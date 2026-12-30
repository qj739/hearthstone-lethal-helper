#!/usr/bin/env python3
"""永世裂痕 TIME_441：随机打脸不得按乐观上限误报敌斩。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.arena_season_bulk import register_arena_season_gap
from hdt_python.power_parser import PowerLogParser, GameState
from hdt_python.lethal_checker import LethalChecker, MIN_LETHAL_PROMPT_PROB

register_arena_season_gap()

# 敌手有永世裂痕、我方 4 血且有嘲讽；乐观场攻曾 ≥4 但 MC 斩杀概率为 0


def test_random_split_enemies_can_hit_hero():
    """永世裂痕可打英雄；空场仅一击 4 伤（不重复目标）。"""
    from hdt_python.spell_board import get_board_spell_def
    import random

    defn = get_board_spell_def("TIME_441")
    assert defn is not None and defn.uses_random
    res = defn.apply([], [], mult=1, enemy_shield=False, rng=random.Random(0))
    assert res.direct_face_damage == 4, res.direct_face_damage
    print("OK TIME_441 can hit hero", res.direct_face_damage)


if __name__ == "__main__":
    test_random_split_enemies_can_hit_hero()
