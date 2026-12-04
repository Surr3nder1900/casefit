"""读嘉立创 EDA 专业版的 `.epro2` 工程，取板框、板厚、器件与高度。

## 文件到底长什么样

`.epro2` 是个 zip，里面除两张预览图和 `project2.json`，真正的设计数据是
一个 `.epru` 文件。`.epru` **不是 JSON、也不是 zip**，而是逐行的文档库：

    10794 行，每行形如： <头 JSON>||<载荷 JSON>|

直接 `json.load` 整个文件会报 `JSONDecodeError: Extra data`，
必须逐行切。头里 `type` 是记录类型，`id` 有时是「字符串化的 JSON 数组」
（例如 `"[\\"LAYER\\",1]"`），要二次解析。

文件用 `DOCHEAD` 分节，一个 `.epru` 装下整个工程：`DEVICE` / `SYMBOL` /
`FOOTPRINT` 这些库文档，加上唯一的 `SCH` 和 `PCB`。所以我们按节定位 PCB。

## 三个必须知道的坑

1. **单位是 mil，不是 mm**。`CANVAS` 里的 `"unit":"mm"` 只是界面显示单位，
   坐标数值仍然是 mil（1 mil = 0.0254 mm）。排针焊盘 `width=60` 就是 60mil。
2. **器件高度没有统一字段**。它散落在 `DEVICE` 文档的 `attributes` 里，
   而且四五种叫法混用（`Z-Height of the Board` / `Switch Height` /
   `Height - Seated (Max)` / `Insulation Height`），绝大多数器件干脆没有。
   这里只做「有就读，没有就标未知」，绝不猜。
3. **y 轴符号是反的**。板框画在正 y 区间，器件的坐标却是负的。
   实测两块板都是这么写的，所以不能当成单块文件的毛病。
   这里用「哪种朝向能把所有器件装进板框」来判定，判不出来就直接报错。

## 为什么读不到就报错

高度缺失、器件跑到板框外这两种情况，都不该被默默修掉：
壳子尺寸算错的代价是打样回来的塑料壳装不上板子。
所以缺数据就抛 `Epro2Error`，让调用方明确决定用哪个默认值。
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ..params import CaseParams, Overhang

MIL = 0.0254
"""1 mil = 0.0254 mm。.epru 里的坐标全是 mil。"""

_OUTLINE_POLY_TYPE = "BOARD_OUTLINE"

# DEVICE 文档里可能存高度的属性名，按可信度从高到低排。
_HEIGHT_KEYS: Tuple[str, ...] = (
    "Z-Height of the Board",
    "Height - Seated (Max)",
    "Insulation Height",
    "Switch Height",
    "Height",
    "height",
)

_MM_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|mil)?\s*$", re.IGNORECASE)

# 封装描述里的高度线索，例如 "插件,D4xL7mm" / "210S-1*2P L=11.6MM"。
_FOOTPRINT_L_RE = re.compile(r"[x×X]L\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_FOOTPRINT_EQ_RE = re.compile(r"\bL\s*=\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


class Epro2Error(ValueError):
    """工程文件读不动，或者读出来的东西自相矛盾。"""


@dataclass(frozen=True)
class Component:
    """板上一个器件。

    坐标已经换成毫米、也换到「板左下角为原点、y 轴向上」的板坐标系里，
    可以直接拿去算探出量、开孔位置。
    """

    designator: str
    """位号，例如 C1 / U3 / CN2。"""

    x_mm: float
    """器件原点在板坐标系里的 x（mm）。"""

    y_mm: float
    """器件原点在板坐标系里的 y（mm），原点在板左下角。"""

    rotation: float
    """旋转角（度）。"""

    footprint: Optional[str] = None
    """封装名，例如 `CONN-TH_2P-P2.50_HX-2.54MM-2P-ZZ-MS`。"""

    lcsc_part: Optional[str] = None
    """立创料号，例如 `C720477`。"""

    part_name: Optional[str] = None
    """立创商城里的品名，例如 `3.9*3*2mm 立贴 轻触开关`。"""

    height_mm: Optional[float] = None
    """器件从板面起算的高度（mm）。None 表示文件里没有，不是 0。"""

    height_source: str = "unknown"
    """高度是哪来的：`device:<属性名>` / `footprint-text` / `unknown`。"""

    def describe(self) -> str:
        """给人看的一行描述，报错和日志都用它。"""
        if self.height_mm is None:
            h = f"高度未知（{self.footprint or self.designator}）"
        else:
            h = f"{self.height_mm:.2f}mm（{self.height_source}）"
        return f"{self.designator} @ ({self.x_mm:.2f}, {self.y_mm:.2f})  {h}"


@dataclass(frozen=True)
class Board:
    """一块板读出来的全部结果。"""

    size_x_mm: float
    """板框在 x 方向的尺寸（mm）。"""

    size_y_mm: float
    """板框在 y 方向的尺寸（mm）。"""

    thickness_mm: Optional[float]
    """板厚（mm），由叠层 `LAYER_PHYS` 累加得到。None 表示文件里没有叠层信息。"""

    components: Tuple[Component, ...] = field(default_factory=tuple)
    """板上器件。"""

    flipped_y: bool = False
    """是否翻转了 y 轴才能把器件装进板框。

    真实工程里通常是 True —— 板框画在正 y 区间，器件坐标却是负的。
    记下来是为了出问题时能解释「为什么坐标对不上原始文件」。
    """

    source: str = ""
    """来源文件名，方便报错时说清是哪块板。"""

    @property
    def unknown_heights(self) -> Tuple[Component, ...]:
        """高度读不到的器件。调用方必须自己决定怎么处理这一批。"""
        return tuple(c for c in self.components if c.height_mm is None)

    @property
    def max_height_mm(self) -> Optional[float]:
        """所有已知高度里的最大值。一个都没有就返回 None。"""
        known = [c.height_mm for c in self.components if c.height_mm is not None]
        return max(known) if known else None

    def describe(self) -> str:
        """多行摘要，命令行和测试失败信息都能直接用。"""
        lines = [
            f"板框：{self.size_x_mm:.2f} x {self.size_y_mm:.2f} mm"
            + (f"，板厚 {self.thickness_mm:.3f} mm" if self.thickness_mm else "，板厚未知"),
            f"器件：{len(self.components)} 个"
            + (f"，其中 {len(self.unknown_heights)} 个高度未知" if self.unknown_heights else ""),
        ]
        if self.flipped_y:
            lines.append("坐标：器件 y 轴与板框相反，已翻转对齐")
        for c in self.components:
            lines.append("  " + c.describe())
        return "\n".join(lines)


# --------------------------------------------------------------------------
# 底层：把 .epru 切成记录、再切成节
# --------------------------------------------------------------------------


def _load_epru_text(path: Path) -> str:
    """从 .epro2（zip）或直接的 .epru 里读出文本。"""
    if path.suffix.lower() == ".epru":
        return path.read_text(encoding="utf-8-sig", errors="replace")

    if not zipfile.is_zipfile(path):
        raise Epro2Error(f"{path.name} 不是 zip，也不是 .epru；专业版工程应该是 .epro2")

    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".epru")]
        if not names:
            raise Epro2Error(f"{path.name} 里没有 .epru，可能不是嘉立创 EDA 专业版工程")
        if len(names) > 1:
            raise Epro2Error(f"{path.name} 里有 {len(names)} 个 .epru，不知道该读哪个：{names}")
        return zf.read(names[0]).decode("utf-8-sig", errors="replace")


def _split_record(line: str, lineno: int) -> Tuple[dict, object]:
    """一行切成 (头, 载荷)。载荷可能为空（例如 `RULE_SELECTOR`）。"""
    head_text, sep, payload = line.partition("||")
    if not sep:
        raise Epro2Error(f"第 {lineno + 1} 行没有 `||` 分隔符，不是 .epru 记录")
    try:
        head = json.loads(head_text)
    except json.JSONDecodeError as exc:
        raise Epro2Error(f"第 {lineno + 1} 行的头 JSON 解析失败：{exc}") from exc

    body = payload.rstrip("|")
    if not body.strip():
        return head, None
    try:
        return head, json.loads(body)
    except json.JSONDecodeError:
        # 真实文件里有个别记录载荷不是合法 JSON（例如 `PAD_NET` 的空壳）。
        # 这类记录我们不关心，返回 None 而不是整份文件报废。
        return head, None


@dataclass(frozen=True)
class _Section:
    """一个 DOCHEAD 分出来的节。start/end 是记录下标，左闭右开。"""

    doc_type: str
    start: int
    end: int
    head: dict


def _sections(records: Sequence[Tuple[dict, object]]) -> List[_Section]:
    starts = [
        (i, pl)
        for i, (head, pl) in enumerate(records)
        if head.get("type") == "DOCHEAD" and isinstance(pl, dict)
    ]
    out: List[_Section] = []
    for k, (i, pl) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(records)
        out.append(_Section(doc_type=str(pl.get("docType", "")), start=i, end=end, head=pl))
    return out


def _layer_id(head: dict) -> Optional[int]:
    """头里的 `id` 形如 `"[\\"LAYER\\",1]"`，要二次解析才拿得到层号。"""
    raw = head.get("id")
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, list) and len(parsed) == 2 and isinstance(parsed[1], int):
        return parsed[1]
    return None


# --------------------------------------------------------------------------
# 中段：板框、板厚、器件
# --------------------------------------------------------------------------


def _poly_points(path: Sequence[object]) -> List[Tuple[float, float]]:
    """从 POLY 的 `path` 里抽出所有坐标点。

    `path` 是「坐标 + 指令」混排的扁平数组，例如
    `[x, y, "L", x, y, x, y]` 或 `["R", x0, y0, x1, y1, ...]`。
    这里只取数字对，够算包围盒。
    """
    nums = [v for v in path if isinstance(v, (int, float))]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _outline_rect(pcb: _Section, records: Sequence[Tuple[dict, object]]) -> Tuple[float, float, float, float]:
    """取板框矩形，返回原始 mil 坐标的 `(x0, y0, x1, y1)`。"""
    for i in range(pcb.start, pcb.end):
        head, pl = records[i]
        if head.get("type") != "POLY" or not isinstance(pl, dict):
            continue
        if pl.get("polyType") != _OUTLINE_POLY_TYPE:
            continue

        path = pl.get("path") or []
        if not path:
            raise Epro2Error("板框 POLY 的 path 是空的")

        if path[0] == "R":
            nums = [v for v in path[1:] if isinstance(v, (int, float))]
            if len(nums) < 4:
                raise Epro2Error(f"板框矩形参数不足 4 个：{path!r}")
            x0, y0, x1, y1 = nums[0], nums[1], nums[2], nums[3]
            return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

        pts = _poly_points(path)
        if not pts:
            raise Epro2Error("板框 POLY 里找不到任何坐标点")
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    raise Epro2Error("PCB 里找不到板框（polyType 为 BOARD_OUTLINE 的 POLY）")


def _board_thickness_mm(pcb: _Section, records: Sequence[Tuple[dict, object]]) -> Optional[float]:
    """板厚 = 叠层里各层 thickness 之和。单位同样是 mil。"""
    total = 0.0
    seen = False
    for i in range(pcb.start, pcb.end):
        head, pl = records[i]
        if head.get("type") != "LAYER_PHYS" or not isinstance(pl, dict):
            continue
        thickness = pl.get("thickness")
        if isinstance(thickness, (int, float)) and thickness > 0:
            total += thickness
            seen = True
    return total * MIL if seen else None


def _parse_height_value(raw: object) -> Optional[float]:
    """把 `"6.05mm"` / `"7mm"` / `"8.5mm"` 这类值换成毫米浮点数。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None

    match = _MM_RE.match(text)
    if match:
        value = float(match.group(1))
        unit = (match.group(2) or "mm").lower()
        if unit == "mm":
            return value
        if unit == "cm":
            return value * 10.0
        if unit == "mil":
            return value * MIL
        return None

    # 有的写法带 ±：`7mm ±0.5mm`，取第一个数字就够了。
    lead = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*mm", text, re.IGNORECASE)
    return float(lead.group(1)) if lead else None


