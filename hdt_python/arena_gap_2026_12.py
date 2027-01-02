"""2026-12 竞技场卡池缺口：会影响斩杀的卡牌（HSReplay 竞技场卡池 1181 张对照）。

只接入影响本回合斩杀的效果：打脸/解场伤害、消灭、本回合能攻击的随从（冲锋/突袭）、加攻、武器。
抽牌、发现、回血、召唤本回合不能攻击的随从等不影响斩杀，不接入（见 docs/TODO.md）。

条件 / 随机部分的处理原则：宁可少算，不误报斩杀。
- 「快枪 / 上回合施放过法术」等条件：日志里满足时手牌发光（POWERED_UP），否则不触发。
- 费用随局面减少的牌（棱彩光束等）只在能读到条件时减费，否则按原价。
"""
from __future__ import annotations

import random
from copy import deepcopy
from typing import Callable, List, Optional

from .arena_season_bulk import (
    _SpellSpec,
    _load_cards,
    _log,
    _make_spell_apply,
    _register_rush_cards,
    _register_weapons,
    _summon_bc_body,
)
from .battlecry_board import _register_bc
from .combat_sim import project_board_face_after_spell
from .deathrattle import on_minion_died
from .location_board import _register_location
from .spell_board import (
    BoardSpellDef,
    SpellApplyResult,
    _add_temp_hero_attack,
    _apply_buff_to_spell_target,
    _apply_random_split_damage,
    _register,
    _remove_dead_taunts,
    _summon_friendly_fighter,
    forced_friendly_fighter_index,
    hand_effect_active,
    scaled_spell_damage as _sd,
    unit_is_undead,
)

_REGISTERED = False


# ---------------------------------------------------------------- 通用小工具
def _alive_enemy_minions(t: List[dict]) -> List[dict]:
    return [
        u for u in t
        if u.get("kind") != "hero" and int(u.get("health", 0) or 0) > 0 and not u.get("dormant")
    ]


def _alive_friendly_minions(f: List[dict]) -> List[dict]:
    return [u for u in f if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0]


def _hit_enemy_minion(unit: dict, amount: int, t: List[dict], f: List[dict]) -> None:
    """对敌方随从造成伤害（圣盾挡一次），死亡时结算亡语。"""
    if amount <= 0 or int(unit.get("health", 0) or 0) <= 0:
        return
    if unit.get("dormant"):
        return
    if unit.get("shield"):
        unit["shield"] = False
        return
    from .board_damage import cap_hit_damage
    from .deathrattle import note_enemy_minion_damaged, resolve_minion_death

    unit["health"] = int(unit.get("health", 0) or 0) - cap_hit_damage(unit, amount)
    note_enemy_minion_damaged(unit, t)
    if unit["health"] <= 0:
        unit["health"] = 0
        resolve_minion_death(unit, t, f)  # 先复生判定，亡语照样触发


def _hit_friendly_minion(unit: dict, amount: int) -> None:
    if amount <= 0 or int(unit.get("health", 0) or 0) <= 0:
        return
    if unit.get("shield"):
        unit["shield"] = False
        return
    unit["health"] = max(0, int(unit.get("health", 0) or 0) - amount)


def _best_buff_index(f: List[dict], keep: Optional[Callable[[dict], bool]] = None) -> Optional[int]:
    """优选本回合可攻、可打脸、攻击高的友方随从（加攻直接变成场攻）。"""
    best_i, best_key = None, None
    for i, u in enumerate(f):
        if u.get("kind") != "minion" or int(u.get("health", 0) or 0) <= 0 or u.get("dormant"):
            continue
        if keep is not None and not keep(u):
            continue
        left = int(u.get("attacks_left", 0) or 0)
        face = bool(u.get("can_face", True))
        atk = int(u.get("atk", 0) or 0)
        key = (2 if left > 0 and face else (1 if left > 0 else 0), left * (atk + 2) if face else 0, atk)
        if best_key is None or key > best_key:
            best_i, best_key = i, key
    return best_i


def _buff_best(f: List[dict], atk: int, hp: int, keep=None, card=None) -> None:
    i = forced_friendly_fighter_index(card, f)
    if i is None:
        i = _best_buff_index(f, keep)
    if i is not None:
        _apply_buff_to_spell_target(f, ("fighter", i, f[i]), bonus_atk=atk, bonus_health=hp)


def _score(t: List[dict], f: List[dict], enemy_shield: bool, res: SpellApplyResult) -> int:
    face = int(res.direct_face_damage or 0) + int(res.battlecry_face_damage or 0)
    return face + (project_board_face_after_spell(t, f, enemy_shield) or 0)


def _pick_best_enemy_center(t, f, enemy_shield, apply_at) -> SpellApplyResult:
    """枚举敌方随从作为中心目标，取解场后打脸最高的一个（相邻 / 连锁伤害类）。"""
    cands = _alive_enemy_minions(t)
    if not cands:
        return SpellApplyResult()
    best_eid, best = None, None
    for c in cands:
        ts, fs = deepcopy(t), deepcopy(f)
        center = next(u for u in ts if u.get("entity_id") == c.get("entity_id"))
        res = apply_at(ts, fs, center)
        s = _score(ts, fs, enemy_shield, res)
        if best is None or s > best:
            best_eid, best = c.get("entity_id"), s
    center = next(u for u in t if u.get("entity_id") == best_eid)
    return apply_at(t, f, center)


def _neighbors_by_pos(t: List[dict], center: dict) -> List[dict]:
    """按 zone_pos 排序后的左右邻居（离中心由近到远：左1, 右1, 左2, 右2 ...）。"""
    row = sorted(_alive_enemy_minions(t), key=lambda u: int(u.get("zone_pos", 0) or 0))
    if center not in row:
        return []
    k = row.index(center)
    left, right = row[:k][::-1], row[k + 1:]
    return [left, right]


