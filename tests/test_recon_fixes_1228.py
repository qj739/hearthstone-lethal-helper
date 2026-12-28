#!/usr/bin/env python3
"""2026-12-28 对账不一致修复的回归测试（lethal_misses_1228 回放出的 16 个我方不一致）。"""
import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hdt_python.spell_board as sb  # noqa: E402
from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState, PowerLogParser  # noqa: E402
from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _hand_minion, _hand_spell, _minion  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


def _seq(gs, card, *, single_play=False):
    lc = LethalChecker(gs)
    fighters = lc._build_fighters(gs.get_overlay_board(1), 1)
    enemy = lc._build_enemy_minion_states(1)
    defn = sb.get_board_spell_def(card.card_id)
    res, _hp, _mana = sb.apply_spell_sequence_with_meta(
        enemy, fighters, [(defn, card.cost, card)], gs=gs, player_id=1, single_play=single_play,
    )
    return res, fighters, enemy


def test_drink_single_play_only_one_cup():
    """麦芽岩浆：对账只结算这一杯（1 伤），斩杀模拟仍可连喝三杯。"""
    gs = _gs(30, mana=10)
    card = _hand_spell(gs, 30, 1, "VAC_323", 2)
    res, _f, _e = _seq(gs, card, single_play=True)
    assert res.direct_face_damage == 1
    res, _f, _e = _seq(gs, card)
    assert res.direct_face_damage == 3


def test_wound_prey_summons_rush_hyena():
    gs = _gs(30, mana=1)
    card = _hand_spell(gs, 30, 1, "CORE_BAR_801", 1)
    _res, fighters, _e = _seq(gs, card)
    hy = [f for f in fighters if f.get("card_id") == "BAR_035t"]
    assert len(hy) == 1 and hy[0]["atk"] == 1 and hy[0]["attacks_left"] == 1 and not hy[0]["can_face"]


def test_floating_lessons_buffs_double_cost():
    """漂浮教程（1 费）：+2/+2，2/2 变 4/4 打 4 血斩杀。"""
    gs = _gs(4, mana=1)
    _ready(gs, 10, 2, 2)
    card = _hand_spell(gs, 30, 1, "BE_094", 1)
    card.tags["COST"] = 1
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_forced_friendly_target_damage_spell_hits_own_minion():
    """灵界打击点了自己的随从：对账按实际目标结算。"""
    gs = _gs(30, mana=4)
    _ready(gs, 10, 2, 1)
    _ready(gs, 11, 2, 4)
    card = _hand_spell(gs, 30, 1, "RLK_024", 4)
    with sb.spell_target_plan(sb.SpellTargetPlan({30: 10})) as plan:
        _res, fighters, _e = _seq(gs, card)
    assert 30 in plan.used
    alive = {f["entity_id"] for f in fighters if f.get("kind") == "minion" and f["health"] > 0}
    assert alive == {11}


def test_draconic_delicacy_takes_one_damage_at_a_time():
    att = {"kind": "minion", "card_id": "VAC_527", "atk": 6, "health": 5, "attacks_left": 1}
    tgt = {"kind": "minion", "card_id": "X", "atk": 4, "health": 5}
    LethalChecker._apply_single_attack_core(att, tgt)
    assert att["health"] == 4 and tgt["health"] == -1
    # 被攻击方是龙族美餐：也只掉 1
    att2 = {"kind": "minion", "card_id": "Y", "atk": 6, "health": 9, "attacks_left": 1}
    tgt2 = {"kind": "minion", "card_id": "VAC_527", "atk": 6, "health": 6}
    LethalChecker._apply_single_attack_core(att2, tgt2)
    assert tgt2["health"] == 5


def test_battlecry_can_target_elusive_taunt():
    """日斑巨龙快枪 6 伤点死扰魔嘲讽（扰魔只挡法术），7/7 打 7 血斩杀。"""
    gs = _gs(7, mana=6)
    _ready(gs, 10, 7, 7)
    t = _minion(gs, 20, 2, 2, 6, taunt=True, card_id="DEEP_006")
    t.tags["ELUSIVE"] = 1
    card = _hand_minion(gs, 30, 1, 6, 6, 6, card_id="WW_434")
    card.tags["BATTLECRY"] = 1
    card.tags["POWERED_UP"] = 1
    face, prob = _lethal(gs)
    assert face >= 7 and prob >= 0.95, (face, prob)


