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
import math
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
_FOOTPRINT_L_RE = re.compile(r"[x×X]L\s*(\d+(?:\.\d+)?)\s*(mm|cm|mil)?", re.IGNORECASE)
_FOOTPRINT_EQ_RE = re.compile(r"\bL\s*=\s*(\d+(?:\.\d+)?)\s*(mm|cm|mil)?", re.IGNORECASE)
# 明确属于机械安装孔的封装命名特征（不靠位号字母猜测，避免误杀排针 H1）
_MOUNTING_HOLE_FP_RE = re.compile(r"(?:mounting[_\-\s]?hole|^hole[_\-]?m\d)", re.IGNORECASE)

# 贴边接口/开关特征（仅用于识别「未探出但紧贴板边、需要开插接窗口」的候选器件）
_CONNECTOR_FP_RE = re.compile(
    r"(?:CONN|USB|TYPE[_\-]?C|MICRO[_\-]?USB|DC[_\-]?JACK|JACK|SW[_\-]|SWITCH|KEY|BTN|BUTTON|"
    r"HDR|PIN|JST|PH2|XH2|XT30|XT60|SMA|RJ45|HDMI|TF|SD[_\-]?CARD|AUDIO|TRS|HEADER|TERMINAL)",
    re.IGNORECASE,
)
_CONNECTOR_DES_RE = re.compile(r"^(?:CN|J|P|USB|SW|KEY|K|CON|DC|PWR)\d*", re.IGNORECASE)

# 常见标准封装的参考高度（仅作 `inspect` / `init` 注释提示，绝不静默参与几何计算）
_FOOTPRINT_HEIGHT_HINTS: Tuple[Tuple[re.Pattern[str], float, str], ...] = (
    (re.compile(r"^[RC]0402\b|_0402\b", re.IGNORECASE), 0.5, "0402 贴片阻容常规参考"),
    (re.compile(r"^[RC]0603\b|_0603\b", re.IGNORECASE), 0.9, "0603 贴片阻容常规参考"),
    (re.compile(r"^[RC]0805\b|_0805\b", re.IGNORECASE), 1.4, "0805 贴片阻容常规参考"),
    (re.compile(r"^[RC]1206\b|_1206\b", re.IGNORECASE), 1.8, "1206 贴片阻容常规参考"),
    (re.compile(r"SOT[_\-]?23", re.IGNORECASE), 1.2, "SOT-23 贴片常规参考"),
    (re.compile(r"SOT[_\-]?223", re.IGNORECASE), 1.8, "SOT-223 贴片常规参考"),
    (re.compile(r"TSSOP", re.IGNORECASE), 1.2, "TSSOP 封装常规参考"),
    (re.compile(r"SOIC|SOP[_\-]?\d", re.IGNORECASE), 1.8, "SOIC/SOP 封装常规参考"),
    (re.compile(r"QFN|DFN", re.IGNORECASE), 1.0, "QFN/DFN 封装常规参考"),
    (re.compile(r"LQFP|TQFP", re.IGNORECASE), 1.6, "LQFP/TQFP 封装常规参考"),
    (re.compile(r"USB[_\-]?C|TYPE[_\-]?C", re.IGNORECASE), 3.4, "标准 16P/6P USB-C 座常规参考"),
    (re.compile(r"XT30PW", re.IGNORECASE), 5.5, "卧式 XT30PW 电源座常规参考"),
    (re.compile(r"XT60", re.IGNORECASE), 8.5, "XT60 电源座常规参考"),
    (re.compile(r"HDR[_\-]?TH.*2\.54.*F", re.IGNORECASE), 8.5, "2.54mm 直插排母常规参考"),
    (re.compile(r"HDR[_\-]?TH.*2\.54", re.IGNORECASE), 11.5, "2.54mm 直插排针常规参考"),
    (re.compile(r"PH2\.0|PH[_\-]?2", re.IGNORECASE), 6.0, "PH2.0 座子常规参考"),
    (re.compile(r"XH2\.54|XH[_\-]?2", re.IGNORECASE), 7.0, "XH2.54 座子常规参考"),
    (re.compile(r"KCD11|ROCKER", re.IGNORECASE), 13.0, "船型开关常规参考"),
    (re.compile(r"LED[_\-]?TH", re.IGNORECASE), 9.0, "直插 LED 常规参考"),
)


