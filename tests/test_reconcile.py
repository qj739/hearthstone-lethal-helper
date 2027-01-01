#!/usr/bin/env python3
"""过程中对账：我方动作的模拟预测 vs 日志实际结果。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.power_parser import GameState  # noqa: E402
from hdt_python.reconcile import ActionReconciler  # noqa: E402
from test_spell_board import _hand_spell, _hero, _minion  # noqa: E402

GS = "D 12:00:00.0000000 GameState.DebugPrintPower() - "
END = GS + "BLOCK_END\n"
DEATHS = GS + "BLOCK_START BlockType=DEATHS Entity=GameEntity EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n"


def _gs() -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=10)
    _hero(gs, 2, 2)
    return gs


def _entity(name, eid, zone, card_id, player, pos=1):
    return (f"[entityName={name} id={eid} zone={zone} zonePos={pos} "
            f"cardId={card_id} player={player}]")


def _play(eid, card_id, target=None, player=1):
    tgt = target if target else "0"
    return (GS + f"BLOCK_START BlockType=PLAY Entity={_entity('x', eid, 'HAND', card_id, player)} "
            f"EffectCardId= EffectIndex=0 Target={tgt} SubOption=-1 \n")


def _attack(eid, target):
    return (GS + f"BLOCK_START BlockType=ATTACK Entity={_entity('x', eid, 'PLAY', 'M', 1)} "
            f"EffectCardId= EffectIndex=0 Target={target} SubOption=-1 \n")


def _trigger(name, eid, zone, card_id, player):
    return (GS + "    BLOCK_START BlockType=TRIGGER Entity="
            + _entity(name, eid, zone, card_id, player)
            + " EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n")


OPP_HERO = _entity("Opp", 2, "PLAY", "HERO_08", 2, pos=0)


def _rec(gs, tmp_path=None):
    return ActionReconciler(gs, report_dir=tmp_path, write_reports=tmp_path is not None)


def test_fireball_face_matches():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 6  # 日志：对手英雄受到 6 点伤害
    rec.on_line(END)
    rec.flush()
    assert rec.stats["checked"] == 1 and rec.stats["matched"] == 1, rec.stats


def test_comparison_waits_for_deaths_block():
    """动作块结束后不立刻比较；后面紧跟 DEATHS 时等它结束。"""
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(END)
    assert rec.stats["checked"] == 0  # 还在等
    rec.on_line(DEATHS)
    gs.get_entity(2).damage = 6
    rec.on_line(END)
    # 死亡结算后先记下快照，等下一个顶层块（可能是对手亡语）再比较
    gs.get_entity(2).damage = 0  # 之后的零散变化不算本动作
    rec.flush()
    assert rec.stats["matched"] == 1, rec.stats


def test_enemy_deathrattle_block_after_deaths_is_waited_for():
    """死亡结算后另起的对手亡语块（瓦格里勇士「其他瓦格里 +1/+1」）也归本动作，并登记为对手牌触发。"""
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(END)
    rec.on_line(DEATHS)
    rec.on_line(END)
    valk = _entity("瓦格里勇士", 71, "PLAY", "TTN_470t", 2)
    rec.on_line(GS + f"BLOCK_START BlockType=TRIGGER Entity={valk} EffectCardId= EffectIndex=0 "
                "Target=0 SubOption=-1 TriggerKeyword=DEATHRATTLE\n")
    gs.get_entity(2).damage = 6  # 亡语块里才结算完
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_hero_weapon_triggers_before_deaths_are_waited_for():
    """英雄挥武器：玩家触发块（掉耐久）和武器攻击后触发排在死亡结算前面，仍等死亡结算和对手亡语。"""
    gs = _gs()
    w = gs.get_entity(17)
    w.cardtype = "WEAPON"; w.controller = 1; w.zone = "PLAY"; w.card_id = "VAC_921"
    w.tags.update({"ZONE": "PLAY", "ATK": 3, "DURABILITY": 3, "CARDTYPE": "WEAPON"})
    hero_eid = gs.get_hero(1).entity_id
    rec = _rec(gs)
    pending = {"kind": "ATTACK", "actor_eid": hero_eid}
    rec._awaiting = pending
    player_trig = GS + ("BLOCK_START BlockType=TRIGGER Entity=LocalPlayer#0001 EffectCardId= "
                        "EffectIndex=-1 Target=0 SubOption=-1 TriggerKeyword=TAG_NOT_SET\n")
    weapon_trig = GS + (f"BLOCK_START BlockType=TRIGGER Entity={_entity('沙滩排槌', 17, 'PLAY', 'VAC_921', 1, 0)} "
                        "EffectCardId= EffectIndex=0 Target=0 SubOption=-1 TriggerKeyword=TAG_NOT_SET\n")
    assert rec._is_hero_attack_followup(player_trig.split(GS, 1)[1].strip())
    assert rec._is_hero_attack_followup(weapon_trig.split(GS, 1)[1].strip())
    # 随从攻击不适用
    rec._awaiting = {"kind": "ATTACK", "actor_eid": 999}
    assert not rec._is_hero_attack_followup(weapon_trig.split(GS, 1)[1].strip())
    rec._awaiting = None


def test_next_non_deaths_block_flushes():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 6
    rec.on_line(END)
    rec.on_line(_play(70, "XXX", None, player=2))  # 下一个最外层块不是 DEATHS
    assert rec.stats["matched"] == 1, rec.stats


def test_fireball_face_mismatch_reported(tmp_path):
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs, tmp_path)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 4  # 实际只打了 4（例如模拟没算对某个减伤效果）
    rec.on_line(END)
    rec.flush()
    assert rec.stats["mismatched"] == 1, rec.stats
    diff = rec.mismatches[0]["diffs"][0]
    assert diff["field"] == "enemy_hero_damage"
    assert (diff["predicted"], diff["actual"]) == (6, 4)
    reports = sorted(tmp_path.glob("recon_*_*.json"))
    assert len(reports) == 1
    data = json.loads(reports[0].read_text(encoding="utf-8"))
    assert data["card_id"] == "CS2_029" and data["status"] == "pending"
    assert data["attribution"] == "我方动作"


def test_same_mismatch_is_deduplicated_in_index(tmp_path):
    gs = _gs()
    rec = _rec(gs, tmp_path)
    for eid in (30, 31):
        _hand_spell(gs, eid, 1, "CS2_029", 4)
        rec.on_line(_play(eid, "CS2_029", OPP_HERO))
        gs.get_entity(2).damage += 4
        rec.on_line(END)
    rec.flush()
    index = json.loads((tmp_path / "recon_index.json").read_text(encoding="utf-8"))
    assert len(index) == 1
    (row,) = index.values()
    assert row["count"] == 2 and row["card_id"] == "CS2_029"
    stats_path = rec.flush_stats()
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    assert stats["CS2_029"]["checked"] == 2 and stats["CS2_029"]["mismatched"] == 2


def test_overkill_on_lethal_is_not_a_mismatch():
    """对手只剩 1 血时火球打脸：实际只掉 1，已经斩杀，不算错。"""
    gs = _gs()
    gs.get_entity(2).damage = 29
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 30
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_spell_on_enemy_minion_matches():
    gs = _gs()
    _minion(gs, 20, 2, 3, 5, card_id="E35")
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", _entity("E35", 20, "PLAY", "E35", 2)))
    gs.get_entity(20).damage = 6  # 3/5 被火球打死（死亡结算在之后的 DEATHS 块）
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_minion_attack_minion_matches():
    gs = _gs()
    m = _minion(gs, 10, 1, 4, 4, card_id="M44")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    _minion(gs, 20, 2, 2, 3, card_id="E23")
    rec = _rec(gs)
    rec.on_line(_attack(10, _entity("E23", 20, "PLAY", "E23", 2)))
    gs.get_entity(20).damage = 4
    gs.get_entity(10).damage = 2
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_attack_counter_damage_mismatch():
    gs = _gs()
    m = _minion(gs, 10, 1, 4, 4, card_id="M44")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    _minion(gs, 20, 2, 2, 3, card_id="E23")
    rec = _rec(gs)
    rec.on_line(_attack(10, _entity("E23", 20, "PLAY", "E23", 2)))
    gs.get_entity(20).damage = 4
    gs.get_entity(10).damage = 3  # 实际反击 3（模拟按 2 攻算）
    rec.on_line(END)
    rec.flush()
    assert rec.stats["mismatched"] == 1
    fields = {d["field"] for d in rec.mismatches[0]["diffs"]}
    assert "attacker_health" in fields and "friendly_health_sum" in fields


def test_poisonous_kill_resolved_in_deaths_block():
    """剧毒：动作块内只掉 1 血并标记 TO_BE_DESTROYED，DEATHS 里才进坟场（脆弱的食尸鬼）。"""
    gs = _gs()
    g = _minion(gs, 10, 1, 1, 1, card_id="HERO_11bpt")
    g.tags["NUM_TURNS_IN_PLAY"] = 1
    g.tags["POISONOUS"] = 1
    _minion(gs, 20, 2, 3, 5, card_id="TIME_002")
    rec = _rec(gs)
    target = _entity("永世巫师", 20, "PLAY", "TIME_002", 2)
    rec.on_line(_attack(10, target))
    rec.on_line(GS + f"        TAG_CHANGE Entity={target} tag=TO_BE_DESTROYED value=1 \n")
    rec.on_line(GS + f"    TAG_CHANGE Entity={target} tag=TO_BE_DESTROYED value=0 \n")
    gs.get_entity(20).damage = 1
    gs.get_entity(10).damage = 3
    rec.on_line(END)
    rec.on_line(DEATHS)
    for eid in (20, 10):
        gs.get_entity(eid).zone = "GRAVEYARD"
        gs.get_entity(eid).tags["ZONE"] = "GRAVEYARD"
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_poisonous_without_deaths_block_uses_destroy_mark():
    gs = _gs()
    g = _minion(gs, 10, 1, 1, 4, card_id="TIME_045")
    g.tags["NUM_TURNS_IN_PLAY"] = 1
    g.tags["POISONOUS"] = 1
    _minion(gs, 20, 2, 3, 8, card_id="T38")
    rec = _rec(gs)
    target = _entity("x", 20, "PLAY", "T38", 2)
    rec.on_line(_attack(10, target))
    rec.on_line(GS + f"        TAG_CHANGE Entity={target} tag=TO_BE_DESTROYED value=1 \n")
    gs.get_entity(20).damage = 1
    gs.get_entity(10).damage = 3
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_reborn_enemy_counts_as_dead():
    """复生：模拟原地复活；游戏里原实体进坟场、复生体是新实体（奔袭侏儒打振翅蝶）。"""
    gs = _gs()
    a = _minion(gs, 10, 1, 1, 1, card_id="WW_368t")
    a.tags["NUM_TURNS_IN_PLAY"] = 1
    t = _minion(gs, 20, 2, 1, 1, card_id="TIME_058")
    t.tags["REBORN"] = 1
    rec = _rec(gs)
    rec.on_line(_attack(10, _entity("振翅蝶", 20, "PLAY", "TIME_058", 2)))
    gs.get_entity(20).damage = 1
    gs.get_entity(10).damage = 1
    rec.on_line(END)
    rec.on_line(DEATHS)
    for eid in (20, 10):
        gs.get_entity(eid).zone = "GRAVEYARD"
        gs.get_entity(eid).tags["ZONE"] = "GRAVEYARD"
    _minion(gs, 21, 2, 1, 1, card_id="TIME_058")  # 复生出来的新实体
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_opponent_trigger_not_counted_against_our_card(tmp_path):
    """对手随从触发加护甲：不一致归为「对手牌触发」，不计入火球术的错误次数。"""
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs, tmp_path)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(_trigger("虚翼龙鹰", 40, "PLAY", "BE_222t", 2))
    rec.on_line(GS + "    BLOCK_END\n")
    gs.get_entity(2).damage = 6
    gs.get_entity(2).tags["ARMOR"] = 3  # 对手获得 3 点护甲
    rec.on_line(END)
    rec.flush()
    assert rec.stats["mismatched"] == 0
    assert rec.stats["mismatched_opponent_trigger"] == 1
    assert rec.per_card["CS2_029"]["mismatched"] == 0
    assert rec.per_card["BE_222t"]["suspect_opponent_trigger"] == 1
    assert rec.mismatches[0]["attribution"] == "对手牌触发"


def test_summon_that_cannot_attack_is_not_compared():
    """地标/亡语/嘲讽召唤等本回合不能攻击，不影响斩杀：模拟没召唤也不算不一致。"""
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 6
    _minion(gs, 50, 1, 2, 3, taunt=True, card_id="BE_013t5")  # 日志里多出一个 2/3 嘲讽
    rec.on_line(END)
    rec.flush()
    assert rec.stats["matched"] == 1, (rec.stats, rec.mismatches)


def test_charge_summon_attack_still_compared():
    """本回合能攻击的召唤（冲锋，如 DK 食尸鬼）仍要对账：攻击力不同照样报出来。"""
    gs = _gs()
    rec = _rec(gs)
    pending = {
        "before": {"enemy": {}, "friendly": {}, "board_ids": [], "opp_hero_eff_hp": 30},
        "pre_reborn_used": set(),
    }
    fighters = [
        {"kind": "minion", "entity_id": None, "card_id": "HERO_11bpt", "atk": 1,
         "health": 1, "attacks_left": 1},
        {"kind": "minion", "entity_id": None, "card_id": "BE_013t5", "atk": 2,
         "health": 3, "attacks_left": 0},  # 嘲讽召唤：不计入
    ]
    pred = rec._prediction_from_sim(pending, fighters, [], 0, body_card_id=None)
    assert (pred["new_friendly_count"], pred["new_friendly_atk_sum"]) == (1, 1)
    ghoul = _minion(gs, 60, 1, 2, 1, card_id="HERO_11bpt")  # 实际 2 攻（全局光环 +1）
    ghoul.tags["CHARGE"] = 1
    rec._actor_eid = None
    actual = rec._observe({**pending["before"], "_to_be_destroyed": set()})
    assert (actual["new_friendly_count"], actual["new_friendly_atk_sum"]) == (1, 2)


def test_opponent_secret_trigger_skips():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(_trigger("寒冰屏障", 60, "SECRET", "EX1_295", 2))
    rec.on_line(GS + "    BLOCK_END\n")
    rec.on_line(END)
    rec.flush()
    assert rec.stats["skip:secret"] == 1 and rec.stats["checked"] == 0


def test_hidden_opponent_secret_trigger_skips():
    """未揭示的奥秘实体名是 "UNKNOWN ENTITY [cardType=INVALID]"，内嵌括号也要能识别。"""
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(GS + "    BLOCK_START BlockType=TRIGGER Entity=[UNKNOWN ENTITY [cardType=INVALID] "
                "id=60 zone=SECRET zonePos=0 cardId= player=2] EffectCardId= EffectIndex=0 "
                "Target=0 SubOption=-1 TriggerKeyword=SECRET \n")
    rec.on_line(GS + "    BLOCK_END\n")
    rec.on_line(END)
    rec.flush()
    assert rec.stats["skip:secret"] == 1 and rec.stats["checked"] == 0


def test_nested_friendly_triggers_are_recorded():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(_trigger("法术迸发随从", 11, "PLAY", "SCH_X", 1))
    rec.on_line(GS + "    BLOCK_END\n")
    gs.get_entity(2).damage = 7  # 额外 1 点来自其他卡触发
    rec.on_line(END)
    rec.flush()
    assert rec.stats["mismatched"] == 1
    assert rec.mismatches[0]["other_triggers"] == ["SCH_X"]


def test_opponent_actions_ignored():
    gs = _gs()
    rec = _rec(gs)
    rec.on_line(_play(70, "CS2_029", None, player=2))
    rec.on_line(END)
    rec.flush()
    assert rec.stats["actions"] == 0


def test_unmodeled_card_skipped():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_023", 3)  # 奥术智慧：过牌，无斩杀相关效果
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_023"))
    rec.on_line(END)
    rec.flush()
    assert rec.stats["skip:unmodeled"] == 1 and rec.stats["checked"] == 0


def test_full_game_log_saved_at_game_end(tmp_path):
    """报告时日志只存到当时；对局结束要用完整日志覆盖，才能看到结局（打没打死、剩几血）。"""
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs, tmp_path)
    rec.on_line(GS + "CREATE_GAME \n")
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 4
    rec.on_line(END)
    rec.flush()
    logs = list(tmp_path.glob("recon_game_*.log"))
    assert len(logs) == 1
    assert "PLAYSTATE value=WON" not in logs[0].read_text(encoding="utf-8")
    rec.on_line(GS + "TAG_CHANGE Entity=LocalPlayer#0001 tag=PLAYSTATE value=WON \n")
    rec.save_full_game_log()  # 对局结束
    assert "PLAYSTATE value=WON" in logs[0].read_text(encoding="utf-8")


def test_no_game_log_written_without_reports(tmp_path):
    gs = _gs()
    rec = _rec(gs, tmp_path)
    rec.on_line(GS + "CREATE_GAME \n")
    rec.on_line(GS + "TAG_CHANGE Entity=GameEntity tag=TURN value=3 \n")
    assert rec.save_full_game_log() is None
    assert not list(tmp_path.glob("recon_game_*.log"))
