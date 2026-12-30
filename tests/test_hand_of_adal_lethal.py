#!/usr/bin/env python3
"""阿达尔之手 CORE_BT_292：友方 +2/+1，应与光速抢购等 buff 组合计入斩杀。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser
from hdt_python.spell_board import get_board_spell_def, apply_spell_sequence

# 打出阿达尔之手前（象牙骑士 8 攻，对手 18 血 + 4 血嘲讽）


def test_registered():
    for cid in ("CORE_BT_292", "BT_292"):
        defn = get_board_spell_def(cid)
        assert defn is not None, cid
        assert defn.name == "阿达尔之手"
        assert defn.base_cost == 2
    print("OK CORE_BT_292 registered")


def test_hand_of_adal_buffs_plus_2_1():
    defn = get_board_spell_def("CORE_BT_292")
    fighters = [
        {
            "kind": "minion",
            "entity_id": 52,
            "atk": 8,
            "health": 2,
            "attacks_left": 1,
            "can_face": True,
        },
    ]
    apply_spell_sequence([], fighters, [(defn, 2, None)])
    assert fighters[0]["atk"] == 10
    assert fighters[0]["health"] == 3
    print("OK hand of adal +2/+1")


if __name__ == "__main__":
    test_registered()
    test_hand_of_adal_buffs_plus_2_1()
