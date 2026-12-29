#!/usr/bin/env python3
"""通用「随从攻击穿插法术」：主搜索（整段先法后攻 / 先攻后法）漏掉的斩杀，限时深搜补上。"""
import contextlib
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _hand_spell  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


def _checker(gs):
    lc = LethalChecker(gs)
    lc.overlay_board_face_damage()
    return lc


def test_giant_hits_face_then_corpsicle_sacrifices_it():
    """萨恩诺斯巨兽 5/3 先打脸 5 → 甜筒殡淇淋点死它（其他随从 +3）→ 两个 5/2 打 10 = 15。
    先法后攻只有 10（巨兽没出手就死了），先攻后法只有 9（加攻时都打完了）。"""
    gs = _gs(15, mana=2)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _ready(gs, 12, 5, 3, card_id="BE_749")
    _hand_spell(gs, 30, 1, "VAC_427", 2)
    t0 = time.perf_counter()
    face, prob = _lethal(gs)
    assert time.perf_counter() - t0 < 5
    assert face >= 15 and prob >= 0.95, (face, prob)
    lc = _checker(gs)
    assert lc._overlay_best_order == "free_interleave"
    labels = lc._overlay_free_interleave_labels
    assert labels and "打脸" in labels[0], labels
    assert "穿插" in (lc.overlay_spell_note() or "")


def test_no_interleave_when_not_enough():
    """差 1 点：穿插也不够，不误报。"""
    gs = _gs(16, mana=2)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _ready(gs, 12, 5, 3, card_id="BE_749")
    _hand_spell(gs, 30, 1, "VAC_427", 2)
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def test_plain_lethal_keeps_main_search_line():
    """主搜索已能斩杀：不走穿插深搜。"""
    gs = _gs(9, mana=2)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _ready(gs, 12, 5, 3, card_id="BE_749")
    _hand_spell(gs, 30, 1, "VAC_427", 2)
    lc = _checker(gs)
    assert lc._overlay_best_order != "free_interleave"
    assert not lc._overlay_free_interleave_labels


def _giant_board(gs):
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _ready(gs, 12, 5, 3, card_id="BE_749")
    _hand_spell(gs, 30, 1, "VAC_427", 2)


def test_interleave_can_be_disabled_in_settings():
    from hdt_python.overlay_settings import OverlaySettings

    gs = _gs(15, mana=2)
    _giant_board(gs)
    lc = LethalChecker(gs)
    lc.apply_search_settings(OverlaySettings(interleave_search=False))
    lc.overlay_board_face_damage()
    assert lc._overlay_best_order != "free_interleave"
    assert lc.overlay_face_stats()[0] < 15


def test_interleave_settings_default_and_clamp():
    from hdt_python.overlay_settings import OverlaySettings

    s = OverlaySettings()
    assert s.interleave_search is True and s.interleave_search_sec == 3
    assert OverlaySettings.from_dict({"interleave_search_sec": 99}).interleave_search_sec == 10
    assert OverlaySettings.from_dict({"interleave_search_sec": 0}).interleave_search_sec == 1
    gs = _gs(15, mana=2)
    lc = LethalChecker(gs)
    lc.apply_search_settings(OverlaySettings(interleave_search_sec=5))
    assert lc.free_interleave_timeout == 5.0
