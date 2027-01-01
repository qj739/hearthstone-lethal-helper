# odyn_p0.py — 首席管理官奥丁 TTN_811
#
# 战吼：在本局对战的剩余时间内，在你的英雄获得护甲值后，还会在当回合获得等量的攻击力。
# 日志（实战 2027-01-01）：玩家实体挂「牢不可破」TTN_811e（ATTACHED=玩家实体）；
# 每次获得护甲触发一次，给英雄挂 TTN_811e1「最好的进攻……」，ATK += 获得的护甲。
# 例：匠人之锤 3 攻 + 全副武装 2 甲 + 清理污染（已锻造）3 甲 + 挥锤时获得 4 甲 = 一刀 12。
#
# 已发生的护甲日志里实时记入英雄 ATK；这里只补「斩杀线里还没发生的护甲」。护甲数值统一从
# 卡牌说明识别（armor_text.py），覆盖所有渠道：
# - 打出 / 使用：法术、战吼、英雄技能、地标、武器战吼
# - 亡语：友方随从在斩杀线里死亡
# - 武器 / 场上随从「每当你的英雄攻击时获得护甲」：攻击时先结算，算进这一刀
# - 「每当本随从造成伤害时获得等量护甲」（米诺陶牛头人等）
# - 「每当本随从 / 友方随从受到伤害时获得护甲」（合金顾问、铸甲师等）
# - 场上「每当你施放法术 / 使用地标后获得护甲」（奥术工匠、XB-931 型家政机）
# - 剃刀沼泽摇滚明星「在你获得护甲值后，再获得 2 点」：每次获得护甲再 +2

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterable, List, Optional, Tuple, TYPE_CHECKING

from .armor_text import armor_profile, _card_table
from .spell_board import BoardSpellDef, SpellApplyResult, _register, get_board_spell_def

if TYPE_CHECKING:
    from .power_parser import GameState

ODYN_PLAYER_ENCHANT = "TTN_811e"

_CTX: ContextVar[Optional[Tuple[object, int]]] = ContextVar("odyn_ctx", default=None)


@contextmanager
def odyn_context(gs, player_id):
    """斩杀计算期间记下局面，供亡语等没有 gs 参数的结算点判断奥丁。"""
    token = _CTX.set((gs, player_id) if gs is not None and player_id is not None else None)
    try:
        yield
    finally:
        _CTX.reset(token)


def _ctx():
    return _CTX.get()


def odyn_active(gs: Optional["GameState"], player_id: Optional[int]) -> bool:
    """玩家身上是否有奥丁的「牢不可破」常驻效果。"""
    if gs is None or player_id is None:
        return False
    entities = getattr(gs, "entities", None)
    if not entities:
        return False
    # 斩杀搜索里每一步都会问：按实体数缓存（奥丁附魔出现 / 消失都会新建或改动实体）
    key = (len(entities), player_id)
    cache = getattr(gs, "_odyn_active_cache", None)
    if cache is not None and cache[0] == key:
        return cache[1]
    result = _scan_odyn(gs, entities, player_id)
    try:
        gs._odyn_active_cache = (key, result)
    except Exception:
        pass
    return result


def _scan_odyn(gs, entities, player_id) -> bool:
    player_ids = getattr(gs, "player_ids", {}) or {}
    for ent in list(entities.values()):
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


def _living_minion_card_ids(fighters: Optional[List[dict]], gs, player_id) -> List[str]:
    """场上存活的我方随从 card_id：有模拟场面用模拟场面，否则读日志场面。"""
    if fighters is not None:
        return [
            str(f.get("card_id") or "") for f in fighters
            if f.get("kind") == "minion" and int(f.get("health", 0) or 0) > 0
        ]
    if gs is None or player_id is None:
        return []
    return [e.card_id or "" for e in gs.get_board(player_id) if e.current_health > 0]


def _board_sum(attr: str, fighters, gs, player_id) -> int:
    total = 0
    for cid in _living_minion_card_ids(fighters, gs, player_id):
        prof = armor_profile(cid)
        if prof is not None:
            total += int(getattr(prof, attr) or 0)
    return total


def _event_armor(armor: int, fighters, gs, player_id) -> int:
    """一次获得护甲的实际数值：剃刀沼泽摇滚明星每个再 +2。"""
    if armor <= 0:
        return 0
    return armor + _board_sum("after_armor_extra", fighters, gs, player_id)


def odyn_armor_to_attack(
    fighters: List[dict],
    armor: int,
    *,
    gs=None,
    player_id=None,
    next_turn_preview: bool = False,
    events: int = 1,
) -> None:
    """斩杀线里获得护甲（events 次，每次 armor 点）：奥丁生效时英雄当回合 +等量攻。"""
    if armor <= 0 or events <= 0 or not odyn_active(gs, player_id):
        return
    total = _event_armor(armor, fighters, gs, player_id) * events
    from .hero_power_p0 import _apply_dh_claws

    _apply_dh_claws(total)(
        [], fighters, mult=1, gs=gs, player_id=player_id,
        next_turn_preview=next_turn_preview,
    )