def suggest_footprint_height(footprint: Optional[str]) -> Optional[Tuple[float, str]]:
    """按常见标准封装名给出参考高度提示（仅供人眼复核，绝不静默用于建模）。"""
    if not footprint:
        return None
    for pattern, h_mm, note in _FOOTPRINT_HEIGHT_HINTS:
        if pattern.search(footprint):
            return h_mm, note
    return None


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

    side: str = "top"
    """器件所在板面：`"top"` / `"bottom"` / `"unknown"`，由 `layerId` 查 `LAYER` 表得到。"""

    bbox_mm: Optional[Tuple[float, float, float, float]] = None
    """器件真实封装 2D 外接矩形 `(x0, y0, x1, y1)`（板坐标系，单位 mm）。

    由 `FOOTPRINT` 节中的 `COMPONENT_SHAPE` / 丝印 / `PAD` 局部几何经旋转平移得到；
    合成工程未提供封装几何时为 `None`。
    """

    def describe(self) -> str:
        """给人看的一行描述，报错和日志都用它。"""
        if self.height_mm is None:
            hint = suggest_footprint_height(self.footprint)
            hint_s = f"，参考约 {hint[0]:.1f}mm" if hint else ""
            h = f"高度未知（{self.footprint or self.designator}{hint_s}）"
        else:
            h = f"{self.height_mm:.2f}mm（{self.height_source}）"
        side_tag = " [背面]" if self.side == "bottom" else ""
        return f"{self.designator}{side_tag} @ ({self.x_mm:.2f}, {self.y_mm:.2f})  {h}"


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

    mounting_holes: Tuple[Tuple[float, float, float], ...] = field(default_factory=tuple)
    """板上的机械安装孔 `(x_mm, y_mm, diameter_mm)`，原点在板左下角。"""

    out_of_outline: Tuple[str, ...] = field(default_factory=tuple)
    """原点落在板框之外的器件位号列表（往往是探出板边的连接器）。"""

    corner_radius_mm: float = 0.0
    """板框四角圆角半径（mm），从 `BOARD_OUTLINE` 矩形路径第 6 项读取，0 表示直角板。"""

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
        corner_str = f"，板角 R{self.corner_radius_mm:.1f}" if self.corner_radius_mm > 0.05 else ""
        lines = [
            f"板框：{self.size_x_mm:.2f} x {self.size_y_mm:.2f} mm{corner_str}"
            + (f"，板厚 {self.thickness_mm:.3f} mm" if self.thickness_mm else "，板厚未知"),
            f"器件：{len(self.components)} 个"
            + (f"，其中 {len(self.unknown_heights)} 个高度未知" if self.unknown_heights else ""),
        ]
        if self.mounting_holes:
            holes_str = ", ".join(f"({x:.1f}, {y:.1f} Ø{d:.1f})" for x, y, d in self.mounting_holes)
            lines.append(f"安装孔：{len(self.mounting_holes)} 个 —— {holes_str}")
        if self.flipped_y:
            lines.append("坐标：器件 y 轴与板框相反，已翻转对齐")
        if self.out_of_outline:
            lines.append(f"提示：以下器件原点在板框外（可能是探出连接器）—— {'、'.join(self.out_of_outline)}")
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


def _layer_types(pcb: _Section, records: Sequence[Tuple[dict, object]]) -> Dict[int, str]:
    """构建 `layerId -> layerType`（如 `1 -> 'TOP'`, `2 -> 'BOTTOM'`, `11 -> 'OUTLINE'`）。"""
    out: Dict[int, str] = {}
    for i in range(pcb.start, pcb.end):
        head, pl = records[i]
        if head.get("type") != "LAYER" or not isinstance(pl, dict):
            continue
        lid = _layer_id(head)
        ltype = pl.get("layerType")
        if lid is not None and isinstance(ltype, str):
            out[lid] = ltype.upper()
    return out


# --------------------------------------------------------------------------
# 中段：板框、板厚、器件
# --------------------------------------------------------------------------


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _rect_path_bounds(path: Sequence[object]) -> Tuple[float, float, float, float]:
    """解析 `"R"` 矩形路径：`["R", x, y, width, height, angle?, cornerRadius?]`。

    注意第 3、4 个数是宽和高（不是 x1/y1）；以前把它们当成终点坐标只在原点
    `(0, 0)` 时碰巧相等，板框一旦平移就会算错尺寸。
    """
    nums = [float(v) for v in path[1:] if _is_num(v)]
    if len(nums) < 4:
        raise Epro2Error(f"板框矩形参数不足 4 个：{path!r}")
    x, y, w, h = nums[0], nums[1], nums[2], nums[3]
    angle_deg = nums[4] if len(nums) >= 5 else 0.0

    corners = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    if abs(angle_deg) > 1e-9:
        rad = math.radians(angle_deg)
        c, s = math.cos(rad), math.sin(rad)
        pts = [(x + dx * c - dy * s, y + dx * s + dy * c) for dx, dy in corners]
    else:
        pts = [(x + dx, y + dy) for dx, dy in corners]

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _poly_points(path: Sequence[object]) -> List[Tuple[float, float]]:
    """按指令从 POLY 的 `path` 里抽出坐标顶点。

    `.epru` 的多段线形如 `[x0, y0, "L", x1, y1, x2, y2, "ARC", angle, x3, y3]`。
    按指令步进可以避免把 `ARC` 的扫掠角等非坐标参数错当成 X/Y 坐标。
    """
    pts: List[Tuple[float, float]] = []
    i = 0
    n = len(path)
    cmd = "L"
    while i < n:
        token = path[i]
        if isinstance(token, str):
            cmd = token.upper()
            i += 1
            if cmd == "ARC" and i + 2 < n and _is_num(path[i]) and _is_num(path[i + 1]) and _is_num(path[i + 2]):
                # ARC 指令格式：["ARC", sweep_angle, end_x, end_y]
                pts.append((float(path[i + 1]), float(path[i + 2])))
                i += 3
                cmd = "L"
            elif cmd == "CIRCLE" and i + 2 < n and _is_num(path[i]) and _is_num(path[i + 1]) and _is_num(path[i + 2]):
                cx, cy, r = float(path[i]), float(path[i + 1]), abs(float(path[i + 2]))
                pts.extend([(cx - r, cy - r), (cx + r, cy + r)])
                i += 3
            continue

        if _is_num(token) and i + 1 < n and _is_num(path[i + 1]):
            pts.append((float(token), float(path[i + 1])))
            i += 2
        else:
            i += 1
    return pts


