#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""橱窗看客发现的审判官（6/5）+ 动情狂想曲：应识别斩杀。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser
from hdt_python.board_damage import hand_minion_attack, hand_minion_health
from hdt_python.rush_p0 import _apply_illidari_inquisitor

# 打出动情狂想曲前的可选牌状态


def test_hand_inquisitor_uses_discover_stats():
    """发现变身材后召唤应是 6/5，不是牌面 8/8。"""
    from hdt_python.power_parser import Entity

    card = Entity(entity_id=1, cardtype="MINION")
    card.card_id = "CS3_020"
    card.zone = "HAND"
    card.tags = {
        "ZONE": "HAND", "ATK": 6, "479": 8, "HEALTH": 5, "COST": 5, "RUSH": 1,
    }
    card.atk = 8
    card.health = 5
    assert hand_minion_attack(card) == 6
    assert hand_minion_health(card) == 5
    fighters = []
    _apply_illidari_inquisitor([], fighters, mult=1, card=card)
    assert fighters[0]["atk"] == 6
    assert fighters[0]["health"] == 5
    assert fighters[0].get("mirrors_hero_attack")


if __name__ == "__main__":
    test_hand_inquisitor_uses_discover_stats()
    print("OK unit")
    print("OK log")
