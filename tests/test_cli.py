"""统一 CLI、TOML 配置、JSON 输出与预览渲染器的端到端测试。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from casefit import CaseParams
from casefit.cli import main as cli_main
from casefit.render import render_cutaway, render_preview
from render_preview import build_suffix

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "sample_board.epro2"


def test_cli_inspect_json(capsys):
    rc = cli_main(["inspect", str(SAMPLE), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["board"]["unknown_heights"] == ["C1"]
    assert len(payload["board"]["mounting_holes"]) == 4


def test_cli_init_and_build_with_config(tmp_path, capsys):
    cfg = tmp_path / "casefit.toml"
    rc = cli_main(["init", str(SAMPLE), "-o", str(cfg)])
    assert rc == 0
    assert cfg.exists()

    # 取消注释填上 C1 的高度，启用安装孔对位与螺丝孔
    text = cfg.read_text(encoding="utf-8")
    text = re.sub(r'#\s*"C1"\s*=\s*[\d.]+', '"C1" = 1.5', text)
    text = text.replace("standoff_hole_r = 0.0", "standoff_hole_r = 1.35")
    cfg.write_text(text, encoding="utf-8")
    capsys.readouterr()

    out_dir = tmp_path / "out"
    rc = cli_main(
        [
            "build",
            str(SAMPLE),
            "--config",
            str(cfg),
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["report"]["passed"] is True
    assert Path(payload["exported"]["step"]).exists()
    assert Path(payload["exported"]["stl"]).exists()


def test_cli_build_overhang_refuses_then_auto_fixes(tmp_path, capsys):
    out_dir = tmp_path / "out"
    # 探出 3mm 默认必失败（退出码 1），且不导出文件
    rc_fail = cli_main(
        [
            "build",
            str(SAMPLE),
            "--default-height",
            "2.0",
            "--overhang",
            "+x:3.0:9.0:3.4",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc_fail == 1
    fail_payload = json.loads(capsys.readouterr().out)
    assert fail_payload["ok"] is False
    assert fail_payload["exported"] == {}
    assert not (out_dir / "sample_board.step").exists()

    # 开启 --auto-fix 自动开让位槽后必须通过并导出
    rc_ok = cli_main(
        [
            "build",
            str(SAMPLE),
            "--default-height",
            "2.0",
            "--overhang",
            "+x:3.0:9.0:3.4",
            "--auto-fix",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc_ok == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["report"]["passed"] is True
    assert ok_payload["report"]["notches"] == 1
    assert (out_dir / "sample_board.step").exists()


def test_cli_build_aperture_on_flush_connector(tmp_path, capsys):
    out_dir = tmp_path / "out"
    rc = cli_main(
        [
            "build",
            str(SAMPLE),
            "--default-height",
            "2.0",
            "--overhang",
            "+x:0.0:9.0:3.4:0.0:true",
            "--apertures",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["report"]["passed"] is True
    assert payload["report"]["apertures"] == 1


def test_render_suffix_combines_all_flags():
    assert build_suffix() == ""
    assert build_suffix(auto_fix=True, apertures=True) == "_fixed_open"
    assert build_suffix(auto_fix=True, apertures=True, show_board=True) == "_fixed_open_board"
    assert (
        build_suffix(auto_fix=True, apertures=True, show_board=True, with_lid=True)
        == "_fixed_open_board_lid"
    )


@pytest.mark.render
def test_render_accepts_pathlib_path(tmp_path):
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[10.0])
    p1 = tmp_path / "nested" / "preview.png"
    p2 = tmp_path / "nested" / "cutaway.png"

    render_preview(params, p1, size=(320, 240), show_board=True, with_lid=True)
    render_cutaway(params, p2, size=(320, 240), show_board=True, with_lid=True)

    assert p1.exists() and p1.stat().st_size > 1000
    assert p2.exists() and p2.stat().st_size > 1000


def test_cli_build_with_lid_exports_four_files(tmp_path, capsys):
    out_dir = tmp_path / "out_lid"
    rc = cli_main(
        [
            "build",
            str(SAMPLE),
            "--default-height",
            "2.0",
            "--with-lid",
            "--use-mounting-holes",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["report"]["passed"] is True
    assert payload["report"]["lid"]["passed"] is True
    for key in ("step", "stl", "lid_step", "lid_stl"):
        assert Path(payload["exported"][key]).exists()


def test_cli_strict_standoffs_blocks_on_critical_collision(tmp_path, capsys):
    """器件正好压在默认左下支撑柱上时：inspect 必须预警，--strict-standoffs 必须拦下导出。"""
    from tests.test_epro2 import MIL, build_epru, write_epru

    epru = write_epru(
        tmp_path,
        build_epru(
            components=(
                {
                    "designator": "C_BAD",
                    "x": round(3.0 / MIL, 4),
                    "y": round(-3.0 / MIL, 4),
                    "device": {"uuid": "dev-bad", "attrs": {"Height": "2mm"}},
                    "footprint": {"uuid": "fp-bad", "title": "C0805"},
                },
            )
        ),
    )

    rc_insp = cli_main(["inspect", str(epru), "--json"])
    assert rc_insp == 0
    insp = json.loads(capsys.readouterr().out)
    assert len(insp["standoff_warnings"]) == 1
    assert insp["standoff_warnings"][0]["severity"] == "critical"

    out_dir = tmp_path / "out_strict"
    rc_block = cli_main(
        [
            "build",
            str(epru),
            "--strict-standoffs",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc_block == 1
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["ok"] is False
    assert blocked["exported"] == {}

    # 调整 standoff-inset 避开左下角元件后应通过并导出
    rc_pass = cli_main(
        [
            "build",
            str(epru),
            "--standoff-inset",
            "10.0",
            "--strict-standoffs",
            "--no-render",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc_pass == 0
    passed = json.loads(capsys.readouterr().out)
    assert passed["ok"] is True
    assert passed["standoff_warnings"] == []
    assert Path(passed["exported"]["step"]).exists()