def _outline_rect_and_radius(
    pcb: _Section,
    records: Sequence[Tuple[dict, object]],
    layer_types: Optional[Dict[int, str]] = None,
) -> Tuple[Tuple[float, float, float, float], float]:
    """取板框外接矩形 `(x0, y0, x1, y1)`（mil）及板角圆角半径（mm）。

    优先读取 `polyType == "BOARD_OUTLINE"` 的 `POLY`；若不存在（例如用四条独立线段
    手绘板框），则回退收集 `OUTLINE` 层所有 `LINE` 的端点计算外接矩形。
    """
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
            nums = [float(v) for v in path[1:] if _is_num(v)]
            corner_r = abs(nums[5]) * MIL if len(nums) >= 6 and nums[5] > 0 else 0.0
            return _rect_path_bounds(path), corner_r

        pts = _poly_points(path)
        if not pts:
            raise Epro2Error("板框 POLY 里找不到任何坐标点")
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys)), 0.0

    # 回退：部分工程用多条独立 LINE 在 OUTLINE 层围出板框
    outline_layers = {lid for lid, lt in (layer_types or {}).items() if lt == "OUTLINE"}
    if outline_layers:
        xs: List[float] = []
        ys: List[float] = []
        for i in range(pcb.start, pcb.end):
            head, pl = records[i]
            if head.get("type") != "LINE" or not isinstance(pl, dict):
                continue
            if pl.get("layerId") not in outline_layers:
                continue
            for xk, yk in (("startX", "startY"), ("endX", "endY"), ("x1", "y1"), ("x2", "y2")):
                xv, yv = pl.get(xk), pl.get(yk)
                if _is_num(xv) and _is_num(yv):
                    xs.append(float(xv))
                    ys.append(float(yv))
        if xs and ys and (max(xs) > min(xs) and max(ys) > min(ys)):
            return (min(xs), min(ys), max(xs), max(ys)), 0.0

    raise Epro2Error("PCB 里找不到板框（polyType 为 BOARD_OUTLINE 的 POLY 或 OUTLINE 层线段）")


def _outline_rect(
    pcb: _Section,
    records: Sequence[Tuple[dict, object]],
    layer_types: Optional[Dict[int, str]] = None,
) -> Tuple[float, float, float, float]:
    return _outline_rect_and_radius(pcb, records, layer_types)[0]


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


def _convert_unit(value: float, unit: Optional[str]) -> Optional[float]:
    u = (unit or "mm").lower()
    if u == "mm":
        return value
    if u == "cm":
        return value * 10.0
    if u == "mil":
        return value * MIL
    return None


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
            val = _convert_unit(float(match.group(1)), match.group(2))
            if val is not None and val > 0:
                return val
    return None


