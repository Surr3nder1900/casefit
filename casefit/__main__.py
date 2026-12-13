"""支持 `python -m casefit ...` 直接调用统一命令行。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
