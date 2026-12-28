#!/usr/bin/env python3
"""PowerTaskList 是动画侧滞后重放：不能用它把 ZONE / ATK / HEALTH 盖回旧值。"""
import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser  # noqa: E402

GS = "D 00:00:00.0000000 GameState.DebugPrintPower() -     "
PTL = "D 00:00:00.0000000 PowerTaskList.DebugPrintPower() -     "
KEEPER = "[entityName=库区守卫 id=55 zone=PLAY zonePos=2 cardId=BE_151 player=1]"
HAULER = "[entityName=扛包收尸人 id=61 zone=PLAY zonePos=1 cardId=RLK_503 player=1]"


def test_lagging_power_tasklist_does_not_revert_board():
    gs = GameState()
    gs.in_game = True
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    for eid, cid in ((55, "BE_151"), (61, "RLK_503")):
        e = gs.get_entity(eid)
        e.cardtype = "MINION"
        e.controller = 1
        e.card_id = cid
        e.zone = "PLAY"
        e.tags["ZONE"] = "PLAY"
    parser = PowerLogParser("dummy.log", gs)
    lines = [
        # GameState：库区守卫死亡，亡语使扛包收尸人 5/7
        GS + f"TAG_CHANGE Entity={KEEPER} tag=ZONE value=GRAVEYARD ",
        GS + f"TAG_CHANGE Entity={HAULER} tag=HEALTH value=7 ",
        GS + f"TAG_CHANGE Entity={HAULER} tag=ATK value=5 ",
        # PowerTaskList 滞后重放更早的事件
        PTL + f"TAG_CHANGE Entity={KEEPER} tag=ZONE value=PLAY ",
        PTL + f"TAG_CHANGE Entity={HAULER} tag=HEALTH value=5 ",
        PTL + f"TAG_CHANGE Entity={HAULER} tag=ATK value=3 ",
    ]
    with contextlib.redirect_stdout(io.StringIO()):
        for ln in lines:
            parser.process_line(ln)
    keeper, hauler = gs.get_entity(55), gs.get_entity(61)
    assert keeper.tags.get("ZONE") == "GRAVEYARD"
    assert int(hauler.tags.get("ATK")) == 5 and int(hauler.tags.get("HEALTH")) == 7


HERO = "[entityName=加尔鲁什·地狱咆哮 id=67 zone=PLAY zonePos=0 cardId=HERO_01 player=2]"


def _hero_gs():
    gs = GameState()
    gs.in_game = True
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    h = gs.get_entity(67)
    h.cardtype = "HERO"
    h.controller = 2
    h.card_id = "HERO_01"
    h.health = 30
    h.damage = 15
    h.tags.update({"ZONE": "PLAY", "HEALTH": 30, "DAMAGE": 15, "ARMOR": 0})
    gs.hero_entity_ids[2] = 67
    return gs, PowerLogParser("dummy.log", gs)


def _feed(parser, lines):
    with contextlib.redirect_stdout(io.StringIO()):
        for ln in lines:
            parser.process_line(ln)


def test_armor_gained_together_with_damage_is_kept():
    """石头护手：英雄 5 点生命转化为护甲 = 先 ARMOR 5 再 DAMAGE +5，护甲不能被当成漏结算清掉。"""
    gs, p = _hero_gs()
    _feed(p, [GS + f"TAG_CHANGE Entity={HERO} tag=ARMOR value=5 ",
              GS + f"TAG_CHANGE Entity={HERO} tag=DAMAGE value=20 "])
    assert int(gs.get_entity(67).tags["ARMOR"]) == 5


def test_stale_armor_still_cleared_when_damage_without_armor_change():
    """原有保护：护甲是之前就有的，英雄掉血时日志没写 ARMOR 变化 → 视为漏结算，清零。"""
    gs, p = _hero_gs()
    _feed(p, [GS + f"TAG_CHANGE Entity={HERO} tag=ARMOR value=5 ",
              GS + f"TAG_CHANGE Entity={HERO} tag=DAMAGE value=16 ",   # 本次护甲是新的：保留
              GS + f"TAG_CHANGE Entity={HERO} tag=DAMAGE value=20 "])  # 之后再掉血且无 ARMOR 变化：清零
    assert int(gs.get_entity(67).tags["ARMOR"]) == 0