def _footprint_local_bounds(
    section: _Section, records: Sequence[Tuple[dict, object]]
) -> Optional[Tuple[float, float, float, float]]:
    """从 FOOTPRINT 节提取器件局部 2D 外接矩形 `(min_x, min_y, max_x, max_y)`（mil）。

    优先级：
      1. `COMPONENT_SHAPE` / `3D_SHELL_OUTLINE` 层的 `POLY` + 全部 `PAD`；
      2. 若无外形层，退回到 `TOP_SILK` / `BOT_SILK` 层的 `POLY` + 全部 `PAD`；
      3. 若无丝印层，仅使用全部 `PAD`。
    """
    fp_layers = _layer_types(section, records)
    shape_pts: List[Tuple[float, float]] = []
    silk_pts: List[Tuple[float, float]] = []
    pad_pts: List[Tuple[float, float]] = []

    for i in range(section.start, section.end):
        head, pl = records[i]
        if not isinstance(pl, dict):
            continue
        rec_type = head.get("type")
        if rec_type == "PAD":
            cx = pl.get("centerX", pl.get("x"))
            cy = pl.get("centerY", pl.get("y"))
            if not (_is_num(cx) and _is_num(cy)):
                continue
            dp = pl.get("defaultPad")
            w = float(dp.get("width", 0.0)) if isinstance(dp, dict) and _is_num(dp.get("width")) else 0.0
            h = float(dp.get("height", 0.0)) if isinstance(dp, dict) and _is_num(dp.get("height")) else 0.0
            r = max(w, h) / 2.0
            fx, fy = float(cx), float(cy)
            pad_pts.append((fx - r, fy - r))
            pad_pts.append((fx + r, fy + r))
        elif rec_type == "POLY":
            path = pl.get("path") or []
            if not path:
                continue
            lid = pl.get("layerId")
            ltype = fp_layers.get(lid, "") if isinstance(lid, int) else ""
            if ltype in ("COMPONENT_SHAPE", "3D_SHELL_OUTLINE"):
                target = shape_pts
            elif ltype in ("TOP_SILK", "BOT_SILK") or lid in (3, 4, 48, 53):
                target = shape_pts if lid in (48, 53) else silk_pts
            else:
                continue
            if path[0] == "R":
                rx0, ry0, rx1, ry1 = _rect_path_bounds(path)
                target.extend([(rx0, ry0), (rx1, ry1)])
            else:
                target.extend(_poly_points(path))

    pts = (shape_pts + pad_pts) if shape_pts else ((silk_pts + pad_pts) if silk_pts else pad_pts)
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if max(xs) - min(xs) < 1e-6 and max(ys) - min(ys) < 1e-6:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _transform_footprint_bbox_mm(
    local_bounds: Tuple[float, float, float, float],
    x_mil: float,
    y_raw: float,
    angle_deg: float,
    x0: float,
    y0: float,
    flipped: bool,
) -> Tuple[float, float, float, float]:
    """把封装局部包围盒（mil）按器件放置位置与旋转角换算为板坐标系（mm）。"""
    lx0, ly0, lx1, ly1 = local_bounds
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    xs_mm: List[float] = []
    ys_mm: List[float] = []
    for lx, ly in ((lx0, ly0), (lx1, ly0), (lx1, ly1), (lx0, ly1)):
        px = x_mil + lx * c - ly * s
        py = y_raw + lx * s + ly * c
        xs_mm.append((px - x0) * MIL)
        ys_mm.append(((-py if flipped else py) - y0) * MIL)
    return (min(xs_mm), min(ys_mm), max(xs_mm), max(ys_mm))


def _collect_library(
    sections: Sequence[_Section], records: Sequence[Tuple[dict, object]]
) -> Tuple[Dict[str, dict], Dict[str, dict], Dict[str, Tuple[float, float, float, float]]]:
    """建三张表：封装 uuid → META、器件 uuid → META、封装 uuid → 局部 2D 包围盒（mil）。"""
    footprints: Dict[str, dict] = {}
    devices: Dict[str, dict] = {}
    fp_bounds: Dict[str, Tuple[float, float, float, float]] = {}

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

        if section.doc_type == "FOOTPRINT":
            footprints[uuid] = meta
            bounds = _footprint_local_bounds(section, records)
            if bounds is not None:
                fp_bounds[uuid] = bounds
        else:
            devices[uuid] = meta

    return footprints, devices, fp_bounds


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
    min_ratio: float = 0.8,
) -> bool:
    """判断要不要把器件坐标的 y 翻过来。

    规则：
      1. 若某种朝向能让 100% 器件落在板框内，直接选用；
      2. 真实板子上偶有探出板边的连接器原点落在板框外：若一种朝向落框内比例
         >= 80% 且严格高于另一朝向，则采用该朝向，由调用方把框外器件记录到提示里；
      3. 两种朝向都不达标说明板框与坐标本身对不上，直接报错，不猜。
    """
    pts = list(points)
    if not pts:
        return False

    x0, y0, x1, y1 = rect

    def count_inside(flip: bool) -> int:
        ok = 0
        for x, y in pts:
            yy = -y if flip else y
            if (x0 - tol_mil <= x <= x1 + tol_mil) and (y0 - tol_mil <= yy <= y1 + tol_mil):
                ok += 1
        return ok

    n = len(pts)
    in_raw = count_inside(False)
    in_flip = count_inside(True)

    if in_raw == n:
        return False
    if in_flip == n:
        return True

    ratio_raw = in_raw / n
    ratio_flip = in_flip / n
    if ratio_raw >= min_ratio and in_raw > in_flip:
        return False
    if ratio_flip >= min_ratio and in_flip > in_raw:
        return True

    miss = n - max(in_raw, in_flip)
    raise Epro2Error(
        "器件坐标和板框对不上："
        f"板框 x {x0:.1f}~{x1:.1f} mil、y {y0:.1f}~{y1:.1f} mil，"
        f"{miss}/{n} 个器件在板框外，翻转 y 也装不进去。"
        "请确认导出的是 PCB 而不是原理图，或者这份工程用了别的坐标约定。"
    )


