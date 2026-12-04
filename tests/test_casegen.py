"""CaseFit 自动化测试。

跑法（在项目根目录下）：

    python -m pytest -v

这些测试不是走形式，它们对应验收表里最硬的那几条：
  尺寸对不对、会不会撞到器件、错误参数会不会被拦住。
每次改完代码先跑一遍，绿了再提交。
"""

import pytest

from casefit import CaseParams, build_and_check, build_case, check_all
from casefit.checks import TOL


# ---------- 三个标准测试案例 ----------
# 赛事要求「至少 3 个可运行测试案例」，这里就是那三个。
# 每个案例代表一类真实场景，不是随便凑数。
CASES = {
    "A-标准小板": CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0]),
    "B-超薄窄板": CaseParams(pcb_l=40.0, pcb_w=30.0, wall=1.5, heights=[8.0]),
    "C-高器件大板": CaseParams(pcb_l=100.0, pcb_w=60.0, heights=[25.0, 12.0, 5.0]),
}


@pytest.mark.parametrize("name", list(CASES.keys()))
def test_dimensions_match_design(name: str):
    """外壳包围盒必须等于参数算出来的设计值。"""
    params = CASES[name]
    case, report = build_and_check(params)

    got = report["dimensions"]["got"]
    assert abs(got["x"] - params.outer_l) <= TOL, f"{name} 长度不对"
    assert abs(got["y"] - params.outer_w) <= TOL, f"{name} 宽度不对"
    assert abs(got["z"] - params.body_h) <= TOL, f"{name} 高度不对"


@pytest.mark.parametrize("name", list(CASES.keys()))
def test_no_interference(name: str):
    """外壳绝对不能撞到「板子 + 器件」包络体。"""
    params = CASES[name]
    case, report = build_and_check(params)
    assert report["interference"]["ok"], (
        f"{name} 发生干涉，交集体积 {report['interference']['volume']:.4f} mm³"
    )


@pytest.mark.parametrize("name", list(CASES.keys()))
def test_all_checks_pass(name: str):
    """完整检查必须 PASS，实体体积必须为正。"""
    params = CASES[name]
    case, report = build_and_check(params)
    assert report["passed"], f"{name} 未通过验收"
    assert report["solid_volume"] > 0, f"{name} 实体体积为 0，模型是空的"


def test_inner_cavity_is_bigger_than_pcb():
    """内腔必须比板子大 —— 不然板子根本塞不进去。"""
    params = CaseParams()
    assert params.inner_l > params.pcb_l
    assert params.inner_w > params.pcb_w


def test_body_height_accounts_for_component():
    """总高必须容纳：底板 + 支撑柱 + 器件 + 间隙。"""
    params = CaseParams(heights=[20.0])
    expected = params.wall + params.standoff_h + 20.0 + params.comp_clear
    assert abs(params.body_h - expected) < 1e-9


def test_thin_wall_rejected():
    """壁厚太薄必须报错，不能默默生成一个会裂的壳。"""
    params = CaseParams(wall=0.5)
    with pytest.raises(ValueError, match="壁厚"):
        build_case(params)


def test_top_clearance_rejected():
    """顶部间隙太小必须报错，不能默默生成一个压坏元件的壳。"""
    params = CaseParams(comp_clear=0.2)
    with pytest.raises(ValueError, match="间隙"):
        build_case(params)


def test_standoff_inset_too_large_rejected():
    """支撑柱内缩量超过板子一半，四根柱子会叠在一起，必须拦住。"""
    params = CaseParams(pcb_l=10.0, pcb_w=10.0, standoff_inset=6.0)
    with pytest.raises(ValueError, match="支撑柱"):
        build_case(params)