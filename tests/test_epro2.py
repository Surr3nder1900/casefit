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

from casefit.eda import Board, Epro2Error, read_board, to_case_params

MIL = 0.0254

# 一块 60 x 60mm 的板（2362.2047 mil），和真实工程里的写法一致。
SIDE_MIL = 2362.2047

REAL_PROJECTS = [
    Path(r"D:\gongcheng\gongxun\电路板硬件部分\电路板硬件部分\主控板.epro2"),
    Path(r"D:\gongcheng\gongxun\电路板硬件部分\电路板硬件部分\开关板.epro2"),
]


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
# 真实工程回归（没有文件就跳过，不假装跑过）
# --------------------------------------------------------------------------


def _real_projects() -> list[Path]:
    env = os.environ.get("CASEFIT_REAL_EPRO2")
    if env:
        return [Path(p) for p in env.split(os.pathsep) if p]
    return [p for p in REAL_PROJECTS if p.exists()]


@pytest.mark.parametrize("path", _real_projects() or [pytest.param(None, marks=pytest.mark.skip(reason="本机没有真实工程文件"))])
def test_real_project_regression(path: Path | None):
    """真实工程打脸测试：板框、板厚、器件数必须是这三个硬数字。"""
    board = read_board(path)

    assert isinstance(board, Board)
    # 两块板都是 1.6mm 厚、正方形；主控板 60、开关板 37
    assert board.thickness_mm == pytest.approx(1.6, abs=0.01)
    assert board.size_x_mm == pytest.approx(board.size_y_mm, abs=1e-6)

    if board.size_x_mm == pytest.approx(60.0, abs=0.01):
        assert len(board.components) == 12
        cn1 = next(c for c in board.components if c.designator == "CN1")
        assert cn1.height_mm == pytest.approx(5.9)
    elif board.size_x_mm == pytest.approx(37.0, abs=0.01):
        assert len(board.components) == 9

    # 所有器件都必须落在板框内，否则坐标映射就是错的
    for c in board.components:
        assert -1e-6 <= c.x_mm <= board.size_x_mm + 1e-6, f"{c.designator} 的 x 出界了"
        assert -1e-6 <= c.y_mm <= board.size_y_mm + 1e-6, f"{c.designator} 的 y 出界了"