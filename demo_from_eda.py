r"""从真实的 `.epro2` 工程直接生成外壳。

用法：

    python demo_from_eda.py "D:\path\to\主控板.epro2"
    python demo_from_eda.py 主控板.epro2 --default-height 2.0 --out-dir out/real

流程：读板框与器件 → 出外壳参数 → 造壳 → 干涉判定 → 导出 STEP/STL → 出预览图。

高度是稀疏数据：`.epro2` 里只有一部分器件写了高度。文件里没写的，这个脚本
**不会自己编一个**，而是让你用 `--default-height` 明确兜底，或者用
`--height CN3=10.0` 逐个指定。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from casefit import build_and_check, export_case, format_report
from casefit.eda import Epro2Error, read_board, to_case_params


def setup_console() -> None:
    """Windows 控制台默认是 GBK，打印 `mm³` 里的 `³` 会直接崩。

    这段以前只存在于 render_preview.py，现在复制过来 —— 两个入口脚本
    都要能在干净环境下跑通，不能指望用户手动 chcp。
    """
    import subprocess

    if sys.platform == "win32":
        try:
            subprocess.run(["chcp", "65001"], capture_output=True, check=False)
        except OSError:
            pass
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace")


def parse_height_args(items: list[str]) -> dict[str, float]:
    """把 `CN3=10.0` 这类命令行参数解析成字典。"""
    out: dict[str, float] = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep:
            raise SystemExit(f"--height 要写成 位号=高度，例如 --height CN3=10.0，收到 {item!r}")
        try:
            out[name.strip()] = float(value)
        except ValueError as exc:
            raise SystemExit(f"--height {item!r} 里的高度不是数字") from exc
    return out


def main(argv: list[str] | None = None) -> int:
    setup_console()

    parser = argparse.ArgumentParser(description="从 .epro2 生成外壳（CaseFit）")
    parser.add_argument("project", type=Path, help=".epro2 或 .epru 文件")
    parser.add_argument("--default-height", type=float, default=None, help="给高度未知器件的兜底值（mm）")
    parser.add_argument("--height", action="append", default=[], metavar="位号=高度", help="按位号指定高度，可重复")
    parser.add_argument("--wall", type=float, default=2.0, help="壁厚（mm），默认 2.0")
    parser.add_argument("--gap", type=float, default=0.4, help="装配间隙（mm），默认 0.4")
    parser.add_argument("--standoff-h", type=float, default=5.0, help="支撑柱高度（mm），默认 5.0")
    parser.add_argument("--out-dir", type=Path, default=Path("out"), help="产物目录，默认 out/")
    parser.add_argument("--no-render", action="store_true", help="只出 STEP/STL，不画预览图")
    args = parser.parse_args(argv)

    try:
        board = read_board(args.project)
    except Epro2Error as exc:
        print(f"读不了这个工程：{exc}", file=sys.stderr)
        return 2

    print(board.describe())
    print()

    if board.unknown_heights:
        names = "、".join(c.designator for c in board.unknown_heights)
        print(f"注意：{len(board.unknown_heights)} 个器件高度未知 —— {names}")
        print("      这些数字文件里没有，别指望它自己变出来。用 --height 或 --default-height 补。")
        print()

    overrides = parse_height_args(args.height)

    try:
        params = to_case_params(
            board,
            wall=args.wall,
            gap=args.gap,
            standoff_h=args.standoff_h,
            default_height_mm=args.default_height,
            overrides=overrides,
        )
    except Epro2Error as exc:
        print(f"参数还没齐：{exc}", file=sys.stderr)
        return 2

    print(
        f"外壳参数：板 {params.pcb_l:.2f} x {params.pcb_w:.2f} mm，"
        f"壁厚 {params.wall}mm，间隙 {params.gap}mm，"
        f"最高器件 {params.h_tall:.2f}mm → 壳体总高 {params.body_h:.2f}mm"
    )
    print()

    case, report = build_and_check(params)
    print(format_report(report))

    if not report["passed"]:
        print("判定没过，不导出 —— 一个装不上的壳子没有导出的意义。", file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.project.stem
    paths = export_case(case, str(args.out_dir), name=stem)
    for kind, path in paths.items():
        size_kb = Path(path).stat().st_size / 1024
        print(f"导出 {kind.upper()}：{path}（{size_kb:.1f} KB）")

    if not args.no_render:
        from render_preview import cut_half, render

        preview = args.out_dir / f"{stem}_preview.png"
        cutaway = args.out_dir / f"{stem}_cutaway.png"
        render(params, preview)
        cut_half(params, cutaway)
        print(f"预览：{preview}")
        print(f"      {cutaway}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())