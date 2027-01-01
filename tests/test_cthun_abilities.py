#!/usr/bin/env python3
"""克苏恩技能：凝视（吸血 5 伤打随从），以及「选择一个克苏恩技能」的子嗣 / 滑行者巨怪。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.black_empire_p0 import _apply_cthun_glare  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from hdt_python.power_parser import GameState  # noqa: E402
from test_spell_board import _hand_minion, _hero, _minion  # noqa: E402


def test_glare_kills_taunt_with_lifesteal():
    taunts = [{"entity_id": 20, "health": 5, "atk": 3, "taunt": True, "shield": False}]
    fighters = [{"kind": "minion", "entity_id": 10, "atk": 6, "health": 6,
                 "attacks_left": 1, "can_face": True}]
    res = _apply_cthun_glare(taunts, fighters, mult=1, enemy_shield=False)
    assert not any(t.get("health", 0) > 0 for t in taunts)
    assert res.self_hero_heal == 5  # 吸血：给我方英雄回血
    assert res.direct_face_damage == 0


def _board(card_id: str, cost: int, atk: int, hp: int, *, powered: bool) -> GameState:
    """对方 3/5 嘲讽、6 血；我方 6/6 可攻击；手牌一张克苏恩战吼随从。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=10)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = 24
    m = _minion(gs, 10, 1, 6, 6, card_id="M66")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    _minion(gs, 20, 2, 3, 5, taunt=True, card_id="T35")
    card = _hand_minion(gs, 30, 1, atk, hp, cost, card_id=card_id)
    card.tags["BATTLECRY"] = 1
    if powered:
        card.tags["POWERED_UP"] = 1
    return gs


def _lethal(gs):
    lc = LethalChecker(gs)
    face = lc.overlay_board_face_damage()
    _max, prob, _rnd, _top = lc.overlay_face_stats()
    return face, prob, lc.overlay_spell_note() or ""


def test_gargantuan_slitherer_glare_clears_taunt_for_lethal():
    face, prob, note = _lethal(_board("BE_204", 6, 6, 7, powered=False))
    assert face >= 6 and prob >= 0.95, (face, prob, note)
    assert "滑行者巨怪" in note, note


def test_spawn_of_cthun_needs_powered_up():
    face, prob, note = _lethal(_board("BE_014", 4, 2, 2, powered=True))
    assert face >= 6 and prob >= 0.95, (face, prob, note)
    # 不发光（克苏恩不在初始牌库）：只有 2/2 身材，嘲讽挡住，不能斩
    face, prob, note = _lethal(_board("BE_014", 4, 2, 2, powered=False))
    assert face < 6 and prob == 0.0, (face, prob, note)


