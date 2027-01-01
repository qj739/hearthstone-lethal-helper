#!/usr/bin/env python3
"""2027-01-01（第二批）手动上报漏斩：

1. 意志熔炉 TTN_465（地标）：选择一个友方随从，召唤一个具有其属性值和突袭的巨人。
2. 随机伤害前，本回合不能打脸的突袭随从先撞死对方非嘲讽随从：
   实战对手 10 血 + 2 血治疗图腾，巨人 3/5 先撞图腾，宝石投掷者压轴 10 点随机伤害全部打脸。
3. 首席管理官奥丁 TTN_811：英雄获得护甲后当回合获得等量攻击力。
   实战：匠人之锤 3 + 全副武装 2 + 清理污染（已锻造）3 + 挥锤获得 4 甲 = 一刀 12。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_arena_gap_2026_12 import _gs, _hand_weapon, _lethal  # noqa: E402
from test_spell_board import _hand_spell, _hero_power, _minion, _weapon  # noqa: E402

from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.location_p0 import _apply_forge_of_wills  # noqa: E402
from hdt_python.odyn_p0 import odyn_active  # noqa: E402
from hdt_python.spell_board import BoardSpellDef, SpellApplyResult  # noqa: E402
from hdt_python.weapon_p0 import _equip  # noqa: E402


def _odyn(gs, eid=150, pid=1):
    e = gs.get_entity(eid)
    e.cardtype = "ENCHANTMENT"
    e.card_id = "TTN_811e"
    e.controller = pid
    e.zone = "PLAY"
    e.tags.update({"ZONE": "PLAY", "ATTACHED": 0, "CARDTYPE": "ENCHANTMENT"})
    return e


# ---------------------------------------------------------------- 意志熔炉

def test_forge_of_wills_summons_rush_copy_of_best_minion():
    fighters = [
        {"kind": "minion", "entity_id": 1, "atk": 2, "health": 2, "attacks_left": 0},
        {"kind": "minion", "entity_id": 2, "atk": 3, "health": 5, "attacks_left": 0},
    ]
    _apply_forge_of_wills([], fighters)
    giant = fighters[-1]
    assert (giant["atk"], giant["health"]) == (3, 5)
    assert giant["attacks_left"] == 1 and not giant.get("can_face", True)


def test_forge_of_wills_needs_board_room():
    fighters = [
        {"kind": "minion", "entity_id": i, "atk": 1, "health": 1, "attacks_left": 0}
        for i in range(7)
    ]
    _apply_forge_of_wills([], fighters)
    assert len(fighters) == 7


# ---------------------------------------------------------------- 突袭先清场再随机伤害

def _random_step():
    defn = BoardSpellDef(("RAND",), 0, "随机", lambda *a, **k: SpellApplyResult(), uses_random=True)
    return (defn, 0, None)


def test_rush_minion_clears_non_taunt_before_random_damage():
    gs = _gs(10)
    lc = LethalChecker(gs)
    enemy = [{"kind": "minion", "entity_id": 50, "atk": 0, "health": 2}]
    fs = [{"kind": "minion", "entity_id": 60, "atk": 3, "health": 5,
           "attacks_left": 1, "can_face": False, "rush": True}]
    lc._rush_clear_before_random(enemy, fs, [_random_step()])
    assert not [m for m in enemy if m["health"] > 0]
    assert fs[0]["attacks_left"] == 0


def test_rush_clear_skipped_without_random_or_with_taunt():
    gs = _gs(10)
    lc = LethalChecker(gs)
    fs = [{"kind": "minion", "entity_id": 60, "atk": 3, "health": 5,
           "attacks_left": 1, "can_face": False, "rush": True}]
    enemy = [{"kind": "minion", "entity_id": 50, "atk": 0, "health": 2}]
    lc._rush_clear_before_random(enemy, fs, [])
    assert enemy[0]["health"] == 2
    enemy = [
        {"kind": "minion", "entity_id": 50, "atk": 0, "health": 2},
        {"kind": "minion", "entity_id": 51, "atk": 1, "health": 9, "taunt": True},
    ]
    lc._rush_clear_before_random(enemy, fs, [_random_step()])
    assert enemy[0]["health"] == 2


def test_rush_clear_does_not_use_chargers():
    """能打脸的随从不拿来清场（打脸更值）。"""
    gs = _gs(10)
    lc = LethalChecker(gs)
    enemy = [{"kind": "minion", "entity_id": 50, "atk": 0, "health": 2}]
    fs = [{"kind": "minion", "entity_id": 60, "atk": 3, "health": 5,
           "attacks_left": 1, "can_face": True}]
    lc._rush_clear_before_random(enemy, fs, [_random_step()])
    assert enemy[0]["health"] == 2 and fs[0]["attacks_left"] == 1


# ---------------------------------------------------------------- 奥丁

def test_odyn_active_detects_player_enchant():
    gs = _gs(10)
    assert not odyn_active(gs, 1)
    _odyn(gs)
    assert odyn_active(gs, 1)
    assert not odyn_active(gs, 2)


def test_warrior_armor_hero_power_only_counts_with_odyn():
    """全副武装 2 甲：没有奥丁不影响斩杀；有奥丁时武器这一刀 +2。"""
    gs = _gs(5, mana=2)
    w = _weapon(gs, 17, 1, "W3", 3)
    w.atk = 3
    w.tags["ATK"] = 3
    _hero_power(gs, 71, 1, "HERO_01bp", 2)
    face, _ = _lethal(gs)
    assert face == 3, face
    _odyn(gs)
    face, prob = _lethal(gs)
    assert face == 5 and prob >= 0.95, face


def test_odyn_smith_hammer_armor_sanitize_line():
    """实战 T21：匠人之锤（手牌）+ 全副武装 + 清理污染（已锻造）= 3 + 4 + 2 + 3 = 12 ≥ 11。"""
    gs = _gs(11, mana=10)
    _odyn(gs)
    _hand_weapon(gs, 63, "TTN_467", 3, 4, 4)
    _hand_spell(gs, 40, 1, "YOG_502t", 4)
    _hero_power(gs, 71, 1, "HERO_01bp", 2)
    face, prob = _lethal(gs)
    assert face >= 11 and prob >= 0.95, (face, prob)


def test_odyn_equipped_smith_hammer_adds_armor_to_swing():
    gs = _gs(7, mana=0)
    w = _weapon(gs, 17, 1, "TTN_467", 3)
    w.atk = 3
    w.tags["ATK"] = 3
    face, _ = _lethal(gs)
    assert face == 3, face
    _odyn(gs)
    face, prob = _lethal(gs)
    assert face == 7 and prob >= 0.95, face


def test_pure_armor_spell_needs_odyn():
    """盾牌格挡（5 甲）：无奥丁不进搜索；有奥丁时英雄本回合 +5 攻。"""
    gs = _gs(8, mana=2)
    w = _weapon(gs, 17, 1, "W3", 3)
    w.atk = 3
    w.tags["ATK"] = 3
    _hand_spell(gs, 30, 1, "EX1_606", 2)
    face, _ = _lethal(gs)
    assert face == 3, face
    _odyn(gs)
    face, prob = _lethal(gs)
    assert face == 8 and prob >= 0.95, face


def test_equip_keeps_hero_attack_bonus():
    """先加英雄攻击再装武器：英雄本回合的攻击力叠到武器这一刀上。"""
    fighters = [{"kind": "hero", "atk": 3, "health": 30, "attacks_left": 1, "can_face": True}]
    _equip(fighters, 3, 4, "TTN_467")
    weapons = [f for f in fighters if f.get("kind") == "weapon"]
    assert len(weapons) == 1 and weapons[0]["atk"] == 6, fighters
