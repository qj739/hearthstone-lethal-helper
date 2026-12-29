#!/usr/bin/env python3
"""2026-12-29 用户反馈：萨恩诺斯巨兽（点死给队友 +3 攻）、轰炸（机械复读）、艾泽里特蛇（偷 10 血）。"""
import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402
from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _hand_spell  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


def _giant(gs, eid=12, *, hp=3):
    m = _ready(gs, eid, 5, hp, card_id="BE_749")
    m.tags["EXHAUSTED"] = 1  # 刚打出，本回合不能攻击
    m.tags["NUM_TURNS_IN_PLAY"] = 0
    return m


def test_corpsicle_kills_own_xelnoth_for_plus_three_attack():
    """两个 2/2 打 4；甜筒殡淇淋点死自己的萨恩诺斯巨兽，两个随从各 +3 → 10。"""
    gs = _gs(10, mana=2)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _giant(gs)
    _hand_spell(gs, 30, 1, "VAC_427", 2)
    face, prob = _lethal(gs)
    assert face >= 10 and prob >= 0.95, (face, prob)


def test_corpsicle_cannot_kill_big_xelnoth():
    """巨兽 4 血：3 点打不死，不能加攻。"""
    gs = _gs(10, mana=2)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _giant(gs, hp=4)
    _hand_spell(gs, 30, 1, "VAC_427", 2)
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def _hand_bc(gs, eid, card_id, atk, hp, cost):
    from test_spell_board import _hand_minion

    c = _hand_minion(gs, eid, 1, atk, hp, cost, card_id=card_id)
    c.tags["BATTLECRY"] = 1
    return c


def test_azerite_snake_steals_ten():
    """对手 14 血：两个 2/2 打 4 + 艾泽里特蛇偷 10。"""
    gs = _gs(14, mana=4)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 2, 2)
    _hand_bc(gs, 30, "WW_001t25", 5, 5, 4)
    face, prob = _lethal(gs)
    assert face >= 14 and prob >= 0.95, (face, prob)


def test_azerite_snake_kills_low_health_through_armor():
    """对手 8 血 + 10 甲：偷 10 点生命上限直接死（护甲救不了）。"""
    gs = _gs(8, mana=4)
    gs.get_entity(2).tags["ARMOR"] = 10
    _hand_bc(gs, 30, "WW_001t25", 5, 5, 4)
    face, prob = _lethal(gs)
    assert prob >= 0.95, (face, prob)


def test_azerite_snake_not_enough():
    gs = _gs(15, mana=4)
    _ready(gs, 10, 2, 2)
    _hand_bc(gs, 30, "WW_001t25", 5, 5, 4)
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def test_bombardment_powered_destroys_two_and_hits_face_twice():
    """轰炸发光（控制机械）：对手两个嘲讽都被消灭、打脸 3+3；1/1 场面 +1 → 7。"""
    from test_spell_board import _minion

    gs = _gs(7, mana=5)
    _ready(gs, 10, 1, 1)
    _minion(gs, 20, 2, 3, 3, taunt=True, card_id="T1")
    _minion(gs, 21, 2, 3, 3, taunt=True, card_id="T2")
    card = _hand_spell(gs, 30, 1, "BE_554", 5)
    card.tags["POWERED_UP"] = 1
    face, prob = _lethal(gs)
    assert face >= 7 and prob >= 0.95, (face, prob)


def test_bombardment_unpowered_once():
    gs = _gs(6, mana=5)
    _hand_spell(gs, 30, 1, "BE_554", 5)
    face, prob = _lethal(gs)
    assert face == 3 and prob < 0.05, (face, prob)


# ---------------------------------------------------------------- 对账不一致修复（1229 日志）
def test_cold_void_hits_adjacent_taunts():
    """冷暗虚空点中间的非嘲讽随从：两侧 2 血嘲讽各吃 2 被打死，4/4 打脸 10 斩杀。"""
    from test_spell_board import _minion

    gs = _gs(4, mana=3)
    _ready(gs, 10, 4, 4)
    a = _minion(gs, 20, 2, 1, 2, taunt=True, card_id="TA")
    b = _minion(gs, 21, 2, 1, 3, card_id="MID")
    c = _minion(gs, 22, 2, 1, 2, taunt=True, card_id="TC")
    for i, m in enumerate((a, b, c), start=1):
        m.tags["ZONE_POSITION"] = i
    _hand_spell(gs, 30, 1, "BE_284", 3)
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_immune_while_attacking_takes_no_counter():
    from hdt_python.lethal_checker import LethalChecker

    att = {"kind": "minion", "atk": 3, "health": 3, "attacks_left": 1, "hero_immune_on_attack": True}
    tgt = {"kind": "minion", "atk": 16, "health": 7, "poisonous": True}
    LethalChecker._apply_single_attack_core(att, tgt)
    assert att["health"] == 3 and tgt["health"] == 4


def test_extra_attack_from_forced_attack_still_usable():
    """猛禽狂怒的小鸟：强制攻击后 NUM_ATTACKS=1、EXTRA_ATTACKS=1，仍可再攻击一次。"""
    from hdt_python.board_damage import attacks_this_turn
    from hdt_python.power_parser import GameState

    gs = GameState()
    e = gs.get_entity(5)
    e.tags["NUM_ATTACKS_THIS_TURN"] = 1
    e.tags["EXTRA_ATTACKS_THIS_TURN"] = 1
    assert attacks_this_turn(e) == 0


def test_neptulon_hands_attack_instead():
    """耐普图隆 7/7 + 两只 4/2 手：耐普图隆攻击 = 两只手各打 4（共 8），耐普图隆不受反击。"""
    from hdt_python.lethal_checker import apply_neptulon_hand_redirect, LethalChecker

    f = [
        {"kind": "minion", "card_id": "TID_712", "atk": 7, "health": 7, "attacks_left": 2},
        {"kind": "minion", "card_id": "TID_712t", "atk": 4, "health": 2, "attacks_left": 0},
        {"kind": "minion", "card_id": "TID_712t2", "atk": 4, "health": 2, "attacks_left": 0},
    ]
    apply_neptulon_hand_redirect(f)
    tgt = {"kind": "minion", "atk": 6, "health": 6}
    LethalChecker._apply_single_attack_core(f[0], tgt)
    assert tgt["health"] == -2 and f[0]["health"] == 7


def test_valkyrie_deathrattle_buffs_other_valkyries():
    from hdt_python.deathrattle import on_minion_died

    dead = {"card_id": "TTN_470t", "atk": 3, "health": 0}
    other = {"card_id": "TTN_470t", "atk": 3, "health": 1}
    board = [dead, other]
    on_minion_died(dead, board, [])
    assert other["atk"] == 4 and other["health"] == 2
