#!/usr/bin/env python3
"""常驻光环「本局剩余时间内，你的随从拥有 +1 攻击力」（伊丽扎·刺刃 VAC_426 亡语，附魔 VAC_426e）。

光环对我方场上所有随从生效。场上随从读到的 ATK 已含加成，不再加；
模拟里新上场的随从（手牌冲锋、DK 技能食尸鬼、法术/战吼召唤等）各补一次。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from hdt_python.spell_board import (  # noqa: E402
    _summon_friendly_fighter,
    count_persistent_minion_atk_aura,
)
from test_spell_board import _hand_minion, _hero, _minion  # noqa: E402

LOCAL_PLAYER_EID = 50
OPP_PLAYER_EID = 51


def _aura(gs, eid, player_eid, controller):
    e = gs.get_entity(eid)
    e.cardtype = "ENCHANTMENT"
    e.card_id = "VAC_426e"
    e.controller = controller
    e.zone = "PLAY"
    e.tags["ZONE"] = "PLAY"
    e.tags["ATTACHED"] = player_eid
    return e


def _game(opp_health: int, *, auras: int = 1, opp_aura: bool = False) -> GameState:
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    gs.player_ids[LOCAL_PLAYER_EID] = 1
    gs.player_ids[OPP_PLAYER_EID] = 2
    _hero(gs, 1, 1, mana=10)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = 30 - opp_health
    for i in range(auras):
        _aura(gs, 60 + i, LOCAL_PLAYER_EID, 1)
    if opp_aura:
        _aura(gs, 70, OPP_PLAYER_EID, 2)
    return gs


def _ready_minion(gs, eid, atk, hp):
    m = _minion(gs, eid, 1, atk, hp, card_id=f"M{eid}")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    return m


def _face(gs):
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()  # 先计算，再读概率
    _max, prob, _rnd, _top = lc.overlay_face_stats()
    return face, prob


def test_count_only_own_player_aura_and_stacks():
    gs = _game(10, auras=2, opp_aura=True)
    assert count_persistent_minion_atk_aura(gs, 1) == 2
    assert count_persistent_minion_atk_aura(gs, 2) == 1


def test_aura_not_in_play_is_ignored():
    gs = _game(10)
    gs.get_entity(60).tags["ZONE"] = "SETASIDE"
    gs.get_entity(60).zone = "SETASIDE"
    assert count_persistent_minion_atk_aura(gs, 1) == 0


def test_board_minion_attack_not_double_counted():
    # 场上 4/4 的 ATK 已含光环：只算 4，不能变成 5
    gs = _game(5)
    _ready_minion(gs, 10, 4, 4)
    face, prob = _face(gs)
    assert face == 4 and prob == 0.0, (face, prob)


def test_hand_charge_minion_gets_aura():
    # 场上 3 + 手牌冲锋 1/1（上场后 2 攻）= 5，正好斩杀
    gs = _game(5)
    _ready_minion(gs, 10, 3, 3)
    _hand_minion(gs, 30, 1, 1, 1, 1, card_id="CHG11", charge=True)
    face, prob = _face(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_hand_charge_gets_aura_with_empty_board():
    gs = _game(3)
    _hand_minion(gs, 30, 1, 2, 1, 1, card_id="CHG21", charge=True)
    face, prob = _face(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_no_aura_no_bonus():
    gs = _game(5, auras=0)
    _ready_minion(gs, 10, 3, 3)
    _hand_minion(gs, 30, 1, 1, 1, 1, card_id="CHG11", charge=True)
    face, prob = _face(gs)
    assert face == 4 and prob == 0.0, (face, prob)


def test_summoned_ghoul_gets_aura_once():
    gs = _game(10)
    _ready_minion(gs, 10, 3, 3)
    lc = LethalChecker(gs)
    fighters = lc._build_fighters(lc._board_view_for_fighters(1), 1)
    board = next(f for f in fighters if f.get("entity_id") == 10)
    assert board["atk"] == 3  # 场上随从不再加
    _summon_friendly_fighter(fighters, 1, 1, charge=True, card_id="HERO_11bpt", from_hero_power=True)
    ghoul = fighters[-1]
    assert ghoul["card_id"] == "HERO_11bpt" and ghoul["atk"] == 2


def test_summoned_charge_minion_gets_aura():
    # 法术召出的冲锋野猪（1/1）上场后也是 2 攻
    gs = _game(10)
    _ready_minion(gs, 10, 3, 3)
    lc = LethalChecker(gs)
    fighters = lc._build_fighters(lc._board_view_for_fighters(1), 1)
    _summon_friendly_fighter(fighters, 1, 1, charge=True, card_id="BE_730t")
    assert fighters[-1]["atk"] == 2


def _rush_vs_taunt(auras: int):
    """对方 5 血嘲讽、5 血英雄；我方场上 5/5 可攻击；手牌 4/4 突袭（3 费）。"""
    gs = _game(5, auras=auras)
    _ready_minion(gs, 10, 5, 5)
    _minion(gs, 20, 2, 1, 5, taunt=True, card_id="TAUNT15")
    _hand_minion(gs, 30, 1, 4, 4, 3, card_id="RUSH44", rush=True)
    return _face(gs)


def test_hand_rush_minion_gets_aura_to_kill_taunt():
    # 有光环：突袭 5 攻刚好打掉 5 血嘲讽，场上 5/5 打脸斩杀
    face, prob = _rush_vs_taunt(1)
    assert face >= 5 and prob >= 0.95, (face, prob)
    # 没光环：突袭只有 4 攻，打不掉嘲讽，不能斩
    face, prob = _rush_vs_taunt(0)
    assert prob == 0.0, (face, prob)