def odyn_weapon_attack_bonus(gs, player_id, weapon_card_id: str, fighters=None) -> int:
    """英雄攻击时（伤害前）获得的护甲：武器「每当你的英雄攻击时」+ 场上重甲暴徒等。"""
    if not odyn_active(gs, player_id):
        return 0
    total = 0
    prof = armor_profile(weapon_card_id or "")
    if prof is not None and prof.on_hero_attack:
        total += _event_armor(prof.on_hero_attack, fighters, gs, player_id)
    for cid in _living_minion_card_ids(fighters, gs, player_id):
        p = armor_profile(cid)
        if p is not None and p.on_hero_attack:
            total += _event_armor(p.on_hero_attack, fighters, gs, player_id)
    return total


def _enemy_has_attackable_minion(gs, player_id) -> bool:
    """只能攻击随从的突袭随从要有目标才会造成伤害。"""
    if gs is None or player_id is None:
        return False
    opp = gs.opponent_player_id if player_id == gs.local_player_id else gs.local_player_id
    if opp is None:
        return False
    for e in gs.get_board(opp):
        if e.current_health <= 0:
            continue
        tags = e.tags or {}
        if tags.get("DORMANT") or tags.get("STEALTH") or tags.get("IMMUNE"):
            continue
        return True
    return False


def _card_cost(card) -> int:
    try:
        raw = card.tags.get("COST")
        if raw is not None:
            return max(0, int(raw))
    except Exception:
        pass
    return max(0, int(getattr(card, "cost", 0) or 0))


def odyn_after_step(fighters, card, step_cid: str, *, gs=None, player_id=None,
                    next_turn_preview: bool = False) -> None:
    """斩杀线里打出一张牌 / 使用英雄技能 / 地标之后的护甲。"""
    if not odyn_active(gs, player_id):
        return
    kw = dict(gs=gs, player_id=player_id, next_turn_preview=next_turn_preview)
    cid = (getattr(card, "card_id", None) or step_cid or "") if card is not None else (step_cid or "")
    prof = armor_profile(cid) or (armor_profile(step_cid) if step_cid != cid else None)
    if prof is not None and prof.on_play:
        odyn_armor_to_attack(fighters, prof.on_play, **kw)
    ctype = (getattr(card, "cardtype", None) or "") if card is not None else ""
    if ctype == "SPELL":
        n = sum(
            1 for c in _living_minion_card_ids(fighters, gs, player_id)
            if (armor_profile(c) or _EMPTY).on_spell_cast_cost
        )
        cost = _card_cost(card)
        if n and cost:
            odyn_armor_to_attack(fighters, cost, events=n, **kw)
    elif ctype == "LOCATION":
        for c in _living_minion_card_ids(fighters, gs, player_id):
            p = armor_profile(c)
            if p is not None and p.on_location_use:
                odyn_armor_to_attack(fighters, p.on_location_use, **kw)
    elif ctype == "MINION" and prof is not None and prof.on_damage_dealt:
        # 米诺陶牛头人等突袭 / 冲锋随从：上场就会攻击，造成的伤害 = 攻击力
        tags = getattr(card, "tags", {}) or {}
        if tags.get("CHARGE") or (tags.get("RUSH") and _enemy_has_attackable_minion(gs, player_id)):
            atk = int(tags.get("ATK", 0) or getattr(card, "atk", 0) or 0)
            if atk > 0:
                odyn_armor_to_attack(fighters, atk, **kw)


def odyn_board_damage_dealers(fighters: List[dict], gs, player_id) -> None:
    """场上「每当本随从造成伤害时获得等量护甲」的随从：每次攻击获得等同攻击力的护甲。

    攻击次序默认这些随从先于英雄攻击（随从先打是常规打法）。
    """
    bonus = odyn_dealer_armor(fighters, gs, player_id)
    if bonus > 0:
        from .hero_power_p0 import _apply_dh_claws

        _apply_dh_claws(bonus)([], fighters, mult=1, gs=gs, player_id=player_id)


def odyn_dealer_armor(minion_fighters: List[dict], gs, player_id) -> int:
    """场上「造成伤害时获得等量护甲」随从本回合攻击会带来的护甲总量（已含摇滚明星加成）。"""
    if not odyn_active(gs, player_id):
        return 0
    total = 0
    for f in list(minion_fighters):
        if f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
            continue
        prof = armor_profile(str(f.get("card_id") or ""))
        if prof is None or not prof.on_damage_dealt:
            continue
        atk = int(f.get("atk", 0) or 0)
        swings = int(f.get("attacks_left", 0) or 0)
        if not f.get("can_face", True) and not _enemy_has_attackable_minion(gs, player_id):
            continue
        if atk > 0 and swings > 0:
            total += _event_armor(atk, minion_fighters, gs, player_id) * swings
    return total