def _extract_holes(
    pcb: _Section,
    records: Sequence[Tuple[dict, object]],
    x0: float,
    y0: float,
    flipped: bool,
    size_x_mm: float,
    size_y_mm: float,
) -> List[Tuple[float, float, float]]:
    """提取板上的机械安装孔（`HOLE` / `MOUNTING_HOLE` 记录）。"""
    holes: List[Tuple[float, float, float]] = []
    for i in range(pcb.start, pcb.end):
        head, pl = records[i]
        if head.get("type") not in ("HOLE", "MOUNTING_HOLE") or not isinstance(pl, dict):
            continue
        raw_x = pl.get("x", pl.get("centerX"))
        raw_y = pl.get("y", pl.get("centerY"))
        dia = pl.get("diameter", pl.get("holeDiameter"))
        if not (_is_num(raw_x) and _is_num(raw_y)):
            continue
        x_mm = (float(raw_x) - x0) * MIL
        y_raw = float(raw_y)
        y_mm = ((-y_raw if flipped else y_raw) - y0) * MIL
        d_mm = float(dia) * MIL if _is_num(dia) and float(dia) > 0 else 3.2
        if 0.0 <= x_mm <= size_x_mm and 0.0 <= y_mm <= size_y_mm:
            holes.append((x_mm, y_mm, d_mm))
    return holes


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

    layer_types = _layer_types(pcb, records)
    rect, corner_radius_mm = _outline_rect_and_radius(pcb, records, layer_types)
    thickness = _board_thickness_mm(pcb, records)

    footprints, devices, fp_bounds = _collect_library(sections, records)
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

    # 先定 y 轴朝向：用器件原点和板框矩形判定（允许少量探出连接器在框外）。
    points = [(float(pl["x"]), float(pl["y"])) for pl, _ in raw_components]
    flipped = _decide_y_flip(points, rect)

    x0, y0, x1, y1 = rect
    size_x_mm = (x1 - x0) * MIL
    size_y_mm = (y1 - y0) * MIL

    mounting_holes = _extract_holes(pcb, records, x0, y0, flipped, size_x_mm, size_y_mm)
    components: List[Component] = []
    out_of_outline: List[str] = []

    for pl, attrs in raw_components:
        designator = str(attrs.get("Designator") or "?")

        fp_uuid = str(attrs.get("Footprint") or "")
        footprint_meta = footprints.get(fp_uuid, {})
        device_meta = devices.get(str(attrs.get("Device") or ""), {})

        footprint_name = footprint_meta.get("title")
        device_attrs = device_meta.get("attributes")
        device_attrs = device_attrs if isinstance(device_attrs, dict) else {}

        x_mil = float(pl["x"])
        y_raw = float(pl["y"])
        # 翻转只在「原始朝向装不进板框」时启用；之后统一平移到板框左下角。
        y_mil = (-y_raw if flipped else y_raw) - y0
        x_mm = (x_mil - x0) * MIL
        y_mm = y_mil * MIL

        # 明确属于机械安装孔封装的器件：记录到安装孔列表，不作为需要填高度的电子元件。
        fp_str = str(footprint_name) if footprint_name else None
        if fp_str and _MOUNTING_HOLE_FP_RE.search(fp_str):
            m_dia = re.search(r"M(\d+(?:\.\d+)?)", fp_str, re.IGNORECASE)
            d_mm = float(m_dia.group(1)) if m_dia else 3.2
            if 0.0 <= x_mm <= size_x_mm and 0.0 <= y_mm <= size_y_mm:
                mounting_holes.append((x_mm, y_mm, d_mm))
            continue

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

        lid = pl.get("layerId")
        ltype = layer_types.get(lid, "") if isinstance(lid, int) else ""
        if ltype == "BOTTOM":
            side = "bottom"
        elif ltype == "TOP" or not ltype:
            side = "top"
        else:
            side = "unknown"

        tol_mm = MIL
        if not (-tol_mm <= x_mm <= size_x_mm + tol_mm and -tol_mm <= y_mm <= size_y_mm + tol_mm):
            out_of_outline.append(designator)

        rotation = float(pl.get("angle") or 0.0)
        local_b = fp_bounds.get(fp_uuid)
        bbox_mm = (
            _transform_footprint_bbox_mm(local_b, x_mil, y_raw, rotation, x0, y0, flipped)
            if local_b is not None
            else None
        )

        components.append(
            Component(
                designator=designator,
                x_mm=x_mm,
                y_mm=y_mm,
                rotation=rotation,
                footprint=fp_str,
                lcsc_part=_maybe_str(device_attrs.get("Supplier Part")),
                part_name=_maybe_str(device_attrs.get("LCSC Part Name")),
                height_mm=height,
                height_source=source,
                side=side,
                bbox_mm=bbox_mm,
            )
        )

    return Board(
        size_x_mm=size_x_mm,
        size_y_mm=size_y_mm,
        thickness_mm=thickness,
        components=tuple(components),
        flipped_y=flipped,
        source=p.name,
        mounting_holes=tuple(mounting_holes),
        out_of_outline=tuple(out_of_outline),
        corner_radius_mm=corner_radius_mm,
    )


