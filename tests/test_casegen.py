"""CaseFit 自动化测试。

跑法（在项目根目录下）：

    python -m pytest -v

这些测试不是走形式，它们对应验收表里最硬的那几条：
  尺寸对不对、会不会撞到器件、错误参数会不会被拦住。
每次改完代码先跑一遍，绿了再提交。
"""

import time

import cadquery as cq
import pytest

from casefit import (
    CaseParams,
    Overhang,
    build_and_check,
    build_case,
    check_all,
    intersection_volume,
    needs_aperture,
    needs_notch,
    pcb_envelope,
    pcb_plate,
)
from casefit.checks import TOL


# ---------- 三个标准测试案例 ----------
# 赛事要求「至少 3 个可运行测试案例」，这里就是那三个。
# 每个案例代表一类真实场景，不是随便凑数。
CASES = {
    "A-标准小板": CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0]),
    "B-超薄窄板": CaseParams(pcb_l=40.0, pcb_w=30.0, wall=1.5, heights=[8.0]),
    "C-高器件大板": CaseParams(pcb_l=100.0, pcb_w=60.0, heights=[25.0, 12.0, 5.0]),
}


# ---------- 案例 D：探出板框的连接器（单独一组，因为它先要「失败」） ----------
# 案例 D 和前三个不一样：它默认状态下**必须被拦下**。
# 真板子上 USB-C / DC 座 / 接线端子常常有一截身子越过板框，
# 只按板框算内腔的模具会当场撞上去，而 3D 视图里还未必看得出来。
USB_C = Overhang(side="+x", depth=3.0, width=9.0, height=3.4, center=0.0)


def case_d(gap: float) -> CaseParams:
    """案例 D 的参数。gap 是唯一变量：默认 0.4 撞，放宽到 3.2 才让开。"""
    return CaseParams(pcb_l=60.0, pcb_w=40.0, gap=gap, heights=[10.0], overhangs=[USB_C])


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


# ---------- 案例 D 的四项断言 ----------


def test_case_d_overhang_collides_at_default_gap():
    """默认 0.4mm 间隙下，探出 3mm 的连接器必须被判为干涉。

    这一条是案例 D 存在的理由：如果它「通过」了，说明包络体根本没算探出部分，
    整个检查就是在骗自己。
    """
    case, report = build_and_check(case_d(gap=0.4))

    assert not report["interference"]["ok"], "探出 3mm 却报零干涉，包络体漏算了"
    assert not report["passed"], "有干涉却整体 PASS，判定逻辑串了"

    # 重叠体积不是「探出量 × 宽 × 高」，而是被壁厚卡住的：
    #   探出 3.0 - 间隙 0.4 = 2.6mm 越过内壁，
    #   但壳壁只有 wall = 2.0mm 厚，所以最多只重叠 2.0mm，
    #   剩下的 0.6mm 是直接从外壁穿出去了（更难看，但体积只能算到壁厚）。
    #   → 2.0 × 9.0 × 3.4 = 61.2 mm³
    params = case_d(gap=0.4)
    overlap_x = min(3.0 - params.gap, params.wall)
    expect = overlap_x * 9.0 * 3.4
    vol = report["interference"]["volume"]
    assert abs(vol - expect) <= 2.0, f"干涉体积 {vol:.2f} 与几何估算 {expect:.2f} 对不上"


def test_case_d_overhang_clears_after_widening_gap():
    """把单边间隙放宽到 3.2mm（> 探出量 3.0）之后，同一块板必须通过。"""
    case, report = build_and_check(case_d(gap=3.2))

    assert report["interference"]["ok"], (
        f"间隙已大于探出量，仍报干涉 {report['interference']['volume']:.4f} mm³"
    )
    assert report["passed"]
    # 外壳长度 = 板长 60 + 两侧间隙 2×3.2 + 两侧壁厚 2×2.0 = 70.4
    assert abs(report["dimensions"]["got"]["x"] - 70.4) <= TOL


# ---------- 案例 D 的自动修复：开让位槽 ----------
# 检查能报错只是第一步。真正的闭环是「报错 → 自己修好 → 再检查通过」。
# 下面三条覆盖了修复逻辑最容易出错的地方：
#   修完是不是真的不撞了、没东西要修的时候会不会乱切、槽有没有开在反面。

