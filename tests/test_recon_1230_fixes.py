#!/usr/bin/env python3
"""lethal_misses_1230 对账 / 漏斩 / 误报修复的回归用例。"""
import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hdt_python.spell_board as sb  # noqa: E402
from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402
from hdt_python.deathrattle import on_minion_died  # noqa: E402
from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _hand_minion, _hand_spell, _minion  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


# ---------------------------------------------------------------- 圣盾挡掉整次法术伤害
def test_spell_damage_divine_shield_absorbs_whole_hit():
    """污亵 2 伤打 2/2 圣盾岩肤护甲商：实战一点不掉血（旧模拟剩 1 血）。"""
    unit = {"kind": "minion", "health": 2, "atk": 2, "shield": True, "card_id": "TTN_469"}
    sb._apply_damage(unit, 2, taunts=[unit], fighters=[])
    assert unit["health"] == 2 and not unit["shield"]


# ---------------------------------------------------------------- 科隆加恩
def test_kologarn_takes_attacked_taunt_into_hand():
    """科隆加恩攻击随从时把它放入手牌：3/12 嘲讽打不死也能直接带走，后面的随从可以打脸。"""
    gs = _gs(5, mana=0)
    _ready(gs, 10, 6, 10, card_id="TTN_330")
    _ready(gs, 11, 5, 5)
    _minion(gs, 20, 2, 3, 12, taunt=True, card_id="E_WALL")
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


# ---------------------------------------------------------------- 格罗玛什激怒
def test_grommash_enrage_after_hellfire():
    """地狱烈焰打到己方格罗玛什（4/9）：受伤后 +6 攻 → 3 + 10 = 13。"""
    gs = _gs(13, mana=3)
    _ready(gs, 10, 4, 9, card_id="CORE_EX1_414")
    _hand_spell(gs, 30, 1, "CORE_CS2_062", 3)
    face, prob = _lethal(gs)
    assert face >= 13 and prob >= 0.95, (face, prob)


# ---------------------------------------------------------------- 晶石魔像亡语回血
def _golem_board(gs, *, assembled=False):
    _ready(gs, 10, 4, 4)
    _ready(gs, 11, 2, 1)
    _ready(gs, 12, 7, 7)
    g = _minion(gs, 20, 2, 2, 5, taunt=True, card_id="BE_861")
    g.tags["REBORN"] = 1
    if assembled:
        g.tags["ASSEMBLED_MINION"] = 1
    _hand_spell(gs, 30, 1, "WW_378", 1)  # 列车烟囱


def test_crystal_golem_heals_on_each_death():
    """2026-12-29 实战：对手 7 血，魔像死两次各回 3 → 需 13，打 7 不是斩杀（旧版误报 7 打 7）。"""
    gs = _gs(7, mana=1)
    _golem_board(gs)
    _face, prob = _lethal(gs)
    assert prob < 0.5, prob


def test_assembled_crystal_golem_does_not_heal():
    """拼装过的晶石魔像亡语被替换（实战不回血）：7 打 7 仍是斩杀。"""
    gs = _gs(7, mana=1)
    _golem_board(gs, assembled=True)
    face, prob = _lethal(gs)
    assert face >= 7 and prob >= 0.95, (face, prob)


# ---------------------------------------------------------------- 邦桑迪亡语召唤
def test_bwonsamdi_deathrattle_summons_body():
    dead = {"kind": "minion", "card_id": "TIME_619t", "health": 0, "atk": 6}
    enemy = [dead]
    on_minion_died(dead, enemy, [])
    bodies = [u for u in enemy if u is not dead and u.get("kind") != "sim_meta"]
    assert bodies and bodies[0]["health"] == 5 and bodies[0]["atk"] == 4


# ---------------------------------------------------------------- 猛禽狂怒
def test_raptor_rage_six_face_through_taunt():
    gs = _gs(6, mana=6)
    _minion(gs, 20, 2, 5, 5, taunt=True, card_id="E_TAUNT")
    _hand_spell(gs, 30, 1, "VAC_410", 6)
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)


# ---------------------------------------------------------------- 发掘宝藏
def test_cave_in_hits_enemy_hero():
    """塌陷：对所有敌人造成 3 点。"""
    gs = _gs(3, mana=3)
    _minion(gs, 20, 2, 2, 2, card_id="E_SMALL")
    _hand_spell(gs, 30, 1, "WW_001t12", 3)
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_stalactite_drop_clears_taunt_and_hits_face():
    """钟乳落石：3 打嘲讽 + 3 打脸，随从再打脸 4 → 7。"""
    gs = _gs(7, mana=2)
    _ready(gs, 10, 4, 4)
    _minion(gs, 20, 2, 3, 3, taunt=True, card_id="E_TAUNT")
    _hand_spell(gs, 30, 1, "WW_001t5", 2)
    face, prob = _lethal(gs)
    assert face >= 7 and prob >= 0.95, (face, prob)


def test_canary_bounces_blocking_taunt():
    """金丝雀战吼把 3/10 嘲讽弹回手牌，5/5 打脸。"""
    gs = _gs(5, mana=2)
    _ready(gs, 10, 5, 5)
    _minion(gs, 20, 2, 3, 10, taunt=True, card_id="E_WALL")
    _hand_minion(gs, 30, 1, 2, 2, 2, card_id="WW_001t7")
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_hellfire_cave_in_azerite_snake_exact_lethal():
    """2026-12-29 实战第 16 回合：地狱烈焰 3 + 塌陷 3 + 艾泽里特蛇 10 = 16，确定斩杀（旧版只有随机线）。"""
    gs = _gs(16, mana=10)
    _hand_spell(gs, 30, 1, "CORE_CS2_062", 3)
    _hand_spell(gs, 31, 1, "WW_001t12", 3)
    _hand_minion(gs, 32, 1, 5, 5, 4, card_id="WW_001t25")
    face, prob = _lethal(gs)
    assert face >= 16 and prob >= 0.95, (face, prob)
