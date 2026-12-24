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
    assert rec.stats["checked"] == 1 and rec.stats["matched"] == 1, rec.stats


def test_fireball_face_mismatch_reported(tmp_path):
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs, tmp_path)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    gs.get_entity(2).damage = 4  # 实际只打了 4（例如模拟没算对某个减伤效果）
    rec.on_line(END)
    assert rec.stats["mismatched"] == 1, rec.stats
    diff = rec.mismatches[0]["diffs"][0]
    assert diff["field"] == "enemy_hero_damage"
    assert (diff["predicted"], diff["actual"]) == (6, 4)
    reports = sorted(tmp_path.glob("recon_*_*.json"))
    assert len(reports) == 1
    data = json.loads(reports[0].read_text(encoding="utf-8"))
    assert data["card_id"] == "CS2_029" and data["status"] == "pending"


def test_same_mismatch_is_deduplicated_in_index(tmp_path):
    gs = _gs()
    rec = _rec(gs, tmp_path)
    for eid in (30, 31):
        _hand_spell(gs, eid, 1, "CS2_029", 4)
        rec.on_line(_play(eid, "CS2_029", OPP_HERO))
        gs.get_entity(2).damage += 4
        rec.on_line(END)
    index = json.loads((tmp_path / "recon_index.json").read_text(encoding="utf-8"))
    assert len(index) == 1
    (row,) = index.values()
    assert row["count"] == 2 and row["card_id"] == "CS2_029"
    stats_path = rec.flush_stats()
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    assert stats["CS2_029"]["checked"] == 2 and stats["CS2_029"]["mismatched"] == 2


def test_spell_on_enemy_minion_matches():
    gs = _gs()
    _minion(gs, 20, 2, 3, 5, card_id="E35")
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", _entity("E35", 20, "PLAY", "E35", 2)))
    gs.get_entity(20).damage = 6  # 3/5 被火球打死（死亡结算在之后的 DEATHS 块）
    rec.on_line(END)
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
    assert rec.stats["mismatched"] == 1
    fields = {d["field"] for d in rec.mismatches[0]["diffs"]}
    assert "attacker_health" in fields and "friendly_health_sum" in fields


def test_opponent_secret_trigger_skips():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(GS + "    BLOCK_START BlockType=TRIGGER Entity="
                + _entity("寒冰屏障", 60, "SECRET", "EX1_295", 2)
                + " EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n")
    rec.on_line(GS + "    BLOCK_END\n")
    rec.on_line(END)
    assert rec.stats["skip:secret"] == 1 and rec.stats["checked"] == 0


def test_nested_friendly_triggers_are_recorded():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_029", OPP_HERO))
    rec.on_line(GS + "    BLOCK_START BlockType=TRIGGER Entity="
                + _entity("法术迸发随从", 11, "PLAY", "SCH_X", 1)
                + " EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n")
    rec.on_line(GS + "    BLOCK_END\n")
    gs.get_entity(2).damage = 7  # 额外 1 点来自其他卡触发
    rec.on_line(END)
    assert rec.stats["mismatched"] == 1
    assert rec.mismatches[0]["other_triggers"] == ["SCH_X"]


def test_opponent_actions_ignored():
    gs = _gs()
    rec = _rec(gs)
    rec.on_line(_play(70, "CS2_029", None, player=2))
    rec.on_line(END)
    assert rec.stats["actions"] == 0


def test_unmodeled_card_skipped():
    gs = _gs()
    _hand_spell(gs, 30, 1, "CS2_023", 3)  # 奥术智慧：过牌，无斩杀相关效果
    rec = _rec(gs)
    rec.on_line(_play(30, "CS2_023"))
    rec.on_line(END)
    assert rec.stats["skip:unmodeled"] == 1 and rec.stats["checked"] == 0