def _wall_probe(p: CaseParams, side: str) -> cq.Workplane:
    """在指定那面侧壁的壁厚正中间取一个 0.6mm 立方体探针。

    用体积求交来问「这个位置还有没有料」，比看包围盒或看截图可靠得多：
    包围盒看不出侧面被挖了个洞，截图在等轴测视角下也容易糊过去。
    """
    if side in ("+x", "-x"):
        d = 1.0 if side == "+x" else -1.0
        cx, cy = d * (p.inner_l / 2 + p.outer_l / 2) / 2, 0.0
    else:
        d = 1.0 if side == "+y" else -1.0
        cx, cy = 0.0, d * (p.inner_w / 2 + p.outer_w / 2) / 2

    z_low = max(0.5, p.wall + p.standoff_h - p.notch_clear)
    zc = (z_low + p.body_h) / 2
    return (
        cq.Workplane("XY")
        .workplane(offset=zc - 0.3)
        .center(cx, cy)
        .rect(0.6, 0.6)
        .extrude(0.6)
    )


def test_auto_fix_clears_case_d_without_touching_gap():
    """案例 D 原样必失败；打开 auto_fix 后必须通过，且外形尺寸一点不变。"""
    _, before = build_and_check(case_d(gap=0.4))
    _, after = build_and_check(case_d(gap=0.4), auto_fix=True)

    assert not before["passed"], "案例 D 原样就通过了，说明它已经不撞了，这条测试失去意义"
    assert after["passed"], f"开了自动修复仍然不过：{after['interference']}"
    assert after["interference"]["volume"] <= 1e-6
    assert after["notches"] == 1

    # 开槽是减法，外壳外形三向尺寸必须跟修之前一模一样
    for axis in ("x", "y", "z"):
        assert abs(after["dimensions"]["got"][axis] - before["dimensions"]["got"][axis]) <= 1e-9

    # 被切掉的只有那一段侧壁，不能啃进内腔或底板：
    #   壁厚 2.0 × (槽宽 9.0 + 两侧余量 2×0.4) × 槽高 (18.5 - 6.6) = 233.24 mm³
    p = case_d(gap=0.4)
    notch_h = p.body_h - (p.wall + p.standoff_h - p.notch_clear)
    expect = p.wall * (9.0 + 2 * p.notch_clear) * notch_h
    removed = before["solid_volume"] - after["solid_volume"]
    assert abs(removed - expect) <= 1.0, (
        f"切掉 {removed:.2f} mm³，按壁厚估算应为 {expect:.2f} mm³ —— "
        f"多出来说明切进了内腔，少了说明槽没切穿"
    )


def test_auto_fix_does_nothing_when_overhang_stops_at_cavity():
    """探出量小于装配间隙时，器件顶不到壁面，不该动刀。"""
    o = Overhang(side="+x", depth=0.3, width=9.0, height=3.4)
    p = CaseParams(pcb_l=60.0, pcb_w=40.0, gap=0.4, heights=[10.0], overhangs=[o])

    raw, before = build_and_check(p)
    fixed, after = build_and_check(p, auto_fix=True)

    assert not needs_notch(p, o), "探出 0.3mm 没越过 0.4mm 间隙，却判定需要开槽"
    assert after["notches"] == 0
    assert abs(after["solid_volume"] - before["solid_volume"]) <= 1e-6
    assert fixed.val().BoundingBox().xlen == pytest.approx(raw.val().BoundingBox().xlen)


@pytest.mark.parametrize(
    "side,opposite",
    [("+x", "-x"), ("-x", "+x"), ("+y", "-y"), ("-y", "+y")],
)
def test_auto_fix_notch_lands_on_correct_side(side: str, opposite: str):
    """槽必须开在器件探出的那一面，别把对面墙拆了。

    先证明探针落在实心壁上（修之前切得出料），再证明修完那一面空了、
    对面那面还在——只断言「体积变小」是不够的，切错方向体积也会变小。
    """
    o = Overhang(side=side, depth=3.0, width=9.0, height=3.4)
    p = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[10.0], overhangs=[o])

    raw, _ = build_and_check(p)
    fixed, report = build_and_check(p, auto_fix=True)

    assert intersection_volume(raw, _wall_probe(p, side)) > 0.1, (
        f"{side} 面探针没落在实心壁上，这条测试的基准就不成立"
    )
    assert intersection_volume(fixed, _wall_probe(p, side)) <= 1e-6, (
        f"{side} 面开槽后仍然有料，让位槽没开到位"
    )
    assert intersection_volume(fixed, _wall_probe(p, opposite)) > 0.1, (
        f"{opposite} 面被误切了，槽开反了"
    )
    assert report["passed"]


