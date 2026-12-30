#!/usr/bin/env python3
"""对手英雄圣盾：火冲破盾后火球/场面应按无盾计入斩杀。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser
from hdt_python.spell_board import (
    SpellApplyResult,
    _apply_direct_face,
    apply_spell_sequence,
    get_board_spell_def,
)
from hdt_python.hero_power_p0 import _apply_mage_fireblast


# 我方回合、火冲破盾之前（对手阿尔萨斯有圣盾，约 10 有效血 + 嘲讽幼龙）


def test_direct_face_marks_shield_break():
    res = _apply_direct_face(1, True)
    assert res.direct_face_damage == 0
    assert res.broke_enemy_hero_shield is True
    res2 = _apply_direct_face(6, False)
    assert res2.direct_face_damage == 6
    assert res2.broke_enemy_hero_shield is False


def test_fireblast_then_fireball_sequence_breaks_shield():
    """序列内：火冲破盾后火球应打满 6。"""
    fireball = get_board_spell_def("CORE_CS2_029")
    assert fireball is not None

    class _Card:
        entity_id = 1
        card_id = "CORE_CS2_029"
        tags: dict = {}

    # 仅火球、有盾 → 0
    alone = apply_spell_sequence(
        [], [], [(fireball, 4, _Card())], enemy_shield=True,
    )
    assert alone.direct_face_damage == 0
    assert alone.broke_enemy_hero_shield is True

    # 火冲结果并入后，第二段火球应无盾
    hp = _apply_mage_fireblast([], [], mult=1, enemy_shield=True)
    assert hp.direct_face_damage == 0
    assert hp.broke_enemy_hero_shield is True
    after = apply_spell_sequence(
        [], [], [(fireball, 4, _Card())], enemy_shield=False,
    )
    assert after.direct_face_damage == 6


if __name__ == "__main__":
    test_direct_face_marks_shield_break()
    test_fireblast_then_fireball_sequence_breaks_shield()
    print("all ok")