# ---------------------------------------------------------------- 法术
def _spec(kind: str, amount: int = 0, amount2: int = 0) -> Callable:
    return _make_spell_apply(_SpellSpec(kind, amount, amount2))


def _apply_aftershocks(t, f, *, mult=1, enemy_shield=False, spell_power=0, **kw):
    """余震：对所有随从造成 1 点伤害，共三次（每次都吃法强）。"""
    aoe = _spec("all_minions_aoe", 1)
    total = SpellApplyResult()
    for _ in range(3):
        res = aoe(t, f, mult=mult, enemy_shield=enemy_shield, spell_power=spell_power, **kw)
        total.self_hero_heal = int(total.self_hero_heal or 0) + int(res.self_hero_heal or 0)
    return total


def _prismatic_beam_cost(gs, player_id) -> int:
    """棱彩光束：每有一个敌方随从，费用减少 1。"""
    opp = gs.opponent_player_id if player_id == gs.local_player_id else gs.local_player_id
    n = sum(1 for e in gs.get_board(opp) if getattr(e, "is_minion", False))
    return max(0, 7 - n)


def _apply_calm(t, f, *, mult=1, **_kw):
    """平心静气：所有敌方随从 -2 攻，消灭攻击力变为 0 的随从。"""
    minus = 2 * max(int(mult), 1)
    for u in _alive_enemy_minions(t):
        u["atk"] = max(0, int(u.get("atk", 0) or 0) - minus)
        if u["atk"] <= 0:
            u["health"] = 0
            on_minion_died(u, t, f)
    _remove_dead_taunts(t)
    return SpellApplyResult()


def _apply_hold_it(t, f, *, mult=1, enemy_shield=False, **_kw):
    """不许乱动：使一个随从变为 1/1（斩杀取挡路最硬的敌方嘲讽；快枪 1 伤不计）。"""
    taunts = [u for u in _alive_enemy_minions(t) if u.get("taunt")]
    if not taunts:
        return SpellApplyResult()
    target = max(taunts, key=lambda u: (int(u.get("health", 0) or 0), bool(u.get("shield"))))
    target["atk"] = 1
    target["health"] = 1
    return SpellApplyResult()


def _apply_heat_wave(t, f, *, mult=1, enemy_shield=False, spell_power=0, **_kw):
    """热浪来袭：对一个敌方随从及其相邻随从造成 2 点伤害（快枪全体敌人不计）。"""
    dmg = _sd(2, mult=mult, spell_power=spell_power)

    def at(ts, fs, center):
        sides = _neighbors_by_pos(ts, center)
        hits = [center] + [s[0] for s in sides if s]
        for u in hits:
            _hit_enemy_minion(u, dmg, ts, fs)
        _remove_dead_taunts(ts)
        return SpellApplyResult()

    return _pick_best_enemy_center(t, f, enemy_shield, at)


def _apply_cleave_darkness(t, f, *, mult=1, enemy_shield=False, spell_power=0, **_kw):
    """裂地黑暗：对一个随从造成 5 点伤害，并向左右延续，每次少 1 点。"""
    base = _sd(5, mult=mult, spell_power=spell_power)

    def at(ts, fs, center):
        sides = _neighbors_by_pos(ts, center)  # 先取邻居：中心死后就不在场上了
        _hit_enemy_minion(center, base, ts, fs)
        for side in sides:
            for k, u in enumerate(side, start=1):
                if base - k <= 0:
                    break
                _hit_enemy_minion(u, base - k, ts, fs)
        _remove_dead_taunts(ts)
        return SpellApplyResult()

    return _pick_best_enemy_center(t, f, enemy_shield, at)


def _apply_silver_sea(t, f, *, mult=1, enemy_shield=False, spell_power=0, rng=None, **_kw):
    """银樽海韵：2 点伤害随机分配到所有敌方随从（不打英雄）。"""
    return _apply_random_split_damage(
        t, f, _sd(2, mult=mult, spell_power=spell_power),
        enemy_shield=enemy_shield, rng=rng, include_enemy_hero=False,
    )


def _apply_slam_dunk(t, f, *, mult=1, enemy_shield=False, spell_power=0, rng=None, **kw):
    """大力扣杀：造成 4 点伤害，随机使一个友方随从 +4/+4。"""
    res = _spec("face_direct", 4)(t, f, mult=mult, enemy_shield=enemy_shield,
                                  spell_power=spell_power, rng=rng, **kw)
    mins = [i for i, u in enumerate(f) if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0]
    if mins:
        i = (rng or random.Random()).choice(mins) if rng is not None else _best_buff_index(f)
        if i is not None:
            _apply_buff_to_spell_target(f, ("fighter", i, f[i]),
                                        bonus_atk=4 * max(int(mult), 1), bonus_health=4 * max(int(mult), 1))
    return res


def _apply_misfire(t, f, *, mult=1, enemy_shield=False, spell_power=0, rng=None, **_kw):
    """误炸：对随机随从（双方）依次造成 3、2、1 点伤害（快枪选目标不计）。"""
    r = rng or random.Random()
    for base in (3, 2, 1):
        dmg = _sd(base, mult=mult, spell_power=spell_power)
        pool = [("e", u) for u in _alive_enemy_minions(t)] + [("f", u) for u in _alive_friendly_minions(f)]
        if not pool:
            break
        side, u = r.choice(pool)
        if side == "e":
            _hit_enemy_minion(u, dmg, t, f)
        else:
            _hit_friendly_minion(u, dmg)
    _remove_dead_taunts(t)
    return SpellApplyResult()


def _apply_acupuncture(t, f, *, mult=1, enemy_shield=False, spell_power=0, **_kw):
    """针灸：对双方英雄各造成 4 点伤害。"""
    dmg = _sd(4, mult=mult, spell_power=spell_power)
    return SpellApplyResult(direct_face_damage=0 if enemy_shield else dmg, self_hero_damage=dmg)