def _maybe_str(value: object) -> Optional[str]:
    return str(value) if value not in (None, "") else None


@dataclass(frozen=True)
class DetectedOverhang:
    """从 `.epro2` 封装包围盒与板框求差自动识别出的探出/贴边接口候选。"""

    designator: str
    side: str
    depth: float
    width: float
    center: float
    height_mm: Optional[float]
    reason: str
    """`"protruding"`（封装真实探出板框）或 `"flush-connector"`（贴边连接器/开关，建议开插接窗口）。"""

    footprint: Optional[str] = None

    def to_overhang(self, fallback_height: float = 3.4) -> Overhang:
        """转为 `CaseParams` 使用的 `Overhang`；高度未知时采用显式传入的兜底值。"""
        h = self.height_mm if (self.height_mm is not None and self.height_mm > 0) else fallback_height
        return Overhang(
            side=self.side,
            depth=round(max(0.0, self.depth), 3),
            width=round(max(0.5, self.width), 3),
            center=round(self.center, 3),
            height=round(h, 3),
            accessible=True,
        )

    def describe(self) -> str:
        kind = f"探出 {self.depth:.2f}mm" if self.reason == "protruding" else "贴边接口（建议开窗）"
        h_s = f"{self.height_mm:.2f}mm" if self.height_mm is not None else "高度未知"
        return (
            f"{self.designator} [{self.side}] {kind}，"
            f"宽 {self.width:.2f}mm，偏移 {self.center:+.2f}mm，高 {h_s}"
        )


def _looks_like_interface(c: Component) -> bool:
    if c.footprint and _CONNECTOR_FP_RE.search(c.footprint):
        return True
    if _CONNECTOR_DES_RE.match(c.designator):
        return True
    return False


def detect_overhangs(
    board: Board,
    *,
    protrude_tol_mm: float = 0.15,
    flush_tol_mm: float = 0.8,
) -> List[DetectedOverhang]:
    """用器件真实封装 2D 包围盒与板框求差，自动识别探出件和贴边接口。

    规则：
      1. 只要封装包围盒任意一条边超出板框 > `protrude_tol_mm`（默认 0.15mm），
         无论什么器件都判为 `protruding` 探出件（精确算出探出方向、深度、宽度、偏心）；
      2. 若未探出，但器件属于连接器/开关且某条边距板框 <= `flush_tol_mm`（默认 0.8mm），
         判为 `flush-connector` 贴边接口（`depth=0.0`，方便自动开插接窗口）。
    """
    detected: List[DetectedOverhang] = []
    w_board, h_board = board.size_x_mm, board.size_y_mm
    half_x, half_y = w_board / 2.0, h_board / 2.0

    for c in board.components:
        if c.bbox_mm is None:
            continue
        x0, y0, x1, y1 = c.bbox_mm
        bw = max(0.1, x1 - x0)
        bh = max(0.1, y1 - y0)
        cx_rel = (x0 + x1) / 2.0 - half_x
        cy_rel = (y0 + y1) / 2.0 - half_y

        # 裁剪到板边内，避免偏心 + 宽度超出板框导致 CaseParams.validate() 拒收
        def clamp_span(center: float, span: float, half_edge: float) -> Tuple[float, float]:
            lo = max(-half_edge, center - span / 2.0)
            hi = min(half_edge, center + span / 2.0)
            if hi <= lo:
                return 0.0, min(span, half_edge * 2.0)
            return (lo + hi) / 2.0, hi - lo

        protrusions: List[Tuple[str, float, float, float]] = []
        if x1 > w_board + protrude_tol_mm:
            cc, ww = clamp_span(cy_rel, bh, half_y)
            protrusions.append(("+x", x1 - w_board, ww, cc))
        if x0 < -protrude_tol_mm:
            cc, ww = clamp_span(cy_rel, bh, half_y)
            protrusions.append(("-x", -x0, ww, cc))
        if y1 > h_board + protrude_tol_mm:
            cc, ww = clamp_span(cx_rel, bw, half_x)
            protrusions.append(("+y", y1 - h_board, ww, cc))
        if y0 < -protrude_tol_mm:
            cc, ww = clamp_span(cx_rel, bw, half_x)
            protrusions.append(("-y", -y0, ww, cc))

        if protrusions:
            for side, depth, width, center in protrusions:
                detected.append(
                    DetectedOverhang(
                        designator=c.designator,
                        side=side,
                        depth=depth,
                        width=width,
                        center=center,
                        height_mm=c.height_mm,
                        reason="protruding",
                        footprint=c.footprint,
                    )
                )
            continue

        if _looks_like_interface(c):
            edge_gaps = [
                ("+x", w_board - x1, bh, cy_rel, half_y),
                ("-x", x0, bh, cy_rel, half_y),
                ("+y", h_board - y1, bw, cx_rel, half_x),
                ("-y", y0, bw, cx_rel, half_x),
            ]
            best_side, best_gap, raw_w, raw_c, half_edge = min(edge_gaps, key=lambda t: t[1])
            if -protrude_tol_mm <= best_gap <= flush_tol_mm:
                cc, ww = clamp_span(raw_c, raw_w, half_edge)
                detected.append(
                    DetectedOverhang(
                        designator=c.designator,
                        side=best_side,
                        depth=0.0,
                        width=ww,
                        center=cc,
                        height_mm=c.height_mm,
                        reason="flush-connector",
                        footprint=c.footprint,
                    )
                )

    return detected


