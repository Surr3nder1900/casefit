"""CaseFit 参数定义。

这个文件只放「数字」，不放任何几何操作。
想改壳子尺寸就改这里，别去动 casegen.py。

所有长度单位统一是毫米（mm）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class CaseParams:
    """一个外壳需要的全部参数。

    下面每一行都写了这个数字是什么意思、为什么取这个值。
    括号里是新手最容易踩的坑。
    """

    # ---------- 板子尺寸 ----------
    pcb_l: float = 60.0
    """板子长度（X 方向），从板框量，单位 mm。"""

    pcb_w: float = 40.0
    """板子宽度（Y 方向），从板框量，单位 mm。"""

    # ---------- 外壳壁厚与配合 ----------
    wall: float = 2.0
    """侧壁与底板的厚度。

    FDM 打印不要低于 1.2mm，否则拆支撑时会裂。
    2.0mm 是「结实又不浪费材料」的常用值。
    """

    gap: float = 0.4
    """板边到内壁的单边间隙（装配余量）。

    0.4mm 是给打印公差 + 手工装配留的余量。
    低于 0.2mm 基本上塞不进去，高于 0.8mm 板子会晃。
    """

    standoff_h: float = 5.0
    """板子底面离壳底的高度，也就是四角支撑柱的高度。

    留出来是为了给板子背面的贴片器件、焊点、走线让位。
    """

    standoff_r: float = 2.5
    """支撑柱半径。M3 螺钉配 2.5mm 半径（外径 5mm）是常规做法。"""

    standoff_inset: float = 3.0
    """支撑柱中心到板边的距离。

    这个数要跟板子上的安装孔位置对齐，否则柱子顶在器件上。
    """

    comp_clear: float = 1.5
    """最高器件顶部到上盖底面的安全间隙。

    低于 1.0mm 在打印件翘曲时会把元件压坏。
    """

    fillet_r: float = 3.0
    """外壳四条竖直棱的圆角半径。0 表示不圆角。"""

    # ---------- 器件高度 ----------
    heights: List[float] = field(default_factory=lambda: [12.0])
    """板上所有器件的高度列表，取最大值决定内腔高度。

    TODO（W3 之后）：这个列表将由解析 BOM + 器件包围盒自动填进来，
    现在先手动给。
    """

    # ---------- 派生尺寸（不用手动填，自动算） ----------

    @property
    def inner_l(self) -> float:
        """内腔长度 = 板长 + 两侧各一个装配余量。"""
        return self.pcb_l + 2 * self.gap

    @property
    def inner_w(self) -> float:
        """内腔宽度 = 板宽 + 两侧各一个装配余量。"""
        return self.pcb_w + 2 * self.gap

    @property
    def outer_l(self) -> float:
        """外壳外轮廓长度 = 内腔 + 两侧壁厚。"""
        return self.inner_l + 2 * self.wall

    @property
    def outer_w(self) -> float:
        """外壳外轮廓宽度 = 内腔 + 两侧壁厚。"""
        return self.inner_w + 2 * self.wall

    @property
    def h_tall(self) -> float:
        """板上最高的那个器件的高度。列表为空时返回 0。"""
        return max(self.heights) if self.heights else 0.0

    @property
    def body_h(self) -> float:
        """外壳总高度（从底面到顶面）。

        组成：底板厚度 + 支撑柱高度 + 最高器件 + 安全间隙。
        注意是「相加」不是「取最大」——支撑柱和器件是上下叠着的。
        """
        return self.wall + self.standoff_h + self.h_tall + self.comp_clear

    # ---------- 自检 ----------
    def validate(self) -> None:
        """参数合理性检查，不合理就抛 ValueError，别让它一路错到导出。

        这些检查看着啰嗦，但每一个都对应一个真实的翻车现场。
        """
        if self.pcb_l <= 0 or self.pcb_w <= 0:
            raise ValueError("板子长宽必须大于 0")

        if self.wall < 1.0:
            raise ValueError(f"壁厚 {self.wall}mm 太薄，FDM 打印会裂，建议 >= 1.2mm")

        if self.gap < 0:
            raise ValueError("装配间隙不能为负数，否则板子装不进去")

        if self.standoff_inset * 2 >= min(self.pcb_l, self.pcb_w):
            raise ValueError(
                f"支撑柱内缩量 {self.standoff_inset}mm 太大，"
                f"板子只有 {self.pcb_l}x{self.pcb_w}，四根柱子会重叠"
            )

        if self.gap * 2 >= self.inner_l or self.gap * 2 >= self.inner_w:
            raise ValueError("装配间隙大过内腔，尺寸关系反了")

        if self.comp_clear < 1.0:
            raise ValueError(f"顶部间隙 {self.comp_clear}mm 太小，会压坏元件，建议 >= 1.0mm")