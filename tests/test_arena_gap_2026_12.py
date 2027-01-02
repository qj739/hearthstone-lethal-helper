#!/usr/bin/env python3
"""2026-12 竞技场卡池缺口接入：每类效果挑代表卡做斩杀端到端测试。"""
import contextlib
import io
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hdt_python.spell_board  # noqa: E402,F401
from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hand_minion, _hand_spell, _hero, _minion  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


def _gs(opp_hp: int, *, mana: int = 10) -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=mana)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = 30 - opp_hp
    return gs


def _ready(gs, eid, atk, hp, **kw):
    m = _minion(gs, eid, 1, atk, hp, card_id=kw.pop("card_id", f"M{eid}"), **kw)
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    return m


def _hand_weapon(gs, eid, card_id, atk, dur, cost):
    w = gs.get_entity(eid)
    w.cardtype = "WEAPON"
    w.controller = 1
    w.zone = "HAND"
    w.card_id = card_id
    w.atk = atk
    w.health = dur
    w.cost = cost
    w.tags.update({"ZONE": "HAND", "ATK": atk, "DURABILITY": dur, "HEALTH": dur, "COST": cost})
    return w


def _lethal(gs):
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()
    _max, prob, _rnd, _top = lc.overlay_face_stats()
    return face, prob


def test_shipwreck_face_3():
    gs = _gs(3, mana=2)
    _hand_spell(gs, 30, 1, "TTN_454", 2)
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_acupuncture_hits_enemy_hero():
    gs = _gs(4, mana=1)
    _hand_spell(gs, 30, 1, "VAC_419", 1)
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_prismatic_beam_cost_reduced_by_enemy_minions():
    gs = _gs(3, mana=4)
    for i in range(3):
        _minion(gs, 20 + i, 2, 1, 5, card_id=f"E{i}")
    card = _hand_spell(gs, 30, 1, "WW_336", 4)
    card.tags["COST"] = 4  # 日志里手牌 COST 已是减费后的值
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)
    from hdt_python.arena_gap_2026_12 import _prismatic_beam_cost

    assert _prismatic_beam_cost(gs, 1) == 4  # 读不到手牌费用时的回退：7 - 3


def test_calm_destroys_low_attack_taunt():
    gs = _gs(5, mana=4)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 2, 8, taunt=True, card_id="T28")
    _hand_spell(gs, 30, 1, "TTN_483", 4)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_cleave_darkness_chain():
    from hdt_python.arena_gap_2026_12 import _apply_cleave_darkness

    t = [
        {"entity_id": 1, "kind": "minion", "shield": False, "atk": 1, "health": 9, "zone_pos": 1},
        {"entity_id": 2, "kind": "minion", "shield": False, "atk": 1, "health": 5, "zone_pos": 2, "taunt": True},
        {"entity_id": 3, "kind": "minion", "shield": False, "atk": 1, "health": 9, "zone_pos": 3},
        {"entity_id": 4, "kind": "minion", "shield": False, "atk": 1, "health": 9, "zone_pos": 4},
    ]
    f = [{"kind": "minion", "entity_id": 10, "atk": 3, "health": 3, "attacks_left": 1, "can_face": True,
          "shield": False}]
    _apply_cleave_darkness(t, f, mult=1, enemy_shield=False)
    hp = {u["entity_id"]: u["health"] for u in t}
    # 中心选嘲讽 2：5 伤打死，左 1 受 4，右 3 受 4、右 4 受 3
    assert 2 not in hp or hp[2] <= 0
    assert hp[1] == 5 and hp[3] == 5 and hp[4] == 6, hp


def test_night_of_ghouls_all_hit_face_on_empty_board():
    from hdt_python.arena_gap_2026_12 import _apply_night_of_ghouls

    f = []
    res = _apply_night_of_ghouls([], f, mult=1, enemy_shield=False, rng=random.Random(1))
    assert res.direct_face_damage == 5
    assert len(f) == 5 and all(u["attacks_left"] == 0 for u in f)


def test_night_of_ghouls_lethal():
    gs = _gs(5, mana=4)
    _hand_spell(gs, 30, 1, "VAC_445", 4)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_rush_minion_clears_taunt():
    gs = _gs(5, mana=5)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 5, taunt=True, card_id="T15")
    _hand_minion(gs, 30, 1, 5, 6, 5, card_id="WW_002", rush=True)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_weapon_from_hand():
    gs = _gs(4, mana=4)
    _hand_weapon(gs, 30, "TTN_725", 4, 2, 4)
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_demonic_form_buff():
    gs = _gs(6, mana=1)
    _ready(gs, 10, 3, 3)
    _hand_spell(gs, 30, 1, "TTN_486", 1)
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)


