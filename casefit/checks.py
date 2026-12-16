"""CaseFit 验收与导出。

这个文件回答两个问题：
  1. 造出来的壳子「对不对」？（尺寸自洽 + 不干涉）
  2. 怎么把结果落成能打开的模型文件？（STEP / STL）

拆成独立的文件，是为了让 demo 和测试都能调用同一套判断标准，
不会出现「demo 里过了、测试里另一套标准」这种鬼事。
"""

from __future__ import annotations

import os
from typing import Dict, Tuple

import cadquery as cq

from .casegen import (
    build_case,
    build_lid,
    case_volume,
    intersection_volume,
    lid_for_print,
    needs_aperture,
    needs_notch,
    pcb_envelope,
)
from .params import CaseParams

# 尺寸比较时允许的误差（mm）。
# 浮点运算加上圆角/布尔的累积误差，卡到 0.01mm 以内不现实，0.05mm 是工程上说得过去的值。
TOL = 0.05


def check_dimensions(p: CaseParams, case: cq.Workplane) -> Dict[str, object]:
    """核对生成实体的包围盒是不是等于设计值。

    包围盒是最便宜的「造歪了」探测器：
    尺寸算错、布尔没切干净、圆角把形体吃了，都会在这里暴露。
    """
    bb = case.val().BoundingBox()
    got = {"x": bb.xlen, "y": bb.ylen, "z": bb.zlen}
    want = {"x": p.outer_l, "y": p.outer_w, "z": p.body_h}

    ok = all(abs(got[k] - want[k]) <= TOL for k in want)
    return {"ok": ok, "got": got, "want": want}


def check_interference(p: CaseParams, case: cq.Workplane) -> Dict[str, object]:
    """检查外壳有没有撞到「板子 + 器件」的包络体。

    这是整个项目最核心的那条验收标准：
    任何时候只要这里不为 0，或者求交本身发生几何异常，就不许导出、不许提交。
    """
    try:
        volume = intersection_volume(case, pcb_envelope(p))
    except Exception as exc:
        return {"ok": False, "volume": float("nan"), "error": str(exc)}
    return {"ok": volume <= 1e-6, "volume": volume}


def check_all(p: CaseParams, case: cq.Workplane) -> Dict[str, object]:
    """跑完全部检查，返回一份可打印的报告。"""
    dims = check_dimensions(p, case)
    inter = check_interference(p, case)
    solid_volume = case_volume(case)

    passed = bool(dims["ok"] and inter["ok"] and solid_volume > 0)
    return {
        "passed": passed,
        "dimensions": dims,
        "interference": inter,
        "solid_volume": solid_volume,
    }


def check_lid(
    p: CaseParams, case: cq.Workplane, lid: cq.Workplane
) -> Dict[str, object]:
    """核对配套上盖：尺寸、与「板 + 器件」包络零干涉、与底壳零干涉。

    与底壳共用同一个 `pcb_envelope(p)` 判据：如果止口伸得太深压到器件，
    或配合间隙写错导致止口啃进底壳侧壁，这里会直接判 FAIL。
    """
    bb = lid.val().BoundingBox()
    got = {"x": bb.xlen, "y": bb.ylen, "z": bb.zlen}
    want = {"x": p.outer_l, "y": p.outer_w, "z": p.lid_total_h}
    dims_ok = all(abs(got[k] - want[k]) <= TOL for k in want)

    try:
        env_vol = intersection_volume(lid, pcb_envelope(p))
        env_inter: Dict[str, object] = {"ok": env_vol <= 1e-6, "volume": env_vol}
    except Exception as exc:
        env_inter = {"ok": False, "volume": float("nan"), "error": str(exc)}

    try:
        case_vol = intersection_volume(lid, case)
        case_inter: Dict[str, object] = {"ok": case_vol <= 1e-6, "volume": case_vol}
    except Exception as exc:
        case_inter = {"ok": False, "volume": float("nan"), "error": str(exc)}

    solid_volume = case_volume(lid)
    passed = bool(dims_ok and env_inter["ok"] and case_inter["ok"] and solid_volume > 0)
    return {
        "passed": passed,
        "dimensions": {"ok": dims_ok, "got": got, "want": want},
        "env_interference": env_inter,
        "case_interference": case_inter,
        "solid_volume": solid_volume,
    }


