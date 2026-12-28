#!/usr/bin/env python3
"""按「每天一个版本号」更新 hdt_python/version.py。

    python tools/bump_version.py           # 今天还没提交过：次版本号 +1 并写入今天日期；已是今天则不变
    python tools/bump_version.py --check   # 只打印当前版本

git pre-commit 钩子（tools/install_git_hooks.py 安装）每次提交前调用，并把 version.py 加入本次提交。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import re
import sys
from pathlib import Path

VERSION_FILE = Path(__file__).resolve().parents[1] / "hdt_python" / "version.py"
# 允许 Windows 换行（git autocrlf 检出后行尾是 \r\n）
_VER_RE = re.compile(r'^VERSION = "V(\d+)\.(\d+)"(?=\r?$)', re.M)
_DATE_RE = re.compile(r'^VERSION_DATE = "(\d{4}-\d{2}-\d{2})"(?=\r?$)', re.M)


def read_version(text: str) -> tuple[int, int, str]:
    mv, md = _VER_RE.search(text), _DATE_RE.search(text)
    if not mv or not md:
        raise ValueError("version.py 格式不对：找不到 VERSION / VERSION_DATE")
    return int(mv.group(1)), int(mv.group(2)), md.group(1)


def bump_text(text: str, today: str) -> tuple[str, bool]:
    """返回 (新文本, 是否改动)。同一天不变；新的一天次版本号 +1。"""
    major, minor, date = read_version(text)
    if date == today:
        return text, False
    minor += 1
    text = _VER_RE.sub(f'VERSION = "V{major}.{minor}"', text, count=1)
    text = _DATE_RE.sub(f'VERSION_DATE = "{today}"', text, count=1)
    return text, True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="只打印当前版本")
    args = ap.parse_args()
    text = VERSION_FILE.read_bytes().decode("utf-8")
    major, minor, date = read_version(text)
    if args.check:
        print(f"V{major}.{minor} ({date})")
        return 0
    new_text, changed = bump_text(text, _dt.date.today().isoformat())
    if changed:
        VERSION_FILE.write_bytes(new_text.encode("utf-8"))  # 原样保留换行风格
        major, minor, date = read_version(new_text)
        print(f"[版本] 新的一天：升级为 V{major}.{minor}")
    else:
        print(f"[版本] 今天已是 V{major}.{minor}，不变")
    return 0


if __name__ == "__main__":
    sys.exit(main())
