#!/usr/bin/env python3
"""攻击对方吸血随从：它的反击伤害给对手英雄回血，且不超过已损失生命（对账实战 12 例）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hero, _minion  # noqa: E402


def _attack(attacker: dict, defender: dict) -> int:
    ck = LethalChecker(GameState())
    return ck._apply_single_attack(attacker, defender, enemy_board=[defender], fighters=[attacker])


def _ls_minion(atk=3, hp=4):
    return {"entity_id": 20, "kind": "minion", "atk": atk, "health": hp,
            "lifesteal": True, "shield": False, "taunt": True}


def test_heal_equals_lifesteal_minion_counter_damage():
    # 实战：1/1 攻击 3/4 吸血随从，对手回 3（不是我方打出的 1）
    me = {"kind": "minion", "entity_id": 10, "atk": 1, "health": 1, "attacks_left": 1}
    assert _attack(me, _ls_minion()) == 3


def test_no_heal_when_counter_blocked_by_divine_shield():
    me = {"kind": "minion", "entity_id": 10, "atk": 1, "health": 1, "attacks_left": 1, "shield": True}
    assert _attack(me, _ls_minion()) == 0


def test_no_heal_from_non_lifesteal_minion():
    me = {"kind": "minion", "entity_id": 10, "atk": 1, "health": 5, "attacks_left": 1}
    d = _ls_minion()
    d["lifesteal"] = False
    assert _attack(me, d) == 0


def _gs(opp_damage: int) -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=0)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = opp_damage
    return gs


def test_heal_capped_by_missing_health():
    ck = LethalChecker(_gs(1))  # 对手 29/30
    assert ck._cap_opponent_heal(3) == 1
    ck = LethalChecker(_gs(10))
    assert ck._cap_opponent_heal(3) == 3


def test_clearing_lifesteal_taunt_is_not_false_lethal():
    """对手 5 血，3/4 吸血嘲讽；我方 4/5 解嘲、5/5 打脸。

    反击 3 点吸血使对手回到 8 血，5 点打不死。旧逻辑按我方打出的 4 点算回血……
    也打不死；关键是回血按 3 算：再给一个 3/3 打脸（共 8）恰好斩杀。
    """
    gs = _gs(25)
    for eid, atk, hp in ((10, 4, 5), (11, 5, 5)):
        m = _minion(gs, eid, 1, atk, hp, card_id=f"M{eid}")
        m.tags["NUM_TURNS_IN_PLAY"] = 1
    t = _minion(gs, 20, 2, 3, 4, taunt=True, card_id="LS34")
    t.tags["LIFESTEAL"] = 1
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()
    _max, prob, _r, _t = lc.overlay_face_stats()
    assert face == 5, face
    assert prob == 0.0, (face, prob, lc.get_opponent_effective_hp())  # 5 < 5 + 3
    assert lc.get_opponent_effective_hp() == 8

    m = _minion(gs, 12, 1, 3, 3, card_id="M12")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()
    _max, prob, _r, _t = lc.overlay_face_stats()
    assert face >= 8 and prob >= 0.95, (face, prob, lc.get_opponent_effective_hp())