def test_destroy_all_skips_dormant():
    from hdt_python.battlecry_p0 import _destroy_all_other_minions

    taunts = [
        {"kind": "minion", "entity_id": 1, "health": 12, "atk": 3, "dormant": True},
        {"kind": "minion", "entity_id": 2, "health": 6, "atk": 4},
    ]
    _destroy_all_other_minions(taunts, [])
    hp = {t["entity_id"]: t["health"] for t in taunts}
    assert hp.get(1) == 12 and hp.get(2, 0) <= 0


def test_constellar_spellburst_doubles_attack():
    gs = _gs(30, mana=2)
    m = _ready(gs, 10, 2, 7, card_id="GDB_860")
    m.tags["SPELLBURST"] = 1
    card = _hand_spell(gs, 30, 1, "VAC_323", 2)
    _res, fighters, _e = _seq(gs, card, single_play=True)
    assert next(f for f in fighters if f.get("entity_id") == 10)["atk"] == 4


def test_lashing_essence_echoes_on_next_shadow_spell():
    """抽笞精华：下一张暗影法术再随机打一个敌人 3（空场即打脸）。"""
    gs = _gs(30, mana=2)
    gs.player_ids[50] = 1
    e = gs.get_entity(60)
    e.cardtype = "ENCHANTMENT"
    e.card_id = "BE_223e"
    e.zone = "PLAY"
    e.tags.update({"ZONE": "PLAY", "ATTACHED": 50})
    card = _hand_spell(gs, 30, 1, "BE_724", 2)  # 孵化（暗影）
    assert sb.lashing_essence_count(gs, 1) == 1
    res, _f, _e = _seq(gs, card, single_play=True)
    assert res.direct_face_damage == 3


GS = "D 00:00:00.0000000 GameState.DebugPrintPower() - "
SHADE = "[entityName=畸变之影 id=145 zone=PLAY zonePos=1 cardId=TIME_610t2 player=2]"


def test_rewind_drops_stale_tags_of_recreated_minion():
    """昨日之影回溯：回溯前随机到的扰魔不能留到重新生成的同一实体上。"""
    gs = GameState()
    gs.in_game = True
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    parser = PowerLogParser("dummy.log", gs)
    created = [
        GS + "    FULL_ENTITY - Creating ID=145 CardID=TIME_610t2",
        GS + "        tag=CONTROLLER value=2",
        GS + "        tag=CARDTYPE value=MINION",
        GS + "        tag=ATK value=3",
        GS + "        tag=HEALTH value=2",
        GS + "        tag=ZONE value=PLAY",
    ]
    lines = created + [
        GS + "    TAG_CHANGE Entity=145 tag=ELUSIVE value=1 ",
        GS + "BLOCK_START BlockType=GAME_RESET Entity=GameEntity EffectIndex=0 Target=0 SubOption=-1",
        GS + "    RESET_GAME",
        GS + "BLOCK_END",
        GS + f"    FULL_ENTITY - Updating {SHADE} CardID=TIME_610t2",
        GS + "        tag=CONTROLLER value=2",
        GS + "        tag=CARDTYPE value=MINION",
        GS + "        tag=ATK value=3",
        GS + "        tag=HEALTH value=2",
        GS + "        tag=ZONE value=PLAY",
        GS + f"    TAG_CHANGE Entity={SHADE} tag=DIVINE_SHIELD value=1 ",
    ]
    with contextlib.redirect_stdout(io.StringIO()):
        for ln in lines:
            parser.process_line(ln)
    shade = gs.get_entity(145)
    assert int(shade.tags.get("ELUSIVE", 0) or 0) == 0
    assert int(shade.tags.get("DIVINE_SHIELD", 0) or 0) == 1
    assert shade.tags.get("ZONE") == "PLAY"


