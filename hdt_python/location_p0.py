# location_p0.py — P0 地标效果

from __future__ import annotations

from typing import List, Optional, TYPE_CHECKING

from .board_damage import (
    attacks_per_turn,
    build_board_card,
    effective_attack_from_tags,
    is_silenced,
)
from .location_board import _register_location
from .spell_board import (
    BoardSpellDef,
    SpellApplyResult,
    _apply_random_split_damage,
    hand_effect_active,
)

if TYPE_CHECKING:
    from .power_parser import Entity, GameState


def _entity_windfury(entity: "Entity") -> bool:
    if is_silenced(entity):
        return False
    return attacks_per_turn(entity) > 1


def _entity_can_attack_this_turn(entity: "Entity", *, active_turn: bool = True) -> bool:
    view = build_board_card(entity, active_turn)
    return view.can_attack_minion or view.can_attack_hero


def pick_cathedral_buff_target(
    gs: "GameState",
    player_id: int,
    *,
    active_turn: bool = True,
) -> Optional["Entity"]:
    """
    赎罪教堂 +2/+1 目标：
    1. 本回合可攻击随从中，优先风怒，同档取攻击最低
    2. 无风怒则取可攻击中攻击最低
    """
    candidates: List[tuple] = []
    for m in gs.get_board(player_id):
        if not _entity_can_attack_this_turn(m, active_turn=active_turn):
            continue
        atk = effective_attack_from_tags(m.tags)
        if atk <= 0 and m.atk > 0:
            atk = m.atk
        wf = _entity_windfury(m)
        candidates.append((0 if wf else 1, atk, m.entity_id, m))
    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    return candidates[0][3]


def _buff_friendly_minion(
    fighters: List[dict],
    entity_id: int,
    *,
    bonus_atk: int,
    bonus_health: int,
) -> bool:
    for i, f in enumerate(fighters):
        if f.get("kind") != "minion" or f.get("health", 0) <= 0:
            continue
        if f.get("entity_id") != entity_id:
            continue
        fighters[i] = dict(f)
        fighters[i]["atk"] = fighters[i].get("atk", 0) + bonus_atk
        fighters[i]["health"] = fighters[i].get("health", 0) + bonus_health
        return True
    return False


def _apply_cathedral_of_atonement(
    taunts,
    fighters,
    *,
    mult: int,
    enemy_shield,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    **_kw,
) -> SpellApplyResult:
    """赎罪教堂：+2/+1，优先风怒可攻随从，否则攻击最低的可攻随从。"""
    if gs is None or player_id is None:
        return SpellApplyResult()
    target = pick_cathedral_buff_target(gs, player_id)
    if target is None:
        return SpellApplyResult()
    bonus_atk = 2 * mult
    bonus_hp = 1 * mult
    eid = target.entity_id
    if not _buff_friendly_minion(
        fighters, eid, bonus_atk=bonus_atk, bonus_health=bonus_hp,
    ):
        atk = effective_attack_from_tags(target.tags)
        if atk <= 0 and target.atk > 0:
            atk = target.atk
        attacks = 0
        view = build_board_card(target, True)
        if view.can_attack_minion or view.can_attack_hero:
            used = int(target.tags.get("NUM_ATTACKS_THIS_TURN", 0) or 0)
            attacks = max(attacks_per_turn(target) - used, 0)
        fighters.append({
            "kind": "minion",
            "entity_id": eid,
            "card_id": target.card_id or "",
            "atk": atk + bonus_atk,
            "health": target.current_health + bonus_hp,
            "attacks_left": attacks,
            "can_face": view.can_attack_hero,
        })
    return SpellApplyResult()


def erupting_volcano_total_damage(
    *,
    card: Optional["Entity"] = None,
    fire_spell_played_this_turn: bool = False,
    mult: int = 1,
) -> int:
    """喷发火山：本回合已打火系法术 6 伤，否则 3 伤（随机 split 敌人）。"""
    powered = fire_spell_played_this_turn or hand_effect_active(card)
    return (6 if powered else 3) * mult


def _apply_erupting_volcano(
    taunts,
    fighters,
    *,
    mult,
    enemy_shield,
    rng=None,
    card=None,
    fire_spell_played_this_turn=False,
    **_kw,
) -> SpellApplyResult:
    total = erupting_volcano_total_damage(
        card=card,
        fire_spell_played_this_turn=fire_spell_played_this_turn,
        mult=mult,
    )
    roll = rng if rng is not None else __import__("random").Random(0)
    return _apply_random_split_damage(
        taunts, fighters, total, enemy_shield=enemy_shield,
        rng=roll, include_enemy_hero=True,
    )


