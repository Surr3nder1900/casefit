"""最小可跑 Demo —— 给一块 60×40mm 的板子套一个壳。

运行方式（在项目根目录 D:\\gongcheng\\casefit 下）：

    python demo_basic.py

跑完会在 out/ 目录下得到两个文件：
    out/case.step   —— 可以拖进 SolidWorks / CATIA 看
    out/case.stl    —— 可以拖进切片软件打印

这个脚本本身就三步：定参数 → 造壳并检查 → 导出。
每一步之间都有检查，前面错了不会一路错到导出。
"""

import os
import sys

from casefit import CaseParams, build_and_check, export_case, format_report

# 固定在项目根目录下输出，不管你在哪个目录敲的 python
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "out")


def setup_console() -> None:
    """把 Windows 控制台切到 UTF-8。

    中文 Windows 的控制台默认代码页是 936（GBK），
    直接 print 出 mm³ 这类字符会抛 UnicodeEncodeError 直接崩掉。
    这不是代码逻辑问题，是终端编码问题——所以单独在这里治。

    非 Windows 系统直接跳过，Linux/macOS 默认就是 UTF-8。
    """
    if os.name != "nt":
        return
    try:
        # >nul 是把 chcp 自己的输出吞掉，不然屏幕上会多一行"活动代码页: 65001"
        os.system("chcp 65001 >nul")
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> int:
    setup_console()  # 必须第一个调：后面所有 print 都依赖它

    # ---------- 第 1 步：定参数 ----------
    # 只改这里，不要改下面的逻辑。
    # 试试把 heights=[12.0] 改成 heights=[20.0]，看外壳高度怎么变。
    params = CaseParams(
        pcb_l=60.0,     # 板长
        pcb_w=40.0,     # 板宽
        wall=2.0,       # 壁厚
        gap=0.4,        # 板边到内壁的间隙
        standoff_h=5.0,  # 板子离壳底的高度
        comp_clear=1.5,  # 器件顶部到上盖的间隙
        fillet_r=3.0,   # 竖直棱圆角
        heights=[12.0],  # 板上最高器件
    )

    print("=" * 56)
    print("CaseFit 最小 Demo")
    print("=" * 56)
    print(f"板子尺寸   : {params.pcb_l} × {params.pcb_w} mm")
    print(f"外壳外径   : {params.outer_l:.2f} × {params.outer_w:.2f} mm")
    print(f"外壳总高   : {params.body_h:.2f} mm")
    print(f"最高器件   : {params.h_tall} mm")
    print("-" * 56)

    # ---------- 第 2 步：造壳 + 检查 ----------
    case, report = build_and_check(params)

    print(format_report(report))
    print("-" * 56)

    if not report["passed"]:
        print("检查没通过，不导出。先回去改参数。")
        return 1

    # ---------- 第 3 步：导出 ----------
    paths = export_case(case, OUT_DIR, name="case")
    for kind, path in paths.items():
        size_kb = os.path.getsize(path) / 1024
        print(f"{kind.upper():<5} → {path}  ({size_kb:.1f} KB)")

    print("-" * 56)
    print("搞定。把 out/case.step 拖进 SolidWorks 看看长什么样。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())