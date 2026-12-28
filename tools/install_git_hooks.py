#!/usr/bin/env python3
"""安装 git pre-commit 钩子：每次提交前按「每天一个版本号」更新 hdt_python/version.py 并加入提交。

每台要提交代码的电脑运行一次即可：python tools/install_git_hooks.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".git" / "hooks" / "pre-commit"

SCRIPT = """#!/bin/sh
# 由 tools/install_git_hooks.py 安装：每天一个版本号
cd "$(git rev-parse --show-toplevel)" || exit 1
PY=python
command -v "$PY" >/dev/null 2>&1 || PY=python3
"$PY" tools/bump_version.py || exit 1
git add hdt_python/version.py
"""


def main() -> int:
    if not HOOK.parent.is_dir():
        print("找不到 .git/hooks，请在仓库根目录的 git 克隆里运行")
        return 1
    if HOOK.exists() and "bump_version.py" not in HOOK.read_text(encoding="utf-8", errors="replace"):
        backup = HOOK.with_name("pre-commit.bak")
        backup.write_bytes(HOOK.read_bytes())
        print(f"已有 pre-commit 钩子，已备份到 {backup}")
    HOOK.write_text(SCRIPT, encoding="utf-8", newline="\n")
    try:
        HOOK.chmod(0o755)
    except OSError:
        pass
    print(f"已安装 {HOOK}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