def _height_from_attributes(attrs: Dict[str, object]) -> Tuple[Optional[float], str]:
    """在 DEVICE 的 attributes 里找高度，返回 (高度, 来源说明)。"""
    for key in _HEIGHT_KEYS:
        if key in attrs:
            value = _parse_height_value(attrs[key])
            if value is not None and value > 0:
                return value, f"device:{key}"
    return None, "unknown"


def _height_from_footprint_text(text: Optional[str]) -> Optional[float]:
    """封装描述里的高度线索，例如 `插件,D4xL7mm` → 7mm。

    这条是**启发式**，只在 DEVICE 属性没有高度时才用，并且来源会被标成
    `footprint-text`，提醒调用方它不如属性可信。
    """
    if not text:
        return None
    for pattern in (_FOOTPRINT_L_RE, _FOOTPRINT_EQ_RE):
        match = pattern.search(text)
        if match:
            return float(match.group(1))
    return None


def _collect_library(
    sections: Sequence[_Section], records: Sequence[Tuple[dict, object]]
) -> Tuple[Dict[str, dict], Dict[str, dict]]:
    """建两张表：封装 uuid → META、器件 uuid → META。"""
    footprints: Dict[str, dict] = {}
    devices: Dict[str, dict] = {}

    for section in sections:
        if section.doc_type not in ("FOOTPRINT", "DEVICE"):
            continue
        uuid = section.head.get("uuid")
        if not isinstance(uuid, str):
            continue

        meta = None
        for i in range(section.start, section.end):
            head, pl = records[i]
            if head.get("type") == "META" and isinstance(pl, dict):
                meta = pl
                break
        if meta is None:
            continue

        (footprints if section.doc_type == "FOOTPRINT" else devices)[uuid] = meta

    return footprints, devices


