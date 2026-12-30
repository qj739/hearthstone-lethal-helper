#!/usr/bin/env python3
"""虫害侵扰斩杀：须校验剩余法力，且 combo 与场攻分项一致。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_spell_board import _hero, _hand_spell
from hdt_python.power_parser import PowerLogParser, GameState, Entity
from hdt_python.lethal_checker import LethalChecker


def _weapon_setup(gs: GameState, player_id: int = 1) -> None:
    w = Entity(
        entity_id=7, card_id="EDR_842", controller=player_id, zone="PLAY",
        cardtype="WEAPON", cost=4, atk=2, health=3,
    )
    w.tags.update({
        "CONTROLLER": player_id, "ZONE": "PLAY", "ATK": 2, "HEALTH": 3,
        "EXHAUSTED": 0, "NUM_ATTACKS_THIS_TURN": 0,
    })
    gs.entities[7] = w
    hero = gs.get_hero(player_id)
    hero.tags["479"] = 2
    hero.tags["ATK"] = 2
    hero.tags["EXHAUSTED"] = 0
    hero.tags["NUM_ATTACKS_THIS_TURN"] = 0


def test_no_lethal_infestation_only_two_mana_vs_seven_hp():
    """剩 2 费：虫害侵扰(4 直伤)+武器(2)=6，不够 7 血。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.in_game = True
    gs.active_player_id = 1
    _hero(gs, 1, 1, mana=7, used=5)
    opp = _hero(gs, 2, 2)
    opp.health = 7
    opp.tags["HEALTH"] = 7
    _weapon_setup(gs)
    _hand_spell(gs, 10, 1, "TLC_902", 2)

    lc = LethalChecker(gs)
    _, _, has = lc.calculate_lethal()
    assert has is False
    assert getattr(lc, "_overlay_total_face", 0) < 7


if __name__ == "__main__":
    test_no_lethal_infestation_only_two_mana_vs_seven_hp()
    print("all passed")
