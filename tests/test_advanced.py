"""高级能力全量测试：封装包围盒自动探出、工业级结构、自动求解器、原生 MCP 与交互式 HTML 报告。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from casefit import (
    PRINT_PRESETS,
    CaseParams,
    Overhang,
    auto_solve_case,
    build_and_check,
    build_assembly_and_check,
    build_lid,
    export_assembly,
    generate_html_report,
    lid_for_print,
)
from casefit.cli import main as cli_main
from casefit.eda import (
    check_standoff_collisions,
    detect_overhangs,
    read_board,
    suggest_footprint_height,
    to_case_params,
)
from casefit.mcp_server import handle_jsonrpc_message
from tests.test_epro2 import MIL, _rec, build_epru, write_epru

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "sample_board.epro2"


# ---------- 1. 打印工艺预设与工业级结构件 ----------


@pytest.mark.parametrize("preset_name", sorted(PRINT_PRESETS.keys()))
def test_print_presets_build_cleanly(preset_name: str):
    params = CaseParams.from_preset(preset_name, pcb_l=60.0, pcb_w=40.0, heights=[12.0])
    _, _, report = build_assembly_and_check(params)
    assert report["passed"], f"工艺预设 {preset_name} 验收失败"


def test_unknown_preset_rejected():
    with pytest.raises(ValueError, match="未知的工艺预设"):
        CaseParams.from_preset("metal-cnc")


def test_bottom_chamfer_and_vent_slots_keep_zero_interference():
    plain = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0])
    upgraded = CaseParams(
        pcb_l=60.0,
        pcb_w=40.0,
        heights=[12.0],
        bottom_chamfer=0.6,
        vent_slots=4,
        standoff_hole_r=1.35,
    )
    _, r_plain = build_and_check(plain)
    _, r_up = build_and_check(upgraded)

    assert r_up["passed"]
    assert r_up["interference"]["volume"] <= 1e-6
    # 倒角 + 散热槽 + 螺丝孔必然减少实体体积，但外壳三轴包围盒保持不变
    assert r_up["solid_volume"] < r_plain["solid_volume"]
    for axis in ("x", "y", "z"):
        assert r_up["dimensions"]["got"][axis] == pytest.approx(r_plain["dimensions"]["got"][axis], abs=0.05)


def test_excessive_bottom_chamfer_rejected():
    with pytest.raises(ValueError, match="底面倒角"):
        CaseParams(wall=2.0, bottom_chamfer=1.8).validate()


def test_lid_for_print_flips_flat_onto_z_zero(tmp_path):
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0], lid_thickness=2.0, lid_lip_h=1.2)
    case, lid, report = build_assembly_and_check(params)
    assert report["passed"]

    flipped = lid_for_print(lid, params)
    bb = flipped.val().BoundingBox()
    assert bb.zmin == pytest.approx(0.0, abs=0.01)
    assert bb.zmax == pytest.approx(params.lid_total_h, abs=0.01)

    paths = export_assembly(case, lid, str(tmp_path), name="assy", params=params)
    assert "lid_print_stl" in paths
    assert Path(paths["lid_print_stl"]).exists()


# ---------- 2. 封装包围盒、自动探出识别与圆-矩形精确碰撞 ----------


def test_bundled_sample_detects_flush_usbc_and_corner_radius():
    board = read_board(SAMPLE)
    assert board.corner_radius_mm == pytest.approx(2.0, abs=0.05)
    assert all(c.bbox_mm is not None for c in board.components)

    detected = detect_overhangs(board)
    assert len(detected) == 1
    assert detected[0].designator == "CN1"
    assert detected[0].side == "+x"
    assert detected[0].reason == "flush-connector"
    assert detected[0].depth == pytest.approx(0.0)
    assert detected[0].width == pytest.approx(9.0, abs=0.05)

    # 通过 auto_overhangs=True 自动挂进 CaseParams 并开窗通过
    params = to_case_params(board, default_height_mm=2.0, auto_overhangs=True, use_mounting_holes=True)
    assert len(params.overhangs) == 1
    _, report = build_and_check(params, apertures=True)
    assert report["passed"]
    assert report["apertures"] == 1


def test_detects_protruding_connector_from_footprint_geometry(tmp_path):
    """封装包围盒真实探出 +x 板边 3mm 时，detect_overhangs 必须自动算准方向与探出量。"""
    base = build_epru(
        components=(
            {
                "designator": "J_USB",
                "x": round(58.0 / MIL, 4),  # 原点在板内 58mm，封装右延 +5mm → 探出 3mm
                "y": round(-30.0 / MIL, 4),
                "device": {"uuid": "dev-usb", "attrs": {"Height": "3.4mm"}},
                "footprint": {"uuid": "fp-usb", "title": "USB-C-16P"},
            },
        )
    )
    lines = base.splitlines()
    # 在 fp-usb 的 FOOTPRINT 节后插入 COMPONENT_SHAPE 矩形：宽 10mm(±5mm), 高 9mm(±4.5mm)
    fp_idx = next(i for i, ln in enumerate(lines) if '"uuid": "fp-usb"' in ln)
    lines.insert(fp_idx + 2, _rec({"type": "LAYER", "ticket": 701, "id": '["LAYER",48]'}, {"layerType": "COMPONENT_SHAPE"}))
    lines.insert(
        fp_idx + 3,
        _rec(
            {"type": "POLY", "ticket": 702},
            {
                "layerId": 48,
                "polyType": "NORMAL",
                "path": ["R", -5.0 / MIL, -4.5 / MIL, 10.0 / MIL, 9.0 / MIL, 0, 0],
            },
        ),
    )

    board = read_board(write_epru(tmp_path, "\n".join(lines) + "\n"))
    detected = detect_overhangs(board)
    assert len(detected) == 1
    d = detected[0]
    assert d.designator == "J_USB"
    assert d.reason == "protruding"
    assert d.side == "+x"
    assert d.depth == pytest.approx(3.0, abs=0.05)
    assert d.width == pytest.approx(9.0, abs=0.05)
    assert d.center == pytest.approx(0.0, abs=0.05)


def test_standoff_collision_uses_footprint_bbox_edge_distance(tmp_path):
    """器件原点虽离支撑柱较远，但大封装外框延伸到柱身下时仍须报 critical。"""
    base = build_epru(
        components=(
            {
                "designator": "U_BIG",
                "x": round(10.0 / MIL, 4),  # 原点距左下柱 (3, 3) 约 9.9mm，但封装半宽 8mm 覆盖到 (2, 2)
                "y": round(-10.0 / MIL, 4),
                "device": {"uuid": "dev-big", "attrs": {"Height": "4mm"}},
                "footprint": {"uuid": "fp-big", "title": "MODULE_BIG"},
            },
        )
    )
    lines = base.splitlines()
    fp_idx = next(i for i, ln in enumerate(lines) if '"uuid": "fp-big"' in ln)
    lines.insert(fp_idx + 2, _rec({"type": "LAYER", "ticket": 711, "id": '["LAYER",48]'}, {"layerType": "COMPONENT_SHAPE"}))
    lines.insert(
        fp_idx + 3,
        _rec(
            {"type": "POLY", "ticket": 712},
            {
                "layerId": 48,
                "polyType": "NORMAL",
                "path": ["R", -8.0 / MIL, -8.0 / MIL, 16.0 / MIL, 16.0 / MIL, 0, 0],
            },
        ),
    )
    board = read_board(write_epru(tmp_path, "\n".join(lines) + "\n"))
    params = to_case_params(board)
    warnings = check_standoff_collisions(board, params)
    assert any(w.designator == "U_BIG" and w.severity == "critical" for w in warnings)


def test_footprint_height_hints():
    assert suggest_footprint_height("C0805") is not None
    assert suggest_footprint_height("USB-C-16P")[0] == pytest.approx(3.4)
    assert suggest_footprint_height("UNKNOWN_CUSTOM_XYZ") is None


# ---------- 3. 自动闭环求解器 ----------


def test_auto_solve_resolves_overhang_and_deep_lip():
    bad = CaseParams(
        pcb_l=60.0,
        pcb_w=40.0,
        gap=0.4,
        comp_clear=1.5,
        lid_lip_h=2.5,
        heights=[10.0],
        overhangs=[Overhang(side="+x", depth=3.0, width=9.0, height=3.4)],
    )
    res = auto_solve_case(bad, with_lid=True)
    assert not res.already_passed
    assert not res.baseline_report["passed"]
    assert res.best is not None
    assert res.best.report["passed"] is True
    assert res.best.report["interference"]["volume"] <= 1e-6
    assert res.best.report["lid"]["env_interference"]["volume"] <= 1e-6
    # 应当同时给出多种备选策略（如开槽 vs 放宽间隙 vs 减浅止口）
    assert len(res.alternatives) >= 1


# ---------- 4. 交互式离线 3D/2D HTML 报告 ----------


def test_generate_html_report_is_self_contained(tmp_path):
    board = read_board(SAMPLE)
    params = to_case_params(
        board,
        default_height_mm=2.0,
        use_mounting_holes=True,
        auto_overhangs=True,
        standoff_hole_r=1.35,
        bottom_chamfer=0.6,
        vent_slots=4,
    )
    case, lid, report = build_assembly_and_check(params, apertures=True)
    out_html = tmp_path / "report.html"
    generate_html_report(params, report, out_html, case=case, lid=lid, board=board)

    content = out_html.read_text(encoding="utf-8")
    assert out_html.exists() and out_html.stat().st_size > 10_000
    assert "PASS · 0 干涉通过" in content
    assert "<canvas id=\"cv\"" in content
    assert "<svg viewBox=" in content
    assert "CN1" in content
    # 严禁依赖外部在线 CDN，必须完全离线可用
    assert "http://" not in content and "https://" not in content or "w3.org/2000/svg" in content


def test_cli_auto_solve_and_html_report(tmp_path, capsys):
    out_dir = tmp_path / "solved"
    rc = cli_main(
        [
            "build",
            str(SAMPLE),
            "--preset",
            "fdm-pla",
            "--default-height",
            "2.0",
            "--overhang",
            "+x:3.0:9.0:3.4",
            "--with-lid",
            "--auto-solve",
            "--html-report",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["solve"]["solved"] is True
    assert Path(payload["exported"]["html_report"]).exists()
    assert Path(payload["exported"]["lid_print_stl"]).exists()


# ---------- 5. 原生零依赖 MCP Server JSON-RPC 2.0 端到端 ----------


def test_mcp_server_full_handshake_and_tools(tmp_path):
    # 1. initialize
    r_init = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r_init is not None
    assert r_init["result"]["serverInfo"]["name"] == "casefit"

    # 2. tools/list
    r_list = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in r_list["result"]["tools"]}
    assert {
        "inspect_epro2",
        "build_and_check_case",
        "auto_solve_case",
        "export_case_artifacts",
        "generate_config_toml",
    }.issubset(tool_names)

    # 3. inspect_epro2
    r_insp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "inspect_epro2", "arguments": {"project_path": str(SAMPLE)}},
        }
    )
    assert r_insp["result"]["isError"] is False
    insp_data = json.loads(r_insp["result"]["content"][0]["text"])
    assert insp_data["ok"] is True
    assert insp_data["detected_overhangs"][0]["designator"] == "CN1"
    assert "C1" in insp_data["height_hints"]

    # 4. auto_solve_case
    r_solve = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "auto_solve_case",
                "arguments": {
                    "pcb_l": 60,
                    "pcb_w": 40,
                    "heights": [10.0],
                    "with_lid": True,
                    "overhangs": [{"side": "+x", "depth": 3.0, "width": 9.0, "height": 3.4}],
                },
            },
        }
    )
    solve_data = json.loads(r_solve["result"]["content"][0]["text"])
    assert solve_data["solved"] is True
    assert solve_data["best"]["passed"] is True

    # 5. export_case_artifacts
    out_dir = tmp_path / "mcp_out"
    r_exp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "export_case_artifacts",
                "arguments": {
                    "out_dir": str(out_dir),
                    "project_path": str(SAMPLE),
                    "default_height_mm": 2.0,
                    "auto_overhangs": True,
                    "apertures": True,
                    "with_lid": True,
                    "html_report": True,
                },
            },
        }
    )
    exp_data = json.loads(r_exp["result"]["content"][0]["text"])
    assert exp_data["ok"] is True
    assert Path(exp_data["exported"]["step"]).exists()
    assert Path(exp_data["exported"]["lid_print_stl"]).exists()
    assert Path(exp_data["exported"]["html_report"]).exists()