def _component_attributes(
    pcb: _Section, records: Sequence[Tuple[dict, object]]
) -> Dict[str, Dict[str, object]]:
    """把 PCB 里所有 ATTR 按 parentId 归到各自的器件下面。"""
    out: Dict[str, Dict[str, object]] = {}
    for i in range(pcb.start, pcb.end):
        head, pl = records[i]
        if head.get("type") != "ATTR" or not isinstance(pl, dict):
            continue
        parent = pl.get("parentId")
        key = pl.get("key")
        if not isinstance(parent, str) or not isinstance(key, str):
            continue
        out.setdefault(parent, {})[key] = pl.get("value")
    return out


def _decide_y_flip(
    points: Iterable[Tuple[float, float]],
    rect: Tuple[float, float, float, float],
    tol_mil: float = 1.0,
) -> bool:
    """判断要不要把器件坐标的 y 翻过来。

    规则只有一条：**哪种朝向能把全部器件装进板框，就用哪种**。
    两种都不行说明数据本身对不上，直接报错，不猜。
    """
    pts = list(points)
    if not pts:
        return False

    x0, y0, x1, y1 = rect

    def inside(flip: bool) -> bool:
        for x, y in pts:
            yy = -y if flip else y
            if not (x0 - tol_mil <= x <= x1 + tol_mil):
                return False
            if not (y0 - tol_mil <= yy <= y1 + tol_mil):
                return False
        return True

    if inside(False):
        return False
    if inside(True):
        return True

    miss = sum(1 for x, y in pts if not (x0 - tol_mil <= x <= x1 + tol_mil and y0 - tol_mil <= y <= y1 + tol_mil))
    raise Epro2Error(
        "器件坐标和板框对不上："
        f"板框 x {x0:.1f}~{x1:.1f} mil、y {y0:.1f}~{y1:.1f} mil，"
        f"{miss}/{len(pts)} 个器件在板框外，翻转 y 也装不进去。"
        "请确认导出的是 PCB 而不是原理图，或者这份工程用了别的坐标约定。"
    )


