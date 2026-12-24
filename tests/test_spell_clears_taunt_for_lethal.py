#!/usr/bin/env python3
"""法术可穿嘲打脸，但「用法术解嘲讽、放随从打脸」仍须作为候选。

回归：e39ad02 起火焰冲击只要能打脸就打脸；横扫 / 深水炸弹选中「打嘲讽」分支后
只返回伤害、不把嘲讽死亡写回场面。两者都会漏掉下面这类最常见的斩杀。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_spell_board import _hand_spell, _hero, _hero_power, _minion  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402


def _board(*, taunt_hp: int, opp_hp: int = 10) -> GameState:
    """我方 10/10 可攻击，对手 1/taunt_hp 嘲讽、opp_hp 血。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.in_game = True
    gs.active_player_id = 1
    _hero(gs, 1, 1, mana=10)
    opp = _hero(gs, 2, 2)
    opp.damage = 30 - opp_hp
    m = _minion(gs, 10, 1, 10, 10)
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    _minion(gs, 20, 2, 1, taunt_hp, taunt=True)
    return gs


def _assert_lethal(gs: GameState, expect_face: int, spell_name: str) -> None:
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()
    _, _, has = lc.calculate_lethal_potential()
    note = lc.overlay_spell_note() or ""
    assert face >= expect_face, (face, lc.overlay_board_breakdown(), note)
    assert has, (face, note)
    assert spell_name in note, note


def test_fireblast_clears_taunt_then_minion_face():
    gs = _board(taunt_hp=1)
    _hero_power(gs, 50, 1, "HERO_08bp", 2)
    _assert_lethal(gs, 10, "火焰冲击")


def test_swipe_clears_taunt_then_minion_face():
    gs = _board(taunt_hp=4)
    _hand_spell(gs, 30, 1, "CS2_012", 4)
    # 横扫 4 解嘲讽 + 溅射英雄 1 + 10/10 打脸 10
    _assert_lethal(gs, 11, "横扫")


def test_precise_shot_clears_taunt_then_minion_face():
    gs = _board(taunt_hp=3)
    _hand_spell(gs, 30, 1, "TIME_600", 2)
    _assert_lethal(gs, 10, "精确射击")


if __name__ == "__main__":
    test_fireblast_clears_taunt_then_minion_face()
    test_swipe_clears_taunt_then_minion_face()
    test_precise_shot_clears_taunt_then_minion_face()
    print("all passed")
