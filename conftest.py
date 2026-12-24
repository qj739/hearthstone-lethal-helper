"""pytest 根配置：让测试无需设置 PYTHONPATH 即可导入 hdt_python 与 tests 辅助模块。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

# 需要人工交互的测试：会真的弹出浮层窗口并等待/读键盘，自动运行会一直挂住。
# 仍可手动执行：python tests/test_overlay.py
collect_ignore = ["tests/test_overlay.py"]

import pytest  # noqa: E402


def _is_missing_hearthstone_log(exc: BaseException) -> bool:
    if not isinstance(exc, FileNotFoundError):
        return False
    name = str(getattr(exc, "filename", "") or exc)
    return "Hearthstone" in name and ("Logs" in name or name.endswith(".log"))


@pytest.hookimpl(hookwrapper=True)
def pytest_pyfunc_call(pyfuncitem):
    """回放本机炉石日志的用例：日志不在（CI / 别的电脑）时记为 skip，而不是失败。

    很多用例已自带 `if not LOG.is_file(): return`（会被记成通过，看不出没跑），
    这里只兜住没写保护的那些，并在报告里明确显示为 skipped。
    """
    outcome = yield
    exc = outcome.excinfo[1] if outcome.excinfo else None
    if exc is not None and _is_missing_hearthstone_log(exc):
        outcome.force_exception(pytest.skip.Exception(f"本机无炉石日志: {exc.filename}"))