def test_thirsty_drifter_needs_powered_up():
    gs = _gs(3, mana=2)
    card = _hand_minion(gs, 30, 1, 2, 2, 2, card_id="WW_407")
    card.tags["BATTLECRY"] = 1
    face, prob = _lethal(gs)
    assert prob == 0.0, (face, prob)
    card.tags["POWERED_UP"] = 1
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_wave_pool_hits_both_sides():
    from hdt_python.arena_gap_2026_12 import _bc_wave_pool

    t = [{"entity_id": 20, "kind": "minion", "atk": 2, "health": 1, "taunt": True}]
    f = [{"kind": "minion", "entity_id": 10, "atk": 3, "health": 3, "attacks_left": 1, "can_face": True}]
    _bc_wave_pool(t, f, mult=1, body=None)
    assert not any(u.get("health", 0) > 0 for u in t)
    assert f[0]["atk"] == 2 and f[0]["health"] == 2


def test_land_end_location_registered_random():
    from hdt_python.location_board import get_location_def

    d = get_location_def("VAC_425")
    assert d is not None and d.uses_random


def test_gilneas_flyer_silence_removes_taunt():
    gs = _gs(5, mana=2)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 8, taunt=True, card_id="T18")
    _hand_spell(gs, 30, 1, "WORK_017t", 2)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_crop_rotation_rush_tokens_clear_taunt():
    gs = _gs(5, mana=3)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 4, taunt=True, card_id="T14")
    _hand_spell(gs, 30, 1, "WW_368", 3)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_festering_devourer_destroys_taunt():
    gs = _gs(5, mana=7)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 12, taunt=True, card_id="T112")
    card = _hand_minion(gs, 30, 1, 9, 6, 7, card_id="BE_781t12")
    card.tags["BATTLECRY"] = 1
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_ragnaros_end_turn_random_enemy_hit():
    gs = _gs(8, mana=8)
    _hand_minion(gs, 30, 1, 8, 8, 8, card_id="CORE_EX1_298")
    face, prob = _lethal(gs)
    assert face >= 8 and prob >= 0.95, (face, prob)  # 没有敌方随从：必定打脸

    gs = _gs(8, mana=8)
    _minion(gs, 20, 2, 1, 3, card_id="E13")
    _hand_minion(gs, 30, 1, 8, 8, 8, card_id="CORE_EX1_298")
    face, prob = _lethal(gs)
    assert 0.3 <= prob <= 0.7, (face, prob)  # 英雄 / 随从二选一


def test_long_arm_gains_attack_per_hand_card():
    # 对方 5 血嘲讽挡路、英雄 5 血；场上 5/5。长臂执法者 1 攻 + 手里还剩 4 张 = 5 攻突袭打掉嘲讽
    gs = _gs(5, mana=5)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 5, taunt=True, card_id="T15")
    _hand_minion(gs, 30, 1, 1, 5, 5, card_id="WW_342", rush=True)
    for i in range(4):
        _hand_spell(gs, 31 + i, 1, "TSC_COIN1_X", 99)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_beastkeeper_needs_four_attack_minion():
    # 3/3 突袭 +2/+2 → 5 攻打掉 5 血嘲讽（场上 5/5 满足条件）
    gs = _gs(5, mana=3)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 5, taunt=True, card_id="T15")
    _hand_minion(gs, 30, 1, 3, 3, 3, card_id="TTN_080", rush=True)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)
    # 场上只有 3/3：不满足条件，3 攻突袭打不掉 5 血嘲讽
    gs = _gs(3, mana=3)
    _ready(gs, 10, 3, 3)
    _minion(gs, 20, 2, 1, 5, taunt=True, card_id="T15")
    _hand_minion(gs, 30, 1, 3, 3, 3, card_id="TTN_080", rush=True)
    face, prob = _lethal(gs)
    assert prob == 0.0, (face, prob)


# ---------------------------------------------------------------- 玩家反馈 2026-12-28
def test_pyroblast():
    gs = _gs(10, mana=10)
    _hand_spell(gs, 30, 1, "CORE_EX1_279", 10)
    face, prob = _lethal(gs)
    assert face >= 10 and prob >= 0.95, (face, prob)


def test_mortal_strike_6_when_low_health():
    gs = _gs(6, mana=4)
    gs.get_entity(1).damage = 18  # 我方 12 血
    _hand_spell(gs, 30, 1, "EX1_408", 4)
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)
    gs = _gs(6, mana=4)  # 我方 30 血：只有 4
    _hand_spell(gs, 30, 1, "EX1_408", 4)
    face, prob = _lethal(gs)
    assert prob == 0.0, (face, prob)


def _blood_fiend(corpses: int):
    gs = _gs(5, mana=4)
    gs.get_entity(1).tags["CORPSES"] = corpses
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 4, taunt=True, card_id="T14")
    card = _hand_minion(gs, 30, 1, 4, 4, 4, card_id="BE_283")
    card.tags["BATTLECRY"] = 1
    return _lethal(gs)


def test_blood_fiend_spends_up_to_four_corpses():
    face, prob = _blood_fiend(4)  # 4 次全场 1 点：4 血嘲讽死，我方 5/5 剩 1 血打脸 5
    assert face >= 5 and prob >= 0.95, (face, prob)
    face, prob = _blood_fiend(1)  # 只有 1 份残骸：嘲讽剩 3 血，挡住
    assert prob == 0.0, (face, prob)