def _apply_elemental_destruction(t, f, *, mult=1, enemy_shield=False, spell_power=0, rng=None, **_kw):
    """元素毁灭：对所有随从造成 4-5 点伤害（每个随从各自随机）。"""
    r = rng or random.Random()
    for u in list(_alive_enemy_minions(t)):
        base = r.choice((4, 5)) if rng is not None else 4
        _hit_enemy_minion(u, _sd(base, mult=mult, spell_power=spell_power), t, f)
    for u in _alive_friendly_minions(f):
        base = r.choice((4, 5)) if rng is not None else 5
        _hit_friendly_minion(u, _sd(base, mult=mult, spell_power=spell_power))
    _remove_dead_taunts(t)
    return SpellApplyResult()


def _summon_and_attack_random(t, f, *, count, atk, hp, card_id, enemy_shield, rng) -> SpellApplyResult:
    """召唤随从并立即各攻击一个随机敌人（英雄或随从，无视嘲讽）。"""
    from .lethal_checker import LethalChecker

    r = rng or random.Random()
    face = 0
    hero_shield = bool(enemy_shield)
    for _ in range(count):
        before = len(f)
        _summon_friendly_fighter(f, atk, hp, card_id=card_id)
        if len(f) == before:
            break  # 场面已满
        unit = f[-1]
        pool = ["hero"] + _alive_enemy_minions(t)
        target = r.choice(pool) if rng is not None else (
            "hero" if len(pool) == 1 else min(pool[1:], key=lambda u: int(u.get("health", 0) or 0))
        )
        if target == "hero":
            if hero_shield:
                hero_shield = False  # 圣盾挡掉第一次
            else:
                face += int(unit.get("atk", 0) or 0)
            continue
        attacker = dict(unit, attacks_left=1)
        LethalChecker._apply_single_attack_core(attacker, target)
        unit["health"] = attacker["health"]
        unit["shield"] = attacker.get("shield", False)
        if int(target.get("health", 0) or 0) <= 0:
            target["health"] = 0
            on_minion_died(target, t, f)
        _remove_dead_taunts(t)
    return SpellApplyResult(direct_face_damage=face)


def _apply_night_of_ghouls(t, f, *, mult=1, enemy_shield=False, rng=None, **_kw):
    """食尸鬼之夜：召唤五个 1/1 食尸鬼并使其攻击随机敌人。"""
    return _summon_and_attack_random(
        t, f, count=5 * max(int(mult), 1), atk=1, hp=1, card_id="VAC_445t",
        enemy_shield=enemy_shield, rng=rng,
    )


def _apply_tsunami(t, f, *, mult=1, enemy_shield=False, rng=None, **_kw):
    """海啸：召唤三个 3/6 水元素并使其攻击随机敌人（冻结不影响斩杀）。"""
    return _summon_and_attack_random(
        t, f, count=3 * max(int(mult), 1), atk=3, hp=6, card_id="VAC_509t",
        enemy_shield=enemy_shield, rng=rng,
    )


def _apply_guardians_might(t, f, *, mult=1, enemy_shield=False, **_kw):
    """守护者的力量：使一个友方随从 +2/+2，然后对所有其他随从造成等同其攻击力的伤害。"""
    i = _best_buff_index(f)
    if i is None:
        return SpellApplyResult()
    _apply_buff_to_spell_target(f, ("fighter", i, f[i]), bonus_atk=2, bonus_health=2)
    me = f[i]
    dmg = int(me.get("atk", 0) or 0)
    from .combat_sim import unit_is_dormant

    # 休眠随从不受伤害（嗜睡巨龙等）
    for u in list(_alive_enemy_minions(t)):
        if not unit_is_dormant(u):
            _hit_enemy_minion(u, dmg, t, f)
    for u in _alive_friendly_minions(f):
        if u is not me and not unit_is_dormant(u):
            _hit_friendly_minion(u, dmg)
    _remove_dead_taunts(t)
    return SpellApplyResult()


def _apply_buff_spell(atk: int, hp: int, keep=None) -> Callable:
    def _fn(t, f, *, mult=1, **_kw):
        m = max(int(mult), 1)
        _buff_best(f, atk * m, hp * m, keep, card=_kw.get("card"))
        return SpellApplyResult()
    return _fn


def _apply_buff_all_friendly(atk: int, hp: int) -> Callable:
    def _fn(t, f, *, mult=1, **_kw):
        m = max(int(mult), 1)
        for i, u in enumerate(f):
            if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0:
                _apply_buff_to_spell_target(f, ("fighter", i, u), bonus_atk=atk * m, bonus_health=hp * m)
        return SpellApplyResult()
    return _fn


def _apply_law_aura(t, f, *, mult=1, **_kw):
    """警务光环：你最左边的随从 +2 攻并获得吸血。"""
    mins = [(i, u) for i, u in enumerate(f) if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0]
    if not mins:
        return SpellApplyResult()
    i, u = min(mins, key=lambda iu: int(iu[1].get("zone_pos", 99) or 99))
    _apply_buff_to_spell_target(f, ("fighter", i, u), bonus_atk=2 * max(int(mult), 1), bonus_health=0)
    return SpellApplyResult()


def _weapon_unit(f: List[dict]) -> Optional[dict]:
    return next((u for u in f if u.get("kind") == "weapon"), None)


def _apply_weapon_buff(atk: int) -> Callable:
    def _fn(t, f, *, mult=1, **_kw):
        w = _weapon_unit(f)
        if w is not None:
            w["atk"] = int(w.get("atk", 0) or 0) + atk * max(int(mult), 1)
        return SpellApplyResult()
    return _fn


def _apply_upgrade(t, f, *, mult=1, gs=None, player_id=None, **kw):
    """升级！：有武器则 +1/+1，否则装备 1/3 武器。"""
    from .weapon_p0 import _equip

    w = _weapon_unit(f)
    if w is not None:
        w["atk"] = int(w.get("atk", 0) or 0) + max(int(mult), 1)
        return SpellApplyResult()
    has_weapon = bool(gs is not None and player_id is not None and gs.get_weapon(player_id))
    if not has_weapon:
        _equip(f, 1, 3, "EX1_409t", mult=mult, gs=gs, player_id=player_id)
    return SpellApplyResult()


