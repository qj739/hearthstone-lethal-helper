#!/usr/bin/env python3
"""版本号：每天一个版本，标题栏显示「HS 斩杀助手 V0.x」。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from bump_version import bump_text, read_version  # noqa: E402
from hdt_python.version import VERSION, app_caption  # noqa: E402

SAMPLE = 'VERSION = "V0.1"\nVERSION_DATE = "2026-12-28"\n'


def test_version_format_and_caption():
    assert VERSION.startswith("V") and VERSION[1:].replace(".", "").isdigit()
    assert app_caption() == f"HS 斩杀助手 {VERSION}"
    assert app_caption("我的助手") == f"我的助手 {VERSION}"


def test_same_day_keeps_version():
    text, changed = bump_text(SAMPLE, "2026-12-28")
    assert not changed and text == SAMPLE


def test_new_day_bumps_minor_once():
    text, changed = bump_text(SAMPLE, "2026-12-29")
    assert changed and read_version(text) == (0, 2, "2026-12-29")
    text2, changed2 = bump_text(text, "2026-12-29")  # 同一天第二次提交：不再升
    assert not changed2 and read_version(text2) == (0, 2, "2026-12-29")
    text3, _ = bump_text(text2, "2027-01-05")
    assert read_version(text3) == (0, 3, "2027-01-05")


def test_minor_goes_past_nine():
    text, _ = bump_text('VERSION = "V0.9"\nVERSION_DATE = "2027-01-01"\n', "2027-01-02")
    assert read_version(text)[:2] == (0, 10)


def test_crlf_line_endings():
    crlf = SAMPLE.replace("\n", "\r\n")
    text, changed = bump_text(crlf, "2026-12-29")
    assert changed and read_version(text) == (0, 2, "2026-12-29") and "\r\n" in text
