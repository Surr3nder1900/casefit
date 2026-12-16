"""CaseFit 原生 MCP Server（Model Context Protocol / JSON-RPC 2.0 over stdio）。

纯 Python 标准库实现，零额外第三方依赖。安装 casefit 后直接通过 `casefit-mcp` 或
`python -m casefit.mcp_server` 启动，即可接入 Claude Desktop、Cursor、Antigravity 等任意 MCP 客户端。

暴露 5 个工具：
  1. inspect_epro2          解析 .epro2/.epru：板框、板厚、圆角、安装孔、自动探出接口与支撑柱预警
  2. build_and_check_case   按参数或工程构建外壳（含可选上盖）并返回 OCCT 0 干涉数值报告
  3. auto_solve_case        发现干涉时自动搜索并验证 0 干涉修复方案（开槽 / 放宽间隙 / 调整止口）
  4. export_case_artifacts  仅在 PASS 时导出 STEP / STL / 打印姿态上盖 STL / 交互式 3D HTML 报告
  5. generate_config_toml   一键生成带标准封装参考高度与自动探出接口注释的 casefit.toml
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import (
    PRINT_PRESETS,
    CaseParams,
    Overhang,
    __version__,
    build_and_check,
    build_assembly_and_check,
    export_assembly,
    export_case,
)
from .cli import board_to_dict, generate_config_template
from .eda import (
    Board,
    Epro2Error,
    check_standoff_collisions,
    detect_overhangs,
    read_board,
    suggest_footprint_height,
    to_case_params,
)
from .solver import auto_solve_case

PROTOCOL_VERSION = "2024-11-05"

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "inspect_epro2",
        "description": (
            "解析嘉立创 EDA 专业版 .epro2/.epru 工程文件，返回板框尺寸、板角圆角、板厚、"
            "安装孔坐标、器件清单、未知高度与封装参考提示、自动检测的探出/贴边连接器，以及默认支撑柱碰撞预警。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".epro2 或 .epru 文件路径"},
                "use_mounting_holes": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否按板上安装孔坐标预检支撑柱碰撞",
                },
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "build_and_check_case",
        "description": (
            "根据纯参数或 .epro2 工程生成参数化外壳（可选配套带止口上盖），执行 OpenCASCADE 实体求交 0 干涉验收。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "可选：.epro2/.epru 路径；不传则使用 pcb_l/pcb_w/heights"},
                "preset": {
                    "type": "string",
                    "enum": sorted(PRINT_PRESETS.keys()),
                    "description": "可选：3D 打印工艺预设（fdm-pla / fdm-petg / sla-resin）",
                },
                "pcb_l": {"type": "number"},
                "pcb_w": {"type": "number"},
                "heights": {"type": "array", "items": {"type": "number"}},
                "default_height_mm": {"type": "number"},
                "overrides": {"type": "object", "additionalProperties": {"type": "number"}},
                "wall": {"type": "number"},
                "gap": {"type": "number"},
                "standoff_h": {"type": "number"},
                "standoff_hole_r": {"type": "number"},
                "comp_clear": {"type": "number"},
                "bottom_chamfer": {"type": "number"},
                "vent_slots": {"type": "integer"},
                "lid_lip_h": {"type": "number"},
                "overhangs": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "side": {"type": "string", "enum": ["+x", "-x", "+y", "-y"]},
                            "depth": {"type": "number"},
                            "width": {"type": "number"},
                            "height": {"type": "number"},
                            "center": {"type": "number", "default": 0.0},
                            "accessible": {"type": "boolean", "default": True},
                        },
                        "required": ["side", "depth", "width", "height"],
                    },
                },
                "auto_overhangs": {"type": "boolean", "default": False},
                "use_mounting_holes": {"type": "boolean", "default": False},
                "auto_fix": {"type": "boolean", "default": False},
                "apertures": {"type": "boolean", "default": False},
                "with_lid": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "auto_solve_case",
        "description": (
            "当外壳发生干涉（如连接器撞壁、上盖止口压器件）时，自动尝试并验证多套工程修复方案"
            "（自动开槽、放宽间隙、调整止口/顶隙），直到 OCCT 交集体积为 0.000000 mm³。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "preset": {"type": "string", "enum": sorted(PRINT_PRESETS.keys())},
                "pcb_l": {"type": "number"},
                "pcb_w": {"type": "number"},
                "heights": {"type": "array", "items": {"type": "number"}},
                "default_height_mm": {"type": "number"},
                "overrides": {"type": "object", "additionalProperties": {"type": "number"}},
                "wall": {"type": "number"},
                "gap": {"type": "number"},
                "comp_clear": {"type": "number"},
                "lid_lip_h": {"type": "number"},
                "overhangs": {"type": "array", "items": {"type": "object"}},
                "auto_overhangs": {"type": "boolean", "default": False},
                "use_mounting_holes": {"type": "boolean", "default": False},
                "apertures": {"type": "boolean", "default": False},
                "with_lid": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "export_case_artifacts",
        "description": (
            "生成外壳并在 0 干涉验收 PASS 后导出 STEP、STL、打印姿态上盖 STL 以及交互式 3D HTML 工程报告。"
            "若验收不通过则拒绝导出并返回详细干涉体积。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "out_dir": {"type": "string", "description": "导出目录路径"},
                "name": {"type": "string", "default": "case"},
                "project_path": {"type": "string"},
                "preset": {"type": "string", "enum": sorted(PRINT_PRESETS.keys())},
                "pcb_l": {"type": "number"},
                "pcb_w": {"type": "number"},
                "heights": {"type": "array", "items": {"type": "number"}},
                "default_height_mm": {"type": "number"},
                "overrides": {"type": "object", "additionalProperties": {"type": "number"}},
                "overhangs": {"type": "array", "items": {"type": "object"}},
                "auto_overhangs": {"type": "boolean", "default": False},
                "use_mounting_holes": {"type": "boolean", "default": False},
                "auto_fix": {"type": "boolean", "default": False},
                "apertures": {"type": "boolean", "default": False},
                "with_lid": {"type": "boolean", "default": True},
                "html_report": {"type": "boolean", "default": True},
            },
            "required": ["out_dir"],
        },
    },
    {
        "name": "generate_config_toml",
        "description": "根据 .epro2 工程文件生成带封装参考高度与自动探出接口注释的 casefit.toml 配置草稿。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
            },
            "required": ["project_path"],
        },
    },
]


def _parse_overhangs_list(raw: Any) -> List[Overhang]:
    out: List[Overhang] = []
    for item in raw or []:
        out.append(
            Overhang(
                side=str(item["side"]),
                depth=float(item["depth"]),
                width=float(item["width"]),
                height=float(item["height"]),
                center=float(item.get("center", 0.0)),
                accessible=bool(item.get("accessible", True)),
            )
        )
    return out


def _params_from_args(args: Dict[str, Any]) -> Tuple[CaseParams, Optional[Board]]:
    preset = args.get("preset")
    base_kw: Dict[str, Any] = dict(PRINT_PRESETS[preset]) if preset else {}
    for k in (
        "wall",
        "gap",
        "standoff_h",
        "standoff_r",
        "standoff_hole_r",
        "standoff_inset",
        "comp_clear",
        "fillet_r",
        "bottom_chamfer",
        "vent_slots",
        "lid_thickness",
        "lid_lip_h",
        "lid_lip_wall",
        "lid_clear",
    ):
        if k in args and args[k] is not None:
            base_kw[k] = args[k]

    overhangs = _parse_overhangs_list(args.get("overhangs"))

    if args.get("project_path"):
        board = read_board(args["project_path"])
        eda_kw = {
            k: v
            for k, v in base_kw.items()
            if k
            in (
                "wall",
                "gap",
                "standoff_h",
                "standoff_r",
                "standoff_hole_r",
                "standoff_inset",
                "comp_clear",
                "fillet_r",
                "bottom_chamfer",
                "vent_slots",
                "lid_thickness",
                "lid_lip_h",
                "lid_lip_wall",
                "lid_clear",
            )
        }
        params = to_case_params(
            board,
            default_height_mm=args.get("default_height_mm"),
            overrides=args.get("overrides"),
            overhangs=overhangs,
            use_mounting_holes=bool(args.get("use_mounting_holes", False)),
            auto_overhangs=bool(args.get("auto_overhangs", False)),
            **eda_kw,
        )
        return params, board

    if "pcb_l" in args and args["pcb_l"] is not None:
        base_kw["pcb_l"] = float(args["pcb_l"])
    if "pcb_w" in args and args["pcb_w"] is not None:
        base_kw["pcb_w"] = float(args["pcb_w"])
    if "heights" in args and args["heights"] is not None:
        base_kw["heights"] = [float(h) for h in args["heights"]]
    if overhangs:
        base_kw["overhangs"] = overhangs

    params = CaseParams(**base_kw)
    params.validate()
    return params, None


def call_tool(name: str, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """执行指定 MCP 工具，返回 `(payload_dict, is_error)`。"""
    try:
        if name == "inspect_epro2":
            board = read_board(arguments["project_path"])
            detected = detect_overhangs(board)
            use_holes = bool(arguments.get("use_mounting_holes", False))
            st_positions = (
                [(hx - board.size_x_mm / 2, hy - board.size_y_mm / 2) for hx, hy, _ in board.mounting_holes]
                if use_holes and board.mounting_holes
                else None
            )
            warnings = []
            try:
                probe = CaseParams(
                    pcb_l=board.size_x_mm,
                    pcb_w=board.size_y_mm,
                    standoff_positions=st_positions,
                    heights=[0.0],
                )
                probe.validate()
                warnings = [asdict(w) for w in check_standoff_collisions(board, probe)]
            except ValueError:
                pass
            hints = {}
            for c in board.unknown_heights:
                h = suggest_footprint_height(c.footprint)
                if h is not None:
                    hints[c.designator] = {"suggested_height_mm": h[0], "note": h[1]}
            return (
                {
                    "ok": True,
                    "board": board_to_dict(board),
                    "detected_overhangs": [asdict(d) for d in detected],
                    "standoff_warnings": warnings,
                    "height_hints": hints,
                },
                False,
            )

        if name == "build_and_check_case":
            params, board = _params_from_args(arguments)
            auto_fix = bool(arguments.get("auto_fix", False))
            apertures = bool(arguments.get("apertures", False))
            with_lid = bool(arguments.get("with_lid", False))
            if with_lid:
                _, _, report = build_assembly_and_check(params, auto_fix=auto_fix, apertures=apertures)
            else:
                _, report = build_and_check(params, auto_fix=auto_fix, apertures=apertures)
            out: Dict[str, Any] = {
                "ok": bool(report["passed"]),
                "report": report,
                "outer_size_mm": {
                    "x": round(params.outer_l, 3),
                    "y": round(params.outer_w, 3),
                    "z": round(params.assembly_h if with_lid else params.body_h, 3),
                },
            }
            if board is not None:
                out["standoff_warnings"] = [asdict(w) for w in check_standoff_collisions(board, params)]
            return out, False

        if name == "auto_solve_case":
            params, _ = _params_from_args(arguments)
            res = auto_solve_case(
                params,
                with_lid=bool(arguments.get("with_lid", False)),
                apertures=bool(arguments.get("apertures", False)),
            )
            return res.to_dict(), False

        if name == "export_case_artifacts":
            params, board = _params_from_args(arguments)
            out_dir = Path(arguments["out_dir"])
            stem = str(arguments.get("name") or (Path(arguments["project_path"]).stem if arguments.get("project_path") else "case"))
            auto_fix = bool(arguments.get("auto_fix", False))
            apertures = bool(arguments.get("apertures", False))
            with_lid = bool(arguments.get("with_lid", True))
            want_html = bool(arguments.get("html_report", True))

            lid = None
            if with_lid:
                case, lid, report = build_assembly_and_check(params, auto_fix=auto_fix, apertures=apertures)
            else:
                case, report = build_and_check(params, auto_fix=auto_fix, apertures=apertures)

            if not report["passed"]:
                return {"ok": False, "error": "验收未通过，拒绝导出", "report": report, "exported": {}}, False

            out_dir.mkdir(parents=True, exist_ok=True)
            if with_lid and lid is not None:
                exported = export_assembly(case, lid, str(out_dir), name=stem, params=params)
            else:
                exported = export_case(case, str(out_dir), name=stem)

            if want_html:
                from .html_report import generate_html_report

                warnings = check_standoff_collisions(board, params) if board is not None else []
                html_path = out_dir / f"{stem}_report.html"
                generate_html_report(
                    params,
                    report,
                    html_path,
                    case=case,
                    lid=lid,
                    board=board,
                    standoff_warnings=warnings,
                    title=f"CaseFit 工程验收报告 — {stem}",
                )
                exported["html_report"] = str(html_path)

            return {"ok": True, "report": report, "exported": exported}, False

        if name == "generate_config_toml":
            board = read_board(arguments["project_path"])
            return {"ok": True, "toml": generate_config_template(board)}, False

        return {"ok": False, "error": f"未知工具：{name}"}, True
    except (Epro2Error, ValueError, KeyError, FileNotFoundError) as exc:
        return {"ok": False, "error": str(exc)}, True


def handle_jsonrpc_message(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理单条 JSON-RPC 2.0 请求；通知类消息返回 None。"""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "casefit", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        payload, is_err = call_tool(tool_name, tool_args)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                "isError": is_err,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    """按行读取 stdio JSON-RPC 请求并写出响应（标准 MCP stdio 传输）。"""
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    while True:
        line = stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue

        # 兼容 LSP Content-Length 帧头与纯换行 JSON 两种常见 MCP 传输封装
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin.read(length)
            use_headers = True
        else:
            body = stripped
            use_headers = False

        try:
            msg = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            resp: Optional[Dict[str, Any]] = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            resp = handle_jsonrpc_message(msg)

        if resp is None:
            continue

        encoded = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        if use_headers:
            stdout.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
        else:
            stdout.write(encoded + b"\n")
        stdout.flush()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
