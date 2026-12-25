"""DOMate 入口：终端控制浏览器。

    python main.py tab list
    python main.py click "text=登录"
    python main.py help
"""

import os
import sys

# 把项目根目录加入 sys.path，保证从任意目录运行都能导入 lib
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _force_utf8():
    """Windows 控制台默认 GBK，强制 UTF-8 才能正常显示中文/emoji。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


def main(argv=None):
    _force_utf8()
    from lib.cli import main as cli_main
    return cli_main(argv)


if __name__ == "__main__":
    sys.exit(main())