def _mograine_aura(gs, eid, player_eid):
    e = gs.get_entity(eid)
    e.cardtype = "ENCHANTMENT"
    e.card_id = "RLK_706e3"
    e.controller = 1
    e.zone = "PLAY"
    e.tags.update({"ZONE": "PLAY", "ATTACHED": player_eid, "CARDTYPE": "ENCHANTMENT"})


def test_mograine_aura_on_player_entity_after_death():
    gs = _gs(3, mana=0)
    gs.player_ids[50] = 1
    _mograine_aura(gs, 60, 50)  # 实战：附魔挂在玩家实体上，莫格莱尼本体已死
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_mograine_played_from_hand_counts_this_turn():
    gs = _gs(3, mana=7)
    card = _hand_minion(gs, 30, 1, 7, 7, 7, card_id="RLK_706")
    card.tags["BATTLECRY"] = 1
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_mograine_body_and_aura_not_double_counted_but_auras_stack():
    gs = _gs(4, mana=0)
    gs.player_ids[50] = 1
    m = _minion(gs, 40, 1, 7, 7, card_id="RLK_706")
    m.tags["NUM_TURNS_IN_PLAY"] = 0  # 刚打出，不能攻击
    _mograine_aura(gs, 60, 50)
    face, prob = _lethal(gs)
    assert prob == 0.0, (face, prob)  # 只有 3，不是 6
    _mograine_aura(gs, 61, 50)  # 第二个莫格莱尼的战吼：叠加到 6
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_sleepy_resident_deathrattle_puts_attackers_to_sleep():
    """困倦的岛民：嘲讽；亡语：所有其他随从陷入沉睡。实战 2026-12-24 曾误报斩杀。"""
    gs = _gs(15, mana=0)
    _ready(gs, 10, 5, 6, card_id="TIME_045").tags["POISONOUS"] = 1
    _ready(gs, 11, 9, 6)
    _ready(gs, 12, 6, 5)
    _minion(gs, 20, 2, 3, 5, taunt=True, card_id="VAC_406")
    face, prob = _lethal(gs)
    assert prob == 0.0, (face, prob)
    # 对照：普通嘲讽就能斩
    gs.get_entity(20).card_id = "T35"
    face, prob = _lethal(gs)
    assert face >= 15 and prob >= 0.95, (face, prob)


def _army_board(with_location: bool):
    """实战 2026-12-25：1 地标 + 2 随从，亡者大军只能召出 4 个 2/2 突袭食尸鬼，清不掉 2+8 血的两个嘲讽。"""
    gs = _gs(10, mana=7)
    gs.get_entity(1).tags["CORPSES"] = 19
    _ready(gs, 10, 4, 6, card_id="TTN_733", rush=True)
    _ready(gs, 11, 8, 8)
    _minion(gs, 20, 2, 5, 2, taunt=True, card_id="T52")
    _minion(gs, 21, 2, 4, 8, taunt=True, card_id="T48")
    if with_location:
        loc = gs.get_entity(40)
        loc.cardtype = "LOCATION"
        loc.controller = 1
        loc.zone = "PLAY"
        loc.card_id = "BE_780"
        loc.health = 3
        loc.damage = 0
        loc.tags.update({"ZONE": "PLAY", "CARDTYPE": "LOCATION", "HEALTH": 3, "ZONE_POSITION": 1})
    _hand_spell(gs, 30, 1, "RLK_060", 5)
    return _lethal(gs)


def test_location_takes_a_board_slot_for_summons():
    face, prob = _army_board(with_location=False)  # 5 个食尸鬼：清嘲后 4+8=12 打 10
    assert face >= 10 and prob >= 0.95, (face, prob)
    face, prob = _army_board(with_location=True)   # 地标占一格：只有 4 个，不能斩
    assert prob == 0.0, (face, prob)

# ---------------------------------------------------------------- 雷霆之锤：攻击后打生命值最低的敌人

def test_thunder_hammer_empty_board_hits_face():
    """对方没有随从：1 攻打脸 + 3 点最低生命敌人（英雄）= 4。"""
    gs = _gs(4, mana=4)
    _hand_weapon(gs, 30, "TTN_725", 1, 2, 4)
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_thunder_hammer_hits_lowest_minion_not_face():
    """对方有 2 血随从：3 点打随从，不算打脸。"""
    gs = _gs(4, mana=4)
    _minion(gs, 20, 2, 1, 2, card_id="E20")
    _hand_weapon(gs, 30, "TTN_725", 1, 2, 4)
    face, prob = _lethal(gs)
    assert prob < 0.95, (face, prob)


def test_thunder_hammer_equipped_empty_board():
    gs = _gs(4, mana=0)
    w = _hand_weapon(gs, 30, "TTN_725", 1, 2, 4)
    w.zone = "PLAY"
    w.tags["ZONE"] = "PLAY"
    gs.get_entity(1).tags["WEAPON"] = 30
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)