def to_case_params(
    board: Board,
    *,
    wall: float = 2.0,
    gap: float = 0.4,
    standoff_h: float = 5.0,
    standoff_r: float = 2.5,
    standoff_hole_r: float = 0.0,
    standoff_inset: float = 3.0,
    comp_clear: float = 1.5,
    fillet_r: float = 3.0,
    bottom_chamfer: float = 0.0,
    vent_slots: int = 0,
    lid_thickness: float = 2.0,
    lid_lip_h: float = 1.2,
    lid_lip_wall: float = 1.6,
    lid_clear: float = 0.2,
    default_height_mm: Optional[float] = None,
    overrides: Optional[Dict[str, float]] = None,
    overhangs: Sequence[Overhang] = (),
    use_mounting_holes: bool = False,
    auto_overhangs: bool = False,
) -> CaseParams:
    """把读出来的板变成外壳参数。

    `overrides` 是按位号手填的高度（`{"CN3": 10.0}`），优先级最高；
    `default_height_mm` 是给剩下那些「高度未知」器件的兜底值。
    **两个都不给就报错** —— 少算一个器件的高度，壳子做出来就是压坏元件的
    结局，不该静默用一个看起来合理的数字糊过去。

    如果板上存在背面器件（`side == "bottom"`），会额外检查其高度是否超出
    `standoff_h`，防止背面元件顶到壳底。
    """
    overrides = overrides or {}

    if default_height_mm is not None and default_height_mm < 0:
        raise Epro2Error(f"兜底高度 default_height_mm={default_height_mm} 不能为负数")

    known_designators = {c.designator for c in board.components}
    unknown_override_keys = [k for k in overrides if k not in known_designators]
    if unknown_override_keys:
        raise Epro2Error(
            f"overrides 里有板上不存在的位号：{'、'.join(unknown_override_keys)}"
            "（请检查是否拼写错误）"
        )
    for k, v in overrides.items():
        if float(v) < 0:
            raise Epro2Error(f"位号 {k} 指定的高度 {v}mm 不能为负数")

    def resolve(component: Component) -> float:
        if component.designator in overrides:
            return float(overrides[component.designator])
        if component.height_mm is not None:
            return component.height_mm
        if default_height_mm is not None:
            return float(default_height_mm)
        raise KeyError(component.designator)

    top_heights: List[float] = []
    bottom_conflicts: List[str] = []
    try:
        for c in board.components:
            h = resolve(c)
            if c.side == "bottom":
                if h > standoff_h - 1e-9:
                    bottom_conflicts.append(f"{c.designator}({h:.2f}mm)")
            else:
                top_heights.append(h)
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

    if bottom_conflicts:
        raise Epro2Error(
            f"背面器件高度超过支撑柱高度 standoff_h={standoff_h}mm："
            f"{'、'.join(bottom_conflicts)}。请调高 standoff_h。"
        )

    standoff_positions: Optional[List[Tuple[float, float]]] = None
    if use_mounting_holes and board.mounting_holes:
        standoff_positions = [
            (hx - board.size_x_mm / 2.0, hy - board.size_y_mm / 2.0)
            for hx, hy, _ in board.mounting_holes
        ]

    final_overhangs: List[Overhang] = list(overhangs)
    if auto_overhangs:
        for d in detect_overhangs(board):
            # 优先使用用户按位号覆盖的高度，其次器件实测高度，再次兜底高度
            h = overrides.get(d.designator, d.height_mm)
            if h is None:
                h = default_height_mm if default_height_mm is not None else 3.4
            if h > 0:
                final_overhangs.append(d.to_overhang(fallback_height=float(h)))

    params = CaseParams(
        pcb_l=board.size_x_mm,
        pcb_w=board.size_y_mm,
        wall=wall,
        gap=gap,
        standoff_h=standoff_h,
        standoff_r=standoff_r,
        standoff_hole_r=standoff_hole_r,
        standoff_inset=standoff_inset,
        standoff_positions=standoff_positions,
        comp_clear=comp_clear,
        fillet_r=fillet_r,
        bottom_chamfer=bottom_chamfer,
        vent_slots=vent_slots,
        lid_thickness=lid_thickness,
        lid_lip_h=lid_lip_h,
        lid_lip_wall=lid_lip_wall,
        lid_clear=lid_clear,
        heights=top_heights,
        overhangs=final_overhangs,
        # 板厚直接取叠层实测值（读不到才退回 1.6），并参与高度与窗口基准面计算。
        board_thickness=board.thickness_mm or 1.6,
    )
    params.validate()
    return params


