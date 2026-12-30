#!/usr/bin/env python3
"""审判 JAIL_326：选择友方随从，将双方其他随从属性变为与其相同。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import PowerLogParser, GameState
from hdt_python.spell_board import get_board_spell_def, apply_spell_sequence

# 打出审判前（象牙骑士 6 攻模板）


def test_registered():
    defn = get_board_spell_def("JAIL_326")
    assert defn is not None
    assert defn.name == "审判"
    print("OK JAIL_326 registered")


def test_judgment_copies_stats_to_other_minions():
    """友方 6/2 模板 → 其他友方/敌方变为 6/2。"""
    defn = get_board_spell_def("JAIL_326")
    fighters = [
        {"kind": "minion", "entity_id": 8, "atk": 6, "health": 2,
         "attacks_left": 1, "can_face": True},
        {"kind": "minion", "entity_id": 79, "atk": 1, "health": 1,
         "attacks_left": 1, "can_face": True},
        {"kind": "minion", "entity_id": 27, "atk": 2, "health": 3,
         "attacks_left": 1, "can_face": True},
    ]
    taunts = [
        {"kind": "minion", "entity_id": 38, "atk": 3, "health": 4},
    ]
    apply_spell_sequence(taunts, fighters, [(defn, 6, None)])
    tmpl = next(f for f in fighters if f["entity_id"] == 8)
    assert tmpl["atk"] == 6 and tmpl["health"] == 2
    for eid in (79, 27):
        u = next(f for f in fighters if f["entity_id"] == eid)
        assert u["atk"] == 6 and u["health"] == 2, u
    assert taunts[0]["atk"] == 6 and taunts[0]["health"] == 2
    print("OK judgment copies stats")


if __name__ == "__main__":
    test_registered()
    test_judgment_copies_stats_to_other_minions()