def _apply_trial_of_fire(t, f, *, mult=1, **_kw):
    """火焰试炼：召唤五个 1/1 突袭瓦格里（突袭只能打随从，可解嘲）。"""
    for _ in range(5 * max(int(mult), 1)):
        _summon_friendly_fighter(f, 1, 1, rush=True, card_id="TTN_470t")
    return SpellApplyResult()


def _apply_floating_lessons(t, f, *, mult=1, card=None, **_kw):
    """漂浮教程：使一个随从（及手牌里随机一张）获得等同于本牌法力值消耗两倍的属性值。"""
    cost = 1
    if card is not None:
        tags = getattr(card, "tags", {}) or {}
        raw = tags.get("COST")
        if raw is None:
            raw = getattr(card, "cost", None)
        if raw is not None:
            cost = max(int(raw or 0), 0)
    n = 2 * cost * max(int(mult), 1)
    if n > 0:
        _buff_best(f, n, n, card=card)
    return SpellApplyResult()


def _apply_wound_prey(t, f, *, mult=1, **kw):
    """击伤猎物：造成 1 点伤害，召唤一只 1/1 突袭鬣狗。"""
    res = _spec("face_direct", 1)(t, f, mult=mult, **kw)
    for _ in range(max(int(mult), 1)):
        _summon_friendly_fighter(f, 1, 1, rush=True, card_id="BAR_035t")
    return res


def _apply_forbidden_fruit(t, f, *, gs=None, player_id=None, **_kw):
    """禁忌之果 YOG_529（抉择取「品尝罪孽」）：消耗所有法力，本回合英雄获得等量攻击力。

    放在线尾最优：吃掉的是打完其他牌后剩下的法力；之后法力归零（CONSUME_ALL_MANA_IDS）。
    英雄被冻结 / 本回合已攻击则无收益。
    """
    from .spell_board import remaining_steps_after_current

    rest = remaining_steps_after_current()
    mana = rest[1] if rest is not None else None
    if not mana or mana <= 0:
        return SpellApplyResult()
    if gs is not None and player_id is not None:
        hero = gs.get_hero(player_id)
        if hero is not None:
            tags = hero.tags
            if tags.get("FROZEN") or int(tags.get("NUM_ATTACKS_THIS_TURN", 0) or 0) > 0:
                return SpellApplyResult()
    _add_temp_hero_attack(f, int(mana))
    return SpellApplyResult()


def _apply_hero_attack(n: int) -> Callable:
    def _fn(t, f, *, mult=1, **_kw):
        _add_temp_hero_attack(f, n * max(int(mult), 1))
        return SpellApplyResult()
    return _fn


# ---------------------------------------------------------------- 战吼（先上身材）
def _bc(effect: Callable, *, powered_only: bool = False) -> Callable:
    def _apply(t, f, *, mult=1, card=None, **kw):
        _summon_bc_body(f, card, mult=mult)
        body = f[-1] if f and f[-1].get("card_id") == getattr(card, "card_id", None) else None
        if powered_only and not hand_effect_active(card):
            return SpellApplyResult()
        return effect(t, f, mult=mult, card=card, body=body, **kw) or SpellApplyResult()
    return _apply


def _bc_buff_undead_attack(t, f, *, mult=1, body=None, **_kw):
    """骷髅帮手：使一个友方亡灵 +2 攻。"""
    _buff_best(f, 2 * max(int(mult), 1), 0, keep=lambda u: u is not body and unit_is_undead(u))


def _bc_busybot(t, f, *, mult=1, body=None, **_kw):
    """忙碌机器人：使你攻击力为 1 的随从 +1/+1。"""
    for i, u in enumerate(f):
        if u is body or u.get("kind") != "minion" or int(u.get("health", 0) or 0) <= 0:
            continue
        if int(u.get("atk", 0) or 0) == 1:
            _apply_buff_to_spell_target(f, ("fighter", i, u), bonus_atk=1, bonus_health=1)


def _bc_wave_pool(t, f, *, mult=1, body=None, **_kw):
    """波池造浪者：使所有其他随从 -1/-1（双方）。"""
    for u in list(_alive_enemy_minions(t)):
        u["atk"] = max(0, int(u.get("atk", 0) or 0) - 1)
        u["health"] = int(u.get("health", 0) or 0) - 1
        if u["health"] <= 0:
            u["health"] = 0
            on_minion_died(u, t, f)
    for u in _alive_friendly_minions(f):
        if u is body:
            continue
        u["atk"] = max(0, int(u.get("atk", 0) or 0) - 1)
        u["health"] = max(0, int(u.get("health", 0) or 0) - 1)
    _remove_dead_taunts(t)


def _bc_weapon_expert(t, f, *, mult=1, **_kw):
    """武器专家：装备着武器则使其 +1/+1。"""
    w = _weapon_unit(f)
    if w is not None:
        w["atk"] = int(w.get("atk", 0) or 0) + 1


def _bc_hero_attack(n: int) -> Callable:
    def _fn(t, f, *, mult=1, **_kw):
        _add_temp_hero_attack(f, n * max(int(mult), 1))
    return _fn


def _friendly_pos(u: dict, gs) -> int:
    if u.get("zone_pos") is not None:
        return int(u.get("zone_pos") or 0)
    eid = u.get("entity_id")
    if gs is not None and isinstance(eid, int) and eid > 0:
        ent = gs.entities.get(eid)
        if ent is not None:
            return int(ent.tags.get("ZONE_POSITION", 0) or 0)
    return 99  # 新召唤的随从排在最右


