#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PowerTaskList 滞后 DAMAGE 不得覆盖 GameState 已结算血量（假斩杀回归）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser

# 我方回合可选牌时（绒绒虎吸血后对手应为 20 血）


def test_tasklist_damage_does_not_overwrite_gamestate():
    gs = GameState()
    gs.in_game = True
    p = PowerLogParser("x", gs)
    p._live_mode = False
    hero = gs.get_entity(68)
    hero.cardtype = "HERO"
    hero.controller = 2
    hero.health = 30
    hero.damage = 0
    gs.hero_entity_ids[2] = 68

    # GameState 终态：吸血后 DAMAGE=10（20 血）
    p.process_line(
        "D 00:00:00.0 GameState.DebugPrintPower() - "
        "TAG_CHANGE Entity=[entityName=h id=68 zone=PLAY zonePos=0 "
        "cardId=HERO_04 player=2] tag=DAMAGE value=10"
    )
    assert hero.damage == 10

    # PowerTaskList 重放中间态 DAMAGE=11，必须忽略
    p.process_line(
        "D 00:00:01.0 PowerTaskList.DebugPrintPower() - "
        "TAG_CHANGE Entity=[entityName=h id=68 zone=PLAY zonePos=0 "
        "cardId=HERO_04 player=2] tag=DAMAGE value=11"
    )
    assert hero.damage == 10, f"stale tasklist overwrote damage to {hero.damage}"


if __name__ == "__main__":
    test_tasklist_damage_does_not_overwrite_gamestate()
    print("OK unit")
    print("OK log replay")
