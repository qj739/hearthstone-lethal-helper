#!/usr/bin/env python3
"""亚煞极，泰坦杀神（BE_784）：上古之神技能没用完不能攻击；凝视迫使敌方随从攻击它（清嘲讽）。

2026-12-29 实战：亚煞极 18/21 还剩两项技能，旧版当成能打脸 18（24 打 20 误报）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _minion  # noqa: E402


def _yshaarj(gs, eid, atk, hp, *, used=(), attacks=0, extra=0, immune=False, pos=None):
    y = _ready(gs, eid, atk, hp, card_id="BE_784")
    if immune:
        y.tags["IMMUNE"] = 1
    if pos is not None:
        y.tags["ZONE_POSITION"] = pos
    # 本回合已激活过（行动 >0）→ 第一次激活的额外行动已给过
    y.tags["TAG_SCRIPT_DATA_NUM_4"] = 1 if attacks else 0
    y.tags["OLD_GOD"] = 1
    y.tags["ACTIVATABLE_MINION"] = 1
    for n in used:
        y.tags[f"ACTIVATABLE_MINION_ABILITY_USED_{n}"] = 1
    y.tags["NUM_ATTACKS_THIS_TURN"] = attacks
    y.tags["EXTRA_ATTACKS_THIS_TURN"] = extra
    return y


def test_old_god_cannot_attack_with_abilities_left():
    """还剩两项（凝视 + 领域）：一回合用两项后行动耗尽，打不了脸。"""
    gs = _gs(18, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(2, 3))
    face, _ = _lethal(gs)
    assert face == 0, face


def test_old_god_attacks_after_all_abilities_used():
    gs = _gs(18, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(1, 2, 3, 4))
    face, _ = _lethal(gs)
    assert face == 18, face


def test_old_god_all_used_but_actions_spent_this_turn():
    """当回合用掉第 4 项技能（两次行动都花在技能上）→ 本回合不能攻击。"""
    gs = _gs(18, mana=0)
    y = _yshaarj(gs, 10, 18, 21, used=(1, 2, 3, 4), attacks=2, extra=1)
    y.tags["EXHAUSTED"] = 1
    face, _ = _lethal(gs)
    assert face == 0, face


def test_gaze_clears_taunts_for_face():
    """凝视：3/3 嘲讽被迫攻击 18/21 亚煞极而死，6/4 随从打脸 6。"""
    gs = _gs(6, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(2, 3))
    _ready(gs, 11, 6, 4)
    _minion(gs, 20, 2, 3, 3, taunt=True, card_id="TT3")
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)


def test_gaze_not_available_when_used_or_no_actions():
    gs = _gs(6, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(2, 3), attacks=2, extra=1)  # 本回合两次行动已用完
    _ready(gs, 11, 6, 4)
    _minion(gs, 20, 2, 3, 3, taunt=True, card_id="TT3")
    face, _ = _lethal(gs)
    assert face < 6, face


def _gaze_direct(gs, y):
    from hdt_python.black_empire_p0 import _apply_yshaarj_gaze
    from hdt_python.lethal_checker import LethalChecker

    lc = LethalChecker(gs)
    t = lc._build_enemy_minion_states(1)
    f = lc._build_fighters(lc._board_view_for_fighters(1), 1)
    r = _apply_yshaarj_gaze(t, f, card=y, gs=gs, player_id=1)
    me = next(u for u in f if u.get("entity_id") == y.entity_id)
    alive = [u for u in t if u.get("kind") != "hero" and "health" in u and u["health"] > 0]
    return r, me, alive


def test_gaze_immune_takes_no_damage_poison_lifesteal_void():
    """高亮免疫：被迫攻击的剧毒 / 吸血随从既杀不死亚煞极、也吸不到血。"""
    gs = _gs(30, mana=0)
    y = _yshaarj(gs, 10, 10, 10, used=(2, 3), immune=True)
    p = _minion(gs, 20, 2, 1, 1, taunt=True, card_id="POI")
    p.tags["POISONOUS"] = 1
    ls = _minion(gs, 21, 2, 5, 5, card_id="LS")
    ls.tags["LIFESTEAL"] = 1
    r, me, alive = _gaze_direct(gs, y)
    assert me["health"] == 10 and r.opponent_lifesteal_heal == 0 and not alive, (me, r, alive)


def test_gaze_not_immune_poison_kills_and_lifesteal_heals():
    gs = _gs(30, mana=0)
    y = _yshaarj(gs, 10, 10, 10, used=(2, 3))
    ls = _minion(gs, 21, 2, 5, 5, card_id="LS")
    ls.tags["LIFESTEAL"] = 1
    ls.tags["ZONE_POSITION"] = 1
    p = _minion(gs, 20, 2, 1, 1, card_id="POI")
    p.tags["POISONOUS"] = 1
    p.tags["ZONE_POSITION"] = 2
    r, me, _alive = _gaze_direct(gs, y)
    assert me["health"] == 0 and r.opponent_lifesteal_heal == 5, (me, r)


def test_last_ability_first_action_then_attack():
    """只剩一项技能、本回合还没行动：用掉它（补 1 次行动）后亚煞极可以打脸。"""
    gs = _gs(18, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(1, 2, 3))
    face, prob = _lethal(gs)
    assert face == 18 and prob >= 0.95, (face, prob)


def test_last_ability_as_second_action_cannot_attack():
    gs = _gs(18, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(1, 2, 3), attacks=1, extra=1)
    face, _ = _lethal(gs)
    assert face == 0, face


def test_last_ability_gaze_clears_taunt_then_attacks():
    gs = _gs(18, mana=0)
    _yshaarj(gs, 10, 18, 21, used=(2, 3, 4))
    _minion(gs, 20, 2, 3, 3, taunt=True, card_id="TT3")
    face, prob = _lethal(gs)
    assert face == 18 and prob >= 0.95, (face, prob)


def test_last_ability_might_gains_adjacent_stats_then_attacks():
    """威力：10/10 夹在 2/5、6/6 中间 → 18/21 后打脸；加上两边随从共 26。"""
    gs = _gs(26, mana=0)
    a = _ready(gs, 11, 2, 5)
    a.tags["ZONE_POSITION"] = 1
    _yshaarj(gs, 10, 10, 10, used=(1, 2, 4), pos=2)
    b = _ready(gs, 12, 6, 6)
    b.tags["ZONE_POSITION"] = 3
    face, prob = _lethal(gs)
    assert face == 26 and prob >= 0.95, (face, prob)