# --------------------------------------------------------------------------
# 对外：读板
# --------------------------------------------------------------------------


def _read_records(path: Path) -> List[Tuple[dict, object]]:
    text = _load_epru_text(path)
    records: List[Tuple[dict, object]] = []
    for lineno, line in enumerate(text.splitlines()):
        if not line.strip():
            continue
        records.append(_split_record(line, lineno))
    if not records:
        raise Epro2Error(f"{path.name} 里一条记录都没有")
    return records


def read_board(path: str | Path) -> Board:
    """读一块板：板框尺寸、板厚、器件清单与高度。

    读不出来的高度不会瞎填，会以 `height_mm=None` 留在结果里，
    由 `to_case_params` 或调用方自己决定怎么办。
    """
    p = Path(path)
    if not p.exists():
        raise Epro2Error(f"找不到文件：{p}")

    records = _read_records(p)
    sections = _sections(records)

    pcbs = [s for s in sections if s.doc_type == "PCB"]
    if not pcbs:
        raise Epro2Error(f"{p.name} 里没有 PCB 文档")
    if len(pcbs) > 1:
        raise Epro2Error(f"{p.name} 里有 {len(pcbs)} 个 PCB 文档，暂不支持多板工程")
    pcb = pcbs[0]

    rect = _outline_rect(pcb, records)
    thickness = _board_thickness_mm(pcb, records)

    footprints, devices = _collect_library(sections, records)
    attrs_by_parent = _component_attributes(pcb, records)

    raw_components: List[Tuple[dict, Dict[str, object]]] = []
    for i in range(pcb.start, pcb.end):
        head, pl = records[i]
        if head.get("type") != "COMPONENT" or not isinstance(pl, dict):
            continue
        attrs = attrs_by_parent.get(str(head.get("id")), {})
        raw_components.append((pl, attrs))

    if not raw_components:
        raise Epro2Error(f"{p.name} 的 PCB 上一个器件都没有")

    # 先定 y 轴朝向：用器件原点就够了，板框矩形是判定依据。
    points = [(float(pl["x"]), float(pl["y"])) for pl, _ in raw_components]
    flipped = _decide_y_flip(points, rect)

    x0, y0, y1 = rect[0], rect[1], rect[3]
    components: List[Component] = []
    for pl, attrs in raw_components:
        designator = str(attrs.get("Designator") or "?")

        footprint_meta = footprints.get(str(attrs.get("Footprint") or ""), {})
        device_meta = devices.get(str(attrs.get("Device") or ""), {})

        footprint_name = footprint_meta.get("title")
        device_attrs = device_meta.get("attributes")
        device_attrs = device_attrs if isinstance(device_attrs, dict) else {}

        height, source = _height_from_attributes(device_attrs)
        if height is None:
            # 属性里没有就退一步看封装描述：立创商城的 `Supplier Footprint`
            # 与 `Description` 里常带 `D4xL7mm` / `L=11.6MM` 这类线索。
            for text in (
                footprint_name,
                device_attrs.get("Supplier Footprint"),
                device_attrs.get("Description"),
            ):
                height = _height_from_footprint_text(_maybe_str(text))
                if height is not None:
                    source = "footprint-text"
                    break

        x_mil = float(pl["x"])
        y_raw = float(pl["y"])
        # 翻转只在「原始朝向装不进板框」时启用；之后统一平移到板框左下角。
        y_mil = (-y_raw if flipped else y_raw) - y0

        components.append(
            Component(
                designator=designator,
                x_mm=(x_mil - x0) * MIL,
                y_mm=y_mil * MIL,
                rotation=float(pl.get("angle") or 0.0),
                footprint=str(footprint_name) if footprint_name else None,
                lcsc_part=_maybe_str(device_attrs.get("Supplier Part")),
                part_name=_maybe_str(device_attrs.get("LCSC Part Name")),
                height_mm=height,
                height_source=source,
            )
        )

    return Board(
        size_x_mm=(rect[2] - rect[0]) * MIL,
        size_y_mm=(rect[3] - rect[1]) * MIL,
        thickness_mm=thickness,
        components=tuple(components),
        flipped_y=flipped,
        source=p.name,
    )


