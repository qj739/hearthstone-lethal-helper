#!/usr/bin/env python3
"""漏斩审计：按回合记录提示、回合初漏算判定、浮层「报漏」手动上报。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hdt_python.lethal_miss_audit as audit  # noqa: E402
from hdt_python.lethal_miss_audit import (  # noqa: E402
    LOCAL_PLACEHOLDER,
    OPPONENT_PLACEHOLDER,
    LethalMissAuditor,
    _judge_miss,
    anonymize_lines,
    trim_current_game_lines,
    write_manual_report,
)
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hand_spell, _hero, _minion  # noqa: E402
from tools.analyze_user_logs_lethal import new_cards_played_in_turn  # noqa: E402

GS = "D 12:00:00.0000000 GameState.DebugPrintPower() - "


def _snap(lethal, overlay, hp):
    return SimpleNamespace(lethal=lethal, overlay=overlay, opp_hp=hp, prob=0.0, note="")


def _rep(ts, pk, new_cards):
    return SimpleNamespace(
        kill_turn_start=ts, pre_kill=pk, local_won=True, end_type="英雄击杀",
        note="", session="s", game_index=1, winner="", local_name="",
        final_judge="", new_cards_played=new_cards,
    )


# --- 回合初漏算：不能拿同一个算法当标准答案 -------------------------------------

def test_turn_start_miss_reported_when_cards_were_already_in_hand():
    """回合初算法没算出、斩杀前一刻算出，且打出的牌回合初都在手上 → 漏算。"""
    rep = _rep(_snap(False, 8, 12), _snap(True, 12, 12), new_cards=[])
    verdict, _diag = _judge_miss(rep, runtime_prompted=False, prompted_before_action=False)
    assert verdict and "回合初漏算" in verdict, verdict


def test_mid_turn_draw_not_reported():
    """用到了回合中抽到/发现的牌：确实是中途才成立，不报。"""
    rep = _rep(_snap(False, 8, 12), _snap(True, 12, 12), new_cards=[77])
    verdict, _diag = _judge_miss(rep, runtime_prompted=False, prompted_before_action=False)
    assert verdict is None


def test_new_cards_scan_from_log():
    lines = [
        GS + "TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION \n",
        # 回合初就在手里的火球（id=40）被打出
        GS + "BLOCK_START BlockType=PLAY Entity=[entityName=火球术 id=40 zone=HAND zonePos=1 "
             "cardId=CS2_029 player=1] EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n",
        # 回合中抽到 id=55 并打出
        GS + "    TAG_CHANGE Entity=[entityName=寒冰箭 id=55 zone=DECK zonePos=0 cardId=CS2_024 "
             "player=1] tag=ZONE value=HAND \n",
        GS + "BLOCK_START BlockType=PLAY Entity=[entityName=寒冰箭 id=55 zone=HAND zonePos=2 "
             "cardId=CS2_024 player=1] EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n",
        # 发现生成 id=88（FULL_ENTITY 进手）并打出
        GS + "        FULL_ENTITY - Creating ID=88 CardID=CS2_029\n",
        GS + "            tag=CONTROLLER value=1\n",
        GS + "            tag=ZONE value=HAND\n",
        GS + "BLOCK_START BlockType=PLAY Entity=[entityName=火球术 id=88 zone=HAND zonePos=3 "
             "cardId=CS2_029 player=1] EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n",
        # 对手打出的牌不算
        GS + "BLOCK_START BlockType=PLAY Entity=[entityName=x id=99 zone=HAND zonePos=1 "
             "cardId=X player=2] EffectCardId= EffectIndex=0 Target=0 SubOption=-1 \n",
    ]
    assert new_cards_played_in_turn(lines, 0, len(lines), 1) == [55, 88]
    assert new_cards_played_in_turn(lines, 0, 2, 1) == []


# --- 提示按回合记录 -------------------------------------------------------------

def test_prompt_flags_reset_each_local_turn():
    """前一回合红过一次，不能掩盖斩杀回合回合初没红。"""
    a = LethalMissAuditor()
    a.on_local_turn_start()
    a.note_overlay(prompt_lethal=True, show_lethal=True, has_lethal=True, face=10, opp_hp=10)
    assert a._turn_prompted_before_action
    a.on_local_action()
    a.on_local_turn_start()  # 下一个我方回合（斩杀回合）
    a.note_overlay(prompt_lethal=False, show_lethal=False, has_lethal=False, face=8, opp_hp=12)
    assert not a._turn_prompted_before_action
    assert not a._turn_had_prompt
    assert a._prompted_before_action  # 整局标记仍保留，供报告参考


def _card(gs, eid, pid, cardtype):
    e = gs.get_entity(eid)
    e.cardtype = cardtype
    e.controller = pid
    e.zone = "PLAY"
    e.tags["ZONE"] = "PLAY"
    return e


def test_hero_power_and_location_count_as_local_action():
    """法师先点火冲、DK 先召食尸鬼、先开地标：都算动手，之后才变红是「打一半才亮」。"""
    from hdt_python.lethal_miss_audit import is_local_action_tag

    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    my_hp = _card(gs, 50, 1, "HERO_POWER")
    opp_hp = _card(gs, 60, 2, "HERO_POWER")
    loc = _card(gs, 70, 1, "LOCATION")
    minion = _card(gs, 80, 1, "MINION")

    assert is_local_action_tag(gs, my_hp, "EXHAUSTED", 1)
    assert not is_local_action_tag(gs, my_hp, "EXHAUSTED", 0)  # 回合开始重置
    assert not is_local_action_tag(gs, opp_hp, "EXHAUSTED", 1)  # 对手的技能
    assert is_local_action_tag(gs, loc, "LOCATION_ACTION_COOLDOWN", 1)
    assert is_local_action_tag(gs, loc, "EXHAUSTED", 1)
    assert not is_local_action_tag(gs, minion, "EXHAUSTED", 1)  # 随从休整不是动手
    assert is_local_action_tag(gs, minion, "NUM_ATTACKS_THIS_TURN", 1)
    assert is_local_action_tag(gs, minion, "JUST_PLAYED", 1)


def test_hero_power_first_then_red_is_not_turn_start_prompt():
    """先点技能、之后才变红：不能记成「动手前已提示」。"""
    from hdt_python.lethal_miss_audit import is_local_action_tag

    gs = GameState()
    gs.local_player_id = 1
    hp = _card(gs, 50, 1, "HERO_POWER")
    a = LethalMissAuditor()
    a.on_local_turn_start()
    a.note_overlay(prompt_lethal=False, show_lethal=False, has_lethal=False, face=9, opp_hp=10)
    if is_local_action_tag(gs, hp, "EXHAUSTED", 1):
        a.on_local_action()
    a.note_overlay(prompt_lethal=True, show_lethal=True, has_lethal=True, face=10, opp_hp=10)
    assert a._turn_had_prompt
    assert not a._turn_prompted_before_action


# --- 浮层「报漏」手动上报 --------------------------------------------------------

def _scene_gs() -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    gs.player_names = {1: "RealMe#5678", 2: "RealOpp#1234"}
    _hero(gs, 1, 1, mana=6)
    opp = _hero(gs, 2, 2)
    opp.damage = 18
    _minion(gs, 10, 1, 4, 4)
    _minion(gs, 20, 2, 2, 3, taunt=True)
    _hand_spell(gs, 30, 1, "CS2_029", 4)
    return gs


def test_trim_and_anonymize_current_game(tmp_path):
    log = tmp_path / "Power.log"
    log.write_text(
        GS + "CREATE_GAME\n"
        + GS + "TAG_CHANGE Entity=RealMe#5678 tag=PLAYSTATE value=PLAYING\n"
        + GS + "CREATE_GAME\n"
        + GS + "TAG_CHANGE Entity=RealMe#5678 tag=CURRENT_PLAYER value=1\n"
        + GS + "TAG_CHANGE Entity=RealOpp#1234 tag=CURRENT_PLAYER value=0\n",
        encoding="utf-8",
    )
    lines = trim_current_game_lines(str(log))
    assert len(lines) == 3 and "CREATE_GAME" in lines[0]  # 只保留最后一局
    gs = _scene_gs()
    out = "".join(anonymize_lines(lines, gs))
    assert "RealMe" not in out and "RealOpp" not in out
    assert LOCAL_PLACEHOLDER in out and OPPONENT_PLACEHOLDER in out


def test_manual_report_writes_scene_and_log(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "miss_reports_dir", lambda: tmp_path)
    log = tmp_path / "Power.log"
    log.write_text(
        GS + "CREATE_GAME\n" + GS + "TAG_CHANGE Entity=RealMe#5678 tag=TURN value=7\n",
        encoding="utf-8",
    )
    gs = _scene_gs()
    lc = LethalChecker(gs)
    lc.overlay_board_face_damage()
    parser = SimpleNamespace(log_file=str(log))

    report = write_manual_report(gs, parser, lc)
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["status"] == "pending"
    assert "手动上报" in data["verdict"]
    assert data["log_path"] == ""  # 不记录本机原始日志路径

    game_log = Path(data["game_log"]).read_text(encoding="utf-8")
    assert "CREATE_GAME" in game_log and "RealMe" not in game_log

    scene_text = Path(data["scene"]).read_text(encoding="utf-8")
    assert "RealMe" not in scene_text and "RealOpp" not in scene_text
    scene = json.loads(scene_text)
    assert [m["atk"] for m in scene["local"]["board"]] == [4]
    assert [m["card_id"] for m in scene["local"]["hand"]] == ["CS2_029"]
    assert "hand" not in scene["opponent"]  # 对手手牌不可见，只记数量
    assert scene["opponent"]["hero"]["damage"] == 18
    assert scene["checker"]["opponent_effective_hp"] == 12
    assert (tmp_path / "PENDING.md").is_file()


# --- 疑似误报：提示斩杀但本回合未获胜 ------------------------------------------------

def _false_lethal_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "miss_reports_dir", lambda: tmp_path)
    log = tmp_path / "Power.log"
    log.write_text(
        GS + "CREATE_GAME\n" + GS + "TAG_CHANGE Entity=RealMe#5678 tag=TURN value=7\n",
        encoding="utf-8",
    )
    gs = _scene_gs()
    lc = LethalChecker(gs)
    lc.overlay_board_face_damage()
    parser = SimpleNamespace(log_file=str(log), _live_mode=True)
    aud = LethalMissAuditor()
    aud.on_local_turn_start()
    return gs, lc, parser, aud


def _prompt(aud, gs, lc):
    assert aud.wants_prompt_scene()
    scene = audit.build_scene_snapshot(gs, lc)
    aud.note_local_prompt(scene, {"turn": 7, "face": 15, "opp_hp": 12, "prob": 1.0,
                                  "note": "法术:测试", "before_action": True})
    assert not aud.wants_prompt_scene()  # 一回合只记第一次提示


def test_false_lethal_report_when_prompted_but_opponent_survives(tmp_path, monkeypatch):
    gs, lc, parser, aud = _false_lethal_setup(tmp_path, monkeypatch)
    _prompt(aud, gs, lc)
    report = aud.on_local_turn_end(gs, parser, lc)
    assert report is not None
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["end_type"] == "疑似误报" and "疑似误报" in data["verdict"]
    assert data["runtime_prompted"] is True and data["log_path"] == ""
    assert "15 vs 对手有效血 12" in data["diagnosis"] and "回合结束时对手剩" in data["diagnosis"]
    game_log = Path(data["game_log"]).read_text(encoding="utf-8")
    assert "CREATE_GAME" in game_log and "RealMe" not in game_log  # 已匿名
    assert Path(data["scene"]).is_file()
    assert list(tmp_path.glob("scene_*_end.json"))  # 回合结束时的现场
    # 同一回合不会重复报告
    assert aud.on_local_turn_end(gs, parser, lc) is None


def test_no_false_lethal_report_when_won(tmp_path, monkeypatch):
    gs, lc, parser, aud = _false_lethal_setup(tmp_path, monkeypatch)
    _prompt(aud, gs, lc)
    gs.get_hero(gs.opponent_player_id).damage = 30  # 对手已死
    assert aud.on_local_turn_end(gs, parser, lc) is None
    assert not list(tmp_path.glob("miss_*.json"))


def test_no_false_lethal_report_without_prompt(tmp_path, monkeypatch):
    gs, lc, parser, aud = _false_lethal_setup(tmp_path, monkeypatch)
    assert aud.on_local_turn_end(gs, parser, lc) is None
    assert not list(tmp_path.glob("miss_*.json"))


def test_new_turn_resets_prompt_scene(tmp_path, monkeypatch):
    gs, lc, parser, aud = _false_lethal_setup(tmp_path, monkeypatch)
    _prompt(aud, gs, lc)
    aud.on_local_turn_start()  # 下一个我方回合：上回合的提示不再算
    assert aud.wants_prompt_scene()
    assert aud.on_local_turn_end(gs, parser, lc) is None
