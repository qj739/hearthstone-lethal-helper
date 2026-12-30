#!/usr/bin/env python3
"""斩杀提示须校验当前剩余法力是否够支付最优线路。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_spell_board import _hero, _minion, _hand_spell
from hdt_python.power_parser import GameState
from hdt_python.lethal_checker import LethalChecker


def test_no_lethal_when_starfire_unaffordable():
    """7 费上限已用 5，剩 2 费：场攻 10 但打不出 6 费星火，对手 12 血不应提示斩杀。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.in_game = True
    gs.active_player_id = 1
    _hero(gs, 1, 1, mana=7, used=5)
    _hero(gs, 2, 2)
    _hero(gs, 2, 2).health = 12
    _hero(gs, 2, 2).tags["HEALTH"] = 12
    _minion(gs, 10, 1, 10, 10)
    _hand_spell(gs, 30, 1, "EX1_173", 6)

    lc = LethalChecker(gs)
    lc.overlay_board_face_damage()
    total, _, has_lethal = lc.calculate_lethal_potential()
    assert lc._available_mana(1) == 2
    assert total >= 10
    assert has_lethal is False, f"only 2 mana left, starfire unaffordable, got lethal total={total}"


def test_lethal_when_starfire_affordable():
    """剩 7 费：场攻 10 + 星火 6 可斩杀 15 血。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.in_game = True
    gs.active_player_id = 1
    _hero(gs, 1, 1, mana=7, used=0)
    opp = _hero(gs, 2, 2)
    opp.health = 15
    opp.tags["HEALTH"] = 15
    _minion(gs, 10, 1, 10, 10)
    _hand_spell(gs, 30, 1, "EX1_173", 6)

    lc = LethalChecker(gs)
    total, _, has_lethal = lc.calculate_lethal_potential()
    assert has_lethal is True, f"expected lethal with 7 mana, total={total}"
    assert getattr(lc, "_overlay_mana_spent", 0) <= 7


if __name__ == "__main__":
    test_no_lethal_when_starfire_unaffordable()
    test_lethal_when_starfire_affordable()
    print("all passed")
