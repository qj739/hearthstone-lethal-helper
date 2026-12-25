#!/usr/bin/env python3
"""组装（可制作）随从的战吼是组装技能，不按卡面文字模拟（如组装出的库区守卫）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.battlecry_board import hand_battlecry_minions  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hand_minion, _hero  # noqa: E402


def _gs(assembled: bool) -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=10)
    _hero(gs, 2, 2)
    card = _hand_minion(gs, 30, 1, 3, 3, 5, card_id="BE_151")
    card.tags["BATTLECRY"] = 1
    if assembled:
        card.tags["ASSEMBLED_MINION"] = 1
        card.tags["CRAFTABLE_OUTPUT_POWER"] = 1
    return gs


def test_normal_vaultkeeper_uses_printed_battlecry():
    ids = [c.entity_id for c, _d, _cost in hand_battlecry_minions(_gs(False), 1, 10)]
    assert ids == [30]


def test_assembled_vaultkeeper_battlecry_not_simulated():
    assert hand_battlecry_minions(_gs(True), 1, 10) == []


def test_craftable_power_tag_alone_is_not_assembled():
    """滑行者巨怪等正常牌也带 CRAFTABLE_OUTPUT_POWER=1，不能当成组装随从跳过。"""
    gs = _gs(False)
    gs.get_entity(30).tags["CRAFTABLE_OUTPUT_POWER"] = 1
    ids = [c.entity_id for c, _d, _cost in hand_battlecry_minions(gs, 1, 10)]
    assert ids == [30]
