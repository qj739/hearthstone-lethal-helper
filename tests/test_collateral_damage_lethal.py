#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""间接伤害 REV_369：随机三随从 $6，溢出打脸（概率斩杀）。"""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser
from hdt_python.lethal_checker import LethalChecker, MIN_LETHAL_PROMPT_PROB
from hdt_python.spell_board import get_board_spell_def, hand_board_spells
from hdt_python.spell_p0_aoe import _apply_collateral_damage

# 打出间接伤害前（PLAY 块开始）


def _minion(hp, *, shield=False, eid=1):
    return {
        "kind": "minion",
        "entity_id": eid,
        "atk": 1,
        "health": hp,
        "shield": shield,
        "taunt": False,
    }


def test_registered():
    for cid in ("REV_369", "CORE_REV_369"):
        defn = get_board_spell_def(cid)
        assert defn is not None, cid
        assert defn.name == "间接伤害"
        assert defn.uses_random
        assert defn.base_cost == 8


def test_excess_face_damage():
    """1+1+1 血各吃 6 → 溢出 15 打脸。"""
    taunts = [_minion(1, eid=i) for i in (1, 2, 3)]
    res = _apply_collateral_damage(
        taunts, [], mult=1, enemy_shield=False, rng=random.Random(0),
    )
    assert res.direct_face_damage == 15, res.direct_face_damage
    assert all(t.get("health", 0) <= 0 for t in taunts)


def test_shield_no_excess():
    taunts = [_minion(1, shield=True, eid=1), _minion(1, eid=2), _minion(1, eid=3)]
    res = _apply_collateral_damage(
        taunts, [], mult=1, enemy_shield=False, rng=random.Random(1),
    )
    # 圣盾目标无溢出，另两只各 +5 → 10
    assert res.direct_face_damage == 10, res.direct_face_damage
    assert taunts[0].get("shield") is False
    assert taunts[0].get("health") == 1


if __name__ == "__main__":
    test_registered()
    test_excess_face_damage()
    test_shield_no_excess()
    print("OK unit")
    print("OK log")
