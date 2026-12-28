#!/usr/bin/env python3
"""我方已点结束回合（MAIN_END / MAIN_CLEANUP / MAIN_NEXT）时不再提示本回合斩杀。

实战 2026-12-24：被冻结的随从在 MAIN_CLEANUP 解冻，回合结束过程中被算成可攻击，浮层闪红 24 vs 20。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hero, _minion  # noqa: E402


def _gs(step: str) -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    gs.game_entity_id = 99
    ge = gs.get_entity(99)
    ge.tags["STEP"] = step
    _hero(gs, 1, 1, mana=0)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = 10  # 20 血
    m = _minion(gs, 10, 1, 24, 10, card_id="M24")
    m.tags["NUM_TURNS_IN_PLAY"] = 2
    return gs


def _red(gs):
    lc = LethalChecker(gs)
    lc.overlay_board_face_damage()
    total, _src, has = lc.calculate_lethal_potential()
    return lc.overlay_red_prompt_ok(), lc.overlay_lethal_prompt_ok(has)


def test_prompt_during_main_action():
    assert _red(_gs("MAIN_ACTION")) == (True, True)


def test_no_prompt_while_turn_is_ending():
    for step in ("MAIN_END", "MAIN_CLEANUP", "MAIN_NEXT"):
        assert _red(_gs(step)) == (False, False), step