# ---------------------------------------------------------------- 对手亡语 / 受伤触发（2026-12-28 第二批）
def _enemy(gs, eid, cid, atk, hp, *, taunt=True):
    return _minion(gs, eid, 2, atk, hp, taunt=taunt, card_id=cid)


def test_ice_sculpture_deathrattle_armor_blocks_lethal():
    """冰雕亡语 +4 甲：解掉它后 10 攻打不死 10 血（原先误报 100%）。"""
    gs = _gs(10, mana=0)
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 10, 10)
    _enemy(gs, 40, "VAC_305t", 2, 2)
    _face, prob = _lethal(gs)
    assert prob == 0.0
    gs = _gs(6, mana=0)  # 6 血 + 4 甲 = 10：刚好够
    _ready(gs, 10, 2, 2)
    _ready(gs, 11, 10, 10)
    _enemy(gs, 40, "VAC_305t", 2, 2)
    _face, prob = _lethal(gs)
    assert prob >= 0.95


def test_frigid_winter_vs_four_ice_sculptures_not_lethal():
    """冷酷严冬清 4 个冰雕：对手 +16 甲，2 血也打不死。"""
    gs = _gs(2, mana=4)
    for i in range(4):
        _enemy(gs, 40 + i, "VAC_305t", 2, 2)
    _hand_spell(gs, 70, 1, "RLK_709", 4)
    _face, prob = _lethal(gs)
    assert prob == 0.0


def test_alloy_advisor_gains_armor_when_damaged():
    """合金顾问每次受伤 +3 甲：6 攻打死它后对手 10 血 +3 甲，10 攻不够。"""
    gs = _gs(10, mana=0)
    _ready(gs, 10, 6, 6)
    _ready(gs, 11, 10, 10)
    _enemy(gs, 40, "WORK_023", 2, 6)
    _face, prob = _lethal(gs)
    assert prob == 0.0


def test_friendly_minion_deathrattle_armor_not_given_to_opponent():
    """我方硬壳甲虫攻击死亡：亡语护甲加给我方，不能算成对手加甲。"""
    att = {"kind": "minion", "entity_id": 10, "card_id": "CORE_LOOT_413", "atk": 3, "health": 1,
           "attacks_left": 1}
    tgt = {"kind": "minion", "entity_id": 40, "card_id": "X", "atk": 4, "health": 2}
    enemy = [tgt]
    fighters = [att]
    LethalChecker(_gs(30))._apply_single_attack(att, tgt, enemy_board=enemy, fighters=fighters)
    from hdt_python.deathrattle import sim_armor_gain

    assert sim_armor_gain(enemy) == 0


def test_obsidian_statue_deathrattle_destroys_one_of_ours():
    from hdt_python.deathrattle import on_minion_died

    dead = {"kind": "minion", "entity_id": 40, "card_id": "CORE_ICC_214", "atk": 4, "health": 0}
    fighters = [
        {"kind": "minion", "entity_id": 10, "atk": 3, "health": 3, "attacks_left": 1},
        {"kind": "minion", "entity_id": 11, "atk": 2, "health": 2, "attacks_left": 1},
    ]
    res = on_minion_died(dead, [dead], fighters)
    assert res.uses_random
    assert sum(1 for f in fighters if f["health"] > 0) == 1


def test_defile_repeats_while_minions_survive():
    """邪爆：有随从存活就再炸一轮（每轮 1 份残骸），残骸够时双方随从全清。"""
    gs = _gs(30, mana=5)
    gs.get_entity(1).tags["CORPSES"] = 10
    _ready(gs, 10, 2, 2)
    _enemy(gs, 40, "M40", 5, 5, taunt=False)
    _enemy(gs, 41, "M41", 8, 8, taunt=False)
    card = _hand_spell(gs, 30, 1, "CORE_RLK_035", 5)
    _res, fighters, enemy = _seq(gs, card)
    assert all(int(t.get("health", 0) or 0) <= 0 for t in enemy if t.get("kind") == "minion")
    assert all(int(f.get("health", 0) or 0) <= 0 for f in fighters if f.get("kind") == "minion")