@pytest.mark.parametrize(
    "side,expect_x,expect_y",
    [
        ("+x", 63.0, 40.0),
        ("-x", 63.0, 40.0),
        ("+y", 60.0, 43.0),
        ("-y", 60.0, 43.0),
    ],
)
def test_overhang_grows_envelope_on_correct_axis(side: str, expect_x: float, expect_y: float):
    """探出方向必须长在对的那根轴上。

    ±x 探出只能把包络体在 X 上撑长，±y 只能撑 Y——
    写反了（把 depth 和 width 搞混）会让检查在错误的方向上放行，
    而且四个方向的干涉体积一模一样，光看体积数字看不出来。
    """
    o = Overhang(side=side, depth=3.0, width=9.0, height=3.4)
    env = pcb_envelope(CaseParams(heights=[10.0], overhangs=[o]))
    bb = env.val().BoundingBox()

    assert abs(bb.xlen - expect_x) <= TOL, f"{side} 方向 X 尺寸 {bb.xlen:.2f} != {expect_x}"
    assert abs(bb.ylen - expect_y) <= TOL, f"{side} 方向 Y 尺寸 {bb.ylen:.2f} != {expect_y}"


def test_tall_overhang_raises_body_height():
    """探出器件如果比板上器件更高，壳子必须跟着长高，不能被它顶穿。"""
    tall_dc_jack = Overhang(side="+y", depth=2.0, width=10.0, height=18.0)
    params = CaseParams(heights=[5.0], overhangs=[tall_dc_jack])

    assert params.h_tall == 18.0
    assert abs(params.body_h - (2.0 + 5.0 + 18.0 + 1.5)) < 1e-9


def test_overhang_wider_than_board_rejected():
    """器件宽度 + 偏心把它顶出了板边，必须在参数层就拦下。"""
    too_wide = Overhang(side="+x", depth=2.0, width=45.0, height=3.0)
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, overhangs=[too_wide])

    with pytest.raises(ValueError, match="探出器件"):
        build_case(params)


# ---------- 插接窗口：不撞墙，但插头得进得来 ----------
# 让位槽治的是「撞了」，窗口治的是「插不进」。
# 最容易漏的一类板子：USB-C 座贴齐板边、探出量 0，包络体完全不碰墙，
# 检查一路绿灯，可侧壁是实心的 —— 成品等于把接口封死。
# 下面几条就是钉这件事。

def _window_probe(
    p: CaseParams, side: str, along: float = 0.0, z: float | None = None, size: float = 0.15
) -> cq.Workplane:
    """在侧壁的壁厚正中间取一个小立方体探针。

    along 是沿板边方向的偏移（对面那根轴），z 是高度；默认取窗口竖直中点。
    探针只问一句话：「这个坐标上还有没有料」——比看截图稳。
    """
    if side in ("+x", "-x"):
        d = 1.0 if side == "+x" else -1.0
        cx, cy = d * (p.inner_l / 2 + p.outer_l / 2) / 2, along
    else:
        d = 1.0 if side == "+y" else -1.0
        cx, cy = along, d * (p.inner_w / 2 + p.outer_w / 2) / 2

    if z is None:
        z = p.wall + p.standoff_h + 1.7  # 3.4mm 高器件的竖直中点

    return (
        cq.Workplane("XY")
        .workplane(offset=z - size / 2)
        .center(cx, cy)
        .rect(size, size)
        .extrude(size)
    )


def flush_usb_c(gap: float = 0.4) -> CaseParams:
    """贴齐板边的 USB-C：depth=0，不产生任何干涉，但仍然要开窗。"""
    o = Overhang(side="+x", depth=0.0, width=9.0, height=3.4, center=0.0)
    return CaseParams(pcb_l=60.0, pcb_w=40.0, gap=gap, heights=[10.0], overhangs=[o])


