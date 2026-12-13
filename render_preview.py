"""把生成的壳体渲染成预览图（VTK 离屏渲染，不需要显卡窗口）。

用法：
    python render_preview.py                 # 默认 A 案例，输出 out/case_preview.png
    python render_preview.py B               # 换案例
    python render_preview.py D --fix         # 案例 D 自动开让位槽，输出 *_fixed.png
    python render_preview.py E --open --board

底层渲染逻辑已收进 `casefit.render`，此脚本保留作为内置案例的快捷入口。
"""

from __future__ import annotations

import sys

from casefit import CaseParams, Overhang
from casefit._console import setup_console
from casefit.casegen import build_case, build_lid
from casefit.checks import export_assembly, export_case
from casefit.render import render_cutaway, render_preview, setup_axonometric

# 向后兼容旧导入名：from render_preview import render, cut_half
render = render_preview
cut_half = render_cutaway

CASES = {
    "A": dict(pcb_l=60, pcb_w=40, heights=[12.0]),
    "B": dict(pcb_l=40, pcb_w=30, wall=1.5, standoff_h=3.0, heights=[8.0]),
    "C": dict(pcb_l=100, pcb_w=60, heights=[25.0, 12.0, 5.0]),
    # 案例 D 故意是「会撞」的配置：USB-C 座探出板框 3mm，而单边间隙只有 0.4mm。
    "D": dict(
        pcb_l=60,
        pcb_w=40,
        heights=[10.0],
        overhangs=[Overhang(side="+x", depth=3.0, width=9.0, height=3.4)],
    ),
    # 案例 E 跟 D 相反：USB-C 座贴齐板边（depth=0），不产生任何干涉，
    # 但侧壁是实心的 —— 不开窗，接口就被这层塑料封死了。
    "E": dict(
        pcb_l=60,
        pcb_w=40,
        heights=[10.0],
        overhangs=[Overhang(side="+x", depth=0.0, width=9.0, height=3.4)],
    ),
}


def build_suffix(
    *,
    auto_fix: bool = False,
    apertures: bool = False,
    show_board: bool = False,
    with_lid: bool = False,
) -> str:
    """按约定顺序拼接文件名后缀，支持多开关同时叠加。"""
    parts = []
    if auto_fix:
        parts.append("_fixed")
    if apertures:
        parts.append("_open")
    if show_board:
        parts.append("_board")
    if with_lid:
        parts.append("_lid")
    return "".join(parts)


def main(argv: list[str] | None = None) -> int:
    setup_console()
    raw_args = sys.argv[1:] if argv is None else argv
    pos = [a for a in raw_args if not a.startswith("--")]
    key = (pos[0] if pos else "A").upper()
    if key not in CASES:
        raise SystemExit(f"未知案例 {key}，可选：{', '.join(CASES)}")

    auto_fix = "--fix" in raw_args
    apertures = "--open" in raw_args
    show_board = "--board" in raw_args
    with_lid = "--lid" in raw_args

    params = CaseParams(**CASES[key])
    suffix = build_suffix(
        auto_fix=auto_fix, apertures=apertures, show_board=show_board, with_lid=with_lid
    )
    out = f"out/case_preview{suffix}.png"
    out_cut = f"out/case_cutaway{suffix}.png"

    case = build_case(params, auto_fix=auto_fix, apertures=apertures)
    if with_lid:
        lid = build_lid(params, auto_fix=auto_fix)
        export_assembly(case, lid, "out/case")
    else:
        export_case(case, "out/case")
    render_preview(
        params, out, show_board=show_board, auto_fix=auto_fix, apertures=apertures, with_lid=with_lid
    )
    render_cutaway(
        params,
        out_cut,
        show_board=show_board,
        auto_fix=auto_fix,
        apertures=apertures,
        with_lid=with_lid,
    )

    print(f"预览图 → {out}")
    print(f"剖视图 → {out_cut}")
    h_desc = f"{params.assembly_h} mm（含上盖）" if with_lid else f"{params.body_h} mm"
    print(
        f"案例 {key}: 板 {params.pcb_l}x{params.pcb_w} -> "
        f"外壳 {params.outer_l}x{params.outer_w}x{h_desc}"
        f"{'（已自动开让位槽）' if auto_fix else ''}"
        f"{'（已开插接窗口）' if apertures else ''}"
        f"{'（已画出板子）' if show_board else ''}"
        f"{'（含配套上盖）' if with_lid else ''}"
    )
    return 0


__all__ = ["CASES", "build_suffix", "cut_half", "main", "render", "setup_axonometric"]


if __name__ == "__main__":
    raise SystemExit(main())