def _apply_radiant_glyph(t, f, *, mult=1, gs=None, **_kw):
    """辐光雕文：使一个随从及其相邻随从 +1/+2（中心取可攻随从里加成后场攻最高的位置）。"""
    m = max(int(mult), 1)
    row = sorted(
        [(i, u) for i, u in enumerate(f) if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0],
        key=lambda iu: _friendly_pos(iu[1], gs),
    )
    if not row:
        return SpellApplyResult()

    def gain(k: int) -> int:
        return sum(
            int(u.get("attacks_left", 0) or 0)
            for _i, u in row[max(0, k - 1):k + 2]
        )

    k = max(range(len(row)), key=gain)
    own_idx = forced_friendly_fighter_index(_kw.get("card"), f)
    if own_idx is not None:
        k = next((j for j, (i, _u) in enumerate(row) if i == own_idx), k)
    for i, u in row[max(0, k - 1):k + 2]:
        _apply_buff_to_spell_target(f, ("fighter", i, f[i]), bonus_atk=1 * m, bonus_health=2 * m)
    return SpellApplyResult()


def _apply_crop_rotation(t, f, *, mult=1, **_kw):
    """耕地轮作：召唤四个 1/1 突袭亡灵（回合结束死亡不影响斩杀）。"""
    for _ in range(4 * max(int(mult), 1)):
        _summon_friendly_fighter(f, 1, 1, rush=True, undead=True, card_id="WW_368t")
    return SpellApplyResult()


def _apply_gilneas_flyer(t, f, *, mult=1, enemy_shield=False, **_kw):
    """吉尔尼斯宣传单：沉默一个随从并使其 -2/-2（沉默去掉嘲讽 / 圣盾 / 亡语 / 复生）。"""

    def at(ts, fs, u):
        for k in ("taunt", "shield", "reborn", "poisonous", "lifesteal"):
            u[k] = False
        u["silenced"] = True
        u.pop("deathrattle", None)
        u["atk"] = max(0, int(u.get("atk", 0) or 0) - 2)
        u["health"] = int(u.get("health", 0) or 0) - 2
        if u["health"] <= 0:
            u["health"] = 0
        _remove_dead_taunts(ts)
        return SpellApplyResult()

    return _pick_best_enemy_center(t, f, enemy_shield, at)


def _bc_blood_fiend(t, f, *, mult=1, body=None, gs=None, player_id=None, **_kw):
    """鲜血邪魔：消耗最多 4 份残骸，每份对所有其他随从（双方）造成 1 点伤害（一次一次结算，圣盾只挡第一下）。

    原先被自动归成「全场 1 点」，忽略残骸数，清场能力被严重低估（玩家反馈：清场后的斩杀没算）。
    """
    from .spell_board import player_corpses

    corpses = player_corpses(gs, player_id) if gs is not None and player_id is not None else 0
    hits = min(4, max(0, int(corpses)))
    for _ in range(hits):
        for u in list(_alive_enemy_minions(t)):
            _hit_enemy_minion(u, 1, t, f)
        for u in _alive_friendly_minions(f):
            if u is not body:
                _hit_friendly_minion(u, 1)
        _remove_dead_taunts(t)
    return SpellApplyResult()


def _apply_corpse_defile(t, f, *, mult=1, gs=None, player_id=None, **_kw):
    """邪爆：引爆一份残骸，对所有随从造成 1 点伤害；如果有随从存活，重复（每次再耗一份残骸）。

    原先只算一轮（2026-12 对账：实际把双方随从全部炸光）。
    """
    from .spell_board import player_corpses

    corpses = player_corpses(gs, player_id) if gs is not None and player_id is not None else 0
    left = max(0, int(corpses))
    dmg = max(int(mult), 1)
    for _ in range(40):
        if left <= 0:
            break
        if not _alive_enemy_minions(t) and not _alive_friendly_minions(f):
            break
        left -= 1
        for u in list(_alive_enemy_minions(t)):
            _hit_enemy_minion(u, dmg, t, f)
        for u in _alive_friendly_minions(f):
            _hit_friendly_minion(u, dmg)
        _remove_dead_taunts(t)
    return SpellApplyResult()


def _apply_mortal_strike(t, f, *, mult=1, enemy_shield=False, spell_power=0, gs=None, player_id=None, **kw):
    """致死打击：造成 4 点伤害；如果你的生命值 ≤12，改为造成 6 点。"""
    base = 4
    hero = gs.get_hero(player_id) if gs is not None and player_id is not None else None
    if hero is not None and int(getattr(hero, "current_health", 99) or 99) <= 12:
        base = 6
    return _spec("face_direct", base)(t, f, mult=mult, enemy_shield=enemy_shield,
                                      spell_power=spell_power, gs=gs, player_id=player_id, **kw)


def _bc_destroy_enemy(t, f, *, mult=1, enemy_shield=False, body=None, **kw):
    """腐臭吞噬者：消灭一个敌方随从。"""
    kw.pop("card", None)
    return _spec("destroy_enemy")(t, f, mult=mult, enemy_shield=enemy_shield, **kw)


# ---------------------------------------------------------------- 条件加攻的突袭随从
def _hand_stats(card, default_atk: int, default_hp: int):
    from .board_damage import hand_minion_attack, hand_minion_health

    if card is None:
        return default_atk, default_hp
    return int(hand_minion_attack(card) or default_atk), int(hand_minion_health(card) or default_hp)


def _rush_long_arm(t, f, *, mult=1, card=None, gs=None, player_id=None, **_kw):
    """长臂执法者：突袭、吸血；战吼：你每有一张手牌，便获得 +1 攻。

    按回合开始时手牌数减去自己（先打出它即可达到）；本回合新拿到的牌不计。
    """
    from .rush_p0 import _summon_rush_fighter

    atk, hp = _hand_stats(card, 1, 5)
    hand_left = 0
    if gs is not None and player_id is not None:
        hand_left = max(0, len(gs.get_hand(player_id)) - 1)
    m = max(int(mult), 1)
    _summon_rush_fighter(f, (atk + hand_left) * m, hp * m, "WW_342", lifesteal=True)
    return SpellApplyResult()


