# CaseFit — PCB 到外壳的参数化协同生成器

[![CI](https://github.com/Surr3nder1900/casefit/actions/workflows/ci.yml/badge.svg)](https://github.com/Surr3nder1900/casefit/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

> 读一块 PCB 的尺寸与器件高度，自动生成带正确避让与公差的参数化外壳，改一个数字就能整体重生成。

**参赛赛道**：工具生态赛道
**赛事**：AI 驱动硬件开发工具生态热身赛（嘉立创 EDA 主办）
**版本与状态**：v0.3（底壳+带止口上盖三方联检、封装包围盒自动探出/贴边识别、自动闭环求解器、零依赖 MCP Server、离线交互式 3D HTML 报告与跨平台 CI 全线就绪 ✅）

---

## 效果一眼看懂

| 撞墙拦截（案例 D：61.20 mm³ FAIL） | 自动开槽闭环（0.000000 mm³ PASS） | 工业级成品合盖剖视（倒角 + 散热槽 + 齐平开窗 + 上盖止口） |
| :---: | :---: | :---: |
| ![案例 D 撞墙干涉](docs/images/case_d_collision.png) | ![案例 D 自动开让位槽](docs/images/case_d_autofix.png) | ![案例 E 合盖成品剖视](docs/images/case_e_lid_cutaway.png) |

---

## 这是什么

做硬件最烦的一件事：板子画完了，外壳还得从头画一遍。改一次板的尺寸，外壳跟着重来一次。

CaseFit 想做的就是把这个来回砍掉：**板子的参数或嘉立创 `.epro2` 工程输入，直接输出经过 OpenCASCADE 实体求交 0 干涉验收的工业级底壳 + 上盖**——支持自动读取板框/圆角/叠层板厚/安装孔/封装 2D 包围盒、自动识别探出与贴边连接器、自动求解干涉修复方案，并同时提供 **CLI、TOML/JSON、离线交互式 3D HTML 报告与零依赖原生 MCP Server（`casefit-mcp`）**。

```
.epro2 工程 / 参数 → 封装包围盒自动识接口 + 支撑柱碰撞预警 → 外壳+上盖三方联检（可自动求解） → STEP / STL / 打印姿态上盖 / 交互式 3D HTML 报告
```

---

## 快速开始

### 0. 环境要求

- Python **3.11 或更高**（本机已验证 3.12.10）
- CadQuery 2.5+（`pip install` 会自动带上 OpenCASCADE）

### 1. 安装依赖（推荐标准可编辑安装）

在仓库根目录下执行：

```powershell
# 推荐：安装为可调用包，同时获得 `casefit` 命令与 pytest 测试依赖
python -m pip install -e ".[dev]"
```

也可以沿用传统 requirements 文件：

```powershell
python -m pip install -r requirements.txt      # 仅运行依赖
python -m pip install -r requirements-dev.txt  # 运行 + pytest 测试依赖
```

> 首次安装约 1.5GB，会下载 `cadquery-ocp`（OpenCASCADE 绑定）。慢是正常的。
> 只装 `requirements.txt` 的话环境里**没有 pytest**，跑测试会报 `No module named pytest`——这不是 bug，是两个文件的分工。

### 2. 跑最小 Demo（或直接试用仓库内置样例板）

```powershell
python demo_basic.py
```

预期输出（v0.2 起 `body_h` 已计入 `board_thickness = 1.6mm`，确保顶面器件不吃掉安全间隙）：

```
========================================================
CaseFit 最小 Demo
========================================================
板子尺寸   : 60.0 × 40.0 mm
外壳外径   : 64.80 × 44.80 mm
外壳总高   : 22.10 mm
最高器件   : 12.0 mm
--------------------------------------------------------
尺寸检查：通过
  x: 实际 64.800 / 期望 64.800
  y: 实际 44.800 / 期望 44.800
  z: 实际 22.100 / 期望 22.100
干涉检查：通过（交集体积 0.000000 mm³）
实体体积：14518.3 mm³
总判定：PASS
--------------------------------------------------------
STEP  → ...\out\case.step  (60.0 KB)
STL   → ...\out\case.stl  (63.2 KB)
--------------------------------------------------------
搞定。把 out/case.step 拖进 SolidWorks 看看长什么样。
```

也可以直接拿仓库自带的脱敏样例工程跑统一 CLI：

```powershell
python -m casefit inspect examples/sample_board.epro2
python -m casefit init examples/sample_board.epro2 -o casefit.toml
python -m casefit build examples/sample_board.epro2 --preset fdm-pla --default-height 2.0 --use-mounting-holes --standoff-hole-r 1.35 --auto-overhangs --apertures --vent-slots 4 --with-lid --html-report --no-render
```

（执行过 `pip install -e .` 后可直接把 `python -m casefit` 简写为 `casefit`，并获得零依赖 AI Agent 服务端命令 `casefit-mcp`。）

### 3. 跑测试

```powershell
python -m pytest -v
```

预期内置测试 `111 passed`（1 项外部真实工程回归默认 skipped；设置 `CASEFIT_REAL_EPRO2` 环境变量后一并执行）。测试需要 `pytest`。

### 4. 从零复现（干净环境）

上面三步是在「已经装过东西的机器」上跑的，说服力有限。下面这套是**干净的**：新 clone、新 venv、只装 requirements 文件里写的东西，不碰任何已有环境。

```powershell
# 1) 新 clone（不带构建产物，不带我本机的缓存）
git clone https://github.com/Surr3nder1900/casefit.git casefit-clean
cd casefit-clean

# 2) 全新 venv
py -3.12 -m venv ..\venv-clean
..\venv-clean\Scripts\python.exe -m pip install -r requirements-dev.txt

# 3) 跑
..\venv-clean\Scripts\python.exe demo_basic.py
..\venv-clean\Scripts\python.exe -m pytest -q
```

本机实测记录（commit `e24994a`，2026-12-04）：

```
=== pip 里装的版本 ===
python 3.12.10
cadquery 2.8.0
pytest 9.2.0

=== python demo_basic.py ===
板子尺寸   : 60.0 × 40.0 mm
外壳外径   : 64.80 × 44.80 mm
外壳总高   : 20.50 mm
干涉检查：通过（交集体积 0.000000 mm³）
实体体积：13854.8 mm³
总判定：PASS
STEP  → out\case.step  (60.0 KB)
STL   → out\case.stl   (63.2 KB)
=== exit: 0 ===

=== python -m pytest -q ===
40 passed in 3.88s
```

**这套流程第一次跑是失败的，而且抓到一个真 bug**：`demo_basic.py` 里定义了 `setup_console()` 却从来没调用，所以干净环境下第一个 `print` 撞上 `mm³` 的 `³`，直接 `UnicodeEncodeError: 'gbk' codec can't encode character '\xb3'` 崩掉。我本机上之所以一直没发现，是因为那个终端早被手动切成了 UTF-8——**这就是「干净环境」唯一的价值：它不继承你偷偷做的修复**。

同一轮还发现：只装 `requirements.txt` 的环境里没有 pytest，第 3 步会报 `No module named pytest`。现在拆成 `requirements.txt`（运行）和 `requirements-dev.txt`（含 pytest）两个文件，README 两处都写清楚了。

**复测（commit `fb8f4d0`，2026-12-04）**：这次不是从本机目录 clone，而是先核对远程 HEAD，再从 GitHub 公开地址重新 clone、用另一个全新 venv 重跑：

```
远程 HEAD (API) : fb8f4d0
克隆后 HEAD     : fb8f4d0
git status      : 空
demo_basic.py   : PASS，64.80 × 44.80 × 20.50，交集体积 0.000000 mm³，体积 13854.8 mm³
pytest -q       : 40 passed in 4.19s
```

耗时比上一次的 3.88s 慢 0.3s，属于同一台机器上的正常波动，不是性能退化——这类数字每次跑都会变，只有 `40 passed` 这个计数是稳定的。

**再复测（commit `bbd4668`，2026-12-04）**：仓库补齐「读工程文件 / 一步出壳 / 真实工程接入」三条之后，又从 GitHub 公开地址重新 clone 了一次，用同一个干净 venv 重跑：

```
远程 HEAD (API)  : bbd46685
克隆后 HEAD      : bbd4668
git status       : 空
受控文件         : 17 个
demo_basic.py    : PASS，64.80 × 44.80 × 20.50，交集体积 0.000000 mm³，体积 13854.8 mm³
STEP / STL       : 60.0 KB / 63.2 KB
pytest -q        : 59 passed in 4.27s
```

这一轮的测试数是 59 而不是 40，因为中间多了工程文件解析的 19 项。`demo_basic.py` 的数字一个没变，说明新增的解析器没有碰标准案例的几何——这是故意的：新功能只许加东西，不许改旧的结论。

前面两轮（干净 venv 首测、`fb8f4d0` 复测）的日志是**当时那一版**的原样记录，数字我没有回头去改。把旧日志里的 40 改成 59，那才是真的不可复现。

---

## 从真实工程生成

前面几个案例都是手写参数的。真拿一块板来，板框和器件高度直接从嘉立创 EDA 的工程文件里读：

```powershell
python demo_from_eda.py "D:\path\to\主控板.epro2" --default-height 2.0 --out-dir out/real
```

`--default-height` 是给**高度未知**的器件用的兜底值；也可以按位号单独给：

```powershell
python demo_from_eda.py 主控板.epro2 --height CN3=10.0 --height H1=2.5 --height U3=5.0
```

本机拿一块真实的 51 主控板跑出来的（2026-12-04）：

```
板框：60.00 x 60.00 mm，板厚 1.600 mm
器件：12 个，其中 6 个高度未知
坐标：器件 y 轴与板框相反，已翻转对齐
  C2 @ (6.60, 47.88)  7.00mm（device:Height - Seated (Max)）
  CN1 @ (47.75, 11.94)  5.90mm（device:Z-Height of the Board）
  U1 @ (38.85, 30.05)  8.50mm（device:Insulation Height）
  ……（其余略）
注意：6 个器件高度未知 —— C1、C3、CN3、H1、U3、U4
外壳参数：板 60.00 x 60.00 mm，壁厚 2.0mm，间隙 0.4mm，最高器件 8.50mm → 壳体总高 17.00mm
尺寸检查：通过（x/y/z 实际 64.800 / 64.800 / 17.000）
干涉检查：通过（交集体积 0.000000 mm³）
实体体积：16195.4 mm³
总判定：PASS
导出 STEP：out\real\主控板.step（62.2 KB）
导出 STL：out\real\主控板.stl（63.2 KB）
```

**高度是稀疏数据，这一点必须说清楚**：`.epro2` 里只有一部分器件写了高度（那块板的 12 个器件里有 6 个没写；另一块开关板 9 个全没写），而且字段名有四五种写法（`Z-Height of the Board`、`Height - Seated (Max)`、`Insulation Height`……）。所以解析器**不猜**：读不到就标 unknown，`to_case_params` 要求你显式给 `--height` 或 `--default-height`，两个都不给直接报错并列出缺哪些位号。少算一个器件的高度，壳子做出来就是压坏元件的结局，这种地方用一个「看起来合理」的数字糊过去最危险。

**探出板框的连接器仍然要手填**：文件里没有「这个器件探出板边多少」的直接字段，得拿封装包围盒和板框求差。这一块在 `to_case_params(overhangs=[...])` 里留着口子，自动化留到下一步。

---

## 目录结构

```
casefit/
├── casefit/                 # 主包
│   ├── __init__.py          # 对外接口（常用 4 入口 + 判据辅助函数）
│   ├── __main__.py          # 支持 `python -m casefit`
│   ├── _console.py          # Windows UTF-8 控制台编码初始化
│   ├── cli.py               # 统一 CLI（inspect / init / build，支持工艺预设、自动求解、HTML 报告）
│   ├── html_report.py       # 离线交互式 3D/2D HTML 工程验收报告（支持 360° 旋转与实时剖切）
│   ├── mcp_server.py        # 零依赖原生 MCP Server（JSON-RPC 2.0 stdio，命令 `casefit-mcp`）
│   ├── solver.py            # 自动闭环干涉求解器（对比开槽 / 放宽间隙 / 止口调整）
│   ├── params.py            # 参数定义 + 打印工艺预设 + 几何边界自检（只放数字，不放几何）
│   ├── casegen.py           # 几何造形核心（底壳、上盖、防大象脚倒角、避柱散热槽、打印翻转）
│   ├── checks.py            # 三方联合验收检查 + 装配导出（不吞内核求交异常）
│   ├── render.py            # VTK 离屏等轴测 / 合盖剖视预览渲染
│   └── eda/                 # 读嘉立创 EDA 工程
│       ├── __init__.py
│       └── epro2.py         # 解析 .epro2/.epru（板框、圆角、封装 2D 包围盒、自动探出、安装孔）
├── examples/
│   └── sample_board.epro2   # 内置脱敏 60×40mm 样例工程（含真实封装几何与 4 个 M3 安装孔）
├── tests/
│   ├── test_casegen.py      # 几何测试（五个标准案例 + 边界保护 + 上盖联检 + 异常保护）
│   ├── test_epro2.py        # 解析测试（合成工程 + 非原点/圆弧/线段板框 + 碰撞预警 + 真实回归）
│   ├── test_cli.py          # CLI / TOML 配置 / JSON 输出 / VTK 渲染端到端测试
│   └── test_advanced.py     # 封装自动探出、工艺预设、自动求解器、MCP 协议与 HTML 报告测试
├── .github/workflows/ci.yml # GitHub Actions 干净环境自动测试（Ubuntu + Windows）
├── docs/
│   ├── images/              # README 实测渲染对比图
│   ├── 使用教程.md          # 从零到出壳的操作单，带预期输出与报错对照
│   └── 设计说明.md          # 架构、关键决策与取舍、失败模式、演进路线
├── pyproject.toml           # 标准 Python 打包配置与 `casefit` 命令行入口
├── LICENSE                  # MIT 开源协议
├── conftest.py              # 让未安装环境下直接跑 pytest 也能找到包
├── demo_basic.py            # 最小可跑 Demo（纯参数）
├── demo_from_eda.py         # 真实工程 Demo（复用 casefit.cli）
├── render_preview.py        # 内置五案例的快捷预览入口
├── requirements.txt         # 运行依赖（cadquery）
├── requirements-dev.txt     # 测试依赖（含 -r requirements.txt，多一个 pytest）
└── out/                     # 生成的模型文件（不进版本库）
```

**为什么这么拆**：`params.py` 只放尺寸，`casegen.py` 只造形，`checks.py` 只判断对不对。改尺寸不用碰几何代码，改几何不会把尺寸搞乱。

想深入了解「为什么这么设计、放弃了什么」——见 [docs/设计说明.md](docs/设计说明.md)。README 回答「怎么用」，设计说明回答「为什么」。

第一次上手、想照着一步步敲的——见 [docs/使用教程.md](docs/使用教程.md)。那份是操作单：每一步都写了敲完应该看到什么，对不上就是卡住了，不用猜。

---

## 目标验收表

这张表的意义不是「我做到了」，而是**每一行都能被别人用一条命令推翻**。

自己这台机器上自证，三步：

```bash
pip install -e ".[dev]"
python demo_basic.py     # 演示款跑通，打印 PASS
python -m pytest -v      # 111 项内置测试全绿（设 CASEFIT_REAL_EPRO2 后含真实工程回归）
```

（只装 `requirements.txt` 也能跑 demo，但没有 pytest。）

状态图例：✅ 已达成（后面必须跟实测数字）· 🟡 部分达成 · ⬜ 未达成（必须写清「拿什么验」）

### A. 已达成（16 项，全部可当场复现）

| # | 验收项 | 通过标准 | 复现方式 | 实测值 |
|---|--------|----------|----------|--------|
| 1 | 外壳包围盒等于设计值 | 三轴偏差 ≤ 0.05mm | `pytest -k dimensions_match_design` | A/B/C 三案例均 0.000mm |
| 2 | 与「板 + 器件」包络体零干涉 | 交集体积 ≤ 1e-6 mm³ | `pytest -k no_interference` | 0.000000 mm³ |
| 3 | 改参数就能改产物，零手改代码 | 同一份代码按参数生成三种外壳 | `pytest -k all_checks_pass` | A/B/C 同一入口，尺寸各不相同 |
| 4 | 案例 D：默认间隙必须被判干涉 | 体积 > 0 且总判定 FAIL | `pytest -k collides_at_default_gap` | 61.20 mm³，FAIL |
| 5 | 案例 D：放宽间隙后必须通过 | 体积 = 0，外壳 70.4mm 长 | `pytest -k clears_after_widening` | 70.4 × 44.8 × 18.5mm |
| 6 | 探出方向不许写反 | `±x` 只撑 X、`±y` 只撑 Y | `pytest -k correct_axis` | 4 个方向全过 |
| 7 | 探出器件更高时必须抬高总高 | `body_h` 含探出件高度 | `pytest -k tall_overhang` | `h_tall` = 18.0mm |
| 8 | 非法参数被拦截而非静默生成 | 壁厚/间隙/支撑柱/探出件 4 类均抛 `ValueError` | `pytest -k rejected` | 4 passed |
| 9 | 导出的 STEP 可被读回且尺寸不变 | 读回包围盒三轴偏差 ≤ 0.01mm | `pytest -k roundtrip` | 偏差 0.000000mm |
| 10 | 同参数生成可复现 | 两次体积逐位相同 | `pytest -k deterministic` | 35629.0 mm³ 两次一致 |
| 11 | 单块板生成 < 30 秒 | 同时留 10s 回归红线防退化 | `pytest -k fast_enough` | 0.03 ~ 0.04s |
| 12 | 案例 D：自动开让位槽后必须通过 | `auto_fix=True` 后交集体积 = 0，外形尺寸不变 | `pytest -k auto_fix` | 61.20 → 0.000000 mm³，切掉 233.24 mm³ 且只切侧壁 |
| 13 | 全量测试通过 | 0 failed | `python -m pytest -q` | 111 passed（含两块真实板回归 113 passed） |
| 14 | 贴边接口必须开得出插接窗口 | 窗口 = 器件 + 0.2mm，四边位置误差 ≤ 0.1mm，外形尺寸不变 | `pytest -k aperture` | 9.2 × 3.6mm，切掉 66.240 mm³，刀具中心偏差 0.000000mm |
| 15 | 干净环境可复现 | 全新 venv + 全新 clone，只装 requirements 文件，demo 与测试全绿 | 见下节「干净环境复现」及 GitHub Actions CI | Ubuntu + Windows 双平台 CI 绿灯；现全量 111 passed |
| 16 | 从 `.epro2` 自动读板框与器件高度 | 板框偏差 ≤ 0.05mm；器件高度与文件里的 DEVICE 属性逐一比对无遗漏；y 轴朝向自动判定 | `pytest -k real_project`（有真实工程时跑） | 60.00 × 60.00mm、板角 R2.0、板厚 1.600mm、12 个器件全部解析出 2D 封装包围盒 |
| 17 | 配套上盖三方联合验收（底壳 + 上盖 + 器件包络） | 上盖包围盒误差 ≤ 0.05mm，与器件包络及底壳交集体积均 ≤ 1e-6 mm³；过深止口必须 FAIL | `pytest -k lid` | A/B/C 三案例全绿；`lid_lip_h=2.5` 必 FAIL，放宽 `comp_clear=3.0` 转 PASS；STEP 读回误差 ≤ 0.01mm |
| 18 | 支撑柱与板上器件碰撞预警（圆-矩形精确距离） | 柱身压器件封装报 `critical`，距柱边不足余量报 `warning`；`--strict-standoffs` 拒绝导出 | `pytest -k standoff_collision` | 主控板实测检出 CN1（3.42mm）、开关板检出 R3（3.84mm）；安装孔对位后清零 |
| 19 | 封装包围盒自动识别探出/贴边接口 + 自动求解器 + 原生 MCP | 封装外框求差精确识别 `side/depth/width/center`；求解器自动修至 0 干涉；MCP 5 工具端到端通过 | `pytest tests/test_advanced.py` | 15 passed（含开关板实测检出贴边 CN2、离线 3D HTML 报告与打印姿态上盖 STL） |

补一条不在测试里、但每次演示都跑的：`python demo_basic.py` 输出外壳 64.80 × 44.80 × 22.10mm（含 1.6mm 板厚）、实体体积 14518.3 mm³、STEP 60.0KB / STL 63.2KB、总判定 PASS。

### B. 未达成（0 项）

原计划里只有一项卡在这里：从 `.eprj3` / `.epro2` 自动读板框与器件高度。2026-12-04 拿到两块真实工程（主控板 60×60mm、开关板 37×37mm）之后接通了，挪进了 A 表第 16 项，这一节因此清空。

清空不等于做完了。还差的、明确不做自欺的三件：

| # | 还没做 | 为什么先不做 |
|---|--------|--------------|
| 1 | 上盖悬臂卡扣 / 顶盖沉头螺钉孔结构 | 现已支持带内嵌定位止口的配套上盖、三方联合 0 干涉验收与零支撑打印翻转 STL，卡扣悬臂梁留待后续结构迭代 |
| 2 | 非矩形异形（L 形 / 圆形）内腔跟随 | 现已自动读取板角圆角半径并支持圆弧/线段板框外接矩形，多边形直接偏移成异形内腔留待后续 |

---

## AI Agent 原生接入（零依赖 MCP Server）

CaseFit 内置纯 Python 标准库实现的 MCP（JSON-RPC 2.0 over stdio）服务端，无需安装额外 SDK，可直接在 Claude Desktop、Cursor、Antigravity 等支持 MCP 的工具中注册：

```json
{
  "mcpServers": {
    "casefit": {
      "command": "casefit-mcp"
    }
  }
}
```

（未全局安装时，也可配置 `"command": "python", "args": ["-m", "casefit.mcp_server"]`。）

提供 5 个工具：`inspect_epro2`、`build_and_check_case`、`auto_solve_case`、`export_case_artifacts`、`generate_config_toml`，支持 AI Agent 自主完成「读 `.epro2` → 发现干涉体积 → 对比开槽/放宽间隙方案并自动求解至 0.000000 mm³ → 导出 STEP/STL/交互式 3D HTML 报告」完整闭环。

---

## 五个标准测试案例

对应赛事「至少 3 个可运行测试案例」的要求。每个案例代表一类真实场景：

| 案例 | 尺寸与特征 | 验证什么 |
|------|-----------|----------|
| **A — 标准小板** | 60 × 40mm，最高器件 12mm | 最基础的闭环，一切从这里开始 |
| **B — 超薄窄板** | 40 × 30mm，壁厚降到 1.5mm，最高器件 8mm | 小尺寸下支撑柱内缩量够不够、壁厚够不够打 |
| **C — 高器件大板** | 100 × 60mm，器件高度列表 `[25, 12, 5]` | 多器件取最大值是否真的撑高了内腔，不会压到 25mm 那个元件 |
| **D — 探出板框的连接器** | 60 × 40mm，USB-C 座探出 `+x` 方向 3.0mm、宽 9mm、高 3.4mm | 只按板框建模会漏判的那类干涉，以及「放宽间隙」或「自动开让位槽」两条修复路线 |
| **E — 贴齐板边的接口** | 60 × 40mm，USB-C 座贴齐 `+x` 板边（探出 0mm）、宽 9mm、高 3.4mm | 零干涉但接口被侧壁封死的那类问题，验证插接窗口的尺寸与对位 |

案例 C 特别重要：它专门验证「高度取 max 而不是求和」这个容易写错的逻辑。

案例 D 跟前三个不一样，**它默认必须先失败**：

- 默认单边间隙 0.4mm 时，连接器越过内壁 2.6mm，而侧壁只有 2.0mm 厚 —— 理论上应该挡住，实测交集体积 **61.2 mm³**（2.0 × 9.0 × 3.4），整体判定 FAIL、拒绝导出。
- 把 `gap` 放宽到 3.2mm（大于探出量 3.0）之后，同一个模型转为 PASS，外壳长度变成 70.4mm。
- 也就是说：**这条检查是真的会拦人，不是摆设。** 如果哪天它突然「通过」了，说明包络体又退回成只认板框的长方体了。

另外还单独测了「探出方向别搞反」：`±x` 只许把包络体在 X 上撑长、`±y` 只许撑 Y。四个方向算出来的干涉体积都是 61.2mm³，光看体积数字发现不了写反，只能量包围盒。

### 案例 D 的自动修复：开让位槽

检查报错是第一步，能自己修好才是闭环。打开 `auto_fix` 之后，凡是真的够到侧壁的探出器件
（判据：`depth > gap`，也就是越过内腔壁面了），都会在对应那面侧壁上开一道**顶部敞开**的槽：

```python
from casefit import build_and_check

_, report = build_and_check(params, auto_fix=True)   # 默认 False，保持「报错→人来改」
print(report["passed"], report["notches"])           # True 1
```

槽的三个范围：

- **壁厚方向**：从内腔壁面往里退 `notch_clear`，一直切到外轮廓之外 1mm —— 两端都切穿，布尔运算才不会留下薄壳。
- **板边方向**：器件宽度两侧各加 `notch_clear`。
- **竖直方向**：从器件底面往下退 `notch_clear`，一直切到壳顶之上。朝上敞口意味着**打印时不需要支撑**，也不用二次加工。

底板和下半截侧壁不动，盒子不会散架。案例 D 实测（`heights=[10.0]`）：交集体积 61.20 → **0.000000 mm³**，
外壳尺寸仍是 64.8 × 44.8 × 20.1mm 一点没变，被切掉的 233.24 mm³ 正好等于
`壁厚 2.0 × (槽宽 9.0 + 2×0.4) × 槽高 11.9`，槽高 = 壳顶 20.1 − 槽底 8.2（板顶面 8.6 往下退 0.4）
—— 证明只切了侧壁，没啃进内腔或底板。

### 案例 E 的插接窗口：不撞墙，但插头得进得来

让位槽治的是「撞了」，插接窗口治的是「插不进」——**这是两件不同的事**，不能混。

最典型的板子：USB-C 座贴齐板边，探出量 0。包络体完全不碰墙，干涉检查一路绿灯，
可侧壁是实心的，成品等于把接口封死。几何上没有任何冲突，功能上却完全不可用。

打开 `apertures` 之后，凡是 `accessible=True`（要对外插接）、又没有撞墙的器件，
都在对应那面侧壁上开一个**封闭矩形窗口**：

```python
from casefit import build_and_check

_, report = build_and_check(params, apertures=True)   # 默认 False
print(report["passed"], report["apertures"])          # True 1
```

窗口的四个范围，和让位槽刻意不同：

- **壁厚方向**：从内腔壁面退一点直切到外轮廓之外 1mm，两面都切穿。
- **板边方向**：按 `center` 对中，宽度 = 器件宽度 + 2×`aperture_clear`。
- **竖直方向**：从板面略退 `aperture_clear`，到器件顶再高 `aperture_clear` —— **上下都留墙**。
  插头是水平插进来的，不用从上让路，留墙更结实也更防尘。
- **不重复开**：已经撞墙的器件交给让位槽（槽本来就整段敞开），不会再叠一个窗口。

案例 E 实测：窗口 **9.2 × 3.6mm**（器件 9.0 × 3.4 + 单边 0.1），外形尺寸 `64.8 × 44.8 × 18.5mm`
开窗前后**一模一样**，切掉 `66.240 mm³` 正好等于 `壁厚 2.0 × 9.2 × 3.6`，
刀具包围盒中心偏差 `0.000000mm`，竖直范围 `6.9 ~ 10.5mm` 与设计值逐位相等。

对位精度不是靠看图，是靠 0.15mm 小探针夹出来的：在理论边界内外各 0.1mm 处各探一次，
里面必须空、外面必须有料 —— 孔边就被夹在 ±0.1mm 之间，这就是验收表里那条标准的实测方式。

---

## 参数说明

全部在 `casefit/params.py`，改这里不用碰任何几何代码。

| 参数 | 默认值 | 含义 | 踩坑提醒 |
|------|--------|------|----------|
| `pcb_l` / `pcb_w` | 60 / 40 | 板子长宽 | 从板框量，不含工艺边 |
| `wall` | 2.0 | 侧壁与底板厚度 | **低于 1.2mm FDM 打印会裂**，且被代码强制拦截 |
| `gap` | 0.4 | 板边到内壁的单边间隙 | 低于 0.2mm 塞不进去，高于 0.8mm 会晃 |
| `standoff_h` | 5.0 | 板子离壳底高度 | 给背面贴片器件让位用 |
| `standoff_r` | 2.5 | 支撑柱半径 | M3 螺钉常规值 |
| `standoff_hole_r` | 0.0 | 支撑柱螺丝底孔半径 | 0 为实心柱；设如 `1.35` 开 M3 自攻孔，柱壁不足 0.6mm 会被拦截 |
| `board_thickness` | 1.6 | 板子本身多厚 | **计入 `body_h` 与器件基准面**；`.epro2` 能读出叠层时自动采用实测值 |
| `standoff_inset` | 3.0 | 支撑柱中心到板边距离 | 未指定 `standoff_positions` 时生效；可开启 `--use-mounting-holes` 自动对位板上安装孔 |
| `comp_clear` | 1.5 | 器件顶到上盖的间隙 | 低于 1.0mm 打印翘曲会压坏元件，被代码拦截 |
| `fillet_r` | 3.0 | 竖直棱圆角 | 0 表示不圆角 |
| `notch_clear` | 0.4 | 自动开让位槽时槽边到器件的单边余量 | 只影响 `auto_fix=True` 的结果，默认路径不受影响 |
| `aperture_clear` | 0.1 | 插接窗口边到器件的单边余量 | 只影响 `apertures=True`；单边 0.1 = 孔径比器件大 0.2mm |
| `lid_thickness` | 2.0 | 配套上盖顶板厚度 | 低于 1.0mm 打印易翘裂，被代码拦截 |
| `lid_lip_h` | 1.2 | 上盖内嵌定位止口高度 | 0 为纯平板盖；默认 1.2 < `comp_clear` 1.5，过大撞到器件会被联合检查拦截 |
| `lid_lip_wall` | 1.6 | 上盖止口环壁厚 | 低于 0.8mm 被拦截 |
| `lid_clear` | 0.2 | 上盖止口与底壳内壁的单边配合间隙 | FDM 常用滑配间隙 |
| `heights` | `[12.0]` | 板上器件高度列表 | **取 max，不是求和** |
| `overhangs` | `[]` | 探出板框的器件列表（`Overhang`） | **连接器探出板边时必须填**，否则干涉检查看不出来（案例 D） |

派生尺寸（自动算，不用填）：`inner_l`、`inner_w`、`outer_l`、`outer_w`、`h_tall`、`body_h`。

---

## 已知限制

诚实列出来，比藏起来强。

1. **目前只做「板 → 壳」单向**。不支持从外壳反推板子约束。
2. **器件高度是稀疏数据**。`.epro2` 里只有一部分器件写了高度（两块真实板分别是 12 个里缺 6 个、9 个里缺口 9 个），字段名还有四五种写法。解析器读不到就标 unknown，`to_case_params` 要求你显式兜底，**不替你猜**。
3. **探出板框的连接器还得手填，而且只按「板正面朝上」建模**。文件里没有「探出多少」这个字段，得拿封装包围盒和板框求差（见 B 节）；也不区分正面/背面，L 形双向探出得拆成两条 `Overhang` 近似，接缝处会略微保守。
4. **只认嘉立创 EDA 专业版的工程格式**（`.epro2` = zip，内含 `.epru` 逐行文本）。老版本 `.eprj3` 是文件夹结构、内容不同，没做兼容；浏览器版根本没有这些文件。
5. **自动修复只会开「顶部敞口槽」**，不会替你判断连接器的朝向、插拔方向或防水需求。槽宽 = 器件宽度 + 2×`notch_clear`，槽底落在器件底面往下 `notch_clear` 处——如果器件本身是底面贴板、需要整面开口的，得手动改几何。另外器件贴着板角时，槽会连带切掉那一角，这是几何的必然结果，不是 bug。
6. **插接窗口只有矩形、只有垂直穿壁**。不做圆孔、不做倒角/沉孔、不做排水斜面；也不判断插头本身要不要更大的让位（Type-C 的插头外壳、防水盖的唇边都得手动加）。窗口落在板角附近时会切到圆角，露出一个斜边，同属几何必然。
7. **`accessible` 要人来判断**。代码不知道这个器件到底插不插东西——把所有 `Overhang` 都当连接器会到处开洞，全设 `False` 又会把接口封死。默认 `True` 是偏保守的选择：宁可多开一个洞，也不要做出一个不能用的壳子。
8. **封装里查不到高度的器件要给兜底值**，兜底值就是估算，会在报告里标出来是哪个位号用了估算。
9. **不输出工程图**。CadQuery 本身不支持出 2D 工程图，需要另外接 FreeCAD TechDraw 或 ezdxf。10 周进度内不打算做。
10. **不覆盖注塑级模具设计**。只考虑 FDM / 3D 打印。
11. **配套上盖目前采用内嵌定位止口配合**，悬臂卡扣与顶盖沉头螺钉孔尚未内置。
12. **没有做结构强度仿真**。壁厚是经验值，不是算出来的。
13. **未设置 `--use-mounting-holes` 时支撑柱默认四角对称**；现已提供支撑柱与器件距离碰撞预警（支持 `--strict-standoffs` 严格拦截）以及基于 `.epro2` 安装孔的自动对位。

---

## 预览图

不用打开 CAD 也能先看长什么样：

```bash
python render_preview.py      # 默认案例 A
python render_preview.py B    # 换案例
python render_preview.py D    # 看连接器撞墙：橙色包络直接扎穿蓝色侧壁
python render_preview.py D --fix   # 同一块板自动开让位槽后长什么样
python render_preview.py A --board       # 把真实板子（1.6mm 薄片）画进内腔
python render_preview.py E --open --board --lid  # 合盖剖视图：底壳 + 板子 + 带止口上盖
```

会输出两张图到 `out/`（带 `--fix` 时文件名加 `_fixed` 后缀，方便左右对比）：

- `case_preview.png`：壳体等轴测视图，能看到内腔、圆角和四根支撑柱。
- `case_cutaway.png`：沿 y=0 的剖视图，露出底板厚度、支撑柱高度、PCB 落位与顶部间隙。

加 `--board` 时，除了壳体还会画一块**真实板厚的板子**（绿色薄片），用来确认
「板子确实落在四根柱子上、四周还有一圈装配间隙」。它跟橙色那块**不是**一个东西：

| 图元 | 是什么 | 尺寸 |
|---|---|---|
| 橙色实心块 | 器件包络体（板 + 器件的最大轮廓），只用来判干涉 | 高度顶到最高器件 |
| 绿色薄片 | 板子本体，`--board` 时出现 | 板厚，默认 1.6mm，可从 `.epro2` 叠层读 |

别把橙色块当成板子——它看起来像一块方砖，那是包络体，不是板。

渲染用 VTK 离屏模式（CadQuery 自带依赖，不用装额外东西），也不需要显卡窗口。

---

## 关于提交记录

赛事明确要求：**从项目启动起的真实连续 Commit/PR 记录，不得临近截止一次性上传。**

所以这个仓库的提交记录本身就是交付物的一部分。开发日志按周记在 commit message 里，不用另一个文档维护。

---

## 赛事信息（截至 2026-12-04）

- **报名与提交**：2026-12-03 至 2027-02-12
- **评审公示**：2027-03-01 至 03-08
- **赛道**：工具生态赛道（EDA 插件 / CLI·SDK·MCP / CI 脚本 / 转换器，不强制接大模型）
- **提交物**：公开 GitHub 仓库 + 中文 README + 目标验收表 + 连续 commit 记录 + ≥3 个可运行测试案例 + 演示视频
- **统一参赛话题**（2026-12-04 两个官方页面逐字核对，两处仍不一致）：
  - 活动主页「作品提交要求 → 统一参赛话题（必填）」给出的、带「复制话题」按钮的版本是：**`#嘉立创EDA AI生态热身赛`**
  - 灵感库文章「参赛速查」仍写着长版：**`#嘉立创EDA CLI API AI硬件开发工具生态热身赛`**（该文更新时间 2026-12-03 10:47）
  - 采用策略：**以活动主页为准**（它是提交入口的规范条款），但本 README 与视频简介**两条都完整保留**——要求是「完整保留以下参赛话题」，多写一条不会更糟，漏写一条可能被判未保留。
- **评审维度**：AI 评审 / 社区影响力 / 大众评审 / 专家评审，具体权重评审前公布，尚未公开。

---

## 技术栈

| 用途 | 选型 | 理由 |
|------|------|------|
| 参数化建模 | CadQuery 2.8 | Python 原生、纯代码、能导出 STEP/STL，OpenCASCADE 内核和 SolidWorks 同源 |
| 几何内核 | OpenCASCADE (`cadquery-ocp`) | 工业级 B-Rep，不是玩具 |
| 测试 | pytest | 断言直白，报告好读 |
| 版本控制 | Git + GitHub | 赛事硬性要求 |

---

## 许可

[MIT License](LICENSE)