def _has_friendly_minion(gs: "GameState", player_id: int) -> bool:
    return any(
        m.current_health > 0
        for m in gs.get_board(player_id)
    )


def location_has_valid_target(
    defn: BoardSpellDef,
    gs: "GameState",
    player_id: int,
) -> bool:
    if "REV_290" in defn.card_ids or "CORE_REV_290" in defn.card_ids:
        return pick_cathedral_buff_target(gs, player_id) is not None
    ids = set(defn.card_ids)
    if ids & {"TIME_044", "TIME_044t1", "TIME_044t2", "JAM_009", "WW_001t11", "TTN_465"}:
        return _has_friendly_minion(gs, player_id)
    return True


def _pick_buff_fighter_index(fighters: List[dict]) -> Optional[int]:
    """优选：本回合可攻且可打脸的随从（抬攻直接加场攻）。"""
    best_idx: Optional[int] = None
    best_key = None
    for i, f in enumerate(fighters):
        if f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
            continue
        if f.get("dormant"):
            continue
        atk_left = int(f.get("attacks_left", 0) or 0)
        can_face = bool(f.get("can_face", True))
        atk = int(f.get("atk", 0) or 0)
        # 可攻可打脸优先，其次仅可攻，再次任意活随从
        key = (
            2 if atk_left > 0 and can_face else (1 if atk_left > 0 else 0),
            atk_left * (atk + 2) if can_face else 0,
            atk,
        )
        if best_key is None or key > best_key:
            best_key = key
            best_idx = i
    return best_idx


def _pick_set_stats_fighter_index(
    fighters: List[dict],
    *,
    new_atk: int,
    new_health: int,
) -> Optional[int]:
    """将属性设为固定值时，选本回合打脸收益最大的友方随从（冲锋食尸鬼等）。"""
    best_idx: Optional[int] = None
    best_key = None
    for i, f in enumerate(fighters):
        if f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
            continue
        if f.get("dormant"):
            continue
        old_atk = int(f.get("atk", 0) or 0)
        swings = int(f.get("attacks_left", 0) or 0)
        can_face = bool(f.get("can_face", True))
        face_delta = swings * (new_atk - old_atk) if can_face and swings > 0 else -10_000
        key = (
            face_delta,
            1 if swings > 0 and can_face else 0,
            1 if swings > 0 else 0,
            -old_atk,
        )
        if best_key is None or key > best_key:
            best_key = key
            best_idx = i
    return best_idx


def _apply_magma_fist_rock(
    taunts,
    fighters,
    *,
    mult: int = 1,
    enemy_shield=False,
    **_kw,
) -> SpellApplyResult:
    """魔拳岩 WW_001t11：将一个随从变为 6/7（斩杀取本回合打脸收益最大的友方）。

    对账指定了目标（日志里实际点的随从）时按指定目标结算：友方或敌方随从都可以。
    """
    from .spell_board import forced_friendly_fighter_index, forced_spell_target

    del enemy_shield
    new_atk = 6 * max(int(mult), 1)
    new_hp = 7 * max(int(mult), 1)
    card = _kw.get("card")
    forced_enemy = forced_spell_target(card)
    if isinstance(forced_enemy, int):
        for u in taunts:
            if u.get("entity_id") == forced_enemy and int(u.get("health", 0) or 0) > 0:
                u["atk"] = new_atk
                u["health"] = new_hp
                return SpellApplyResult()
    own = forced_friendly_fighter_index(card, fighters)
    if own is not None:
        unit = dict(fighters[own])
        unit["atk"] = new_atk
        unit["health"] = new_hp
        fighters[own] = unit
        return SpellApplyResult()
    idx = _pick_set_stats_fighter_index(
        fighters, new_atk=new_atk, new_health=new_hp,
    )
    if idx is None:
        return SpellApplyResult()
    unit = dict(fighters[idx])
    unit["atk"] = new_atk
    unit["health"] = new_hp
    fighters[idx] = unit
    return SpellApplyResult()


def _apply_gnomeregan_buff(
    taunts,
    fighters,
    *,
    mult: int = 1,
    enemy_shield=False,
    divine_shield: bool = False,
    **_kw,
) -> SpellApplyResult:
    """诺莫瑞根系列：使一个友方随从 +2/+1（未来形态另给圣盾）。亡语打脸 v1 不计。"""
    _ = taunts, enemy_shield
    idx = _pick_buff_fighter_index(fighters)
    if idx is None:
        return SpellApplyResult()
    bonus_atk = 2 * mult
    bonus_hp = 1 * mult
    f = dict(fighters[idx])
    f["atk"] = int(f.get("atk", 0) or 0) + bonus_atk
    f["health"] = int(f.get("health", 0) or 0) + bonus_hp
    if divine_shield:
        f["shield"] = True
    fighters[idx] = f
    return SpellApplyResult()