def _rush_beastkeeper(t, f, *, mult=1, card=None, **_kw):
    """神秘动物饲养员：突袭；战吼：如果你控制攻击力 ≥4 的随从，获得 +2/+2（按模拟到此刻的场面判断）。"""
    from .rush_p0 import _summon_rush_fighter

    atk, hp = _hand_stats(card, 3, 3)
    strong = any(
        u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0 and int(u.get("atk", 0) or 0) >= 4
        for u in f
    )
    bonus = 2 if strong else 0
    m = max(int(mult), 1)
    _summon_rush_fighter(f, (atk + bonus) * m, (hp + bonus) * m, "TTN_080")
    return SpellApplyResult()


# ---------------------------------------------------------------- 地标
def _loc_silvermoon_past(t, f, *, mult=1, enemy_shield=False, rng=None, **_kw):
    """过去的银月城：随机对一个敌方随从造成 5 点伤害。"""
    from .spell_board import _apply_random_minion_hits

    return _apply_random_minion_hits(
        t, f, hits=1, damage=5 * max(int(mult), 1), enemy_shield=enemy_shield, rng=rng,
    )


def _loc_land_end(t, f, *, mult=1, enemy_shield=False, rng=None, **_kw):
    """大地之末号：3 点伤害随机分配到所有敌人（斩杀按每回合激活一次）。"""
    return _apply_random_split_damage(
        t, f, 3 * max(int(mult), 1), enemy_shield=enemy_shield, rng=rng, include_enemy_hero=True,
    )


# ---------------------------------------------------------------- 注册
def _apply_raptor_rage(t, f, *, mult=1, **_kw) -> SpellApplyResult:
    """猛禽狂怒：召唤两只攻击时免疫的 3/3 小鸟攻击选中的敌人。

    按打脸 6 点模拟：效果强制攻击无视嘲讽，小鸟攻击时免疫不受反击；是随从攻击，不吃法强。
    小鸟攻击后本回合不能再攻击，不计入场攻。
    """
    return SpellApplyResult(direct_face_damage=6 * max(int(mult), 1))


def _apply_stalactite_drop(t, f, *, mult=1, enemy_shield=False, spell_power=0, **kw) -> SpellApplyResult:
    """钟乳落石（发掘宝藏）：对一个随从和敌方英雄造成 3 点伤害。

    随从部分按单体解场择优（优先挡路的嘲讽），英雄部分直伤打脸（吃法强）。
    """
    res = _spec("minion_direct", 3)(
        t, f, mult=mult, enemy_shield=enemy_shield, spell_power=spell_power, **kw,
    ) or SpellApplyResult()
    face = _sd(3, mult=mult, spell_power=spell_power)
    if enemy_shield and not res.broke_enemy_hero_shield:
        res.broke_enemy_hero_shield = True
    else:
        res.direct_face_damage += face
    return res