def odyn_on_friendly_death(dead: dict, fighters: List[dict]) -> None:
    """友方随从在斩杀线里死亡：亡语护甲（厚皮科多兽、废铁魔像等）。"""
    ctx = _ctx()
    if ctx is None:
        return
    gs, player_id = ctx
    prof = armor_profile(str(dead.get("card_id") or ""))
    if prof is None:
        return
    armor = int(prof.deathrattle or 0)
    if prof.deathrattle_atk:
        armor += max(0, int(dead.get("atk", 0) or 0))
    if armor > 0:
        odyn_armor_to_attack(fighters, armor, gs=gs, player_id=player_id)


def odyn_on_friendly_damaged(victim: dict, fighters: List[dict], gs, player_id) -> None:
    """友方随从受到伤害：自身「受到伤害时获得护甲」+ 场上铸甲师等。"""
    if not odyn_active(gs, player_id):
        return
    armor = 0
    prof = armor_profile(str(victim.get("card_id") or ""))
    if prof is not None and prof.on_damaged_self and int(victim.get("health", 0) or 0) > 0:
        armor += prof.on_damaged_self
    if armor > 0:
        odyn_armor_to_attack(fighters, armor, gs=gs, player_id=player_id)
    for cid in _living_minion_card_ids(fighters, gs, player_id):
        p = armor_profile(cid)
        if p is not None and p.on_friendly_damaged:
            odyn_armor_to_attack(fighters, p.on_friendly_damaged, gs=gs, player_id=player_id)


from .armor_text import ArmorProfile as _AP  # noqa: E402

_EMPTY = _AP()


# ---------------------------------------------------------------- 注册


def _noop(*_a, **_kw):
    return SpellApplyResult()


def _apply_sanitize_forged(
    taunts, fighters, *, mult=1, enemy_shield=False, spell_power=0, gs=None, player_id=None, **_kw,
) -> SpellApplyResult:
    """清理污染（已锻造）YOG_502t：获得 3 点护甲，然后对所有随从造成等同于护甲的伤害。"""
    from .spell_p0_aoe import _apply_all_minions_aoe_spell, _sd

    armor = 0
    if gs is not None and player_id is not None:
        hero = gs.get_hero(player_id)
        if hero:
            armor = int(hero.tags.get("ARMOR", 0) or 0)
    dmg = _sd(armor + 3, mult=mult, spell_power=spell_power)
    if dmg <= 0:
        return SpellApplyResult()
    return _apply_all_minions_aoe_spell(taunts, fighters, dmg)


def _bc_body(t, f, *, card=None, mult=1, **_kw):
    """没建模的加护甲战吼随从：只召唤身材（护甲由 odyn_after_step 结算）。"""
    from .arena_gap_2026_12 import _summon_bc_body

    _summon_bc_body(f, card, mult=mult)
    return SpellApplyResult()


def armor_hero_power_def(card_id: str) -> Optional[BoardSpellDef]:
    """没建模的加护甲英雄技能：奥丁生效时才可用（护甲由结算点统一计入）。"""
    prof = armor_profile(card_id)
    if prof is None or not prof.on_play:
        return None
    return BoardSpellDef((card_id,), 2, card_id, _noop)


def _iter_cards() -> Iterable[dict]:
    import json
    import os

    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "json", "cards_zhCN.json",
    )
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return []


def _register_odyn_cards() -> None:
    from .battlecry_board import BATTLECRY_PLAYABLE_IF, BOARD_BATTLECRY, get_battlecry_def
    from .spell_board import SPELL_PLAYABLE_IF

    _register(BoardSpellDef(
        card_ids=("YOG_502t",),
        base_cost=4,
        name="清理污染",
        apply=_apply_sanitize_forged,
        uses_random=False,
    ))
    table = _card_table()
    for c in _iter_cards():
        cid = c.get("id") or ""
        prof = table.get(cid)
        if prof is None or not prof.on_play:
            continue
        ctype = c.get("type")
        name = c.get("name") or cid
        cost = int(c.get("cost") or 0)
        if ctype == "SPELL" and get_board_spell_def(cid) is None:
            _register(BoardSpellDef((cid,), cost, name, _noop))
            SPELL_PLAYABLE_IF[cid] = odyn_active
        elif ctype == "MINION" and get_battlecry_def(cid) is None:
            BOARD_BATTLECRY[cid] = BoardSpellDef((cid,), cost, name, _bc_body)
            BATTLECRY_PLAYABLE_IF[cid] = odyn_active


def _register_odyn_hero_powers() -> None:
    from .hero_power_board import HERO_POWER_USABLE_IF, _register_hero_power

    # 战士技能：效果只有护甲，没奥丁时不影响斩杀（护甲由结算点按技能说明计入）
    for key, name in (("__warrior_armor_2", "全副武装"), ("__warrior_armor_4", "铜墙铁壁")):
        _register_hero_power(BoardSpellDef((key,), 2, name, _noop))
        HERO_POWER_USABLE_IF[key] = odyn_active


_register_odyn_cards()
_register_odyn_hero_powers()
