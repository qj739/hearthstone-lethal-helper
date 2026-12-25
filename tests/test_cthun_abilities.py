#!/usr/bin/env python3
"""克苏恩技能：凝视（吸血 5 伤打随从），以及「选择一个克苏恩技能」的子嗣 / 滑行者巨怪。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.black_empire_p0 import _apply_cthun_glare  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hand_minion, _hero, _minion  # noqa: E402


def test_glare_kills_taunt_with_lifesteal():
    taunts = [{"entity_id": 20, "health": 5, "atk": 3, "taunt": True, "shield": False}]
    fighters = [{"kind": "minion", "entity_id": 10, "atk": 6, "health": 6,
                 "attacks_left": 1, "can_face": True}]
    res = _apply_cthun_glare(taunts, fighters, mult=1, enemy_shield=False)
    assert not any(t.get("health", 0) > 0 for t in taunts)
    assert res.self_hero_heal == 5  # 吸血：给我方英雄回血
    assert res.direct_face_damage == 0


def _board(card_id: str, cost: int, atk: int, hp: int, *, powered: bool) -> GameState:
    """对方 3/5 嘲讽、6 血；我方 6/6 可攻击；手牌一张克苏恩战吼随从。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=10)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = 24
    m = _minion(gs, 10, 1, 6, 6, card_id="M66")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    _minion(gs, 20, 2, 3, 5, taunt=True, card_id="T35")
    card = _hand_minion(gs, 30, 1, atk, hp, cost, card_id=card_id)
    card.tags["BATTLECRY"] = 1
    if powered:
        card.tags["POWERED_UP"] = 1
    return gs


def _lethal(gs):
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()
    _max, prob, _rnd, _top = lc.overlay_face_stats()
    return face, prob, lc.overlay_spell_note() or ""


def test_gargantuan_slitherer_glare_clears_taunt_for_lethal():
    face, prob, note = _lethal(_board("BE_204", 6, 6, 7, powered=False))
    assert face >= 6 and prob >= 0.95, (face, prob, note)
    assert "滑行者巨怪" in note, note


def test_spawn_of_cthun_needs_powered_up():
    face, prob, note = _lethal(_board("BE_014", 4, 2, 2, powered=True))
    assert face >= 6 and prob >= 0.95, (face, prob, note)
    # 不发光（克苏恩不在初始牌库）：只有 2/2 身材，嘲讽挡住，不能斩
    face, prob, note = _lethal(_board("BE_014", 4, 2, 2, powered=False))
    assert face < 6 and prob == 0.0, (face, prob, note)
