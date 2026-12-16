"""自包含离线交互式 3D/2D HTML 工程验收报告生成器。

特点：
  1. 零外部 CDN 依赖，断网双击即可在浏览器打开；
  2. 直接从 CadQuery 实体提取精确三角网格，内置可 360° 拖拽旋转、滚轮缩放、
     半透明透视与实时剖切滑块的交互式 3D 检视器；
  3. 内嵌高精度 SVG 2D 俯视图：标出外壳、内腔、PCB、支撑柱（含螺丝孔）、
     器件真实封装包围盒、探出/贴边接口及支撑柱碰撞预警圈；
  4. 展示三方干涉体积、尺寸对账表、PLA 预估克重与全量预警清单。
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import cadquery as cq

from .casegen import build_case, pcb_envelope, pcb_plate
from .eda import Board, StandoffWarning
from .params import CaseParams

PathLike = Union[str, Path]


def _mesh_payload(shape: cq.Workplane, tol: float = 0.35) -> Dict[str, Any]:
    """将 CadQuery 实体离散为紧凑的顶点 + 三角面索引数组（保留 2 位小数减小体积）。"""
    solids = shape.solids().vals()
    verts_out: List[List[float]] = []
    tris_out: List[List[int]] = []
    offset = 0
    for solid in solids:
        verts, tris = solid.tessellate(tol)
        for v in verts:
            verts_out.append([round(float(v.x), 2), round(float(v.y), 2), round(float(v.z), 2)])
        for a, b, c in tris:
            tris_out.append([a + offset, b + offset, c + offset])
        offset += len(verts)
    return {"v": verts_out, "t": tris_out}


def _build_top_svg(
    p: CaseParams,
    board: Optional[Board],
    warnings: Sequence[StandoffWarning],
) -> str:
    """生成 2D 俯视工程矢量图（外壳、内腔、PCB、支撑柱、器件封装框与碰撞预警）。"""
    pad = 8.0
    vb_w = p.outer_l + pad * 2
    vb_h = p.outer_w + pad * 2
    ox = p.outer_l / 2 + pad
    oy = p.outer_w / 2 + pad

    def sx(x: float) -> float:
        return ox + x

    def sy(y: float) -> float:
        # SVG Y 轴向下，翻转成工程 Y 轴向上
        return oy - y

    elems: List[str] = []
    # 外轮廓与内腔
    elems.append(
        f'<rect x="{sx(-p.outer_l/2):.2f}" y="{sy(p.outer_w/2):.2f}" '
        f'width="{p.outer_l:.2f}" height="{p.outer_w:.2f}" rx="{p.fillet_r:.2f}" '
        f'fill="#e2edf8" stroke="#2b5b84" stroke-width="0.6"/>'
    )
    elems.append(
        f'<rect x="{sx(-p.inner_l/2):.2f}" y="{sy(p.inner_w/2):.2f}" '
        f'width="{p.inner_l:.2f}" height="{p.inner_w:.2f}" '
        f'fill="#ffffff" stroke="#648db3" stroke-width="0.35" stroke-dasharray="1.4,0.8"/>'
    )
    # PCB 板框
    pcb_r = board.corner_radius_mm if board is not None else 0.0
    elems.append(
        f'<rect x="{sx(-p.pcb_l/2):.2f}" y="{sy(p.pcb_w/2):.2f}" '
        f'width="{p.pcb_l:.2f}" height="{p.pcb_w:.2f}" rx="{pcb_r:.2f}" '
        f'fill="#d6f0de" fill-opacity="0.72" stroke="#1e7a44" stroke-width="0.5"/>'
    )

    # 探出/贴边接口示意
    for o in p.overhangs:
        d = max(o.depth, 1.2)
        if o.side == "+x":
            rx, ry, rw, rh = p.pcb_l / 2 - (0.0 if o.depth > 0 else d), o.center - o.width / 2, d, o.width
        elif o.side == "-x":
            rx, ry, rw, rh = -p.pcb_l / 2 - (d if o.depth > 0 else 0.0), o.center - o.width / 2, d, o.width
        elif o.side == "+y":
            rx, ry, rw, rh = o.center - o.width / 2, p.pcb_w / 2 - (0.0 if o.depth > 0 else d), o.width, d
        else:
            rx, ry, rw, rh = o.center - o.width / 2, -p.pcb_w / 2 - (d if o.depth > 0 else 0.0), o.width, d
        color = "#e65100" if o.depth > p.gap else "#0288d1"
        elems.append(
            f'<rect x="{sx(rx):.2f}" y="{sy(ry + rh):.2f}" width="{rw:.2f}" height="{rh:.2f}" '
            f'fill="{color}" fill-opacity="0.55" stroke="{color}" stroke-width="0.35">'
            f'<title>Overhang {o.side} depth={o.depth}mm w={o.width}mm h={o.height}mm</title></rect>'
        )

    # 器件封装框或中心点
    if board is not None:
        hx, hy = board.size_x_mm / 2.0, board.size_y_mm / 2.0
        for c in board.components:
            tip = html.escape(c.describe())
            fill = "#9c27b0" if c.side == "bottom" else "#455a64"
            if c.bbox_mm is not None:
                bx0, by0, bx1, by1 = c.bbox_mm
                elems.append(
                    f'<rect x="{sx(bx0 - hx):.2f}" y="{sy(by1 - hy):.2f}" '
                    f'width="{max(0.6, bx1 - bx0):.2f}" height="{max(0.6, by1 - by0):.2f}" '
                    f'fill="{fill}" fill-opacity="0.22" stroke="{fill}" stroke-width="0.25">'
                    f"<title>{tip}</title></rect>"
                )
            else:
                elems.append(
                    f'<circle cx="{sx(c.x_mm - hx):.2f}" cy="{sy(c.y_mm - hy):.2f}" r="1.1" '
                    f'fill="{fill}" fill-opacity="0.65"><title>{tip}</title></circle>'
                )
            elems.append(
                f'<text x="{sx(c.x_mm - hx):.2f}" y="{sy(c.y_mm - hy) - 0.8:.2f}" '
                f'font-size="2.1" text-anchor="middle" fill="#263238">{html.escape(c.designator)}</text>'
            )

    # 支撑柱（及预警圈）
    warn_indices = {w.standoff_index: w.severity for w in warnings}
    for idx, (px, py) in enumerate(p.resolved_standoff_positions, start=1):
        sev = warn_indices.get(idx)
        stroke = "#d32f2f" if sev == "critical" else ("#f57c00" if sev == "warning" else "#1565c0")
        elems.append(
            f'<circle cx="{sx(px):.2f}" cy="{sy(py):.2f}" r="{p.standoff_r:.2f}" '
            f'fill="#1976d2" fill-opacity="0.28" stroke="{stroke}" stroke-width="0.45">'
            f"<title>支撑柱 #{idx} ({px + p.pcb_l/2:.1f}, {py + p.pcb_w/2:.1f}) r={p.standoff_r}mm</title></circle>"
        )
        if p.standoff_hole_r > 0:
            elems.append(
                f'<circle cx="{sx(px):.2f}" cy="{sy(py):.2f}" r="{p.standoff_hole_r:.2f}" '
                f'fill="#ffffff" stroke="{stroke}" stroke-width="0.25"/>'
            )
        if sev:
            elems.append(
                f'<circle cx="{sx(px):.2f}" cy="{sy(py):.2f}" r="{p.standoff_r + 1.5:.2f}" '
                f'fill="none" stroke="{stroke}" stroke-width="0.35" stroke-dasharray="1.0,0.7"/>'
            )

    # 尺寸标注文字
    elems.append(
        f'<text x="{ox:.2f}" y="{vb_h - 1.8:.2f}" font-size="2.8" text-anchor="middle" fill="#37474f">'
        f'外径 {p.outer_l:.1f} × {p.outer_w:.1f} mm · PCB {p.pcb_l:.1f} × {p.pcb_w:.1f} mm</text>'
    )

    return (
        f'<svg viewBox="0 0 {vb_w:.2f} {vb_h:.2f}" class="top-svg" xmlns="http://www.w3.org/2000/svg">'
        + "".join(elems)
        + "</svg>"
    )


def generate_html_report(
    params: CaseParams,
    report: Dict[str, Any],
    out_path: PathLike,
    *,
    case: Optional[cq.Workplane] = None,
    lid: Optional[cq.Workplane] = None,
    board: Optional[Board] = None,
    standoff_warnings: Sequence[StandoffWarning] = (),
    title: str = "CaseFit 工程验收报告",
) -> Path:
    """生成自包含离线交互式 3D/2D HTML 工程验收报告。"""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    case_solid = case if case is not None else build_case(
        params,
        auto_fix=bool(report.get("auto_fix", False)),
        apertures=bool(report.get("open_apertures", False)),
    )
    plate_solid = pcb_plate(params)
    env_solid = pcb_envelope(params)

    scene: Dict[str, Any] = {
        "bounds": {
            "x": params.outer_l,
            "y": params.outer_w,
            "z": params.assembly_h if lid is not None else params.body_h,
        },
        "meshes": {
            "case": _mesh_payload(case_solid),
            "plate": _mesh_payload(plate_solid, tol=0.5),
            "envelope": _mesh_payload(env_solid, tol=0.5),
            "lid": _mesh_payload(lid) if lid is not None else None,
        },
    }

    passed = bool(report.get("passed", False))
    badge_cls = "pass" if passed else "fail"
    badge_txt = "PASS · 0 干涉通过" if passed else "FAIL · 验收未通过"

    dims = report["dimensions"]
    inter = report["interference"]
    lid_rep = report.get("lid") if isinstance(report.get("lid"), dict) else None

    total_vol_mm3 = float(report.get("solid_volume", 0.0))
    if lid_rep:
        total_vol_mm3 += float(lid_rep.get("solid_volume", 0.0))
    # PLA 密度 1.24 g/cm³（1 cm³ = 1000 mm³）
    pla_grams = total_vol_mm3 / 1000.0 * 1.24

    svg_html = _build_top_svg(params, board, standoff_warnings)

    dim_rows = []
    for axis in ("x", "y", "z"):
        got_v = float(dims["got"][axis])
        want_v = float(dims["want"][axis])
        err = got_v - want_v
        dim_rows.append(
            f"<tr><td>底壳 {axis.upper()}</td><td>{want_v:.3f} mm</td>"
            f"<td>{got_v:.3f} mm</td><td>{err:+.4f} mm</td></tr>"
        )
    if lid_rep:
        for axis in ("x", "y", "z"):
            got_v = float(lid_rep["dimensions"]["got"][axis])
            want_v = float(lid_rep["dimensions"]["want"][axis])
            err = got_v - want_v
            dim_rows.append(
                f"<tr><td>上盖 {axis.upper()}</td><td>{want_v:.3f} mm</td>"
                f"<td>{got_v:.3f} mm</td><td>{err:+.4f} mm</td></tr>"
            )

    inter_rows = [
        f"<tr><td>底壳 ↔ 板+器件包络</td><td>{inter['volume']:.6f} mm³</td>"
        f"<td class=\"{'ok' if inter['ok'] else 'bad'}\">{'PASS' if inter['ok'] else 'FAIL'}</td></tr>"
    ]
    if lid_rep:
        le = lid_rep["env_interference"]
        lc = lid_rep["case_interference"]
        inter_rows.append(
            f"<tr><td>上盖 ↔ 板+器件包络</td><td>{le['volume']:.6f} mm³</td>"
            f"<td class=\"{'ok' if le['ok'] else 'bad'}\">{'PASS' if le['ok'] else 'FAIL'}</td></tr>"
        )
        inter_rows.append(
            f"<tr><td>上盖 ↔ 底壳实体</td><td>{lc['volume']:.6f} mm³</td>"
            f"<td class=\"{'ok' if lc['ok'] else 'bad'}\">{'PASS' if lc['ok'] else 'FAIL'}</td></tr>"
        )

    if standoff_warnings:
        warn_items = "".join(
            f'<li class="sev-{w.severity}">{html.escape(w.describe())}</li>'
            for w in standoff_warnings
        )
        warn_section = f'<div class="card"><h3>支撑柱碰撞预警（{len(standoff_warnings)} 项）</h3><ul class="warn-list">{warn_items}</ul></div>'
    else:
        warn_section = '<div class="card"><h3>支撑柱碰撞预警</h3><p class="muted">未检测到支撑柱与板上器件距离过近风险。</p></div>'

    scene_json = json.dumps(scene, separators=(",", ":"))
    has_lid_js = "true" if lid is not None else "false"
    max_y = round(params.outer_w / 2.0, 2)

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --line:#334155; --text:#e2e8f0; --muted:#94a3b8; --ok:#22c55e; --bad:#ef4444; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); }}
  header {{ display:flex; align-items:center; justify-content:space-between; padding:18px 28px; border-bottom:1px solid var(--line); background:#0b1220; flex-wrap:wrap; gap:12px; }}
  h1 {{ margin:0; font-size:20px; letter-spacing:0.3px; }}
  .badge {{ padding:6px 14px; border-radius:999px; font-weight:700; font-size:13px; }}
  .badge.pass {{ background:rgba(34,197,94,.16); color:#4ade80; border:1px solid rgba(34,197,94,.45); }}
  .badge.fail {{ background:rgba(239,68,68,.18); color:#f87171; border:1px solid rgba(239,68,68,.5); }}
  main {{ max-width:1360px; margin:0 auto; padding:20px 24px 40px; display:grid; gap:18px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; }}
  .kpi {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
  .kpi .label {{ font-size:12px; color:var(--muted); margin-bottom:6px; }}
  .kpi .val {{ font-size:20px; font-weight:700; color:#f8fafc; }}
  .grid2 {{ display:grid; grid-template-columns:1.35fr 1fr; gap:18px; }}
  @media (max-width:960px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px 18px; }}
  .card h3 {{ margin:0 0 12px; font-size:15px; color:#f1f5f9; display:flex; justify-content:space-between; align-items:center; }}
  .viewer-wrap {{ position:relative; background:#0b1220; border:1px solid var(--line); border-radius:10px; overflow:hidden; }}
  canvas {{ display:block; width:100%; height:440px; cursor:grab; }}
  canvas:active {{ cursor:grabbing; }}
  .controls {{ display:flex; flex-wrap:wrap; gap:10px 16px; align-items:center; margin-top:12px; font-size:13px; color:var(--muted); }}
  .controls label {{ display:inline-flex; align-items:center; gap:6px; cursor:pointer; user-select:none; }}
  .controls button {{ background:#0ea5e9; color:#fff; border:none; border-radius:6px; padding:5px 12px; cursor:pointer; font-size:12px; font-weight:600; }}
  .controls button:hover {{ background:#0284c7; }}
  .top-svg {{ width:100%; max-height:440px; background:#f8fafc; border-radius:10px; border:1px solid var(--line); }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th,td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); }}
  th {{ color:var(--muted); font-weight:600; }}
  .ok {{ color:var(--ok); font-weight:700; }}
  .bad {{ color:var(--bad); font-weight:700; }}
  .muted {{ color:var(--muted); font-size:13px; margin:0; }}
  .warn-list {{ margin:0; padding-left:18px; font-size:13px; line-height:1.7; }}
  .sev-critical {{ color:#f87171; }}
  .sev-warning {{ color:#fbbf24; }}
  .legend {{ display:flex; flex-wrap:wrap; gap:12px; margin-top:10px; font-size:12px; color:var(--muted); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:5px; vertical-align:middle; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>{html.escape(title)}</h1>
    <div style="font-size:12px;color:#94a3b8;margin-top:4px;">OpenCASCADE 实体求交数值验收 · 离线交互式 3D / 2D 工程报告</div>
  </div>
  <span class="badge {badge_cls}">{badge_txt}</span>
</header>

<main>
  <section class="kpis">
    <div class="kpi"><div class="label">外壳外径（含上盖）</div><div class="val">{params.outer_l:.1f} × {params.outer_w:.1f} × {(params.assembly_h if lid is not None else params.body_h):.1f} mm</div></div>
    <div class="kpi"><div class="label">底壳交集体积</div><div class="val">{inter['volume']:.6f} mm³</div></div>
    <div class="kpi"><div class="label">模型总实体体积</div><div class="val">{total_vol_mm3:.1f} mm³</div></div>
    <div class="kpi"><div class="label">PLA 预估耗材克重</div><div class="val">≈ {pla_grams:.1f} g</div></div>
    <div class="kpi"><div class="label">开槽 / 开窗统计</div><div class="val">{report.get('notches', 0)} 槽 / {report.get('apertures', 0)} 窗</div></div>
  </section>

  <section class="grid2">
    <div class="card">
      <h3>交互式 3D 检视器 <span style="font-size:12px;color:#94a3b8;font-weight:400;">拖拽旋转 · 滚轮缩放 · 实时剖切</span></h3>
      <div class="viewer-wrap"><canvas id="cv"></canvas></div>
      <div class="controls">
        <label><input type="checkbox" id="chkLid" {"checked" if lid is not None else "disabled"}/> 上盖</label>
        <label><input type="checkbox" id="chkXray"/> 半透明透视</label>
        <label><input type="checkbox" id="chkPlate" checked/> 真实板厚 PCB</label>
        <label><input type="checkbox" id="chkEnv"/> 器件包络体</label>
        <label>Y 轴剖切 <input type="range" id="rngSlice" min="{-max_y - 1:.1f}" max="{max_y + 1:.1f}" step="0.5" value="{-max_y - 1:.1f}"/> <span id="lblSlice">关闭</span></label>
        <button id="btnReset">重置视角</button>
      </div>
    </div>

    <div class="card">
      <h3>2D 俯视装配与支撑柱预警图</h3>
      {svg_html}
      <div class="legend">
        <span><i class="dot" style="background:#2b5b84;"></i>外壳</span>
        <span><i class="dot" style="background:#1e7a44;"></i>PCB</span>
        <span><i class="dot" style="background:#1976d2;"></i>支撑柱</span>
        <span><i class="dot" style="background:#e65100;"></i>撞墙探出件</span>
        <span><i class="dot" style="background:#0288d1;"></i>贴边接口</span>
        <span><i class="dot" style="background:#d32f2f;"></i>支撑柱高危预警</span>
      </div>
    </div>
  </section>

  <section class="grid2">
    <div class="card">
      <h3>三维尺寸对账（容差 ±0.05mm）</h3>
      <table><thead><tr><th>维度</th><th>设计期望</th><th>实体实测</th><th>偏差</th></tr></thead><tbody>{"".join(dim_rows)}</tbody></table>
    </div>
    <div class="card">
      <h3>实体求交干涉验收（阈值 ≤ 1e-6 mm³）</h3>
      <table><thead><tr><th>检查项</th><th>交集体积</th><th>判定</th></tr></thead><tbody>{"".join(inter_rows)}</tbody></table>
    </div>
  </section>

  {warn_section}
</main>

<script>
const SCENE = {scene_json};
const HAS_LID = {has_lid_js};
const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');

let yaw = -0.72, pitch = 0.56, zoom = 1.0;
let dragging = false, lx = 0, ly = 0;

function resize() {{
  const r = cv.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  cv.width = Math.max(300, Math.floor(r.width * dpr));
  cv.height = Math.max(240, Math.floor(r.height * dpr));
  draw();
}}

function project(p, cx, cy, scale, cyaw, syaw, cp, sp, cz) {{
  const x = p[0], y = p[1], z = p[2] - cz;
  const x1 = x * cyaw - y * syaw;
  const y1 = x * syaw + y * cyaw;
  const y2 = y1 * cp - z * sp;
  const z2 = y1 * sp + z * cp;
  return [cx + x1 * scale, cy - z2 * scale, y2];
}}

function shade(rgb, intensity, alpha) {{
  const r = Math.min(255, Math.round(rgb[0] * intensity));
  const g = Math.min(255, Math.round(rgb[1] * intensity));
  const b = Math.min(255, Math.round(rgb[2] * intensity));
  return `rgba(${{r}},${{g}},${{b}},${{alpha}})`;
}}

function draw() {{
  const w = cv.width, h = cv.height;
  ctx.clearRect(0, 0, w, h);
  const b = SCENE.bounds;
  const extent = Math.max(b.x, b.y, b.z, 10);
  const scale = (Math.min(w, h) * 0.62 / extent) * zoom;
  const cx = w / 2, cy = h / 2, cz = b.z / 2;
  const cyaw = Math.cos(yaw), syaw = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);

  const showLid = HAS_LID && document.getElementById('chkLid').checked;
  const xray = document.getElementById('chkXray').checked;
  const showPlate = document.getElementById('chkPlate').checked;
  const showEnv = document.getElementById('chkEnv').checked;
  const sliceVal = parseFloat(document.getElementById('rngSlice').value);
  const sliceActive = sliceVal > parseFloat(document.getElementById('rngSlice').min) + 0.01;
  document.getElementById('lblSlice').textContent = sliceActive ? `y >= ${{sliceVal.toFixed(1)}}mm` : '关闭';

  const layers = [
    {{ mesh: SCENE.meshes.case, rgb: [96, 165, 224], alpha: xray ? 0.35 : 0.96 }},
    showPlate ? {{ mesh: SCENE.meshes.plate, rgb: [52, 180, 104], alpha: 0.92 }} : null,
    showEnv ? {{ mesh: SCENE.meshes.envelope, rgb: [245, 130, 48], alpha: 0.38 }} : null,
    showLid ? {{ mesh: SCENE.meshes.lid, rgb: [58, 112, 175], alpha: xray ? 0.32 : 0.78 }} : null,
  ].filter(Boolean);

  const faces = [];
  const light = [0.42, -0.58, 0.70];

  for (const layer of layers) {{
    const m = layer.mesh;
    if (!m) continue;
    const verts = m.v, tris = m.t;
    const proj = new Array(verts.length);
    for (let i = 0; i < verts.length; i++) {{
      proj[i] = project(verts[i], cx, cy, scale, cyaw, syaw, cp, sp, cz);
    }}
    for (let i = 0; i < tris.length; i++) {{
      const [i0, i1, i2] = tris[i];
      const v0 = verts[i0], v1 = verts[i1], v2 = verts[i2];
      if (sliceActive && (v0[1] + v1[1] + v2[1]) / 3 < sliceVal) continue;
      const ux = v1[0] - v0[0], uy = v1[1] - v0[1], uz = v1[2] - v0[2];
      const vx = v2[0] - v0[0], vy = v2[1] - v0[1], vz = v2[2] - v0[2];
      let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      const nl = Math.hypot(nx, ny, nz) || 1;
      nx /= nl; ny /= nl; nz /= nl;
      const dot = Math.abs(nx * light[0] + ny * light[1] + nz * light[2]);
      const intensity = 0.34 + 0.66 * dot;
      const p0 = proj[i0], p1 = proj[i1], p2 = proj[i2];
      faces.push({{
        p0, p1, p2,
        depth: (p0[2] + p1[2] + p2[2]) / 3,
        color: shade(layer.rgb, intensity, layer.alpha),
      }});
    }}
  }}

  faces.sort((a, b) => b.depth - a.depth);
  for (let i = 0; i < faces.length; i++) {{
    const f = faces[i];
    ctx.beginPath();
    ctx.moveTo(f.p0[0], f.p0[1]);
    ctx.lineTo(f.p1[0], f.p1[1]);
    ctx.lineTo(f.p2[0], f.p2[1]);
    ctx.closePath();
    ctx.fillStyle = f.color;
    ctx.fill();
  }}
}}

cv.addEventListener('mousedown', e => {{ dragging = true; lx = e.clientX; ly = e.clientY; }});
window.addEventListener('mouseup', () => dragging = false);
window.addEventListener('mousemove', e => {{
  if (!dragging) return;
  yaw += (e.clientX - lx) * 0.01;
  pitch = Math.max(-1.45, Math.min(1.45, pitch + (e.clientY - ly) * 0.01));
  lx = e.clientX; ly = e.clientY;
  draw();
}});
cv.addEventListener('wheel', e => {{
  e.preventDefault();
  zoom = Math.max(0.35, Math.min(3.5, zoom * (e.deltaY > 0 ? 0.92 : 1.08)));
  draw();
}}, {{ passive: false }});
for (const id of ['chkLid','chkXray','chkPlate','chkEnv','rngSlice']) {{
  document.getElementById(id).addEventListener('input', draw);
}}
document.getElementById('btnReset').addEventListener('click', () => {{
  yaw = -0.72; pitch = 0.56; zoom = 1.0;
  document.getElementById('rngSlice').value = document.getElementById('rngSlice').min;
  draw();
}});
window.addEventListener('resize', resize);
resize();
</script>
</body>
</html>
"""
    dest.write_text(doc, encoding="utf-8")
    return dest