def _apply_gnomeregan_past(taunts, fighters, *, mult=1, enemy_shield=False, **kw):
    return _apply_gnomeregan_buff(
        taunts, fighters, mult=mult, enemy_shield=enemy_shield, divine_shield=False, **kw,
    )


def _apply_gnomeregan_present(taunts, fighters, *, mult=1, enemy_shield=False, **kw):
    # 现在：+2/+1 + 亡语 2 脸（v1 仅 buff）
    return _apply_gnomeregan_buff(
        taunts, fighters, mult=mult, enemy_shield=enemy_shield, divine_shield=False, **kw,
    )


def _apply_gnomeregan_future(taunts, fighters, *, mult=1, enemy_shield=False, **kw):
    return _apply_gnomeregan_buff(
        taunts, fighters, mult=mult, enemy_shield=enemy_shield, divine_shield=True, **kw,
    )


def _apply_glitter_dancefloor(
    taunts,
    fighters,
    *,
    mult=1,
    enemy_shield=False,
    **_kw,
) -> SpellApplyResult:
    """闪亮舞池：使你的所有随从获得突袭（上场疲劳随从可攻怪、不可打脸）。"""
    _ = taunts, enemy_shield, mult
    for i, f in enumerate(fighters):
        if f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
            continue
        if f.get("dormant"):
            continue
        atk = int(f.get("atk", 0) or 0)
        if atk <= 0:
            continue
        updated = dict(f)
        updated["rush"] = True
        if int(updated.get("attacks_left", 0) or 0) <= 0:
            # 召唤疲劳 → 突袭：可攻随从一次，仍不能打脸
            updated["attacks_left"] = 1
            updated["can_face"] = False
        fighters[i] = updated
    return SpellApplyResult()


def _apply_forge_of_wills(
    taunts,
    fighters,
    *,
    mult=1,
    enemy_shield=False,
    **_kw,
) -> SpellApplyResult:
    """意志熔炉 TTN_465：选择一个友方随从，召唤一个具有其属性值和突袭的巨人（实战 2027-01-01）。

    复制的是当前攻击力/生命值。选攻击力最高的友方随从（同攻取血多）；场满不召唤。
    """
    from .rush_p0 import _summon_rush_fighter
    from .spell_board import friendly_board_has_room

    _ = taunts, enemy_shield, mult
    if not friendly_board_has_room(fighters):
        return SpellApplyResult()
    best = None
    for f in fighters:
        if f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
            continue
        if f.get("dormant"):
            continue
        key = (int(f.get("atk", 0) or 0), int(f.get("health", 0) or 0))
        if best is None or key > best[0]:
            best = (key, f)
    if best is None or best[0][0] <= 0:
        return SpellApplyResult()
    atk, hp = best[0]
    _summon_rush_fighter(fighters, atk, hp, "TTN_465t")
    return SpellApplyResult()


def _register_p0_locations() -> None:
    _register_location(BoardSpellDef(
        card_ids=("TTN_465",),
        base_cost=0,
        name="意志熔炉",
        apply=_apply_forge_of_wills,
        uses_random=False,
    ))
    _register_location(BoardSpellDef(
        card_ids=("REV_290", "CORE_REV_290"),
        base_cost=0,
        name="赎罪教堂",
        apply=_apply_cathedral_of_atonement,
        uses_random=False,
    ))
    _register_location(BoardSpellDef(
        card_ids=("CATA_584",),
        base_cost=0,
        name="喷发火山",
        apply=_apply_erupting_volcano,
        uses_random=True,
    ))
    _register_location(BoardSpellDef(
        card_ids=("TIME_044",),
        base_cost=0,
        name="过去的诺莫瑞根",
        apply=_apply_gnomeregan_past,
        uses_random=False,
    ))
    _register_location(BoardSpellDef(
        card_ids=("TIME_044t1",),
        base_cost=0,
        name="现在的诺莫瑞根",
        apply=_apply_gnomeregan_present,
        uses_random=False,
    ))
    _register_location(BoardSpellDef(
        card_ids=("TIME_044t2",),
        base_cost=0,
        name="未来的诺莫瑞根",
        apply=_apply_gnomeregan_future,
        uses_random=False,
    ))
    _register_location(BoardSpellDef(
        card_ids=("JAM_009",),
        base_cost=0,
        name="闪亮舞池",
        apply=_apply_glitter_dancefloor,
        uses_random=False,
    ))
    _register_location(BoardSpellDef(
        card_ids=("WW_001t11",),
        base_cost=0,
        name="魔拳岩",
        apply=_apply_magma_fist_rock,
        uses_random=False,
    ))


_register_p0_locations()