_SPELLS = [
    # (ids, 费用, 名称, apply, 随机, cost_fn)
    (("WW_380",), 2, "起爆炸药", _spec("destroy_damaged_enemy"), False, None),
    (("DEEP_010",), 4, "余震", _apply_aftershocks, False, None),
    (("WW_378",), 1, "列车烟囱", _spec("minion_direct", 1), False, None),
    (("TTN_454",), 2, "殉船", _spec("face_direct", 3), False, None),
    (("WW_336",), 7, "棱彩光束", _spec("all_enemies", 3), False, _prismatic_beam_cost),
    (("TTN_483",), 4, "平心静气", _apply_calm, False, None),
    (("YOG_508",), 2, "暮光洪流", _spec("face_direct", 3), False, None),
    (("WW_365",), 2, "不许乱动", _apply_hold_it, False, None),
    (("WW_090",), 7, "巨型风滚草！", _spec("all_minions_aoe", 6), False, None),
    (("WW_377",), 2, "热浪来袭", _apply_heat_wave, False, None),
    (("DEEP_003",), 1, "磷光射击", _spec("face_direct", 1), False, None),
    (("WORK_007",), 2, "最后期限", _spec("destroy_any"), False, None),
    (("BE_EVENT_102",), 5, "裂地黑暗", _apply_cleave_darkness, False, None),
    (("YOG_526",), 2, "触须缠握", _spec("face_direct", 3), False, None),
    (("VAC_520",), 1, "银樽海韵", _apply_silver_sea, True, None),
    (("VAC_526",), 4, "炭火", _spec("minion_direct", 7), False, None),
    (("VAC_509",), 8, "海啸", _apply_tsunami, True, None),
    (("VAC_915",), 6, "大力扣杀", _apply_slam_dunk, True, None),
    (("TTN_831",), 5, "雷电崩鸣", _spec("all_enemies", 3), False, None),
    (("DEEP_009",), 4, "向下深挖", _spec("minion_direct", 8), False, None),
    (("VAC_952",), 4, "邪能篝火", _spec("minion_direct", 4), False, None),
    (("WW_325",), 3, "脱水", _spec("minion_direct", 4), False, None),
    (("WW_348",), 2, "误炸", _apply_misfire, True, None),
    (("YOG_082",), 3, "星体射击", _spec("face_direct", 3), False, None),
    (("WORK_008",), 4, "合约细则", _spec("all_minions_aoe", 4), False, None),
    (("VAC_419",), 1, "针灸", _apply_acupuncture, False, None),
    (("WW_410",), 7, "三条七", _spec("minion_direct", 7), False, None),
    (("WW_403",), 2, "袋底藏沙", _spec("face_direct", 3), False, None),
    (("DEEP_013",), 4, "邪能陷隙", _spec("all_minions_aoe", 2), False, None),
    (("WW_409",), 3, "装填弹膛", _spec("face_direct", 2), False, None),
    (("OG_206",), 2, "雷暴术", _spec("minion_direct", 4), False, None),
    (("AT_051",), 3, "元素毁灭", _apply_elemental_destruction, True, None),
    (("VAC_445",), 4, "食尸鬼之夜", _apply_night_of_ghouls, True, None),
    # 加攻 / 武器 / 英雄攻击 / 本回合能攻击的召唤
    (("TTN_486",), 1, "魔化形态", _apply_buff_spell(3, 3), False, None),
    (("WW_810",), 4, "迷彩坐骑", _apply_buff_spell(3, 3), False, None),
    (("YOG_513",), 4, "邪恶魂笼", _apply_buff_spell(2, 2, keep=unit_is_undead), False, None),
    (("WORK_017",), 2, "银月城宣传单", _apply_buff_spell(2, 2), False, None),
    (("YOG_509",), 4, "守护者的力量", _apply_guardians_might, False, None),
    (("WW_341",), 3, "警务光环", _apply_law_aura, False, None),
    (("YOG_505",), 2, "兽性癫狂", _apply_buff_all_friendly(1, 0), False, None),
    (("CORE_EX1_160", "EX1_160"), 2, "野性之力", _apply_buff_all_friendly(1, 1), False, None),
    (("CORE_CS2_009", "CS2_009"), 2, "野性印记", _apply_buff_spell(2, 3), False, None),
    (("TTN_954",), 8, "栽培", _apply_buff_all_friendly(2, 2), False, None),
    (("TTN_841",), 5, "势如破竹", _apply_hero_attack(4), False, None),
    (("YOG_529",), 0, "禁忌之果", _apply_forbidden_fruit, False, None),
    (("WORK_005",), 4, "快刀快递", _apply_weapon_buff(2), False, None),
    (("EX1_409",), 1, "升级！", _apply_upgrade, False, None),
    (("TTN_470",), 7, "火焰试炼", _apply_trial_of_fire, False, None),
    (("BAR_801", "CORE_BAR_801"), 1, "击伤猎物", _apply_wound_prey, False, None),
    (("BE_094",), 1, "漂浮教程", _apply_floating_lessons, False, None),
    # 玩家反馈（2026-12-28）：经典牌进了竞技场卡池
    (("EX1_279", "CORE_EX1_279", "VAN_EX1_279"), 10, "炎爆术", _spec("face_direct", 10), False, None),
    (("EX1_408", "VAN_EX1_408"), 4, "致死打击", _apply_mortal_strike, False, None),
    (("CORE_RLK_035", "RLK_035"), 5, "邪爆", _apply_corpse_defile, False, None),
    # 实战日志里出现、未建模且影响斩杀的牌
    (("WW_368",), 3, "耕地轮作", _apply_crop_rotation, False, None),
    (("WORK_017t",), 2, "吉尔尼斯宣传单", _apply_gilneas_flyer, False, None),
    (("WW_001t8",), 2, "辐光雕文", _apply_radiant_glyph, False, None),
    # 2026-12-28 猎人对局：手动上报诊断里列为未建模
    (("VAC_410",), 6, "猛禽狂怒", _apply_raptor_rage, False, None),
    # 发掘宝藏（2026-12-29 实战：塌陷 + 艾泽里特蛇 + 宝石投掷者斩杀 19 血，塌陷未建模 → 漏斩；
    # 钟乳落石 3 打脸未建模 → 漏斩）
    (("WW_001t12",), 3, "塌陷", _spec("all_enemies", 3), False, None),
    (("WW_001t5",), 2, "钟乳落石", _apply_stalactite_drop, False, None),
]

def _apply_gem_thrower(t, f, *, mult=1, card=None, finale_active=False, gs=None, player_id=None,
                       enemy_shield=False, rng=None, **_kw):
    """穴居人宝石投掷者：压轴——你每有一个法力水晶，随机对一个敌人造成 1 点伤害。

    压轴 = 用最后的法力打出（引擎判断，可先用无战吼小随从垫费）。身材本回合不能攻击。
    """
    from .spell_board import max_mana_crystals_for_spells

    _summon_bc_body(f, card, mult=mult)
    if not finale_active:
        return SpellApplyResult()
    n = max_mana_crystals_for_spells(gs, player_id) if gs is not None and player_id is not None else 0
    if n <= 0:
        return SpellApplyResult()
    return _apply_random_split_damage(
        t, f, n * max(int(mult), 1), enemy_shield=enemy_shield, rng=rng, include_enemy_hero=True,
    )


def _bc_canary_bounce(t, f, **_kw):
    """金丝雀：将一个敌方随从移回其拥有者的手牌。斩杀侧弹走最难打的嘲讽；没有嘲讽则不动。"""
    from .combat_sim import unit_is_dormant

    taunts = [
        u for u in t
        if u.get("kind") != "sim_meta" and int(u.get("health", 0) or 0) > 0
        and u.get("taunt") and not unit_is_dormant(u)
    ]
    if not taunts:
        return SpellApplyResult()
    target = max(taunts, key=lambda u: (
        int(u.get("health", 0) or 0) + (100 if u.get("shield") else 0), int(u.get("atk", 0) or 0),
    ))
    target["health"] = 0
    target["returned_to_hand"] = True
    _remove_dead_taunts(t)
    return SpellApplyResult()


def _bc_azerite_snake(t, f, *, gs=None, player_id=None, **_kw):
    """艾泽里特蛇（发掘宝藏）：战吼——你的英雄从敌方英雄处偷取 10 点生命值。

    实战 2026-12-28：敌方英雄生命上限 30→20、我方 30→40。是扣生命上限，不是伤害：
    不吃护甲、不吃英雄圣盾。敌方剩余生命 ≤10 时直接死亡（护甲也救不了）。
    按回合开始时的敌方血量判断（同回合先打的伤害只会让它更容易致死，不会多算）。
    """
    steal = 10
    face = steal
    try:
        if gs is not None and player_id is not None:
            opp = gs.opponent_player_id if player_id == gs.local_player_id else gs.local_player_id
            hero = gs.get_hero(opp) if opp is not None else None
            if hero is not None:
                hp = int(hero.current_health or 0)
                armor = int(hero.tags.get("ARMOR", 0) or 0)
                if 0 < hp <= steal:
                    face = hp + armor
    except Exception:
        face = steal
    return SpellApplyResult(direct_face_damage=face)


