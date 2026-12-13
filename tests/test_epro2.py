"""`.epro2` 解析器的测试。

分两半：

1. **合成 fixture** —— 在临时目录里现造一个 `.epro2` / `.epru`，逐条验证
   解析规则（单位换算、y 轴翻转、高度三态、错误分支）。这部分在任何机器上
   都能跑，不依赖用户手里的工程文件。
2. **真实文件回归** —— 只有在 `CASEFIT_REAL_EPRO2` 环境变量（或默认路径）
   存在时才跑，用来保证解析器没被真实文件打脸。
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from casefit.eda import (
    Board,
    Epro2Error,
    StandoffWarning,
    check_standoff_collisions,
    format_standoff_warnings,
    read_board,
    to_case_params,
)

MIL = 0.0254

# 一块 60 x 60mm 的板（2362.2047 mil），和真实工程里的写法一致。
SIDE_MIL = 2362.2047

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_SAMPLE = REPO_ROOT / "examples" / "sample_board.epro2"


def _rec(head: dict, payload: dict | None = None) -> str:
    """拼一行 .epru 记录：`<头>||<载荷>|`。载荷为空时也要保留两个竖线。"""
    body = "" if payload is None else json.dumps(payload, ensure_ascii=False)
    return json.dumps(head, ensure_ascii=False) + "||" + body + "|"


def build_epru(
    *,
    side_mil: float = SIDE_MIL,
    thicknesses: tuple[float, ...] = (59.449, 1.379, 1.378),
    components: tuple[dict, ...] | None = None,
    with_poly=True,
) -> str:
    """造一份最小但结构真实的 .epru 文本。

    真实文件里顺序是「库文档 → PCB」，这里保持同样的顺序，
    因为解析器要按 DOCHEAD 分节。
    """
    components = components or (
        {
            "designator": "CN1",
            "x": 1000.0,
            "y": -1181.10235,
            "device": {"uuid": "dev-conn", "attrs": {"Z-Height of the Board": "6.05mm"}},
            "footprint": {"uuid": "fp-conn", "title": "CONN-TH_2P"},
        },
        {
            "designator": "C1",
            "x": 500.0,
            "y": -2000.0,
            "device": {"uuid": "dev-cap", "attrs": {"Height - Seated (Max)": "7mm"}},
            "footprint": {"uuid": "fp-cap", "title": "CAP_0805"},
        },
    )

    lines: list[str] = []
    ticket = 0

    # 先写库文档：每个 DEVICE / FOOTPRINT 各占一节
    for index, comp in enumerate(components):
        for kind, payload in (("DEVICE", comp["device"]), ("FOOTPRINT", comp["footprint"])):
            ticket += 1
            lines.append(_rec({"type": "DOCHEAD", "ticket": ticket}, {"docType": kind, "uuid": payload["uuid"]}))
            ticket += 1
            meta = {"title": payload.get("title", payload["uuid"])}
            if "attrs" in payload:
                meta["attributes"] = payload["attrs"]
            lines.append(_rec({"type": "META", "ticket": ticket}, meta))
            _ = index

    # 再写 PCB 节
    ticket += 1
    lines.append(_rec({"type": "DOCHEAD", "ticket": ticket}, {"docType": "PCB"}))
    ticket += 1
    lines.append(
        _rec(
            {"type": "LAYER", "ticket": ticket, "id": '["LAYER",11]'},
            {"layerType": "OUTLINE", "layerName": "Board Outline Layer"},
        )
    )

    if with_poly:
        ticket += 1
        lines.append(
            _rec(
                {"type": "POLY", "ticket": ticket},
                {"polyType": "BOARD_OUTLINE", "layerId": 11, "path": ["R", 0, 0, side_mil, side_mil, 0, 78.7402]},
            )
        )

    for thickness in thicknesses:
        ticket += 1
        lines.append(_rec({"type": "LAYER_PHYS", "ticket": ticket}, {"thickness": thickness}))

    for comp in components:
        cid = f"comp-{comp['designator']}"
        ticket += 1
        lines.append(
            _rec(
                {"type": "COMPONENT", "ticket": ticket, "id": cid},
                {"x": comp["x"], "y": comp["y"], "angle": comp.get("angle", 0)},
            )
        )
        for key, value in (
            ("Designator", comp["designator"]),
            ("Device", comp["device"]["uuid"]),
            ("Footprint", comp["footprint"]["uuid"]),
        ):
            ticket += 1
            lines.append(_rec({"type": "ATTR", "ticket": ticket}, {"parentId": cid, "key": key, "value": value}))

    return "\n".join(lines) + "\n"


def write_epru(tmp_path: Path, text: str, name: str = "board.epru") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def write_epro2(tmp_path: Path, text: str, name: str = "board.epro2") -> Path:
    """造一个真的 zip：project2.json + 一个 .epru。"""
    path = tmp_path / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project2.json", json.dumps({"title": "合成工程"}))
        zf.writestr("board.epru", text)
    return path


# --------------------------------------------------------------------------
# 板框、板厚、单位
# --------------------------------------------------------------------------


def test_reads_outline_in_millimetres(tmp_path):
    board = read_board(write_epru(tmp_path, build_epru()))

    # 2362.2047 mil = 60.000 mm —— 差一点点都说明 mil→mm 换算错了
    assert board.size_x_mm == pytest.approx(60.0, abs=1e-3)
    assert board.size_y_mm == pytest.approx(60.0, abs=1e-3)


def test_sums_layer_stack_for_board_thickness(tmp_path):
    board = read_board(write_epru(tmp_path, build_epru(thicknesses=(59.449, 1.379, 1.378))))

    # 62.206 mil = 1.580 mm
    assert board.thickness_mm == pytest.approx(62.206 * MIL, abs=1e-6)
    assert board.thickness_mm == pytest.approx(1.58, abs=1e-3)


def test_reports_none_when_no_layer_stack(tmp_path):
    board = read_board(write_epru(tmp_path, build_epru(thicknesses=())))

    assert board.thickness_mm is None


def test_reads_dot_epro2_zip_container(tmp_path):
    board = read_board(write_epro2(tmp_path, build_epru()))

    assert board.size_x_mm == pytest.approx(60.0, abs=1e-3)
    assert board.source.endswith(".epro2")


# --------------------------------------------------------------------------
# y 轴翻转
# --------------------------------------------------------------------------


def test_flips_y_when_components_are_negative(tmp_path):
    board = read_board(write_epru(tmp_path, build_epru()))

    assert board.flipped_y is True
    cn1 = next(c for c in board.components if c.designator == "CN1")
    # 原始 y = -1181.10235 mil，翻转后 1181.10235 mil = 30.0mm
    assert cn1.y_mm == pytest.approx(30.0, abs=1e-3)
    assert cn1.x_mm == pytest.approx(1000 * MIL, abs=1e-3)


def test_does_not_flip_when_components_already_inside(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "U1",
                "x": 800.0,
                "y": 900.0,
                "device": {"uuid": "dev-u1", "attrs": {}},
                "footprint": {"uuid": "fp-u1", "title": "TSSOP-16"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))

    assert board.flipped_y is False
    u1 = board.components[0]
    assert u1.y_mm == pytest.approx(900 * MIL, abs=1e-3)


def test_refuses_when_components_cannot_fit_the_outline(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "CN9",
                "x": 100.0,
                "y": -9000.0,
                "device": {"uuid": "dev-cn9", "attrs": {}},
                "footprint": {"uuid": "fp-cn9", "title": "CONN"},
            },
        )
    )

    with pytest.raises(Epro2Error, match="对不上"):
        read_board(write_epru(tmp_path, text))


# --------------------------------------------------------------------------
# 器件高度：三态（属性 / 封装文本 / 未知）
# --------------------------------------------------------------------------


def test_height_from_device_attribute(tmp_path):
    board = read_board(write_epru(tmp_path, build_epru()))

    cn1 = next(c for c in board.components if c.designator == "CN1")
    assert cn1.height_mm == pytest.approx(6.05)
    assert cn1.height_source == "device:Z-Height of the Board"

    c1 = next(c for c in board.components if c.designator == "C1")
    assert c1.height_mm == pytest.approx(7.0)
    assert c1.height_source == "device:Height - Seated (Max)"


def test_height_falls_back_to_footprint_text(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "J1",
                "x": 600.0,
                "y": -600.0,
                "device": {"uuid": "dev-j1", "attrs": {"Supplier Footprint": "插件,D4xL7mm"}},
                "footprint": {"uuid": "fp-j1", "title": "CONN-TH_2P"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))

    j1 = board.components[0]
    assert j1.height_mm == pytest.approx(7.0)
    assert j1.height_source == "footprint-text"


def test_unknown_height_stays_none(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "R1",
                "x": 400.0,
                "y": -400.0,
                "device": {"uuid": "dev-r1", "attrs": {}},
                "footprint": {"uuid": "fp-r1", "title": "R0805"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))

    r1 = board.components[0]
    assert r1.height_mm is None
    assert r1.height_source == "unknown"
    assert board.unknown_heights == (r1,)
    assert board.max_height_mm is None


# --------------------------------------------------------------------------
# 接到外壳参数
# --------------------------------------------------------------------------


def test_to_case_params_refuses_when_height_missing(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "R1",
                "x": 400.0,
                "y": -400.0,
                "device": {"uuid": "dev-r1", "attrs": {}},
                "footprint": {"uuid": "fp-r1", "title": "R0805"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))

    with pytest.raises(Epro2Error, match="R1"):
        to_case_params(board)


def test_to_case_params_uses_default_for_unknown(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "R1",
                "x": 400.0,
                "y": -400.0,
                "device": {"uuid": "dev-r1", "attrs": {}},
                "footprint": {"uuid": "fp-r1", "title": "R0805"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))
    params = to_case_params(board, default_height_mm=1.0)

    assert params.pcb_l == pytest.approx(60.0, abs=1e-3)
    assert params.pcb_w == pytest.approx(60.0, abs=1e-3)
    assert params.h_tall == pytest.approx(1.0)


def test_to_case_params_carries_measured_board_thickness(tmp_path):
    """板厚要从叠层实测值带进 CaseParams，而不是永远停在默认 1.6。

    fixture 叠层加起来是 59.449 + 1.379 + 1.378 mil ≈ 1.58mm，跟默认值只差
    0.02mm —— 正因为差别小，写死 1.6 也看不出来，所以才要单独断言。
    """
    text = build_epru(
        components=(
            {
                "designator": "R1",
                "x": 400.0,
                "y": -400.0,
                "device": {"uuid": "dev-r1", "attrs": {}},
                "footprint": {"uuid": "fp-r1", "title": "R0805"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))
    params = to_case_params(board, default_height_mm=1.0)

    assert board.thickness_mm is not None
    assert params.board_thickness == pytest.approx(board.thickness_mm)


def test_to_case_params_falls_back_to_1_6mm_without_stackup(tmp_path):
    """文件里没有叠层信息时退回 1.6mm，而不是崩掉或给 0。

    板厚只影响预览图上那块板画多厚，缺失不该阻断整个生成流程。
    但退回 0 会让薄片变成零厚度面片，所以必须有个合理默认值。
    """
    text = build_epru(
        thicknesses=(),
        components=(
            {
                "designator": "R1",
                "x": 400.0,
                "y": -400.0,
                "device": {"uuid": "dev-r1", "attrs": {}},
                "footprint": {"uuid": "fp-r1", "title": "R0805"},
            },
        ),
    )
    board = read_board(write_epru(tmp_path, text))
    params = to_case_params(board, default_height_mm=1.0)

    assert board.thickness_mm is None
    assert params.board_thickness == pytest.approx(1.6)


def test_to_case_params_accepts_per_designator_override(tmp_path):
    text = build_epru(
        components=(
            {
                "designator": "R1",
                "x": 400.0,
                "y": -400.0,
                "device": {"uuid": "dev-r1", "attrs": {}},
                "footprint": {"uuid": "fp-r1", "title": "R0805"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))
    params = to_case_params(board, overrides={"R1": 3.0})

    assert params.h_tall == pytest.approx(3.0)


def test_to_case_params_prefers_file_height_over_default(tmp_path):
    board = read_board(write_epru(tmp_path, build_epru()))
    params = to_case_params(board, default_height_mm=99.0)

    # 文件里有高度的一律用文件值，兜底值只填空缺
    assert params.heights == pytest.approx([6.05, 7.0])
    assert params.h_tall == pytest.approx(7.0)


# --------------------------------------------------------------------------
# 错误分支
# --------------------------------------------------------------------------


def test_raises_when_outline_missing(tmp_path):
    with pytest.raises(Epro2Error, match="板框"):
        read_board(write_epru(tmp_path, build_epru(with_poly=False)))


def test_raises_when_not_a_zip(tmp_path):
    bogus = tmp_path / "bogus.epro2"
    bogus.write_text("这不是 zip", encoding="utf-8")

    with pytest.raises(Epro2Error, match="不是 zip"):
        read_board(bogus)


def test_raises_when_file_missing(tmp_path):
    with pytest.raises(Epro2Error, match="找不到"):
        read_board(tmp_path / "nope.epro2")


# --------------------------------------------------------------------------
# 新增边界与健壮性回归：非原点板框、圆弧/独立线段板框、探出件、底层器件、安装孔
# --------------------------------------------------------------------------


def test_reads_non_origin_rect_outline(tmp_path):
    """非原点板框 ["R", x, y, width, height, 0, r] 必须按宽/高算尺寸，不能把宽/高当终点。"""
    text = build_epru(
        components=(
            {
                "designator": "U1",
                "x": 1500.0,
                "y": -1000.0,
                "device": {"uuid": "dev-u1", "attrs": {"Height": "3mm"}},
                "footprint": {"uuid": "fp-u1", "title": "QFN-32"},
            },
        ),
        with_poly=False,
    )
    # 起点 (1000, 500)，宽 2362.2047 (60mm)，高 1574.8031 (40mm)
    outline = _rec(
        {"type": "POLY", "ticket": 999},
        {"polyType": "BOARD_OUTLINE", "layerId": 11, "path": ["R", 1000, 500, 2362.2047, 1574.8031, 0, 0]},
    )
    board = read_board(write_epru(tmp_path, text + outline + "\n"))

    assert board.size_x_mm == pytest.approx(60.0, abs=1e-3)
    assert board.size_y_mm == pytest.approx(40.0, abs=1e-3)
    assert board.components[0].x_mm == pytest.approx(500 * MIL, abs=1e-3)
    assert board.components[0].y_mm == pytest.approx(500 * MIL, abs=1e-3)


def test_reads_poly_outline_with_arc_commands(tmp_path):
    """含 ARC 指令的多段线板框不得把扫掠角当成坐标点污染包围盒。"""
    text = build_epru(
        components=(
            {
                "designator": "U1",
                "x": 500.0,
                "y": -500.0,
                "device": {"uuid": "dev-u1", "attrs": {"Height": "2mm"}},
                "footprint": {"uuid": "fp-u1", "title": "SOIC-8"},
            },
        ),
        with_poly=False,
    )
    # 60x40mm 带 90 度圆角的板框，如果把 90 当坐标会破坏包围盒
    w, h = 2362.2047, 1574.8031
    outline = _rec(
        {"type": "POLY", "ticket": 999},
        {
            "polyType": "BOARD_OUTLINE",
            "layerId": 11,
            "path": [100, 0, "L", w - 100, 0, "ARC", 90, w, 100, "L", w, h, 0, h, 0, 100, "ARC", 90, 100, 0],
        },
    )
    board = read_board(write_epru(tmp_path, text + outline + "\n"))

    assert board.size_x_mm == pytest.approx(60.0, abs=1e-3)
    assert board.size_y_mm == pytest.approx(40.0, abs=1e-3)


def test_reads_outline_from_independent_lines(tmp_path):
    """没有 BOARD_OUTLINE POLY 时，能从 OUTLINE 层独立 LINE 线段算出板框。"""
    text = build_epru(
        components=(
            {
                "designator": "U1",
                "x": 500.0,
                "y": -500.0,
                "device": {"uuid": "dev-u1", "attrs": {"Height": "2mm"}},
                "footprint": {"uuid": "fp-u1", "title": "SOIC-8"},
            },
        ),
        with_poly=False,
    )
    w, h = 2362.2047, 1574.8031
    seg_lines = [
        _rec({"type": "LINE", "ticket": 901}, {"layerId": 11, "startX": 0, "startY": 0, "endX": w, "endY": 0}),
        _rec({"type": "LINE", "ticket": 902}, {"layerId": 11, "startX": w, "startY": 0, "endX": w, "endY": h}),
        _rec({"type": "LINE", "ticket": 903}, {"layerId": 11, "startX": w, "startY": h, "endX": 0, "endY": h}),
        _rec({"type": "LINE", "ticket": 904}, {"layerId": 11, "startX": 0, "startY": h, "endX": 0, "endY": 0}),
    ]
    board = read_board(write_epru(tmp_path, text + "\n".join(seg_lines) + "\n"))

    assert board.size_x_mm == pytest.approx(60.0, abs=1e-3)
    assert board.size_y_mm == pytest.approx(40.0, abs=1e-3)


def test_allows_minor_out_of_outline_overhang_component(tmp_path):
    """真实板上有少量原点超出板框的探出连接器时，仍能正确判定 y 翻转并标出框外位号。"""
    comps = tuple(
        {
            "designator": f"R{i}",
            "x": 300.0 * i,
            "y": -500.0,
            "device": {"uuid": f"dev-r{i}", "attrs": {"Height": "1mm"}},
            "footprint": {"uuid": f"fp-r{i}", "title": "R0805"},
        }
        for i in range(1, 5)
    ) + (
        {
            "designator": "J_EDGE",
            "x": SIDE_MIL + 60.0,  # 原点探出 +x 边约 1.5mm
            "y": -1000.0,
            "device": {"uuid": "dev-edge", "attrs": {"Height": "3.4mm"}},
            "footprint": {"uuid": "fp-edge", "title": "USB-C"},
        },
    )
    board = read_board(write_epru(tmp_path, build_epru(components=comps)))

    assert board.flipped_y is True
    assert board.out_of_outline == ("J_EDGE",)


def test_detects_bottom_side_component_and_checks_standoff(tmp_path):
    """背面器件高度超过 standoff_h 必须拦截，小于则不撑高顶面内腔。"""
    base = build_epru(
        components=(
            {
                "designator": "U1",
                "x": 500.0,
                "y": -500.0,
                "device": {"uuid": "dev-u1", "attrs": {"Height": "4mm"}},
                "footprint": {"uuid": "fp-u1", "title": "QFN"},
            },
        )
    )
    extra = "\n".join(
        [
            _rec({"type": "LAYER", "ticket": 950, "id": '["LAYER",1]'}, {"layerType": "TOP"}),
            _rec({"type": "LAYER", "ticket": 951, "id": '["LAYER",2]'}, {"layerType": "BOTTOM"}),
            _rec({"type": "DOCHEAD", "ticket": 952}, {"docType": "DEVICE", "uuid": "dev-bot"}),
            _rec({"type": "META", "ticket": 953}, {"title": "bot", "attributes": {"Height": "6mm"}}),
        ]
    )
    # 重新拼一份带顶/底层 LAYER 定义的完整文档
    lines = base.splitlines()
    pcb_idx = next(i for i, ln in enumerate(lines) if '"docType": "PCB"' in ln)
    lines.insert(pcb_idx, _rec({"type": "DOCHEAD", "ticket": 952}, {"docType": "DEVICE", "uuid": "dev-bot"}))
    lines.insert(pcb_idx + 1, _rec({"type": "META", "ticket": 953}, {"title": "bot", "attributes": {"Height": "6mm"}}))
    lines.insert(pcb_idx + 2, _rec({"type": "DOCHEAD", "ticket": 954}, {"docType": "FOOTPRINT", "uuid": "fp-bot"}))
    lines.insert(pcb_idx + 3, _rec({"type": "META", "ticket": 955}, {"title": "CAP_BOT"}))
    lines.append(_rec({"type": "LAYER", "ticket": 950, "id": '["LAYER",1]'}, {"layerType": "TOP"}))
    lines.append(_rec({"type": "LAYER", "ticket": 951, "id": '["LAYER",2]'}, {"layerType": "BOTTOM"}))
    lines.append(_rec({"type": "COMPONENT", "ticket": 960, "id": "comp-B1"}, {"layerId": 2, "x": 800.0, "y": -800.0, "angle": 0}))
    lines.append(_rec({"type": "ATTR", "ticket": 961}, {"parentId": "comp-B1", "key": "Designator", "value": "B1"}))
    lines.append(_rec({"type": "ATTR", "ticket": 962}, {"parentId": "comp-B1", "key": "Device", "value": "dev-bot"}))
    lines.append(_rec({"type": "ATTR", "ticket": 963}, {"parentId": "comp-B1", "key": "Footprint", "value": "fp-bot"}))
    _ = extra

    board = read_board(write_epru(tmp_path, "\n".join(lines) + "\n"))
    b1 = next(c for c in board.components if c.designator == "B1")
    assert b1.side == "bottom"

    # 默认 standoff_h=5.0 装不下 6mm 背面器件
    with pytest.raises(Epro2Error, match="背面器件"):
        to_case_params(board, standoff_h=5.0)

    # 抬高 standoff_h=7.0 后通过，且顶面高度仍由 U1(4mm) 决定
    params = to_case_params(board, standoff_h=7.0)
    assert params.h_tall == pytest.approx(4.0)


def test_extracts_mounting_holes_and_maps_to_standoffs(tmp_path):
    """读取 HOLE 与 MountingHole 封装，并在 use_mounting_holes=True 时自动对位支撑柱。"""
    text = build_epru()
    hole_line = _rec(
        {"type": "HOLE", "ticket": 980, "id": "h-1"},
        {"x": 200.0, "y": -200.0, "diameter": 126.0},
    )
    board = read_board(write_epru(tmp_path, text + hole_line + "\n"))
    assert len(board.mounting_holes) == 1
    hx, hy, hd = board.mounting_holes[0]
    assert hx == pytest.approx(200 * MIL, abs=1e-3)
    assert hy == pytest.approx(200 * MIL, abs=1e-3)
    assert hd == pytest.approx(126 * MIL, abs=1e-3)

    params = to_case_params(board, use_mounting_holes=True)
    assert params.standoff_positions is not None
    assert len(params.standoff_positions) == 1
    assert params.standoff_positions[0][0] == pytest.approx(hx - board.size_x_mm / 2, abs=1e-3)


def test_overrides_typo_and_negative_height_rejected(tmp_path):
    """overrides 拼错位号或填负数高度必须报错，不得静默忽略。"""
    board = read_board(write_epru(tmp_path, build_epru()))

    with pytest.raises(Epro2Error, match="CN99"):
        to_case_params(board, overrides={"CN99": 5.0})

    with pytest.raises(Epro2Error, match="负数"):
        to_case_params(board, overrides={"CN1": -1.0})

    with pytest.raises(Epro2Error, match="负数"):
        to_case_params(board, default_height_mm=-2.0)


def test_footprint_text_converts_mil_unit(tmp_path):
    """封装文本里的 L=200mil 必须换算成 5.08mm，而不是当成 200mm。"""
    text = build_epru(
        components=(
            {
                "designator": "J1",
                "x": 600.0,
                "y": -600.0,
                "device": {"uuid": "dev-j1", "attrs": {"Description": "PIN L=200mil"}},
                "footprint": {"uuid": "fp-j1", "title": "HDR"},
            },
        )
    )
    board = read_board(write_epru(tmp_path, text))
    assert board.components[0].height_mm == pytest.approx(200 * MIL, abs=1e-3)


def test_bundled_sample_board_end_to_end():
    """仓库内置样例工程必须可随时在任意机器上跑通解析与参数转换。"""
    assert BUNDLED_SAMPLE.exists()
    board = read_board(BUNDLED_SAMPLE)
    assert board.size_x_mm == pytest.approx(60.0, abs=0.05)
    assert board.size_y_mm == pytest.approx(40.0, abs=0.05)
    assert board.thickness_mm == pytest.approx(1.6, abs=0.02)
    assert len(board.mounting_holes) == 4
    assert [c.designator for c in board.unknown_heights] == ["C1"]


def test_standoff_collision_warns_critical_and_warning(tmp_path):
    """靠近支撑柱的器件必须被预警，且严格区分高危(<=r)与注意(<=r+clearance)。"""
    # 60x60mm 板，默认左下支撑柱在 (3.0, 3.0)，半径 2.5mm，阈值 4.0mm
    comps = (
        {
            "designator": "C_HIT",
            "x": round(3.5 / MIL, 4),   # 距 (3.0, 3.0) 约 0.5mm -> critical
            "y": round(-3.0 / MIL, 4),
            "device": {"uuid": "dev-hit", "attrs": {"Height": "2mm"}},
            "footprint": {"uuid": "fp-hit", "title": "C0805"},
        },
        {
            "designator": "R_NEAR",
            "x": round(6.2 / MIL, 4),   # 距 (3.0, 3.0) 约 3.2mm (2.5 < 3.2 <= 4.0) -> warning
            "y": round(-3.0 / MIL, 4),
            "device": {"uuid": "dev-near", "attrs": {"Height": "1mm"}},
            "footprint": {"uuid": "fp-near", "title": "R0805"},
        },
        {
            "designator": "U_SAFE",
            "x": round(30.0 / MIL, 4),  # 板中央，安全
            "y": round(-30.0 / MIL, 4),
            "device": {"uuid": "dev-safe", "attrs": {"Height": "3mm"}},
            "footprint": {"uuid": "fp-safe", "title": "QFN-32"},
        },
    )
    board = read_board(write_epru(tmp_path, build_epru(components=comps)))
    params = to_case_params(board, standoff_r=2.5, standoff_inset=3.0)

    warnings = check_standoff_collisions(board, params, clearance_mm=1.5)
    assert len(warnings) == 2
    assert isinstance(warnings[0], StandoffWarning)
    # 最危险的高危项必须排在第一位
    assert warnings[0].designator == "C_HIT"
    assert warnings[0].severity == "critical"
    assert warnings[1].designator == "R_NEAR"
    assert warnings[1].severity == "warning"
    text = format_standoff_warnings(warnings)
    assert "高危" in text and "C_HIT" in text and "R_NEAR" in text

    # 把支撑柱内缩调整到远离左下角后，预警清零
    safe_params = to_case_params(board, standoff_r=2.5, standoff_inset=12.0)
    assert check_standoff_collisions(board, safe_params, clearance_mm=1.5) == []


def test_standoff_collision_resolved_by_mounting_holes(tmp_path):
    """默认四角柱撞到角落元件，启用板上安全安装孔对位后预警清零。"""
    comps = (
        {
            "designator": "C_CORNER",
            "x": round(3.0 / MIL, 4),
            "y": round(-3.0 / MIL, 4),
            "device": {"uuid": "dev-c", "attrs": {"Height": "2mm"}},
            "footprint": {"uuid": "fp-c", "title": "C0805"},
        },
    )
    text = build_epru(components=comps)
    # 安装孔放在远离左下角元件的位置
    holes = "\n".join(
        [
            _rec({"type": "HOLE", "ticket": 981, "id": "h-1"}, {"x": round(15.0 / MIL, 4), "y": round(-15.0 / MIL, 4), "diameter": 126.0}),
            _rec({"type": "HOLE", "ticket": 982, "id": "h-2"}, {"x": round(45.0 / MIL, 4), "y": round(-45.0 / MIL, 4), "diameter": 126.0}),
        ]
    )
    board = read_board(write_epru(tmp_path, text + holes + "\n"))

    default_params = to_case_params(board)
    assert len(check_standoff_collisions(board, default_params)) == 1

    aligned_params = to_case_params(board, use_mounting_holes=True)
    assert check_standoff_collisions(board, aligned_params) == []


# --------------------------------------------------------------------------
# 真实工程回归（通过环境变量 CASEFIT_REAL_EPRO2 传入，未设置则跳过）
# --------------------------------------------------------------------------


def _real_projects() -> list[Path]:
    env = os.environ.get("CASEFIT_REAL_EPRO2")
    if env:
        return [Path(p) for p in env.split(os.pathsep) if p and Path(p).exists()]
    return []


@pytest.mark.parametrize(
    "path",
    _real_projects() or [pytest.param(None, marks=pytest.mark.skip(reason="未设置 CASEFIT_REAL_EPRO2"))],
)
def test_real_project_regression(path: Path | None):
    """外部真实工程回归（通过 CASEFIT_REAL_EPRO2 指定路径启用）。"""
    board = read_board(path)

    assert isinstance(board, Board)
    assert board.size_x_mm > 0 and board.size_y_mm > 0
    for c in board.components:
        if c.designator not in board.out_of_outline:
            assert -0.1 <= c.x_mm <= board.size_x_mm + 0.1
            assert -0.1 <= c.y_mm <= board.size_y_mm + 0.1