def _eye_board(opp_hp: int, *, taunt=True, tripled=False, used=(), attacked=False):
    """场上刚打出的克苏恩，帝国之眼（本回合不能攻击）+ 技能实体（SETASIDE）。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=0)
    _hero(gs, 2, 2)
    gs.get_entity(2).damage = 30 - opp_hp
    m = _minion(gs, 10, 1, 6, 6, card_id="M66")
    m.tags["NUM_TURNS_IN_PLAY"] = 1
    if taunt:
        _minion(gs, 20, 2, 3, 5, taunt=True, card_id="T35")
    eye = _minion(gs, 40, 1, 12, 12, card_id="BE_013")
    eye.tags["NUM_TURNS_IN_PLAY"] = 0
    if attacked:
        eye.tags["NUM_ATTACKS_THIS_TURN"] = 1
    for n in used:
        eye.tags[f"ACTIVATABLE_MINION_ABILITY_USED_{n}"] = 1
    for i, cid in enumerate(("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4")):
        e = gs.get_entity(50 + i)
        e.card_id = cid
        e.cardtype = "SPELL"
        e.controller = 1
        e.zone = "SETASIDE"
        e.tags["ZONE"] = "SETASIDE"
        if tripled:
            e.tags["USE_ALTERNATE_CARD_TEXT"] = 1
        if (i + 1) in used:
            e.tags["LITERALLY_UNPLAYABLE"] = 1
    return gs


def test_cthun_eye_glare_activation_clears_taunt():
    face, prob, note = _lethal(_eye_board(6))
    assert face >= 6 and prob >= 0.95, (face, prob, note)


def test_cthun_eye_no_activation_after_attacking():
    face, prob, note = _lethal(_eye_board(6, attacked=True))
    assert prob == 0.0, (face, prob, note)


def test_cthun_eye_used_glare_not_offered():
    # 凝视(3) 用过了：剩愤怒（随机 6，可能打不死嘲讽）和领域，不能稳斩
    face, prob, note = _lethal(_eye_board(6, used=(3,)))
    assert prob < 0.95, (face, prob, note)


def test_cthun_eye_tripled_wrath_goes_face():
    # 三倍愤怒：18 点随机分配（实战单倍 6）；对方无随从时全部打脸。场上 6/6 + 18 = 24
    face, prob, note = _lethal(_eye_board(24, taunt=False, tripled=True))
    assert face >= 24 and prob >= 0.95, (face, prob, note)
    face, prob, note = _lethal(_eye_board(24, taunt=False, tripled=False))
    assert prob == 0.0, (face, prob, note)


def test_domain_is_random_and_excludes_source():
    import random

    from hdt_python.black_empire_p0 import _apply_cthun_domain

    picked = set()
    for seed in range(40):
        f = [{"kind": "minion", "entity_id": i, "atk": 1, "health": 1, "attacks_left": 1, "can_face": True}
             for i in (1, 2, 3, 4)]
        _apply_cthun_domain([], f, mult=1, rng=random.Random(seed), exclude_ids=(4,))
        buffed = [u["entity_id"] for u in f if u["atk"] == 3]
        assert len(buffed) == 2 and 4 not in buffed
        picked.add(tuple(sorted(buffed)))
    assert len(picked) == 3  # (1,2) (1,3) (2,3) 都出现过：随机


def test_domain_without_rng_is_conservative():
    from hdt_python.black_empire_p0 import _apply_cthun_domain

    f = [
        {"kind": "minion", "entity_id": 1, "atk": 6, "health": 1, "attacks_left": 2, "can_face": True},
        {"kind": "minion", "entity_id": 2, "atk": 1, "health": 1, "attacks_left": 0, "can_face": False},
        {"kind": "minion", "entity_id": 3, "atk": 2, "health": 1, "attacks_left": 0, "can_face": False},
    ]
    _apply_cthun_domain([], f, mult=1)
    assert f[0]["atk"] == 6  # 没有随机源时不假设落到最好的随从上


def test_slitherer_domain_lethal_is_about_half_like_real_game():
    """2026-12-27 实战：场面 21 + 武器 4 = 25 打 30 血，只有领域落到风怒泰坦猛击者上才够。"""
    gs = GameState()
    gs.local_player_id = 1
    gs.opponent_player_id = 2
    gs.active_player_id = 1
    gs.in_game = True
    _hero(gs, 1, 1, mana=6)
    _hero(gs, 2, 2)
    for eid, atk, hp, wf in ((10, 6, 1, True), (11, 1, 1, False), (12, 2, 1, False), (13, 6, 6, False)):
        m = _minion(gs, eid, 1, atk, hp, card_id=f"M{eid}")
        m.tags["NUM_TURNS_IN_PLAY"] = 2
        if wf:
            m.tags["WINDFURY"] = 1
    # 对方两个非嘲讽随从（愤怒要分摊到它们身上，不如领域）
    _minion(gs, 20, 2, 2, 3, card_id="E23")
    _minion(gs, 21, 2, 2, 3, card_id="E23b")
    gs.get_entity(2).damage = 30 - 27  # 场面 21 打 27 血：只有泰坦 +4 才够（+2 的只够 25）
    card = _hand_minion(gs, 30, 1, 6, 7, 6, card_id="BE_204")
    card.tags["BATTLECRY"] = 1
    face, prob, note = _lethal(gs)
    assert 0.3 <= prob <= 0.7, (face, prob, note)
