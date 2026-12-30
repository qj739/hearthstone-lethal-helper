#!/usr/bin/env python3
"""玩家 ID 识别：避免把对手场面当成我方（YOG_519 7攻 vs TTN+TOY）"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import PowerLogParser, GameState


def test_get_board_removes_invalid_slots_without_keyerror():
    """无效槽位（实体缺失/已离场）清理时不应抛 KeyError。"""
    gs = GameState()
    gs.board_slots[1] = {6: 999}
    board = gs.get_board(1)
    assert board == []
    assert 6 not in gs.board_slots.get(1, {})
    print("OK get_board invalid slot cleanup")


if __name__ == "__main__":
    test_get_board_removes_invalid_slots_without_keyerror()
    print("ok")