def format_report(report: Dict[str, object]) -> str:
    """把检查结果排版成一段人能读的文字。"""
    dims = report["dimensions"]
    inter = report["interference"]
    lines = [
        f"尺寸检查：{'通过' if dims['ok'] else '不通过'}",
    ]
    for axis in ("x", "y", "z"):
        lines.append(
            f"  {axis}: 实际 {dims['got'][axis]:.3f} / 期望 {dims['want'][axis]:.3f}"
        )
    if inter.get("error"):
        lines.append(f"干涉检查：失败（几何求交异常：{inter['error']}）")
    else:
        lines.append(
            f"干涉检查：{'通过' if inter['ok'] else '不通过'}"
            f"（交集体积 {inter['volume']:.6f} mm³）"
        )
    lines.append(f"实体体积：{report['solid_volume']:.1f} mm³")
    if report.get("notches"):
        lines.append(f"自动修复：已开 {report['notches']} 道让位槽")
    elif report.get("auto_fix"):
        lines.append("自动修复：已开启，但没有器件需要让位")
    if report.get("apertures"):
        lines.append(f"插接窗口：已开 {report['apertures']} 个")
    elif report.get("open_apertures"):
        lines.append("插接窗口：已开启，但没有器件需要开窗")

    lid_rep = report.get("lid")
    if isinstance(lid_rep, dict):
        ldims = lid_rep["dimensions"]
        lenv = lid_rep["env_interference"]
        lcase = lid_rep["case_interference"]
        lines.append(
            f"上盖尺寸：{'通过' if ldims['ok'] else '不通过'}"
            f"（{ldims['got']['x']:.2f} × {ldims['got']['y']:.2f} × {ldims['got']['z']:.2f} mm）"
        )
        if lenv.get("error"):
            lines.append(f"上盖-器件干涉：失败（求交异常：{lenv['error']}）")
        else:
            lines.append(
                f"上盖-器件干涉：{'通过' if lenv['ok'] else '不通过'}"
                f"（交集体积 {lenv['volume']:.6f} mm³）"
            )
        if lcase.get("error"):
            lines.append(f"上盖-底壳干涉：失败（求交异常：{lcase['error']}）")
        else:
            lines.append(
                f"上盖-底壳干涉：{'通过' if lcase['ok'] else '不通过'}"
                f"（交集体积 {lcase['volume']:.6f} mm³）"
            )
        lines.append(f"上盖体积：{lid_rep['solid_volume']:.1f} mm³")

    lines.append(f"总判定：{'PASS' if report['passed'] else 'FAIL'}")
    return "\n".join(lines)


def build_and_check(
    p: CaseParams, auto_fix: bool = False, apertures: bool = False
) -> Tuple[cq.Workplane, Dict[str, object]]:
    """造壳 + 检查，一步到位。demo 和测试都走这个入口。

    auto_fix=True 时，会给够到侧壁的探出器件自动开让位槽（见 casegen.build_case）。
    apertures=True 时，会给需要外部插接的器件在侧壁上开插接窗口。
    两者互不替代：前者治「撞了」，后者治「插不进去」。

    报告里多几项，方便一眼看出「这次是修过的还是原样的」：

      notches        实际开了几道让位槽
      auto_fix       这次有没有走自动修复分支
      apertures      实际开了几个插接窗口
      open_apertures 这次有没有走开窗分支
    """
    case = build_case(p, auto_fix=auto_fix, apertures=apertures)
    report = check_all(p, case)
    report["auto_fix"] = auto_fix
    report["notches"] = (
        sum(1 for o in p.overhangs if needs_notch(p, o)) if auto_fix else 0
    )
    report["open_apertures"] = apertures
    report["apertures"] = (
        sum(1 for o in p.overhangs if needs_aperture(p, o)) if apertures else 0
    )
    return case, report


def build_assembly_and_check(
    p: CaseParams, auto_fix: bool = False, apertures: bool = False
) -> Tuple[cq.Workplane, cq.Workplane, Dict[str, object]]:
    """同时生成底壳与配套上盖，并执行三方（底壳、上盖、器件包络）联合验收。"""
    case, report = build_and_check(p, auto_fix=auto_fix, apertures=apertures)
    lid = build_lid(p, auto_fix=auto_fix)
    lid_report = check_lid(p, case, lid)
    report["lid"] = lid_report
    report["passed"] = bool(report["passed"] and lid_report["passed"])
    return case, lid, report


def export_case(case: cq.Workplane, out_dir: str, name: str = "case") -> Dict[str, str]:
    """导出 STEP 和 STL。

    为什么两种都要：
      STEP 是精确几何，给 SolidWorks / CATIA 做二次修改用；
      STL 是三角网格，给切片软件直接打印用。
    少任何一个，别人都复现不了你的结果。
    """
    os.makedirs(out_dir, exist_ok=True)
    step_path = os.path.join(out_dir, f"{name}.step")
    stl_path = os.path.join(out_dir, f"{name}.stl")

    cq.exporters.export(case, step_path)
    # tolerance 越小网格越细。0.1mm 对 60mm 级的零件足够，再小文件会暴涨。
    cq.exporters.export(case, stl_path, tolerance=0.1, angularTolerance=0.2)

    return {"step": step_path, "stl": stl_path}


def export_assembly(
    case: cq.Workplane,
    lid: cq.Workplane,
    out_dir: str,
    name: str = "case",
    *,
    params: CaseParams | None = None,
) -> Dict[str, str]:
    """同时导出底壳与配套上盖的 STEP/STL；传入 `params` 时额外导出零支撑打印姿态上盖 STL。"""
    paths = export_case(case, out_dir, name=name)
    lid_paths = export_case(lid, out_dir, name=f"{name}_lid")
    paths["lid_step"] = lid_paths["step"]
    paths["lid_stl"] = lid_paths["stl"]
    if params is not None:
        print_stl = os.path.join(out_dir, f"{name}_lid_print.stl")
        cq.exporters.export(
            lid_for_print(lid, params), print_stl, tolerance=0.1, angularTolerance=0.2
        )
        paths["lid_print_stl"] = print_stl
    return paths


def export_refused(case: cq.Workplane, out_dir: str, name: str = "case") -> Dict[str, str]:
    """检查没过时的唯一出口。

    直接抛异常，不允许「先导出来看看」。
    这条约束是故意的：拿一个不达标的结果去截图交作业，
    比报错难看得多，也更难修。
    """
    _ = (case, out_dir, name)
    raise RuntimeError("检查未通过，拒绝导出。请先修好参数或几何。")