def _maybe_str(value: object) -> Optional[str]:
    return str(value) if value not in (None, "") else None


def to_case_params(
    board: Board,
    *,
    wall: float = 2.0,
    gap: float = 0.4,
    standoff_h: float = 5.0,
    comp_clear: float = 1.5,
    default_height_mm: Optional[float] = None,
    overrides: Optional[Dict[str, float]] = None,
    overhangs: Sequence[Overhang] = (),
) -> CaseParams:
    """把读出来的板变成外壳参数。

    `overrides` 是按位号手填的高度（`{"CN3": 10.0}`），优先级最高；
    `default_height_mm` 是给剩下那些「高度未知」器件的兜底值。
    **两个都不给就报错** —— 少算一个器件的高度，壳子做出来就是压坏元件的
    结局，不该静默用一个看起来合理的数字糊过去。

    `overhangs` 还是手填：哪个连接器探出板框多少，文件里没有直接答案
    （要拿封装包围盒去和板框求差），这一块留给下一步。
    """
    overrides = overrides or {}

    def resolve(component: Component) -> float:
        if component.designator in overrides:
            return float(overrides[component.designator])
        if component.height_mm is not None:
            return component.height_mm
        if default_height_mm is not None:
            return float(default_height_mm)
        raise KeyError(component.designator)

    try:
        heights = [resolve(c) for c in board.components]
    except KeyError as exc:
        missing = [
            c.designator
            for c in board.components
            if c.designator not in overrides
            and c.height_mm is None
            and default_height_mm is None
        ]
        raise Epro2Error(
            f"{board.source} 里有 {len(missing)} 个器件读不到高度：{'、'.join(missing)}。"
            "请在 DEVICE 属性里补上高度，或者用 overrides 按位号手填，"
            "再或者显式传 default_height_mm 兜底。"
        ) from exc

    params = CaseParams(
        pcb_l=board.size_x_mm,
        pcb_w=board.size_y_mm,
        wall=wall,
        gap=gap,
        standoff_h=standoff_h,
        comp_clear=comp_clear,
        heights=heights,
        overhangs=list(overhangs),
        # 板厚直接取叠层实测值（读不到才退回 1.6）；
        # 它只影响预览图上那块板画多厚，不参与壳体尺寸。
        board_thickness=board.thickness_mm or 1.6,
    )
    params.validate()
    return params