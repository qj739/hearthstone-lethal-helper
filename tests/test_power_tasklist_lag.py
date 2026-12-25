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
