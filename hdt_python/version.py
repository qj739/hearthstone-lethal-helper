# version.py — 当前版本号（显示在浮层标题栏 / 控制台标题）
#
# 规则：同一天的提交共用一个版本号；换了一天的第一次提交，次版本号 +1（V0.1 → V0.2 → …）。
# 由 tools/bump_version.py 在 git pre-commit 钩子里自动更新，不要手改日期。

VERSION = "V0.3"
VERSION_DATE = "2026-12-30"


def app_caption(title: str = "HS 斩杀助手") -> str:
    """标题 + 版本号，如「HS 斩杀助手 V0.1」。"""
    title = (title or "").strip()
    return f"{title} {VERSION}".strip()
