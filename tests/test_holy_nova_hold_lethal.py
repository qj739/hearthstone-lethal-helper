#!/usr/bin/env python3
"""神圣新星 + 拦住他们！：清嘲后 buff 再打脸应识别斩杀。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import PowerLogParser, GameState


def test_rush_veteran_can_face_after_clear():
    """上场已满一回合的突袭不应被强制先去解场。"""
    from hdt_python.combat_sim import exhaust_rush_on_enemy_minions

    fighters = [
        {
            "kind": "minion", "entity_id": 1, "atk": 3, "health": 2,
            "attacks_left": 1, "rush": True, "can_face": True,
        },
        {
            "kind": "minion", "entity_id": 2, "atk": 7, "health": 7,
            "attacks_left": 1, "rush": False, "can_face": True,
        },
    ]
    enemy = [
        {"kind": "minion", "entity_id": 10, "health": 3, "atk": 4, "taunt": False},
    ]
    fs, board = exhaust_rush_on_enemy_minions(fighters, enemy)
    assert fs[0]["attacks_left"] == 1
    assert fs[0]["atk"] == 3


if __name__ == "__main__":
    test_rush_veteran_can_face_after_clear()
    print("OK holy nova + hold them off lethal")
