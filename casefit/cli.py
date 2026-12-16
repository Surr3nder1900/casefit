"""CaseFit 命令行入口。

三个子命令覆盖日常与 CI 全流程：

  casefit inspect board.epro2 [--json]        查看板框、器件高度与缺口
  casefit init    board.epro2 [-o casefit.toml] 生成可复用的 TOML 参数配置草稿
  casefit build   board.epro2 [选项]           一键生成外壳、数值验收并导出 STEP/STL/预览图

退出码约定：
  0  验收通过并完成导出
  1  几何/干涉检查未通过（拒绝导出）
  2  文件读取失败或参数非法
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import (
    PRINT_PRESETS,
    CaseParams,
    Overhang,
    build_and_check,
    build_assembly_and_check,
    export_assembly,
    export_case,
    format_report,
)
from ._console import setup_console
from .eda import (
    Board,
    Epro2Error,
    StandoffWarning,
    check_standoff_collisions,
    detect_overhangs,
    format_standoff_warnings,
    read_board,
    suggest_footprint_height,
    to_case_params,
)
from .solver import auto_solve_case


def parse_height_args(items: List[str]) -> Dict[str, float]:
    """把 `CN3=10.0` 这类命令行参数解析成字典。"""
    out: Dict[str, float] = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep or not name.strip():
            raise ValueError(f"--height 要写成 位号=高度，例如 --height CN3=10.0，收到 {item!r}")
        try:
            out[name.strip()] = float(value)
        except ValueError as exc:
            raise ValueError(f"--height {item!r} 里的高度不是数字") from exc
    return out


def parse_overhang_arg(spec: str) -> Overhang:
    """解析 `--overhang side:depth:width:height[:center[:accessible]]`。

    示例：
      +x:3.0:9.0:3.4           -> 探出 +x 3mm、宽 9mm、高 3.4mm、居中、可插接
      +x:0:9.0:3.4:5.0:true    -> 贴齐 +x 边、偏心 +5mm、需开插接窗口
    """
    parts = [p.strip() for p in spec.split(":")]
    if not (4 <= len(parts) <= 6):
        raise ValueError(
            f"--overhang 格式应为 side:depth:width:height[:center[:accessible]]，"
            f"例如 +x:3.0:9.0:3.4，收到 {spec!r}"
        )
    side = parts[0]
    try:
        depth = float(parts[1])
        width = float(parts[2])
        height = float(parts[3])
        center = float(parts[4]) if len(parts) >= 5 and parts[4] != "" else 0.0
    except ValueError as exc:
        raise ValueError(f"--overhang {spec!r} 里包含非法数字") from exc

    accessible = True
    if len(parts) == 6 and parts[5] != "":
        low = parts[5].lower()
        if low in ("true", "1", "yes", "y"):
            accessible = True
        elif low in ("false", "0", "no", "n"):
            accessible = False
        else:
            raise ValueError(f"--overhang {spec!r} 的 accessible 必须是 true/false")

    return Overhang(
        side=side,
        depth=depth,
        width=width,
        height=height,
        center=center,
        accessible=accessible,
    )


def load_config(path: Path) -> Dict[str, Any]:
    """读取 TOML 配置文件（支持 `[case]`、`[heights]`、`[[overhangs]]`）。"""
    if not path.exists():
        raise ValueError(f"找不到配置文件：{path}")
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"配置文件 {path} 的 TOML 语法错误：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"配置文件 {path} 顶层必须是表")
    return data


def board_to_dict(board: Board) -> Dict[str, Any]:
    """把 `Board` 转成可 JSON 序列化的字典，供 CI 或 AI Agent 调用。"""
    return {
        "source": board.source,
        "size_x_mm": round(board.size_x_mm, 4),
        "size_y_mm": round(board.size_y_mm, 4),
        "corner_radius_mm": round(board.corner_radius_mm, 4),
        "thickness_mm": round(board.thickness_mm, 4) if board.thickness_mm is not None else None,
        "flipped_y": board.flipped_y,
        "max_height_mm": board.max_height_mm,
        "unknown_heights": [c.designator for c in board.unknown_heights],
        "out_of_outline": list(board.out_of_outline),
        "mounting_holes": [
            {"x_mm": round(x, 4), "y_mm": round(y, 4), "diameter_mm": round(d, 4)}
            for x, y, d in board.mounting_holes
        ],
        "components": [asdict(c) for c in board.components],
    }


def _preview_standoff_warnings(
    board: Board,
    *,
    use_mounting_holes: bool = False,
    standoff_r: float = 2.5,
    standoff_inset: float = 3.0,
    clearance_mm: float = 1.5,
) -> List[StandoffWarning]:
    """在不要求补全器件高度的前提下，对支撑柱与板上器件做平面碰撞预检。"""
    standoff_positions = None
    if use_mounting_holes and board.mounting_holes:
        standoff_positions = [
            (hx - board.size_x_mm / 2.0, hy - board.size_y_mm / 2.0)
            for hx, hy, _ in board.mounting_holes
        ]
    try:
        probe_params = CaseParams(
            pcb_l=board.size_x_mm,
            pcb_w=board.size_y_mm,
            standoff_r=standoff_r,
            standoff_inset=standoff_inset,
            standoff_positions=standoff_positions,
            heights=[0.0],
        )
        probe_params.validate()
    except ValueError:
        return []
    return check_standoff_collisions(board, probe_params, clearance_mm=clearance_mm)


def generate_config_template(board: Board) -> str:
    """根据已解析的板卡信息生成带注释的 `casefit.toml` 草稿。"""
    use_holes = bool(board.mounting_holes)
    preview_warnings = _preview_standoff_warnings(board, use_mounting_holes=use_holes)
    detected = detect_overhangs(board)

    lines = [
        f"# CaseFit 配置文件（由 {board.source} 自动生成）",
        f"# 板框：{board.size_x_mm:.2f} x {board.size_y_mm:.2f} mm"
        + (f"，板角 R{board.corner_radius_mm:.1f}" if board.corner_radius_mm > 0.05 else "")
        + (f"，板厚 {board.thickness_mm:.3f} mm" if board.thickness_mm else ""),
    ]
    if preview_warnings:
        lines.append(f"# 注意：当前支撑柱配置检测到 {len(preview_warnings)} 处靠近器件预警：")
        for w in preview_warnings[:5]:
            lines.append(f"#   {w.describe()}")
    lines.extend(
        [
            "",
            "[case]",
            '# preset = "fdm-pla"     # 可选工艺预设：fdm-pla / fdm-petg / sla-resin',
            "wall = 2.0",
            "gap = 0.4",
            "standoff_h = 5.0",
            "standoff_r = 2.5",
            "standoff_inset = 3.0",
            "standoff_hole_r = 0.0    # 需要螺丝底孔可设为如 1.35（M3 自攻孔）",
            "comp_clear = 1.5",
            "fillet_r = 3.0",
            "bottom_chamfer = 0.0     # 外底面防大象脚 45° 倒角，FDM 推荐 0.6",
            "vent_slots = 0           # 底板中央自动避柱散热槽数量，如 4",
            "with_lid = false         # 设为 true 同时生成配套带止口上盖并联合验收",
            "lid_thickness = 2.0",
            "lid_lip_h = 1.2",
            "lid_lip_wall = 1.6",
            "lid_clear = 0.2",
            "auto_fix = false         # 撞墙的探出连接器是否自动开顶部敞口让位槽",
            "apertures = false        # 贴边可插接器件是否自动开封闭插接窗口",
            f"auto_overhangs = {'true' if detected else 'false'}",
            f"use_mounting_holes = {'true' if use_holes else 'false'}",
            "# default_height = 2.0   # 取消注释可给所有未知高度器件统一兜底",
            "",
            "[heights]",
            "# 在这里按位号填写高度（mm），优先级高于工程文件属性与 default_height。",
        ]
    )
    if board.unknown_heights:
        for c in board.unknown_heights:
            fp = c.footprint or "未知封装"
            hint = suggest_footprint_height(c.footprint)
            if hint is not None:
                h_ref, note = hint
                lines.append(
                    f'# "{c.designator}" = {h_ref:.1f}   # {fp}（{note}，请实测复核）@ ({c.x_mm:.1f}, {c.y_mm:.1f})'
                )
            else:
                lines.append(f'# "{c.designator}" = 2.0   # {fp} @ ({c.x_mm:.1f}, {c.y_mm:.1f})')
    else:
        lines.append("# 所有器件均已从工程文件读到高度，按需覆盖即可。")

    if detected:
        lines.append("")
        lines.append(f"# 以下 {len(detected)} 处接口已由封装包围盒自动检出（auto_overhangs = true 时自动生效，也可取消注释手调）：")
        for d in detected:
            h_est = d.height_mm if d.height_mm is not None else 3.4
            lines.extend(
                [
                    f"# [[overhangs]]  # {d.describe()}",
                    f'# side = "{d.side}"',
                    f"# depth = {d.depth:.2f}",
                    f"# width = {d.width:.2f}",
                    f"# height = {h_est:.2f}",
                    f"# center = {d.center:.2f}",
                    "# accessible = true",
                ]
            )
    else:
        lines.extend(
            [
                "",
                "# 探出板框或贴边需要开窗的接口，取消注释并按实测填写：",
                "# [[overhangs]]",
                '# side = "+x"           # "+x" / "-x" / "+y" / "-y"',
                "# depth = 0.0           # 探出板框距离（mm），0 表示贴齐板边",
                "# width = 9.0           # 沿板边宽度（mm）",
                "# height = 3.4          # 相对板顶面高度（mm）",
                "# center = 0.0          # 沿板边相对板中心的偏移（mm）",
                "# accessible = true     # 是否需要对外插接",
            ]
        )
    lines.append("")
    return "\n".join(lines)


def _add_build_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("project", type=Path, help=".epro2 或 .epru 工程文件")
    parser.add_argument("-c", "--config", type=Path, default=None, help="TOML 配置文件（如 casefit.toml）")
    parser.add_argument(
        "--preset",
        choices=sorted(PRINT_PRESETS.keys()),
        default=None,
        help="3D 打印工艺预设（fdm-pla / fdm-petg / sla-resin）",
    )
    parser.add_argument("--default-height", type=float, default=None, help="高度未知器件的兜底值（mm）")
    parser.add_argument("--height", action="append", default=[], metavar="位号=高度", help="按位号指定高度，可重复")
    parser.add_argument(
        "--overhang",
        action="append",
        default=[],
        metavar="side:depth:width:height[:center[:accessible]]",
        help="声明探出或贴边接口（如 +x:3.0:9.0:3.4），可重复",
    )
    parser.add_argument("--auto-overhangs", action="store_true", default=None, help="自动从封装包围盒识别探出/贴边接口")
    parser.add_argument("--wall", type=float, default=None, help="侧壁与底板厚度（mm），默认 2.0")
    parser.add_argument("--gap", type=float, default=None, help="板边到内壁装配间隙（mm），默认 0.4")
    parser.add_argument("--standoff-h", type=float, default=None, help="支撑柱高度（mm），默认 5.0")
    parser.add_argument("--standoff-r", type=float, default=None, help="支撑柱半径（mm），默认 2.5")
    parser.add_argument("--standoff-inset", type=float, default=None, help="支撑柱内缩距离（mm），默认 3.0")
    parser.add_argument("--standoff-hole-r", type=float, default=None, help="支撑柱螺丝底孔半径（mm），默认 0")
    parser.add_argument("--standoff-clearance", type=float, default=1.5, help="支撑柱碰撞预警安全余量（mm），默认 1.5")
    parser.add_argument("--strict-standoffs", action="store_true", default=None, help="存在高危支撑柱碰撞时拒绝导出")
    parser.add_argument("--comp-clear", type=float, default=None, help="器件顶部安全间隙（mm），默认 1.5")
    parser.add_argument("--fillet-r", type=float, default=None, help="外壁竖棱圆角半径（mm），默认 3.0")
    parser.add_argument("--bottom-chamfer", type=float, default=None, help="底面防大象脚 45° 倒角（mm），默认 0")
    parser.add_argument("--vent-slots", type=int, default=None, help="底板自动避柱散热槽数量，默认 0")
    parser.add_argument("--with-lid", action="store_true", default=None, help="同时生成配套上盖并执行三方联合干涉验收")
    parser.add_argument("--lid-thickness", type=float, default=None, help="上盖顶板厚度（mm），默认 2.0")
    parser.add_argument("--lid-lip-h", type=float, default=None, help="上盖内嵌止口高度（mm），默认 1.2")
    parser.add_argument("--lid-lip-wall", type=float, default=None, help="上盖止口壁厚（mm），默认 1.6")
    parser.add_argument("--lid-clear", type=float, default=None, help="上盖止口单边滑配间隙（mm），默认 0.2")
    parser.add_argument("--auto-fix", action="store_true", default=None, help="为撞墙的探出器件自动开让位槽")
    parser.add_argument("--auto-solve", action="store_true", default=None, help="发生干涉时自动搜索最优 0 干涉方案并应用")
    parser.add_argument("--apertures", action="store_true", default=None, help="为贴边可插接器件自动开插接窗口")
    parser.add_argument("--use-mounting-holes", action="store_true", default=None, help="支撑柱自动对位到板上安装孔")
    parser.add_argument("--out-dir", type=Path, default=Path("out"), help="产物输出目录，默认 out/")
    parser.add_argument("--name", type=str, default=None, help="导出文件名前缀（默认跟随工程文件名）")
    parser.add_argument("--no-render", action="store_true", help="只导出 STEP/STL，不渲染预览图")
    parser.add_argument("--html-report", action="store_true", help="额外生成离线交互式 3D/2D HTML 工程验收报告")
    parser.add_argument("--show-board", action="store_true", help="预览图里一并画出真实板厚薄片")
    parser.add_argument("--json", dest="as_json", action="store_true", help="以 JSON 格式输出结果（适合 CI / Agent）")


def _emit_error(msg: str, *, as_json: bool, code: int = 2) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
    else:
        print(msg, file=sys.stderr)
    return code


def run_inspect(args: argparse.Namespace) -> int:
    try:
        board = read_board(args.project)
    except Epro2Error as exc:
        return _emit_error(f"读不了这个工程：{exc}", as_json=args.as_json, code=2)

    use_holes = bool(getattr(args, "use_mounting_holes", False))
    warnings = _preview_standoff_warnings(board, use_mounting_holes=use_holes)
    detected = detect_overhangs(board)
    height_hints = {}
    for c in board.unknown_heights:
        h = suggest_footprint_height(c.footprint)
        if h is not None:
            height_hints[c.designator] = {"suggested_height_mm": h[0], "note": h[1]}

    if args.as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "board": board_to_dict(board),
                    "detected_overhangs": [asdict(d) for d in detected],
                    "standoff_warnings": [asdict(w) for w in warnings],
                    "height_hints": height_hints,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(board.describe())
        if detected:
            print()
            print(f"自动检出探出/贴边接口：{len(detected)} 处（可在 build 时加 --auto-overhangs 自动启用）")
            for d in detected:
                print("  " + d.describe())
        if warnings:
            print()
            print(format_standoff_warnings(warnings, has_mounting_holes=bool(board.mounting_holes)))
    return 0


def run_init(args: argparse.Namespace) -> int:
    try:
        board = read_board(args.project)
    except Epro2Error as exc:
        print(f"读不了这个工程：{exc}", file=sys.stderr)
        return 2

    out_path: Path = args.output
    if out_path.exists() and not args.force:
        print(f"配置文件已存在：{out_path}（加 --force 可覆盖）", file=sys.stderr)
        return 2

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(generate_config_template(board), encoding="utf-8")
    print(f"已生成配置模板：{out_path}")
    if board.unknown_heights:
        names = "、".join(c.designator for c in board.unknown_heights)
        print(f"提示：有 {len(board.unknown_heights)} 个器件高度未知（{names}），请在 [heights] 中补全或启用 default_height。")
    return 0


def run_build(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "as_json", False))

    try:
        board = read_board(args.project)
    except Epro2Error as exc:
        return _emit_error(f"读不了这个工程：{exc}", as_json=as_json, code=2)

    cfg: Dict[str, Any] = {}
    if getattr(args, "config", None) is not None:
        try:
            cfg = load_config(args.config)
        except ValueError as exc:
            return _emit_error(str(exc), as_json=as_json, code=2)

    case_cfg: Dict[str, Any] = cfg.get("case", {}) if isinstance(cfg.get("case"), dict) else {}
    heights_cfg: Dict[str, Any] = cfg.get("heights", {}) if isinstance(cfg.get("heights"), dict) else {}
    overhangs_cfg = cfg.get("overhangs", [])

    def pick(cli_val: Any, key: str, default: Any) -> Any:
        if cli_val is not None:
            return cli_val
        return case_cfg.get(key, default)

    try:
        overrides: Dict[str, float] = {str(k): float(v) for k, v in heights_cfg.items()}
        overrides.update(parse_height_args(args.height))

        overhangs: List[Overhang] = []
        if isinstance(overhangs_cfg, list):
            for item in overhangs_cfg:
                if not isinstance(item, dict):
                    raise ValueError("配置文件中的 [[overhangs]] 每项必须是表")
                overhangs.append(
                    Overhang(
                        side=str(item["side"]),
                        depth=float(item["depth"]),
                        width=float(item["width"]),
                        height=float(item["height"]),
                        center=float(item.get("center", 0.0)),
                        accessible=bool(item.get("accessible", True)),
                    )
                )
        for spec in getattr(args, "overhang", []):
            overhangs.append(parse_overhang_arg(spec))
    except (ValueError, KeyError) as exc:
        return _emit_error(f"参数解析失败：{exc}", as_json=as_json, code=2)

    preset_name = pick(getattr(args, "preset", None), "preset", None)
    preset_defaults: Dict[str, Any] = {}
    if preset_name is not None:
        if preset_name not in PRINT_PRESETS:
            return _emit_error(f"未知的工艺预设：{preset_name}", as_json=as_json, code=2)
        preset_defaults = dict(PRINT_PRESETS[preset_name])

    def pick_preset(cli_val: Any, key: str, fallback: Any) -> Any:
        if cli_val is not None:
            return cli_val
        if key in case_cfg:
            return case_cfg[key]
        if key in preset_defaults:
            return preset_defaults[key]
        return fallback

    default_height = pick(args.default_height, "default_height", None)
    wall = float(pick_preset(args.wall, "wall", 2.0))
    gap = float(pick_preset(args.gap, "gap", 0.4))
    standoff_h = float(pick(args.standoff_h, "standoff_h", 5.0))
    standoff_r = float(pick(getattr(args, "standoff_r", None), "standoff_r", 2.5))
    standoff_inset = float(pick(getattr(args, "standoff_inset", None), "standoff_inset", 3.0))
    standoff_hole_r = float(pick(getattr(args, "standoff_hole_r", None), "standoff_hole_r", 0.0))
    standoff_clearance = float(getattr(args, "standoff_clearance", 1.5))
    strict_standoffs = bool(pick(getattr(args, "strict_standoffs", None), "strict_standoffs", False))
    comp_clear = float(pick_preset(getattr(args, "comp_clear", None), "comp_clear", 1.5))
    fillet_r = float(pick(getattr(args, "fillet_r", None), "fillet_r", 3.0))
    bottom_chamfer = float(pick_preset(getattr(args, "bottom_chamfer", None), "bottom_chamfer", 0.0))
    vent_slots = int(pick(getattr(args, "vent_slots", None), "vent_slots", 0))
    with_lid = bool(pick(getattr(args, "with_lid", None), "with_lid", False))
    lid_thickness = float(pick(getattr(args, "lid_thickness", None), "lid_thickness", 2.0))
    lid_lip_h = float(pick(getattr(args, "lid_lip_h", None), "lid_lip_h", 1.2))
    lid_lip_wall = float(pick(getattr(args, "lid_lip_wall", None), "lid_lip_wall", 1.6))
    lid_clear = float(pick_preset(getattr(args, "lid_clear", None), "lid_clear", 0.2))
    auto_fix = bool(pick(getattr(args, "auto_fix", None), "auto_fix", False))
    auto_solve = bool(pick(getattr(args, "auto_solve", None), "auto_solve", False))
    apertures = bool(pick(getattr(args, "apertures", None), "apertures", False))
    auto_overhangs = bool(pick(getattr(args, "auto_overhangs", None), "auto_overhangs", False))
    use_mounting_holes = bool(pick(getattr(args, "use_mounting_holes", None), "use_mounting_holes", False))

    if not as_json:
        print(board.describe())
        print()
        if board.unknown_heights:
            names = "、".join(c.designator for c in board.unknown_heights)
            print(f"注意：{len(board.unknown_heights)} 个器件高度未知 —— {names}")
            print("      这些数字文件里没有，别指望它自己变出来。用 --height / --default-height 或配置文件补。")
            print()

    try:
        params: CaseParams = to_case_params(
            board,
            wall=wall,
            gap=gap,
            standoff_h=standoff_h,
            standoff_r=standoff_r,
            standoff_hole_r=standoff_hole_r,
            standoff_inset=standoff_inset,
            comp_clear=comp_clear,
            fillet_r=fillet_r,
            bottom_chamfer=bottom_chamfer,
            vent_slots=vent_slots,
            lid_thickness=lid_thickness,
            lid_lip_h=lid_lip_h,
            lid_lip_wall=lid_lip_wall,
            lid_clear=lid_clear,
            default_height_mm=default_height,
            overrides=overrides,
            overhangs=overhangs,
            use_mounting_holes=use_mounting_holes,
            auto_overhangs=auto_overhangs,
        )
        standoff_warnings = check_standoff_collisions(board, params, clearance_mm=standoff_clearance)
    except (Epro2Error, ValueError) as exc:
        return _emit_error(f"参数还没齐或不合法：{exc}", as_json=as_json, code=2)

    solve_info: Optional[Dict[str, Any]] = None
    lid = None
    if with_lid:
        case, lid, report = build_assembly_and_check(params, auto_fix=auto_fix, apertures=apertures)
    else:
        case, report = build_and_check(params, auto_fix=auto_fix, apertures=apertures)

    if auto_solve and not report["passed"]:
        solved = auto_solve_case(params, with_lid=with_lid, apertures=apertures)
        solve_info = solved.to_dict()
        if solved.best is not None:
            params = solved.best.params
            auto_fix = solved.best.auto_fix
            if with_lid:
                case, lid, report = build_assembly_and_check(params, auto_fix=auto_fix, apertures=apertures)
            else:
                case, report = build_and_check(params, auto_fix=auto_fix, apertures=apertures)
            if not as_json:
                print(f"自动求解生效：{solved.best.summary}")
                print()

    has_critical_standoff = any(w.severity == "critical" for w in standoff_warnings)
    if strict_standoffs and has_critical_standoff:
        report["passed"] = False

    if not as_json:
        if standoff_warnings:
            print(format_standoff_warnings(standoff_warnings, has_mounting_holes=bool(board.mounting_holes)))
            print()
        lid_note = f"（合盖总高 {params.assembly_h:.2f}mm）" if with_lid else ""
        print(
            f"外壳参数：板 {params.pcb_l:.2f} x {params.pcb_w:.2f} mm（厚 {params.board_thickness:.2f}mm），"
            f"壁厚 {params.wall}mm，间隙 {params.gap}mm，"
            f"最高器件 {params.h_tall:.2f}mm → 壳体总高 {params.body_h:.2f}mm{lid_note}"
        )
        print()
        print(format_report(report))

    if not report["passed"]:
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "board": board_to_dict(board),
                        "standoff_warnings": [asdict(w) for w in standoff_warnings],
                        "report": report,
                        "solve": solve_info,
                        "exported": {},
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if strict_standoffs and has_critical_standoff:
                print("严格支撑柱检查未通过（存在高危碰撞），拒绝导出。", file=sys.stderr)
            else:
                print("判定没过，不导出 —— 一个装不上的壳子没有导出的意义。", file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem = getattr(args, "name", None) or args.project.stem
    if with_lid and lid is not None:
        paths = export_assembly(case, lid, str(args.out_dir), name=stem, params=params)
    else:
        paths = export_case(case, str(args.out_dir), name=stem)
    exported: Dict[str, str] = dict(paths)

    if not as_json:
        for kind, path in paths.items():
            size_kb = Path(path).stat().st_size / 1024
            print(f"导出 {kind.upper()}：{path}（{size_kb:.1f} KB）")

    if getattr(args, "html_report", False):
        from .html_report import generate_html_report

        html_path = args.out_dir / f"{stem}_report.html"
        generate_html_report(
            params,
            report,
            html_path,
            case=case,
            lid=lid,
            board=board,
            standoff_warnings=standoff_warnings,
            title=f"CaseFit 工程验收报告 — {stem}",
        )
        exported["html_report"] = str(html_path)
        if not as_json:
            print(f"交互式 3D 报告：{html_path}")

    if not args.no_render:
        from .render import render_cutaway, render_preview

        preview = args.out_dir / f"{stem}_preview.png"
        cutaway = args.out_dir / f"{stem}_cutaway.png"
        show_board = bool(getattr(args, "show_board", False))
        render_preview(
            params,
            preview,
            show_board=show_board,
            auto_fix=auto_fix,
            apertures=apertures,
            with_lid=with_lid,
        )
        render_cutaway(
            params,
            cutaway,
            show_board=show_board,
            auto_fix=auto_fix,
            apertures=apertures,
            with_lid=with_lid,
        )
        exported["preview"] = str(preview)
        exported["cutaway"] = str(cutaway)
        if not as_json:
            print(f"预览：{preview}")
            print(f"      {cutaway}")

    if as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "board": board_to_dict(board),
                    "standoff_warnings": [asdict(w) for w in standoff_warnings],
                    "report": report,
                    "solve": solve_info,
                    "exported": exported,
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="casefit",
        description="CaseFit —— PCB 到外壳的参数化协同生成器",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="解析工程文件，查看板框、安装孔与器件高度")
    p_inspect.add_argument("project", type=Path, help=".epro2 或 .epru 工程文件")
    p_inspect.add_argument("--use-mounting-holes", action="store_true", help="按板上安装孔位置预检支撑柱碰撞")
    p_inspect.add_argument("--json", dest="as_json", action="store_true", help="输出 JSON 格式")
    p_inspect.set_defaults(func=run_inspect)

    p_init = sub.add_parser("init", help="根据工程文件生成可编辑的 casefit.toml 配置草稿")
    p_init.add_argument("project", type=Path, help=".epro2 或 .epru 工程文件")
    p_init.add_argument("-o", "--output", type=Path, default=Path("casefit.toml"), help="输出路径，默认 casefit.toml")
    p_init.add_argument("--force", action="store_true", help="覆盖已存在的配置文件")
    p_init.set_defaults(func=run_init)

    p_build = sub.add_parser("build", help="从工程文件生成外壳、执行 0 干涉验收并导出")
    _add_build_arguments(p_build)
    p_build.set_defaults(func=run_build)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
