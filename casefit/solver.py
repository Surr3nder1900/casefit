"""CaseFit 自动闭环干涉求解器。

当初始参数发生几何干涉（例如探出连接器撞穿侧壁、上盖止口压到高器件）时，
求解器自动构造多种工程修复方案并逐一调用 OpenCASCADE 实测验收到 0 干涉，
返回所有可行方案的尺寸/体积对比，供命令行或 AI Agent 直接决策。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional

from .casegen import needs_notch
from .checks import build_and_check, build_assembly_and_check
from .params import CaseParams


@dataclass(frozen=True)
class SolveCandidate:
    """一套经过 OCCT 实测验证的候选修复方案。"""

    strategy: str
    summary: str
    params: CaseParams
    auto_fix: bool
    apertures: bool
    with_lid: bool
    report: Dict[str, Any]
    changes: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy": self.strategy,
            "summary": self.summary,
            "auto_fix": self.auto_fix,
            "apertures": self.apertures,
            "with_lid": self.with_lid,
            "passed": bool(self.report["passed"]),
            "outer_size_mm": {
                "x": round(self.params.outer_l, 3),
                "y": round(self.params.outer_w, 3),
                "z": round(self.params.assembly_h if self.with_lid else self.params.body_h, 3),
            },
            "changes": self.changes,
            "report": self.report,
        }


@dataclass(frozen=True)
class SolveResult:
    """自动求解完整结果：含原始基线、最优方案及所有备选方案。"""

    already_passed: bool
    baseline_report: Dict[str, Any]
    best: Optional[SolveCandidate]
    alternatives: List[SolveCandidate]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "solved": self.best is not None,
            "already_passed": self.already_passed,
            "baseline_report": self.baseline_report,
            "best": self.best.to_dict() if self.best else None,
            "alternatives": [c.to_dict() for c in self.alternatives],
        }


def _evaluate(p: CaseParams, *, auto_fix: bool, apertures: bool, with_lid: bool) -> Dict[str, Any]:
    if with_lid:
        _, _, rep = build_assembly_and_check(p, auto_fix=auto_fix, apertures=apertures)
        return rep
    _, rep = build_and_check(p, auto_fix=auto_fix, apertures=apertures)
    return rep


def auto_solve_case(
    params: CaseParams,
    *,
    with_lid: bool = False,
    apertures: bool = False,
) -> SolveResult:
    """对存在干涉的外壳参数自动搜索并验证 0 干涉修复方案。

    尝试策略：
      1. `auto_notch`：对撞墙探出件启用顶部敞口让位槽（保持外形尺寸不变）；
         若同时存在上盖止口压器件，同步抬高 `comp_clear` 到 `lid_lip_h + 0.5`。
      2. `widen_gap`：保持侧壁完整不开槽，放宽单边装配间隙至 `max_overhang_depth + 0.2`。
      3. `raise_clearance`：仅因上盖止口过深压器件时，自动抬高 `comp_clear` 或减浅 `lid_lip_h`。
    """
    params.validate()
    baseline = _evaluate(params, auto_fix=False, apertures=apertures, with_lid=with_lid)
    if baseline["passed"]:
        cand = SolveCandidate(
            strategy="already_passed",
            summary="原始参数已通过 0 干涉验收，无需修改。",
            params=params,
            auto_fix=False,
            apertures=apertures,
            with_lid=with_lid,
            report=baseline,
            changes={},
        )
        return SolveResult(
            already_passed=True,
            baseline_report=baseline,
            best=cand,
            alternatives=[],
        )

    candidates: List[SolveCandidate] = []
    colliding = [o for o in params.overhangs if needs_notch(params, o)]

    # 检测是否因上盖止口深度 >= 顶部安全间隙导致上盖压器件
    lid_rep = baseline.get("lid") if isinstance(baseline.get("lid"), dict) else None
    lid_env_hit = bool(lid_rep and not lid_rep["env_interference"]["ok"])

    # --- 策略 1：自动开让位槽（最小体积、外形不变）---
    if colliding or lid_env_hit:
        changes: Dict[str, Any] = {}
        p1 = params
        use_fix = False
        if colliding:
            use_fix = True
            changes["auto_fix"] = True
        if lid_env_hit and p1.lid_lip_h > 0:
            new_cc = round(max(p1.comp_clear, p1.lid_lip_h + 0.5), 3)
            if new_cc > p1.comp_clear:
                p1 = replace(p1, comp_clear=new_cc)
                changes["comp_clear"] = {"from": params.comp_clear, "to": new_cc}
        try:
            p1.validate()
            rep1 = _evaluate(p1, auto_fix=use_fix, apertures=apertures, with_lid=with_lid)
            if rep1["passed"]:
                parts = []
                if use_fix:
                    parts.append(f"为 {len(colliding)} 个撞墙探出件自动开让位槽（外形尺寸不变）")
                if "comp_clear" in changes:
                    parts.append(f"顶部间隙抬高至 {p1.comp_clear:.2f}mm 避让上盖止口")
                candidates.append(
                    SolveCandidate(
                        strategy="auto_notch" if use_fix else "raise_clearance",
                        summary="；".join(parts),
                        params=p1,
                        auto_fix=use_fix,
                        apertures=apertures,
                        with_lid=with_lid,
                        report=rep1,
                        changes=changes,
                    )
                )
        except ValueError:
            pass

    # --- 策略 2：放宽装配间隙（保留完整封闭侧壁，不开让位槽）---
    if colliding:
        max_depth = max(o.depth for o in colliding)
        new_gap = round(max_depth + 0.2, 3)
        changes2: Dict[str, Any] = {"gap": {"from": params.gap, "to": new_gap}}
        p2 = replace(params, gap=new_gap)
        if lid_env_hit and p2.lid_lip_h > 0:
            new_cc = round(max(p2.comp_clear, p2.lid_lip_h + 0.5), 3)
            if new_cc > p2.comp_clear:
                p2 = replace(p2, comp_clear=new_cc)
                changes2["comp_clear"] = {"from": params.comp_clear, "to": new_cc}
        try:
            p2.validate()
            rep2 = _evaluate(p2, auto_fix=False, apertures=apertures, with_lid=with_lid)
            if rep2["passed"]:
                candidates.append(
                    SolveCandidate(
                        strategy="widen_gap",
                        summary=(
                            f"放宽装配间隙 {params.gap} → {new_gap}mm"
                            f"（保留完整侧壁，外轮廓扩至 {p2.outer_l:.1f}×{p2.outer_w:.1f}mm）"
                        ),
                        params=p2,
                        auto_fix=False,
                        apertures=apertures,
                        with_lid=with_lid,
                        report=rep2,
                        changes=changes2,
                    )
                )
        except ValueError:
            pass

    # --- 策略 3：仅上盖止口压器件时，提供「减浅止口保持壳高不变」备选 ---
    if lid_env_hit and params.lid_lip_h > 0:
        safe_lip = round(max(0.0, params.comp_clear - 0.3), 3)
        p3 = replace(params, lid_lip_h=safe_lip)
        use_fix3 = bool(colliding)
        changes3: Dict[str, Any] = {"lid_lip_h": {"from": params.lid_lip_h, "to": safe_lip}}
        if use_fix3:
            changes3["auto_fix"] = True
        try:
            p3.validate()
            rep3 = _evaluate(p3, auto_fix=use_fix3, apertures=apertures, with_lid=with_lid)
            if rep3["passed"]:
                candidates.append(
                    SolveCandidate(
                        strategy="trim_lid_lip",
                        summary=f"减浅上盖止口 {params.lid_lip_h} → {safe_lip}mm（保持底壳总高不变）",
                        params=p3,
                        auto_fix=use_fix3,
                        apertures=apertures,
                        with_lid=with_lid,
                        report=rep3,
                        changes=changes3,
                    )
                )
        except ValueError:
            pass

    best = candidates[0] if candidates else None
    alts = candidates[1:] if len(candidates) > 1 else []
    return SolveResult(
        already_passed=False,
        baseline_report=baseline,
        best=best,
        alternatives=alts,
    )
