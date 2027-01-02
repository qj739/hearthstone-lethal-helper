#!/usr/bin/env python3
"""2027-01-02 对账剩余不一致：

1. 对方英雄变成亚煞极形态（CHANGE_ENTITY HERO_xx_meta）保留已受伤害，不能清零。
2. PowerTaskList 滞后重放的 CHANGE_ENTITY 不清伤害（历战无面者复制受伤的米诺陶牛头人）。
3. 身上有减攻附魔（平心静气「镇定 -2 攻击力」）时，不再按「ATK 低于牌面 → 补光环」抬回去。
4. 守护者的力量：休眠随从（嗜睡巨龙）不受伤害。
5. 活体根须：对账按日志 SubOption 结算抉择分支。
6. 仙人掌割水工：施放它抽到的法术后 +1/+2 嘲讽。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_arena_gap_2026_12 import _gs  # noqa: E402
from test_spell_board import _minion  # noqa: E402

from hdt_python.board_damage import _std_attack  # noqa: E402
from hdt_python.power_parser import GameState, PowerLogParser  # noqa: E402

_GS = "D 15:00:00.0000000 GameState.DebugPrintPower() - "
_PTL = "D 15:00:00.0000000 PowerTaskList.DebugPrintPower() - "


def _parser_with_entity(eid, cardtype, card_id, damage):
    gs = GameState()
    gs.in_game = True
    p = PowerLogParser("", gs)
    e = gs.get_entity(eid)
    e.cardtype = cardtype
    e.card_id = card_id
    e.controller = 2
    e.zone = "PLAY"
    e.tags.update({"CARDTYPE": cardtype, "ZONE": "PLAY", "HEALTH": 30, "DAMAGE": damage})
    e.health = 30
    e.damage = damage
    return gs, p, e


def _change(prefix, eid, old, new, name="X"):
    return (
        f"{prefix}    CHANGE_ENTITY - Updating Entity=[entityName={name} id={eid} zone=PLAY "
        f"zonePos=0 cardId={old} player=2] CardID={new}"
    )


def test_hero_transform_keeps_damage():
    gs, p, e = _parser_with_entity(66, "HERO", "HERO_09ce", 6)
    p.process_line(_change(_GS, 66, "HERO_09ce", "HERO_09ce_meta"))
    assert e.card_id == "HERO_09ce_meta"
    assert int(e.tags.get("DAMAGE", 0) or 0) == 6


def test_tasklist_change_entity_keeps_gamestate_damage():
    gs, p, e = _parser_with_entity(17, "MINION", "TTN_466", 3)
    p.process_line(_change(_PTL, 17, "YOG_501", "TTN_466"))
    assert int(e.tags.get("DAMAGE", 0) or 0) == 3


def test_gamestate_minion_transform_resets_damage():
    gs, p, e = _parser_with_entity(17, "MINION", "YOG_501", 3)
    p.process_line(_change(_GS, 17, "YOG_501", "TTN_466"))
    assert int(e.tags.get("DAMAGE", 0) or 0) == 0


def _enchant(gs, eid, card_id, attached, **tags):
    en = gs.get_entity(eid)
    en.cardtype = "ENCHANTMENT"
    en.card_id = card_id
    en.zone = "PLAY"
    en.tags.update({"CARDTYPE": "ENCHANTMENT", "ZONE": "PLAY", "ATTACHED": attached, **tags})
    return en


def test_attack_debuff_enchant_not_refilled():
    """威猛银翼巨龙 2/1 + 伊丽扎 +1 再被平心静气 -2：日志 ATK=1，不能抬成 3。"""
    gs = _gs(30)
    m = _minion(gs, 20, 1, 1, 1, card_id="WW_344")
    m.tags["ATK"] = 1
    _enchant(gs, 40, "VAC_426e2", 20, ATK=1)
    assert _std_attack(m, gs) == 3  # 无减攻附魔时沿用旧补光环规则
    _enchant(gs, 41, "TTN_483e", 20)
    assert _std_attack(m, gs) == 1


def test_guardians_might_skips_dormant():
    from hdt_python.arena_gap_2026_12 import _apply_guardians_might

    f = [
        {"kind": "minion", "entity_id": 1, "atk": 3, "health": 1, "attacks_left": 1},
        {"kind": "minion", "entity_id": 2, "atk": 3, "health": 5, "dormant": True},
    ]
    _apply_guardians_might([], f)
    assert f[1]["health"] == 5


def test_living_roots_forced_branch():
    from hdt_python.spell_board import forced_choose_one
    from hdt_python.spell_p0_other import _apply_living_roots

    f = [{"kind": "minion", "entity_id": 1, "atk": 1, "health": 1, "attacks_left": 0}]
    import hdt_python.spell_board as sb
    tok = sb._CURRENT_STEP_CARD.set(None)
    try:
        with forced_choose_one(99, 1):
            res = _apply_living_roots([], f, mult=1, enemy_shield=False)
    finally:
        sb._CURRENT_STEP_CARD.reset(tok)
    assert int(res.direct_face_damage or 0) == 0
    assert sum(1 for u in f if u.get("kind") == "minion") == 3


def test_cactus_drawn_spell_cast_bonus():
    from hdt_python.spell_board import apply_drawn_spell_cast_bonus

    gs = _gs(30)
    card = gs.get_entity(73)
    card.cardtype = "SPELL"
    _enchant(gs, 174, "WW_327e", 3, CREATOR=50, TAG_SCRIPT_DATA_NUM_1=73)
    f = [{"kind": "minion", "entity_id": 50, "atk": 2, "health": 2}]
    apply_drawn_spell_cast_bonus(f, card, gs)
    assert (f[0]["atk"], f[0]["health"], f[0].get("taunt")) == (3, 4, True)
    other = gs.get_entity(74)
    other.cardtype = "SPELL"
    apply_drawn_spell_cast_bonus(f, other, gs)
    assert f[0]["atk"] == 3
