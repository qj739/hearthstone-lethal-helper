# odyn_p0.py — 首席管理官奥丁 TTN_811
#
# 战吼：在本局对战的剩余时间内，在你的英雄获得护甲值后，还会在当回合获得等量的攻击力。
# 日志（实战 2027-01-01）：玩家实体挂「牢不可破」TTN_811e（ATTACHED=玩家实体）；
# 每次获得护甲触发一次，给英雄挂 TTN_811e1「最好的进攻……」，ATK += 获得的护甲。
# 例：匠人之锤 3 攻 + 全副武装 2 甲 + 清理污染（已锻造）3 甲 + 挥锤时获得 4 甲 = 一刀 12。
#
# 已记入英雄 ATK 的部分日志里实时可读；这里只补「斩杀线里还没发生的护甲」：
# - 英雄技能：全副武装 2 / 铜墙铁壁 4 / 变形 1
# - 法术：清理污染（已锻造）3，以及纯「获得 N 点护甲值」的法术（盾牌格挡、加固护板等）
# - 武器：匠人之锤「每当你的英雄攻击时，获得 4 点护甲值」——攻击时先结算，算进这一刀

from __future__ import annotations

import json
import os
import re
from typing import List, Optional, TYPE_CHECKING

from .spell_board import BoardSpellDef, SpellApplyResult, _register, get_board_spell_def

if TYPE_CHECKING:
    from .power_parser import GameState

ODYN_PLAYER_ENCHANT = "TTN_811e"
# 武器：英雄攻击时（伤害结算前）获得的护甲
ARMOR_ON_HERO_ATTACK_WEAPONS = {"TTN_467": 4}  # 匠人之锤


def odyn_active(gs: Optional["GameState"], player_id: Optional[int]) -> bool:
    """玩家身上是否有奥丁的「牢不可破」常驻效果。"""
    if gs is None or player_id is None:
        return False
    player_ids = getattr(gs, "player_ids", {}) or {}
    for ent in list(gs.entities.values()):
        if (ent.card_id or "") != ODYN_PLAYER_ENCHANT:
            continue
        zone = ent.tags.get("ZONE") or getattr(ent, "zone", None)
        if zone != "PLAY":
            continue
        attached = int(ent.tags.get("ATTACHED", 0) or 0)
        if attached in player_ids:
            owner = player_ids[attached]
        else:
            target = gs.entities.get(attached) if attached else None
            owner = getattr(target, "controller", None) if target is not None else None
            if owner is None:
                owner = ent.controller
        if owner == player_id:
            return True
    return False


def odyn_armor_to_attack(
    fighters: List[dict],
    armor: int,
    *,
    gs=None,
    player_id=None,
    next_turn_preview: bool = False,
) -> None:
    """斩杀线里获得 armor 点护甲：奥丁生效时英雄当回合 +armor 攻。"""
    if armor <= 0 or not odyn_active(gs, player_id):
        return
    from .hero_power_p0 import _apply_dh_claws

    _apply_dh_claws(armor)(
        [], fighters, mult=1, gs=gs, player_id=player_id,
        next_turn_preview=next_turn_preview,
    )


def odyn_weapon_attack_bonus(gs, player_id, weapon_card_id: str) -> int:
    """装备「英雄攻击时获得护甲」的武器：奥丁生效时这一刀额外的攻击力。"""
    bonus = ARMOR_ON_HERO_ATTACK_WEAPONS.get(weapon_card_id or "", 0)
    if bonus and odyn_active(gs, player_id):
        return bonus
    return 0


def _armor_spell(armor: int):
    def _fn(t, f, *, mult=1, gs=None, player_id=None, next_turn_preview=False, **_kw):
        odyn_armor_to_attack(
            f, armor * max(int(mult), 1), gs=gs, player_id=player_id,
            next_turn_preview=next_turn_preview,
        )
        return SpellApplyResult()

    return _fn


def _apply_sanitize_forged(
    taunts, fighters, *, mult=1, enemy_shield=False, spell_power=0, gs=None, player_id=None,
    next_turn_preview=False, **_kw,
) -> SpellApplyResult:
    """清理污染（已锻造）YOG_502t：获得 3 点护甲，然后对所有随从造成等同于护甲的伤害。"""
    from .spell_p0_aoe import _apply_all_minions_aoe_spell, _sd

    armor = 0
    if gs is not None and player_id is not None:
        hero = gs.get_hero(player_id)
        if hero:
            armor = int(hero.tags.get("ARMOR", 0) or 0)
    odyn_armor_to_attack(
        fighters, 3, gs=gs, player_id=player_id, next_turn_preview=next_turn_preview,
    )
    dmg = _sd(armor + 3, mult=mult, spell_power=spell_power)
    if dmg <= 0:
        return SpellApplyResult()
    return _apply_all_minions_aoe_spell(taunts, fighters, dmg)


_PURE_ARMOR_RE = re.compile(r"^获得(\d+)点护甲值。")
# 除护甲外还有会影响场面的效果（召唤 / 伤害 / 给对手东西），不当成纯护甲法术
_NOT_PURE = ("召唤", "伤害", "消灭", "对手", "随从", "攻击力")


def _pure_armor_spells():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "json", "cards_zhCN.json")
    try:
        with open(path, encoding="utf-8") as fh:
            cards = json.load(fh)
    except Exception:
        return []
    out = []
    for c in cards:
        if c.get("type") != "SPELL":
            continue
        text = re.sub(r"<[^>]+>", "", c.get("text") or "").replace("\n", "")
        m = _PURE_ARMOR_RE.match(text)
        if not m:
            continue
        rest = text[m.end():]
        if any(k in rest for k in _NOT_PURE):
            continue
        out.append((c["id"], int(c.get("cost") or 0), c.get("name") or c["id"], int(m.group(1))))
    return out


def _apply_warrior_armor(armor: int):
    def _fn(t, f, *, mult=1, gs=None, player_id=None, next_turn_preview=False, **_kw):
        """全副武装 / 铜墙铁壁：获得护甲（奥丁生效时当回合等量加攻）。"""
        odyn_armor_to_attack(
            f, armor * max(int(mult), 1), gs=gs, player_id=player_id,
            next_turn_preview=next_turn_preview,
        )
        return SpellApplyResult()

    return _fn


def _register_odyn_hero_powers() -> None:
    from .hero_power_board import HERO_POWER_USABLE_IF, _register_hero_power

    for key, armor, name in (
        ("__warrior_armor_2", 2, "全副武装"),
        ("__warrior_armor_4", 4, "铜墙铁壁"),
    ):
        _register_hero_power(BoardSpellDef((key,), 2, name, _apply_warrior_armor(armor)))
        HERO_POWER_USABLE_IF[key] = odyn_active


def _register_odyn_spells() -> None:
    from .spell_board import SPELL_PLAYABLE_IF

    _register(BoardSpellDef(
        card_ids=("YOG_502t",),
        base_cost=4,
        name="清理污染",
        apply=_apply_sanitize_forged,
        uses_random=False,
    ))
    for cid, cost, name, armor in _pure_armor_spells():
        if get_board_spell_def(cid) is not None:
            continue
        _register(BoardSpellDef(
            card_ids=(cid,),
            base_cost=cost,
            name=name,
            apply=_armor_spell(armor),
            uses_random=False,
        ))
        SPELL_PLAYABLE_IF[cid] = odyn_active


_register_odyn_spells()
_register_odyn_hero_powers()