@dataclass(frozen=True)
class StandoffWarning:
    """支撑柱与板上器件距离过近的碰撞预警。

    坐标统一采用板坐标系（板左下角为原点、单位 mm），方便直接在嘉立创 EDA 里核对。
    """

    standoff_index: int
    """第几根支撑柱（从 1 开始计数）。"""

    standoff_x_mm: float
    """支撑柱中心在板坐标系下的 x（mm）。"""

    standoff_y_mm: float
    """支撑柱中心在板坐标系下的 y（mm）。"""

    designator: str
    """疑似发生碰撞的器件位号。"""

    side: str
    """器件所在板面：`"top"` / `"bottom"` / `"unknown"`。"""

    distance_mm: float
    """支撑柱中心到器件原点的平面距离（mm）。"""

    threshold_mm: float
    """触发本次预警的距离阈值（`standoff_r + clearance_mm`，单位 mm）。"""

    severity: str
    """严重等级：`"critical"`（柱身直接覆盖器件原点）或 `"warning"`（距柱边不足安全余量）。"""

    def describe(self) -> str:
        tag = "高危" if self.severity == "critical" else "注意"
        face = "背面" if self.side == "bottom" else "正面"
        reason = "柱身直接落在器件原点下方" if self.severity == "critical" else "距柱边不足安全余量"
        return (
            f"[{tag}] 支撑柱 #{self.standoff_index} ({self.standoff_x_mm:.1f}, {self.standoff_y_mm:.1f})"
            f" 距{face}器件 {self.designator} 仅 {self.distance_mm:.2f}mm"
            f"（阈值 {self.threshold_mm:.2f}mm，{reason}）"
        )


def check_standoff_collisions(
    board: Board,
    params: CaseParams,
    clearance_mm: float = 1.5,
) -> List[StandoffWarning]:
    """检查支撑柱位置是否离板上器件过近（防止柱顶顶在焊脚、背面贴片或角落元件上）。

    判定逻辑：
      - `distance <= standoff_r`：记为 `critical`（柱顶直接覆盖器件原点）；
      - `standoff_r < distance <= standoff_r + clearance_mm`：记为 `warning`
        （器件本体通常有一定封装尺寸，离柱边不到 1.5mm 极易顶到焊盘或本体）。
    """
    if clearance_mm < 0:
        raise ValueError(f"安全余量 clearance_mm={clearance_mm} 不能为负数")

    threshold = params.standoff_r + clearance_mm
    half_x = board.size_x_mm / 2.0
    half_y = board.size_y_mm / 2.0

    warnings: List[StandoffWarning] = []
    for idx, (sx_center, sy_center) in enumerate(params.resolved_standoff_positions, start=1):
        sx = sx_center + half_x
        sy = sy_center + half_y
        for comp in board.components:
            if comp.bbox_mm is not None:
                # 精确计算支撑柱圆心到器件真实 2D 封装矩形的最小欧氏距离
                bx0, by0, bx1, by1 = comp.bbox_mm
                dx = max(bx0 - sx, 0.0, sx - bx1)
                dy = max(by0 - sy, 0.0, sy - by1)
                dist = math.hypot(dx, dy)
            else:
                dist = math.hypot(comp.x_mm - sx, comp.y_mm - sy)
            if dist <= threshold + 1e-9:
                severity = "critical" if dist <= params.standoff_r + 1e-9 else "warning"
                warnings.append(
                    StandoffWarning(
                        standoff_index=idx,
                        standoff_x_mm=sx,
                        standoff_y_mm=sy,
                        designator=comp.designator,
                        side=comp.side,
                        distance_mm=dist,
                        threshold_mm=threshold,
                        severity=severity,
                    )
                )

    warnings.sort(
        key=lambda w: (0 if w.severity == "critical" else 1, w.distance_mm, w.standoff_index, w.designator)
    )
    return warnings


def format_standoff_warnings(
    warnings: Sequence[StandoffWarning],
    *,
    has_mounting_holes: bool = False,
) -> str:
    """把支撑柱碰撞预警列表排版成可读提示并给出可操作建议。"""
    if not warnings:
        return ""
    critical_n = sum(1 for w in warnings if w.severity == "critical")
    lines = [
        f"支撑柱碰撞预警：发现 {len(warnings)} 处风险"
        + (f"（其中高危 {critical_n} 处）" if critical_n else "")
    ]
    for w in warnings:
        lines.append("  " + w.describe())
    if has_mounting_holes:
        lines.append("  建议：检测到板上有安装孔，可加 --use-mounting-holes 让支撑柱自动对位，或调整 standoff_inset / standoff_r。")
    else:
        lines.append("  建议：调小 standoff_inset / standoff_r，或在代码中用 standoff_positions 指定避开器件的柱位。")
    return "\n".join(lines)