_BATTLECRIES = [
    ("RLK_958", 1, "骷髅帮手", _bc(_bc_buff_undead_attack), False),
    ("WORK_002", 2, "忙碌机器人", _bc(_bc_busybot), False),
    ("VAC_947", 4, "波池造浪者", _bc(_bc_wave_pool), False),
    ("MAW_029", 3, "武器专家", _bc(_bc_weapon_expert), False),
    # 条件：手牌发光才满足（握着时施放过法术 / 本局施放过 5 个法术）
    ("WW_407", 2, "焦渴的亡命徒", _bc(_bc_hero_attack(3), powered_only=True), False),
    ("YOG_521", 2, "萨隆铁矿蹒跚者", _bc(_bc_hero_attack(4), powered_only=True), False),
    ("BE_283", 4, "鲜血邪魔", _bc(_bc_blood_fiend), False),
    ("BE_781t11", 7, "腐臭吞噬者", _bc(_bc_destroy_enemy), False),
    ("BE_781t12", 7, "腐臭吞噬者", _bc(_bc_destroy_enemy), False),
    # 实战 2026-12-27：滑行者巨怪 + 1 费垫费 + 宝石投掷者压轴 10 点随机伤害可斩杀，旧版未建模
    ("DEEP_029", 3, "穴居人宝石投掷者", _apply_gem_thrower, True),
    # 用户反馈（2026-12-29）：发掘宝藏艾泽里特蛇偷 10 血没算
    ("WW_001t25", 4, "艾泽里特蛇", _bc(_bc_azerite_snake), False),
    # 发掘宝藏金丝雀：战吼把一个敌方随从移回手牌（可弹走挡路的嘲讽，不触发亡语）
    ("WW_001t7", 2, "金丝雀", _bc(_bc_canary_bounce), False),
]

# 突袭身材（本回合可攻击随从解嘲）；长臂执法者 / 神秘动物饲养员另有条件加攻实现（见上）
_RUSH_IDS = [
    "WW_002", "TTN_733", "VAC_412", "TTN_832", "WW_420", "TTN_087",
    "WW_382", "WW_406", "WORK_025", "TTN_727", "TTN_459", "YOG_500", "DEEP_012", "VAC_923",
    # 发掘宝藏：主矿区幼龙（突袭圣盾吸血）、脱逃的穴居人（突袭）
    "WW_001t17", "WW_001t4",
]

# 武器：装备后英雄攻击（特效多为抽牌/洗牌等，不影响斩杀）
_WEAPON_IDS = [
    "DEEP_016", "TTN_736", "VAC_921", "WW_412", "DEEP_014", "TTN_725", "WW_347", "VAC_330",
    "VAC_960", "WW_813", "TTN_088", "LOOT_222", "WC_032", "VAC_525", "WORK_016", "VAC_932",
]


def register_arena_gap_2026_12() -> None:
    global _REGISTERED
    if _REGISTERED:
        return
    _REGISTERED = True
    cards, zh = _load_cards()
    for ids, cost, name, fn, uses_random, cost_fn in _SPELLS:
        cid = ids[0]
        cost = int(cards.get(cid, {}).get("cost", cost) or cost)
        cname = zh.get(cid) or name
        _register(BoardSpellDef(ids, cost, cname, fn, cost_fn=cost_fn, uses_random=uses_random))
        _log("法术", cid, cname, "arena_2026_12")
    for cid, cost, name, fn, uses_random in _BATTLECRIES:
        cost = int(cards.get(cid, {}).get("cost", cost) or cost)
        cname = zh.get(cid) or name
        _register_bc(BoardSpellDef((cid,), cost, cname, fn, uses_random=uses_random))
        _log("战吼", cid, cname, "arena_2026_12")
    from .rush_board import _register_rush

    for cid, fn in (("WW_342", _rush_long_arm), ("TTN_080", _rush_beastkeeper)):
        cname = zh.get(cid) or cid
        _register_rush(BoardSpellDef((cid,), int(cards.get(cid, {}).get("cost", 0) or 0), cname, fn))
        _log("突袭", cid, cname, "arena_2026_12 条件加攻")
    _register_rush_cards(_RUSH_IDS, cards, zh)
    _register_weapons(_WEAPON_IDS, cards, zh)
    cid = "VAC_425"
    cname = zh.get(cid) or "大地之末号"
    _register_location(BoardSpellDef(
        (cid,), int(cards.get(cid, {}).get("cost", 4) or 4), cname, _loc_land_end, uses_random=True,
    ))
    _log("地标", cid, cname, "arena_2026_12")
    # 奥迪尔隔离区：随机召唤一个 5 费随从（可能带冲锋 / 突袭），斩杀不计；标记随机，对账跳过
    cid = "BE_780"
    cname = zh.get(cid) or "奥迪尔隔离区"
    _register_location(BoardSpellDef(
        (cid,), int(cards.get(cid, {}).get("cost", 3) or 3), cname,
        lambda *_a, **_k: SpellApplyResult(), uses_random=True,
    ))
    _log("地标", cid, cname, "arena_2026_12 随机召唤不计")
    cid = "TIME_810"
    cname = zh.get(cid) or "过去的银月城"
    _register_location(BoardSpellDef(
        (cid,), int(cards.get(cid, {}).get("cost", 2) or 2), cname, _loc_silvermoon_past, uses_random=True,
    ))
    _log("地标", cid, cname, "arena_2026_12")