def test_aperture_opens_the_blind_interface():
    """贴着板边的接口：不开窗时侧壁是实心的，开了窗同一个位置必须通。"""
    p = flush_usb_c()

    raw, before = build_and_check(p)
    opened, after = build_and_check(p, apertures=True)

    assert before["passed"], "贴边件本来就不该有干涉，这条测试的前提不对"
    assert after["passed"]
    assert after["apertures"] == 1

    # 壁厚正中、窗口中心：没开窗时是整块料（0.6 探针 ≈ 0.72mm³），开完必须是空的
    probe = _window_probe(p, "+x", size=0.6)
    assert intersection_volume(raw, probe) > 0.1, "探针没落在实心壁上，基准不成立"
    assert intersection_volume(opened, probe) <= 1e-6, "开了窗这里还有料，窗口没切穿"


def test_aperture_size_is_component_plus_two_tenths():
    """孔径必须等于器件尺寸 + 0.2mm（单边 0.1），并且只切掉壁厚那层。"""
    p = flush_usb_c()
    _, before = build_and_check(p)
    _, after = build_and_check(p, apertures=True)

    removed = before["solid_volume"] - after["solid_volume"]
    expect = p.wall * (9.0 + 2 * p.aperture_clear) * (3.4 + 2 * p.aperture_clear)
    assert abs(removed - expect) <= 1.0, (
        f"切掉 {removed:.2f} mm³，按 壁厚×孔径×孔高 应为 {expect:.2f} mm³ —— "
        f"多出来说明切进了内腔，少了说明没切穿"
    )


def test_aperture_edges_within_tenth_mm():
    """窗口四条边必须落在 ±0.1mm 以内 —— 这是「对位精度」的实测，不是口号。

    做法：拿 0.15mm 的小探针，在理论边界内外各 0.1mm 处各探一次。
    里面那次必须空、外面那次必须有料，边界就被夹在 ±0.1mm 之间了。
    """
    p = flush_usb_c()
    case, _ = build_and_check(p, apertures=True)

    half_w = 9.0 / 2 + p.aperture_clear  # 沿板边方向的半宽（相对 o.center=0）
    z_top = p.wall + p.standoff_h + 3.4 + p.aperture_clear

    inside = _window_probe(p, "+x", along=half_w - 0.1)
    outside = _window_probe(p, "+x", along=half_w + 0.1)
    assert intersection_volume(case, inside) <= 1e-6, "窗口比标称尺寸小，边往里收了"
    # 外侧探针整颗埋在壁里 → 交集体积就是探针自身 (0.15³ = 0.003375)，不是 0
    assert intersection_volume(case, outside) > 0.001, "窗口比标称尺寸大，边往外跑了"

    below_top = _window_probe(p, "+x", z=z_top - 0.1)
    above_top = _window_probe(p, "+x", z=z_top + 0.1)
    assert intersection_volume(case, below_top) <= 1e-6, "窗口上沿偏低，会挡住插头上半截"
    assert intersection_volume(case, above_top) > 0.001, "窗口上沿偏高，切过头了"


def test_aperture_skipped_for_colliding_overhang():
    """撞墙件交给让位槽，不重复开窗 —— 槽已经整段敞开，再来个窗口是白费。"""
    p = case_d(gap=0.4)
    o = p.overhangs[0]

    assert needs_notch(p, o)
    assert not needs_aperture(p, o), "撞墙件不该走开窗分支"

    plain, _ = build_and_check(p)
    apt_only, _ = build_and_check(p, apertures=True)
    notch_only, _ = build_and_check(p, auto_fix=True)
    both, _ = build_and_check(p, auto_fix=True, apertures=True)

    assert abs(apt_only.val().Volume() - plain.val().Volume()) <= 1e-6, (
        "撞墙件不该被开窗，体积却变了"
    )
    assert abs(both.val().Volume() - notch_only.val().Volume()) <= 1e-6, (
        "撞墙件被重复开窗了，体积对不上"
    )


def test_aperture_skipped_when_not_accessible():
    """不对外插接的器件（比如纯装饰、堵头）不该在壳上开洞。"""
    o = Overhang(side="+x", depth=0.0, width=9.0, height=3.4, accessible=False)
    p = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[10.0], overhangs=[o])

    plain, _ = build_and_check(p)
    opened, _ = build_and_check(p, apertures=True)

    assert not needs_aperture(p, o)
    assert abs(plain.val().Volume() - opened.val().Volume()) <= 1e-6, "不该开窗却开了"


