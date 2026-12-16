"""CaseFit 参数定义。

这个文件只放「数字」，不放任何几何操作。
想改壳子尺寸就改这里，别去动 casegen.py。

所有长度单位统一是毫米（mm）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# 面向不同 3D 打印工艺的实测经验公差预设（壁厚、装配间隙、窗口余量、止口滑配、底边防大象脚倒角）
PRINT_PRESETS: Dict[str, Dict[str, float]] = {
    "fdm-pla": {
        "wall": 2.0,
        "gap": 0.4,
        "comp_clear": 1.5,
        "notch_clear": 0.4,
        "aperture_clear": 0.15,
        "lid_clear": 0.2,
        "bottom_chamfer": 0.6,
    },
    "fdm-petg": {
        "wall": 2.4,
        "gap": 0.5,
        "comp_clear": 1.8,
        "notch_clear": 0.5,
        "aperture_clear": 0.2,
        "lid_clear": 0.25,
        "bottom_chamfer": 0.6,
    },
    "sla-resin": {
        "wall": 1.6,
        "gap": 0.25,
        "comp_clear": 1.2,
        "notch_clear": 0.25,
        "aperture_clear": 0.1,
        "lid_clear": 0.12,
        "bottom_chamfer": 0.4,
    },
}


@dataclass
class Overhang:
    """一个「探出板框之外」的器件。

    真板子上太常见了：USB-C、DC 插座、接线端子、侧按开关，经常有一截身子
    越过板框边缘。如果内腔只按板框 + 间隙去算，壳子会当场撞在它身上——
    这是「按板框建模」最典型的漏判，肉眼在 3D 视图里还未必看得出来。
    """

    side: str
    """探出方向，只能取 "+x" / "-x" / "+y" / "-y"（以板中心为原点）。"""

    depth: float
    """探出板框多远（mm）。"""

    width: float
    """沿板边方向的宽度（mm）。"""

    height: float
    """器件从板面起算的高度（mm）。"""

    center: float = 0.0
    """沿板边方向的位置，相对板中心（mm）。0 表示居中。"""

    accessible: bool = True
    """这个器件需不需要从外面插接（USB、DC 座、端子、侧按开关 → True）。

    它跟「会不会撞墙」是两件事，必须分开判断：

      · 撞墙（depth > gap）→ 几何冲突，不开槽就干涉，交给让位槽处理；
      · 要插接（accessible）→ 哪怕没撞墙，侧壁也得有个窗口，否则插头进不来。

    典型例子：USB-C 座贴齐板边、探出量 0（depth=0），包络体完全不碰墙，
    检查一路绿灯，可侧壁是实心的 —— 壳子做出来等于把接口封死了。
    这种情况只有 accessible 能救。
    """

    def validate(self) -> None:
        """单独校验一个探出器件。错误信息要说清是哪一个，不然报错看不懂。"""
        if self.side not in ("+x", "-x", "+y", "-y"):
            raise ValueError(f'side 只能是 "+x"/"-x"/"+y"/"-y"，收到 {self.side!r}')

        # depth = 0 是合法的：器件贴齐板边、没有探出，不产生干涉，
        # 但仍然可能需要开窗（见 accessible）。负数才是真的填错了。
        if self.depth < 0:
            raise ValueError(f"探出深度 {self.depth}mm 不能为负数（0 表示贴齐板边）")

        if self.width <= 0:
            raise ValueError(f"器件宽度 {self.width}mm 必须大于 0")

        if self.height <= 0:
            raise ValueError(f"器件高度 {self.height}mm 必须大于 0")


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

    board_thickness: float = 1.6
    """板子本身的厚度（mm），1.6 是嘉立创最常见的板材。

    板底面落在支撑柱顶面（z = wall + standoff_h），板上器件从板顶面
    （z = wall + standoff_h + board_thickness）起算。
    真实工程可以直接从 `.epro2` 的叠层读出来（主控板实测 1.600）。
    """

    standoff_r: float = 2.5
    """支撑柱半径。M3 螺钉配 2.5mm 半径（外径 5mm）是常规做法。"""

    standoff_hole_r: float = 0.0
    """支撑柱中心的螺丝底孔半径（mm）。

    0 表示实心支撑柱；设为正数（例如 M3 自攻孔 1.35mm 或热熔螺母孔 2.0mm）
    会在柱子中心开出通到底板顶面的同心孔，柱壁至少保留 0.6mm 厚度。
    """

    standoff_inset: float = 3.0
    """支撑柱中心到板边的距离（仅在未指定 standoff_positions 时生效）。

    这个数要跟板子上的安装孔位置对齐，否则柱子顶在器件上。
    """

    standoff_positions: Optional[List[Tuple[float, float]]] = None
    """自定义支撑柱中心坐标列表，单位 mm，原点在板中心。

    为 None 时自动按四角 standoff_inset 对称放置；传列表时直接按给定坐标放置
    （例如从 `.epro2` 的安装孔自动提取），传空列表表示不生成支撑柱。
    """

    comp_clear: float = 1.5
    """最高器件顶部到上盖底面的安全间隙。

    低于 1.0mm 在打印件翘曲时会把元件压坏。
    """

    fillet_r: float = 3.0
    """外壳四条竖直棱的圆角半径。0 表示不圆角。"""

    bottom_chamfer: float = 0.0
    """外壳外底面 45° 倒角尺寸（mm）。

    0 表示直角底边；设为 0.4~0.8mm 可同时消除 FDM 打印首层「大象脚」溢出并改善握持手感。
    """

    vent_slots: int = 0
    """底板中央散热通风槽数量。

    0 表示封闭底板；设正整数（如 4~6）会在底板中央安全区域切出均匀分布的长圆散热槽，
    并自动避开全部支撑柱根部至少 2mm。
    """

    notch_clear: float = 0.4
    """自动修复开让位槽时，槽边到器件轮廓的单边余量（mm）。

    0.4mm 跟装配间隙取同一个数量级：够让连接器顺滑进出，
    又不会把槽开得像被啃过一口。
    """

    aperture_clear: float = 0.1
    """开插接窗口时，窗口边到器件轮廓的单边余量（mm）。

    取 0.1 而不是 0.4，是因为窗口是「看着整齐」的成品面：
    单边 0.1 → 孔径 = 器件尺寸 + 0.2，正是验收表里写的标准。
    再大会漏灰、会显出加工毛边，再小插头容易卡。
    """

    # ---------- 配套上盖参数（仅在生成上盖时生效） ----------
    lid_thickness: float = 2.0
    """上盖顶板厚度（mm）。与底壳壁厚同量级，低于 1.0mm 打印易翘曲开裂。"""

    lid_lip_h: float = 1.2
    """上盖内嵌止口向下伸入底壳内腔的高度（mm）。

    0 表示纯平板盖（无止口）。默认 1.2mm 严格小于默认 comp_clear=1.5mm，
    既能起到四向定位防滑作用，又不会压到靠边的高器件。
    如果人为设得大于 comp_clear，联合干涉检查会直接拦截。
    """

    lid_lip_wall: float = 1.6
    """上盖止口环的壁厚（mm）。低于 0.8mm 难以用常见 0.4mm 喷嘴双圈打印。"""

    lid_clear: float = 0.2
    """上盖止口外壁与底壳内腔壁之间的单边配合间隙（mm）。

    0.2mm 是 FDM 滑配常用值：过小扣不进去，过大盖子会松动晃动。
    """

    # ---------- 器件高度 ----------
    heights: List[float] = field(default_factory=lambda: [12.0])
    """板上所有器件的高度列表，取最大值决定内腔高度。

    真实工程可以直接从 `.epro2` 读出来：

        from casefit.eda import read_board, to_case_params
        params = to_case_params(read_board("主控板.epro2"), default_height_mm=2.0)

    文件里读不到高度的器件会标成未知，`to_case_params` 要求你显式给
    `overrides` 或 `default_height_mm`，不会替你猜。
    """

    overhangs: List[Overhang] = field(default_factory=list)
    """探出板框的器件列表（连接器、端子、侧按开关等）。

    空列表表示「所有器件都在板框以内」，此时包络体就是一个长方体。
    一旦这里有东西，包络体就会在对应边上鼓出一块，干涉检查才拦得住
    「内腔按板框算、连接器却已经撞墙」这种事故。
    """

    @classmethod
    def from_preset(cls, preset: str, **overrides: object) -> "CaseParams":
        """按 3D 打印工艺预设（`fdm-pla` / `fdm-petg` / `sla-resin`）构造参数。"""
        key = preset.lower().strip()
        if key not in PRINT_PRESETS:
            opts = ", ".join(sorted(PRINT_PRESETS))
            raise ValueError(f"未知的工艺预设 {preset!r}，可选：{opts}")
        merged: Dict[str, object] = dict(PRINT_PRESETS[key])
        merged.update(overrides)
        return cls(**merged)  # type: ignore[arg-type]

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
        """板上最高的那个器件的高度。

        板上器件和探出板框的器件一起参与比较——探出的那个往往更高
        （USB-C 座子 3.4mm、DC 座 11mm 都常见），漏算它壳子就矮了。
        两边都空时返回 0。
        """
        hs = list(self.heights) + [o.height for o in self.overhangs]
        return max(hs) if hs else 0.0

    @property
    def pcb_bottom_z(self) -> float:
        """板子底面所在高度 = 底板厚度 + 支撑柱高度。"""
        return self.wall + self.standoff_h

    @property
    def pcb_top_z(self) -> float:
        """板子顶面（器件焊接面）所在高度 = 底板厚度 + 支撑柱高度 + 板厚。"""
        return self.pcb_bottom_z + self.board_thickness

    @property
    def resolved_standoff_positions(self) -> List[Tuple[float, float]]:
        """实际使用的支撑柱中心坐标列表（相对板中心，单位 mm）。"""
        if self.standoff_positions is not None:
            return list(self.standoff_positions)
        px = self.pcb_l / 2 - self.standoff_inset
        py = self.pcb_w / 2 - self.standoff_inset
        return [(px, py), (-px, py), (-px, -py), (px, -py)]

    @property
    def body_h(self) -> float:
        """外壳总高度（从底面到顶面）。

        组成：底板厚度 + 支撑柱高度 + 板厚 + 最高器件 + 安全间隙。
        注意是「相加」不是「取最大」——它们在竖直方向上是层层叠起来的。
        """
        return self.pcb_top_z + self.h_tall + self.comp_clear

    @property
    def lid_lip_outer_l(self) -> float:
        """上盖止口外轮廓长度 = 底壳内腔长度 - 两侧配合间隙。"""
        return self.inner_l - 2 * self.lid_clear

    @property
    def lid_lip_outer_w(self) -> float:
        """上盖止口外轮廓宽度 = 底壳内腔宽度 - 两侧配合间隙。"""
        return self.inner_w - 2 * self.lid_clear

    @property
    def lid_lip_inner_l(self) -> float:
        """上盖止口内轮廓长度（中空避让区）。"""
        return self.lid_lip_outer_l - 2 * self.lid_lip_wall

    @property
    def lid_lip_inner_w(self) -> float:
        """上盖止口内轮廓宽度（中空避让区）。"""
        return self.lid_lip_outer_w - 2 * self.lid_lip_wall

    @property
    def lid_total_h(self) -> float:
        """上盖自身总高 = 顶板厚度 + 止口伸入高度。"""
        return self.lid_thickness + self.lid_lip_h

    @property
    def assembly_h(self) -> float:
        """底壳 + 上盖合盖后的总高度。"""
        return self.body_h + self.lid_thickness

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

        if self.standoff_h <= 0:
            raise ValueError(f"支撑柱高度 {self.standoff_h}mm 必须大于 0")

        if self.standoff_r <= 0:
            raise ValueError(f"支撑柱半径 {self.standoff_r}mm 必须大于 0")

        if self.standoff_hole_r < 0:
            raise ValueError(f"支撑柱孔半径 {self.standoff_hole_r}mm 不能为负数")

        if self.standoff_hole_r > 0 and (self.standoff_r - self.standoff_hole_r) < 0.6 - 1e-9:
            raise ValueError(
                f"支撑柱孔半径 {self.standoff_hole_r}mm 过大（外半径 {self.standoff_r}mm），"
                "柱壁不足 0.6mm，打印会裂"
            )

        if self.gap * 2 >= self.inner_l or self.gap * 2 >= self.inner_w:
            raise ValueError("装配间隙大过内腔，尺寸关系反了")

        if self.comp_clear < 1.0:
            raise ValueError(f"顶部间隙 {self.comp_clear}mm 太小，会压坏元件，建议 >= 1.0mm")

        if self.fillet_r < 0:
            raise ValueError(f"圆角半径 {self.fillet_r}mm 不能为负数")

        if self.bottom_chamfer < 0:
            raise ValueError(f"底面倒角 {self.bottom_chamfer}mm 不能为负数")

        if self.bottom_chamfer > min(self.wall * 0.6, 1.5) + 1e-9:
            raise ValueError(
                f"底面倒角 {self.bottom_chamfer}mm 过大，不能超过 min(0.6*wall, 1.5) "
                f"= {min(self.wall * 0.6, 1.5):.2f}mm"
            )

        if self.vent_slots < 0:
            raise ValueError(f"散热槽数量 {self.vent_slots} 不能为负数")

        if self.fillet_r >= min(self.outer_l, self.outer_w) / 2:
            raise ValueError(
                f"圆角半径 {self.fillet_r}mm 过大，超过外壳短边的一半 "
                f"({min(self.outer_l, self.outer_w) / 2:.2f}mm)"
            )

        if self.fillet_r > self.wall:
            # 当外圆角半径大于壁厚时，外角切入量会削薄内腔四角转角处的壁厚：
            # 最小剩余壁厚 = sqrt(2)*wall - (sqrt(2)-1)*fillet_r
            corner_wall = math.sqrt(2.0) * self.wall - (math.sqrt(2.0) - 1.0) * self.fillet_r
            if corner_wall < 0.6 - 1e-9:
                raise ValueError(
                    f"圆角半径 {self.fillet_r}mm 相对壁厚 {self.wall}mm 过大，"
                    f"四角剩余壁厚仅 {corner_wall:.2f}mm（会削穿或脆裂），请减小 fillet_r 或加厚 wall"
                )

        if self.notch_clear < 0:
            raise ValueError(f"让位槽余量 {self.notch_clear}mm 不能为负数")

        if self.aperture_clear < 0:
            raise ValueError(f"开孔余量 {self.aperture_clear}mm 不能为负数")

        if self.board_thickness <= 0:
            raise ValueError(f"板厚 {self.board_thickness}mm 必须大于 0")

        # 上盖与止口参数校验
        if self.lid_thickness < 1.0:
            raise ValueError(f"上盖厚度 {self.lid_thickness}mm 太薄，建议 >= 1.0mm")

        if self.lid_lip_h < 0:
            raise ValueError(f"上盖止口高度 {self.lid_lip_h}mm 不能为负数")

        if self.lid_clear < 0:
            raise ValueError(f"上盖配合间隙 {self.lid_clear}mm 不能为负数")

        if self.lid_lip_h > 0:
            if self.lid_lip_wall < 0.8:
                raise ValueError(f"上盖止口壁厚 {self.lid_lip_wall}mm 太薄，建议 >= 0.8mm")
            if self.lid_lip_h >= self.body_h - self.wall:
                raise ValueError(
                    f"上盖止口高度 {self.lid_lip_h}mm 超过底壳内腔净深 "
                    f"({self.body_h - self.wall:.2f}mm)"
                )
            if self.lid_lip_inner_l <= 0 or self.lid_lip_inner_w <= 0:
                raise ValueError(
                    f"上盖止口内腔尺寸无效（{self.lid_lip_inner_l:.2f}x{self.lid_lip_inner_w:.2f}mm），"
                    "请减小 lid_lip_wall 或 lid_clear"
                )

        for idx, h in enumerate(self.heights, start=1):
            if h < 0:
                raise ValueError(f"第 {idx} 个器件高度 {h}mm 不能为负数")

        # 支撑柱位置校验：不能重叠，也不能跑出内腔
        if self.standoff_positions is None:
            if self.standoff_inset < 0:
                raise ValueError(f"支撑柱内缩量 {self.standoff_inset}mm 不能为负数")
            if self.standoff_inset * 2 >= min(self.pcb_l, self.pcb_w):
                raise ValueError(
                    f"支撑柱内缩量 {self.standoff_inset}mm 太大，"
                    f"板子只有 {self.pcb_l}x{self.pcb_w}，四根柱子会重叠"
                )
            if (self.standoff_inset + self.standoff_r) * 2 >= min(self.pcb_l, self.pcb_w):
                raise ValueError(
                    f"支撑柱内缩量 {self.standoff_inset}mm 加上半径 {self.standoff_r}mm 太大，"
                    f"四根柱子在板内会互相重叠"
                )
        else:
            half_il = self.inner_l / 2
            half_iw = self.inner_w / 2
            for idx, (sx, sy) in enumerate(self.standoff_positions, start=1):
                if abs(sx) + self.standoff_r > half_il + 1e-9 or abs(sy) + self.standoff_r > half_iw + 1e-9:
                    raise ValueError(
                        f"第 {idx} 根支撑柱 ({sx:.2f}, {sy:.2f}) 超出内腔范围 "
                        f"(±{half_il:.2f} x ±{half_iw:.2f}mm)"
                    )
            for i in range(len(self.standoff_positions)):
                x1, y1 = self.standoff_positions[i]
                for j in range(i + 1, len(self.standoff_positions)):
                    x2, y2 = self.standoff_positions[j]
                    if math.hypot(x1 - x2, y1 - y2) < 2 * self.standoff_r - 1e-9:
                        raise ValueError(
                            f"第 {i + 1} 根与第 {j + 1} 根支撑柱中心距过近，柱身会重叠"
                        )

        # 探出板框的器件：先各自校验，再校验「沿板边方向放不放得下」。
        # 这一条最容易漏：连接器本身没超板框，但宽度 + 偏心把它顶出了板边。
        for idx, o in enumerate(self.overhangs, start=1):
            try:
                o.validate()
            except ValueError as exc:
                raise ValueError(f"第 {idx} 个探出器件不合法：{exc}") from exc

            # ±x 方向探出 → 跨的是 Y 向板边，可用半长是 pcb_w/2；反之是 pcb_l/2
            half_edge = (self.pcb_w if o.side in ("+x", "-x") else self.pcb_l) / 2
            need = abs(o.center) + o.width / 2
            if need > half_edge + 1e-9:
                raise ValueError(
                    f"第 {idx} 个探出器件（{o.side} 方向，宽 {o.width}mm，"
                    f"中心偏 {o.center}mm）沿板边方向超出板框："
                    f"可用半长 {half_edge:.2f}mm，实际需要 {need:.2f}mm"
                )