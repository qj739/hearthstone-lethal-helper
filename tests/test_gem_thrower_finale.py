#!/usr/bin/env python3
"""穴居人宝石投掷者（压轴：每有一个法力水晶随机对敌人 1 伤）与垫费、巨怪选技能往后看。

实战 2026-12-27（对手死亡骑士）：10 费，场面 21，对手 30 血、两个 2/3 非嘲讽。
滑行者巨怪选愤怒（6 随机）+ 1 费白板垫费 + 宝石投掷者压轴 10 随机，最差也打脸 10（两个 2/3 最多吃掉 6），场面 21 → 31 斩杀。
旧版：宝石投掷者未建模，巨怪只会选领域赌风怒（约 50%）。
"""
import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402
from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _hand_minion, _minion  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


def _thrower(gs, eid=40):
    c = _hand_minion(gs, eid, 1, 3, 2, 3, card_id="DEEP_029")
    c.tags["FINALE"] = 1
    return c


def test_finale_exact_mana_hits_per_crystal():
    """3 费、3 个水晶：压轴 3 点随机伤害，对手无随从 → 全打脸。"""
    gs = _gs(3, mana=3)
    _thrower(gs)
    face, prob = _lethal(gs)
    assert face >= 3 and prob >= 0.95, (face, prob)


def test_no_finale_when_mana_left_over():
    """4 费只打 3 费的宝石投掷者：剩 1 费，压轴不触发。"""
    gs = _gs(4, mana=4)
    _thrower(gs)
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def test_vanilla_one_drop_fills_gap_for_finale():
    """4 费：先打 1 费白板垫费，再打宝石投掷者，压轴 4 点。"""
    gs = _gs(4, mana=4)
    _thrower(gs)
    _hand_minion(gs, 41, 1, 1, 2, 1, card_id="UNG_809t1")
    face, prob = _lethal(gs)
    assert face >= 4 and prob >= 0.95, (face, prob)


def test_battlecry_minion_not_used_as_filler():
    """垫费只用无战吼随从（随机战吼可能坏事）。"""
    gs = _gs(4, mana=4)
    _thrower(gs)
    bc = _hand_minion(gs, 41, 1, 1, 1, 1, card_id="YOG_514")
    bc.tags["BATTLECRY"] = 1
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def test_filler_needs_board_slot():
    """场上已 6 个随从：宝石投掷者占最后一格，没地方放垫费随从。"""
    gs = _gs(4, mana=4)
    for i in range(6):
        m = _ready(gs, 10 + i, 0, 1)
        m.tags["EXHAUSTED"] = 1
    _thrower(gs)
    _hand_minion(gs, 41, 1, 1, 2, 1, card_id="UNG_809t1")
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def test_slitherer_wrath_then_gem_thrower_finale_lethal():
    """实战局面：巨怪应选愤怒（配合压轴必斩），不是领域赌风怒。"""
    gs = _gs(30, mana=10)
    for eid, atk, hp, wf in ((10, 6, 1, True), (11, 1, 1, False), (12, 2, 1, False), (13, 6, 6, False)):
        m = _ready(gs, eid, atk, hp)
        if wf:
            m.tags["WINDFURY"] = 1
    _minion(gs, 20, 2, 2, 3, card_id="E23")
    _minion(gs, 21, 2, 2, 3, card_id="E23b")
    troll = _hand_minion(gs, 30, 1, 6, 7, 6, card_id="BE_204")
    troll.tags["BATTLECRY"] = 1
    _thrower(gs)
    _hand_minion(gs, 41, 1, 1, 2, 1, card_id="UNG_809t1")
    face, prob = _lethal(gs)
    assert face >= 30 and prob >= 0.95, (face, prob)


def _life_tap(gs, eid=60, *, exhausted=False):
    """生命分流（2 费，无伤害效果）：只能当垫费用。"""
    p = gs.get_entity(eid)
    p.cardtype = "HERO_POWER"
    p.controller = 1
    p.zone = "PLAY"
    p.card_id = "HERO_07bp"
    p.cost = 2
    p.tags["ZONE"] = "PLAY"
    p.tags["COST"] = 2
    p.tags["EXHAUSTED"] = 1 if exhausted else 0
    return p


def test_hero_power_fills_gap_for_finale():
    """5 费：宝石投掷者 3 + 生命分流 2 垫费，压轴 5 点。"""
    gs = _gs(5, mana=5)
    _thrower(gs)
    _life_tap(gs)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_exhausted_hero_power_cannot_fill_gap():
    gs = _gs(5, mana=5)
    _thrower(gs)
    _life_tap(gs, exhausted=True)
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)


def test_hero_power_plus_minion_fill_gap():
    """6 费：1 费白板 + 生命分流 2 + 宝石投掷者 3，压轴 6 点。"""
    gs = _gs(6, mana=6)
    _thrower(gs)
    _life_tap(gs)
    _hand_minion(gs, 41, 1, 1, 2, 1, card_id="UNG_809t1")
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)


def test_filler_mana_not_reused_for_charge():
    """5 费：压轴 5 + 2 费冲锋 2 需要 7 费，打不出来；对手 7 血不能显示斩杀。"""
    gs = _gs(7, mana=5)
    _thrower(gs)
    _life_tap(gs)
    _hand_minion(gs, 42, 1, 2, 1, 2, card_id="CH2", charge=True)
    face, prob = _lethal(gs)
    assert prob < 0.05, (face, prob)