@pytest.mark.parametrize(
    "side,opposite",
    [("+x", "-x"), ("-x", "+x"), ("+y", "-y"), ("-y", "+y")],
)
def test_aperture_lands_on_correct_side(side: str, opposite: str):
    """窗口必须开在器件所在的那一面，别把对面的墙掏个洞。"""
    o = Overhang(side=side, depth=0.3, width=9.0, height=3.4)
    p = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[10.0], overhangs=[o])

    raw, _ = build_and_check(p)
    opened, report = build_and_check(p, apertures=True)

    assert intersection_volume(raw, _window_probe(p, side, size=0.6)) > 0.1
    assert intersection_volume(opened, _window_probe(p, side, size=0.6)) <= 1e-6, (
        f"{side} 面没开窗"
    )
    assert intersection_volume(opened, _window_probe(p, opposite, size=0.6)) > 0.1, (
        f"{opposite} 面被误开了窗口"
    )
    assert report["passed"]
    assert report["apertures"] == 1


# ---------- 交付质量的三条硬指标（验收表里那几项靠它们自证） ----------


def test_step_roundtrip_keeps_dimensions(tmp_path):
    """导出的 STEP 必须能被重新读回，且包围盒不变。

    这一步是防「导出了一个能生成、但打开是空壳的文件」——
    只看文件大小是看不出这种问题的。
    """
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0])
    case, report = build_and_check(params)
    assert report["passed"]

    step_path = tmp_path / "roundtrip.step"
    cq.exporters.export(case, str(step_path))
    back = cq.importers.importStep(str(step_path)).val().BoundingBox()

    assert abs(back.xlen - params.outer_l) <= 0.01
    assert abs(back.ylen - params.outer_w) <= 0.01
    assert abs(back.zlen - params.body_h) <= 0.01


def test_generation_is_deterministic():
    """同一组参数生成两次，结果必须逐位相同。

    几何里一旦混进随机或时间因素，复现和 diff 就全废了，
    提交记录里那些「文件又变了」也没法解释。
    """
    params = CASES["C-高器件大板"]
    _, r1 = build_and_check(params)
    _, r2 = build_and_check(params)

    assert r1["solid_volume"] == r2["solid_volume"]


def test_generation_is_fast_enough():
    """单块板生成必须远快于验收表写的 30 秒上限。

    留 10 秒的宽松阈值是故意的：这条测的是「别退化成分钟级」，
    不是测这台机器有多快，否则换台机器就红了。
    """
    params = CaseParams(pcb_l=100.0, pcb_w=60.0, heights=[25.0, 12.0, 5.0])
    build_and_check(params)  # 预热，别把首次 import/惰性加载算进去

    t0 = time.perf_counter()
    build_and_check(params)
    elapsed = time.perf_counter() - t0

    assert elapsed < 10.0, f"生成耗时 {elapsed:.2f}s，超出 10s 阈值"


# ---------- 板子本体（预览用，不参与尺寸计算） ----------


def test_board_plate_is_a_thin_slab_on_the_standoffs():
    """板子本体必须是「薄片」，且底面正好坐在支撑柱顶面。

    这条防的是把 `pcb_envelope` 当成板子用——包络体直接顶到最高器件，
    画出来是一块方砖，看预览的人会以为板子有 12mm 厚。
    """
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0], board_thickness=1.6)
    bb = pcb_plate(params).val().BoundingBox()

    assert abs(bb.xlen - params.pcb_l) <= 0.01
    assert abs(bb.ylen - params.pcb_w) <= 0.01
    assert abs(bb.zlen - params.board_thickness) <= 0.01

    # 底面 = 底板厚 + 柱高；顶面再往上一个板厚
    assert abs(bb.zmin - (params.wall + params.standoff_h)) <= 0.01
    assert abs(bb.zmax - (params.wall + params.standoff_h + params.board_thickness)) <= 0.01


def test_board_plate_does_not_touch_the_case():
    """板子落在内腔里，必须与壳体零干涉。

    板子尺寸是 pcb_l × pcb_w，内腔两侧各留了一个 gap，
    所以正常情况下这块板四周都不碰墙——碰了说明 gap 没生效或尺寸算错。
    """
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0])
    case = build_case(params)

    assert intersection_volume(case, pcb_plate(params)) <= 1e-6


def test_board_thickness_must_be_positive():
    """板厚 <= 0 属于填错，必须当场拦下，别让它导出一个零厚度片体。"""
    params = CaseParams(pcb_l=60.0, pcb_w=40.0, heights=[12.0], board_thickness=0.0)
    with pytest.raises(ValueError, match="板厚"):
        params.validate()