# weapon_p0.py — 竞技场武器（31 张）

from __future__ import annotations

import random
from typing import List, Optional, TYPE_CHECKING

from .board_damage import INFINITE_ATK
from .eudora_loot import (
    _add_temp_weapon,
    _buff_all_friendly_paladin_minions,
    _buff_friendly_minion,
    strip_weapon_fighters,
)
from .spell_board import (
    BoardSpellDef,
    SpellApplyResult,
    _apply_all_minions_aoe_spell,
    _apply_direct_face,
    _apply_random_enemy_hits,
    _summon_friendly_fighter,
)
from .weapon_board import _register_weapon

if TYPE_CHECKING:
    from .power_parser import Entity, GameState

MC_SEED = 0


def _rng(rng: Optional[random.Random]) -> random.Random:
    return rng if rng is not None else random.Random(MC_SEED)


def _weapon_stats_from_card(
    card: Optional["Entity"],
    default_atk: int,
    default_dur: int,
) -> tuple[int, int]:
    """手牌武器打出时读取实体当前攻/耐久（含 BUFF）。"""
    if card is None:
        return default_atk, default_dur
    from .board_damage import _std_attack

    atk = _std_attack(card) or default_atk
    dur = card.current_durability
    if dur <= 0:
        dur = max(1, int(card.health or card.tags.get("HEALTH", 0) or default_dur))
    return atk, max(1, dur)


def _card_has_windfury(card: Optional["Entity"]) -> bool:
    if card is None:
        return False
    return bool(
        card.tags.get("WINDFURY")
        or card.tags.get("MEGA_WINDFURY")
    )


def _hero_attack_slots_left(
    gs: Optional["GameState"],
    player_id: Optional[int],
    *,
    next_turn_preview: bool = False,
    weapon_windfury: bool = False,
    weapon_mega_windfury: bool = False,
) -> Optional[int]:
    """本回合英雄剩余可挥次数；None 表示无局面信息（单测乐观按满挥）。

    weapon_windfury：即将装备的武器带风怒时，按风怒抬高上限（未攻击→2，已攻1次→1）。

    冰冻角色会错过下一次攻击：攻击后被冻（水元素等）会冻到下回合结束。
    因此对方回合的 next_turn_preview 也必须尊重 FROZEN，不能乐观满挥
    （否则求真之锤等攻击后 buff 会假计入下回合斩杀）。
    """
    if gs is None or player_id is None:
        return None
    from .board_damage import (
        attacks_per_turn,
        attacks_this_turn,
        is_silenced,
        _tag,
    )

    hero = gs.get_hero(player_id)
    if hero is None:
        return 0
    if _tag(hero, "CANT_ATTACK") or _tag(hero, "FROZEN"):
        return 0
    max_a = attacks_per_turn(hero, is_silenced(hero))
    if weapon_mega_windfury:
        max_a = max(max_a, 4)
    elif weapon_windfury:
        max_a = max(max_a, 2)
    if next_turn_preview:
        return max_a
    used = attacks_this_turn(hero)
    return max(max_a - used, 0)


def _equip(
    fighters: List[dict],
    atk: int,
    dur: int,
    card_id: str,
    *,
    mult: int = 1,
    windfury: bool = False,
    lifesteal: bool = False,
    face_after_minion_attack: int = 0,
    all_minions_after_attack: int = 0,
    random_other_enemy_atk: bool = False,
    buff_friendly_atk_after: int = 0,
    buff_friendly_stats_after: tuple[int, int] = (0, 0),
    buff_all_paladin_stats_after: tuple[int, int] = (0, 0),
    summon_on_attack: tuple[int, int] | None = None,
    summon_on_attack_charge: bool = False,
    summon_on_attack_card_id: str = "",
    deathrattle_buff_friendly_from_script: bool = False,
    script_data_num_1: int = 0,
    cannoneers_fire: bool = False,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    next_turn_preview: bool = False,
    **_kw,
) -> None:
    """装备武器：替换已有武器/空手挥击，且不刷新本回合攻击次数。

    旧逻辑在「场面无武器 fighter」时总是给满挥击，导致英雄已攻击后再打出
    手牌武器会重复计伤。
    """
    # 只要模拟线里已有英雄/武器挥击状态（含 attacks_left=0），装备只继承剩余次数
    had_swing_tracker = any(f.get("kind") in ("weapon", "hero") for f in fighters)
    remaining = strip_weapon_fighters(fighters)
    kept: List[dict] = []
    # 空手挥击的攻击力（恶魔之爪、奥丁护甲转攻等本回合英雄攻击力）装备武器后仍在，叠到武器这一刀上
    hero_bonus_atk = 0
    for f in fighters:
        if f.get("kind") == "hero" and int(f.get("attacks_left", 0) or 0) > 0:
            remaining = max(remaining, int(f.get("attacks_left", 0) or 0))
            hero_bonus_atk = max(hero_bonus_atk, int(f.get("atk", 0) or 0))
            continue
        kept.append(f)
    fighters[:] = kept

    max_swings = (2 if windfury else 1) * mult
    dur_cap = max(1, dur)
    if had_swing_tracker:
        # 已有挥击 tracker：装备风怒武器时，若英雄尚未用尽风怒次数，抬到风怒上限
        if windfury and remaining > 0:
            remaining = max(remaining, max_swings)
        swings = min(remaining, max_swings, dur_cap)
    else:
        slots = _hero_attack_slots_left(
            gs, player_id, next_turn_preview=next_turn_preview,
            weapon_windfury=windfury,
        )
        if slots is not None:
            swings = min(slots, max_swings, dur_cap) if slots > 0 else 0
        else:
            swings = min(max_swings, dur_cap)
    _add_temp_weapon(
        fighters,
        atk * mult,
        max(1, dur),
        card_id=card_id,
        attacks_left=swings,
    )
    w = fighters[-1]
    if hero_bonus_atk > 0:
        w["atk"] = int(w.get("atk", 0) or 0) + hero_bonus_atk
    if w.get("attacks_left", 0) > 0:
        # 奥丁：英雄攻击时获得的护甲（匠人之锤、场上重甲暴徒）算进这一刀
        from .odyn_p0 import odyn_weapon_attack_bonus

        w["atk"] = int(w.get("atk", 0) or 0) + odyn_weapon_attack_bonus(
            gs, player_id, card_id, fighters,
        )
    if lifesteal:
        w["lifesteal"] = True
    if face_after_minion_attack:
        w["face_after_minion_attack"] = face_after_minion_attack * mult
    if all_minions_after_attack:
        w["all_minions_after_attack"] = all_minions_after_attack * mult
    if random_other_enemy_atk:
        w["random_other_enemy_atk"] = True
    if buff_friendly_atk_after:
        w["buff_friendly_atk_after"] = buff_friendly_atk_after * mult
    if buff_friendly_stats_after != (0, 0):
        ba, bh = buff_friendly_stats_after
        w["buff_friendly_stats_after"] = (ba * mult, bh * mult)
    if buff_all_paladin_stats_after != (0, 0):
        ba, bh = buff_all_paladin_stats_after
        w["buff_all_paladin_stats_after"] = (ba * mult, bh * mult)
    if summon_on_attack:
        sa, sh = summon_on_attack
        w["summon_on_attack"] = (sa * mult, sh * mult)
        if summon_on_attack_charge:
            w["summon_on_attack_charge"] = True
        if summon_on_attack_card_id:
            w["summon_on_attack_card_id"] = summon_on_attack_card_id
    if deathrattle_buff_friendly_from_script:
        w["deathrattle_buff_friendly_from_script"] = True
        w["script_data_num_1"] = max(1, int(script_data_num_1 or 0) or 1) * mult
    if cannoneers_fire:
        w["cannoneers_fire"] = True
    low = int(_weapon_meta(card_id).get("lowest_enemy_after_attack", 0) or 0)
    if low > 0:
        w["lowest_enemy_after_attack"] = low * mult


# 已装备武器的攻击后效果（与 _equip 中 hand 打出一致；供 _build_fighters 挂载）
WEAPON_AFTER_ATTACK_META: dict[str, dict] = {
    "RLK_516": {"face_after_minion_attack": 2},
    "CATA_467": {"buff_friendly_atk_after": 2},
    "EDR_842": {"random_other_enemy_atk": True},
    "TLC_478": {"all_minions_after_attack": 1},
    "DMF_705": {"buff_friendly_stats_after": (1, 1)},
    "JAIL_329": {"buff_all_paladin_stats_after": (2, 2)},
    "TOY_358": {"summon_on_attack": (1, 1)},
    # 尸骨火炮：英雄攻击后召唤冲锋 1/1 脆弱的食尸鬼
    "JAIL_450": {
        "summon_on_attack": (1, 1),
        "summon_on_attack_charge": True,
        "summon_on_attack_card_id": "HERO_11bpt",
    },
    # 迪斯科战槌：耐久耗尽亡语，随机友方 +N/+N（N=TAG_SCRIPT_DATA_NUM_1）
    "ETC_317": {"deathrattle_buff_friendly_from_script": True},
    "CAP_103": {"cannoneers_fire": True},
    # 雷霆之锤：英雄攻击后对生命值最低的敌人造成 3 点伤害
    "TTN_725": {"lowest_enemy_after_attack": 3},
}


def _weapon_meta(card_id: str) -> dict:
    cid = card_id or ""
    meta = WEAPON_AFTER_ATTACK_META.get(cid)
    if meta is None and cid.startswith("CORE_"):
        meta = WEAPON_AFTER_ATTACK_META.get(cid[5:])
    if meta is None:
        meta = WEAPON_AFTER_ATTACK_META.get("CORE_" + cid)
    return meta or {}


def stamp_equipped_weapon_effects(fighter: dict, card_id: str) -> None:
    """把已装备武器 card_id 对应的攻击后触发写入 fighter（敲狼锤 +1/+1 等）。"""
    cid = card_id or ""
    if cid == "END_012" or cid.endswith("END_012"):
        fighter["can_face"] = False
    meta = WEAPON_AFTER_ATTACK_META.get(cid)
    if meta is None and cid.startswith("CORE_"):
        meta = WEAPON_AFTER_ATTACK_META.get(cid[5:])
    if meta is None:
        meta = WEAPON_AFTER_ATTACK_META.get("CORE_" + cid)
    if not meta:
        return
    for key, val in meta.items():
        fighter[key] = val
    # 迪斯科战槌等：脚本层数未知时按基础 +1/+1
    if fighter.get("deathrattle_buff_friendly_from_script"):
        if int(fighter.get("script_data_num_1", 0) or 0) <= 0:
            fighter["script_data_num_1"] = 1


def apply_after_attack_friendly_buffs(weapon: dict, fighters: List[dict]) -> None:
    """英雄武器攻击后的友方增益（敲狼锤单体 / 求真之锤全体圣骑）。"""
    batk = int(weapon.get("buff_friendly_atk_after", 0) or 0)
    if batk > 0:
        _buff_friendly_minion(fighters, atk_bonus=batk)

    bstats = weapon.get("buff_friendly_stats_after")
    if bstats:
        ba, bh = bstats
        _buff_friendly_minion(fighters, atk_bonus=int(ba), hp_bonus=int(bh))

    all_pal = weapon.get("buff_all_paladin_stats_after")
    if all_pal:
        ba, bh = all_pal
        _buff_all_friendly_paladin_minions(
            fighters, atk_bonus=int(ba), hp_bonus=int(bh),
        )


def apply_summon_on_attack(weapon: dict, fighters: List[dict]) -> int:
    """英雄武器攻击后的召唤（遥控器 / 尸骨火炮等）。返回新召唤数量。"""
    summon = weapon.get("summon_on_attack")
    if not summon:
        return 0
    sa, sh = summon
    before = len(fighters)
    _summon_friendly_fighter(
        fighters,
        int(sa),
        int(sh),
        charge=bool(weapon.get("summon_on_attack_charge")),
        card_id=str(weapon.get("summon_on_attack_card_id") or ""),
    )
    return max(0, len(fighters) - before)


def apply_weapon_break_deathrattle(
    weapon: dict,
    fighters: List[dict],
    *,
    rng: Optional[random.Random] = None,
) -> None:
    """武器耐久耗尽时的亡语（迪斯科战槌：随机友方 +N/+N）。

    无 rng 时偏斩杀：把 buff 给「剩余打脸贡献」最大的友方随从。
    """
    if not weapon.get("deathrattle_buff_friendly_from_script"):
        return
    n = int(weapon.get("script_data_num_1", 0) or 0)
    if n <= 0:
        n = 1
    alive = [
        f for f in fighters
        if f.get("kind") == "minion" and int(f.get("health", 0) or 0) > 0
    ]
    if not alive:
        return
    if rng is not None:
        target = rng.choice(alive)
        target["atk"] = int(target.get("atk", 0) or 0) + n
        target["health"] = int(target.get("health", 0) or 0) + n
        return
    _buff_friendly_minion(fighters, atk_bonus=n, hp_bonus=n)


def after_hero_weapon_attack(
    weapon: dict,
    target: dict,
    taunts: List[dict],
    fighters: List[dict],
    *,
    enemy_shield: bool,
    rng: Optional[random.Random] = None,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> int:
    """英雄武器攻击后触发（碎骨手斧、远祖之斧、求真之锤等）。"""
    if weapon.get("kind") != "weapon" or weapon.get("health", 0) <= 0:
        return 0
    heal = 0
    roll = _rng(rng)
    # 攻击结算后随从可能已死亡，不能用 health>0 判断是否为随从目标
    target_is_minion = target.get("kind") != "hero"

    face_extra = int(weapon.get("face_after_minion_attack", 0) or 0)
    if face_extra > 0 and target_is_minion:
        fighters.append({
            "kind": "hero",
            "atk": face_extra,
            "health": 10**9,
            "attacks_left": 1,
            "can_face": True,
        })

    aoe_min = int(weapon.get("all_minions_after_attack", 0) or 0)
    if aoe_min > 0:
        res = _apply_all_minions_aoe_spell(taunts, fighters, aoe_min)
        heal += res.opponent_lifesteal_heal

    if weapon.get("random_other_enemy_atk") and target_is_minion:
        dmg = int(weapon.get("atk", 0))
        if dmg > 0:
            res = _apply_random_enemy_hits(
                taunts, fighters, hits=1, damage=dmg,
                enemy_shield=enemy_shield, rng=roll,
            )
            heal += res.opponent_lifesteal_heal

    if weapon.get("cannoneers_fire"):
        from .end_turn_board import (
            cannoneer_shots_per_fire,
            count_friendly_cannoneers,
        )

        n = count_friendly_cannoneers(fighters)
        shots = cannoneer_shots_per_fire(fighters=fighters)
        total_hits = n * shots
        if total_hits > 0:
            res = _apply_random_enemy_hits(
                taunts, fighters, hits=total_hits, damage=1,
                enemy_shield=enemy_shield, rng=roll,
            )
            heal += res.opponent_lifesteal_heal
            face = int(res.direct_face_damage or 0)
            if face > 0:
                # 随机点脸伤害不在 taunts 上落账，追加一次挥击计入打脸
                fighters.append({
                    "kind": "hero",
                    "atk": face,
                    "health": 10**9,
                    "attacks_left": 1,
                    "can_face": True,
                })

    low = int(weapon.get("lowest_enemy_after_attack", 0) or 0)
    if low > 0:
        heal += _apply_lowest_after_attack(
            taunts, fighters, low, enemy_shield=enemy_shield, rng=roll,
            gs=gs, player_id=player_id,
        )

    apply_after_attack_friendly_buffs(weapon, fighters)

    apply_summon_on_attack(weapon, fighters)

    return heal


def _apply_lowest_after_attack(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    enemy_shield: bool,
    rng: Optional[random.Random] = None,
    gs=None,
    player_id: Optional[int] = None,
) -> int:
    """雷霆之锤：对生命值最低的敌人（含英雄）造成伤害；打到英雄的计入打脸。"""
    from .odyn_p0 import _ctx
    from .spell_board import _apply_lowest_enemy_hits

    if gs is None or player_id is None:
        ctx = _ctx()
        gs, player_id = ctx if ctx else (None, None)
    pid = player_id
    res = _apply_lowest_enemy_hits(
        taunts, fighters, damage, hits=1, enemy_shield=enemy_shield,
        rng=rng, gs=gs, player_id=pid,
    )
    face = int(res.direct_face_damage or 0)
    if face > 0:
        fighters.append({
            "kind": "hero",
            "atk": face,
            "health": 10**9,
            "attacks_left": 1,
            "can_face": True,
        })
    return int(res.opponent_lifesteal_heal or 0)


def lowest_after_attack_hits_face(gs, player_id) -> bool:
    """纯场面打脸路径：对方没有可被点名的随从，或英雄生命严格最低时，伤害必打脸。"""
    if gs is None or player_id is None:
        return False
    opp = gs.opponent_player_id if player_id == gs.local_player_id else gs.local_player_id
    if opp is None:
        return False
    hero = gs.get_hero(opp)
    hero_hp = int(hero.current_health) if hero is not None else 10**9
    mins = []
    for e in gs.get_board(opp):
        if e.current_health <= 0 or (e.tags or {}).get("DORMANT"):
            continue
        mins.append(int(e.current_health))
    return not mins or hero_hp < min(mins)


# --- 各武器 ---

def _apply_cata_axe(t, f, *, mult, **_kw):
    _equip(f, 3, 2, "CATA_580", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_ashbringer_lite(t, f, *, mult, **_kw):
    _equip(f, 3, 2, "ETC_423", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_shatterbone(t, f, *, mult, **_kw):
    _equip(f, 2, 2, "RLK_516", mult=mult, face_after_minion_attack=2, **_kw)
    return SpellApplyResult()


def _apply_commanding_claw(t, f, *, mult, **_kw):
    _equip(f, 2, 2, "CATA_467", mult=mult, buff_friendly_atk_after=2, **_kw)
    return SpellApplyResult()


def _apply_defiling_spear(t, f, *, mult, **_kw):
    _equip(f, 2, 4, "EDR_842", mult=mult, random_other_enemy_atk=True, **_kw)
    return SpellApplyResult()


def _apply_forward_axe(t, f, *, mult, **_kw):
    _equip(f, 3, 4, "BAR_844", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_crimson_wings(t, f, *, mult, **_kw):
    _equip(f, 1, 2, "BT_922", mult=mult, **_kw)
    for _ in range(2):
        _summon_friendly_fighter(f, 1 * mult, 1 * mult, card_id="BT_922")
    return SpellApplyResult()


def _apply_ancestral_axe(t, f, *, mult, **_kw):
    _equip(f, 2, 3, "TLC_478", mult=mult, all_minions_after_attack=1, **_kw)
    return SpellApplyResult()


def _apply_hammer(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "DMF_705", mult=mult, buff_friendly_stats_after=(1, 1), **_kw)
    return SpellApplyResult()


def _apply_disco_maul(t, f, *, mult, card=None, **_kw):
    """迪斯科战槌：亡语随机友方 +N/+N（N 随装备期间打出的随从提升）。"""
    wa, wd = _weapon_stats_from_card(card, 3, 2)
    script = 1
    if card is not None:
        script = int(getattr(card, "tags", {}).get("TAG_SCRIPT_DATA_NUM_1", 0) or 0) or 1
    _equip(
        f, wa, wd, "ETC_317", mult=mult,
        deathrattle_buff_friendly_from_script=True,
        script_data_num_1=script,
        **_kw,
    )
    return SpellApplyResult()


def _apply_truth_seeker(t, f, *, mult, **_kw):
    """求真之锤：英雄攻击后，友方圣骑士随从 +2/+2。"""
    _equip(
        f, 3, 3, "JAIL_329", mult=mult,
        buff_all_paladin_stats_after=(2, 2), **_kw,
    )
    return SpellApplyResult()


def _apply_plague_knife(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "BOT_286", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_kingslayer(t, f, *, mult, **_kw):
    _equip(f, 3, 2, "TIME_875t1", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_atiesh(t, f, *, mult, **_kw):
    _equip(f, 1, 10, "TIME_890t", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_muradin_hammer(t, f, *, mult, **_kw):
    _equip(f, 3, 4, "TIME_209t", mult=mult, windfury=True, **_kw)
    return SpellApplyResult()


def _apply_horn_of_the_windlord(t, f, *, mult, card=None, **_kw):
    """风领主的管号：3/4 风怒；攻击随从时变 3/3（斩杀线打脸不依赖该效果）。"""
    wa, wd = _weapon_stats_from_card(card, 3, 4)
    _equip(f, wa, wd, "JAM_011", mult=mult, windfury=True, **_kw)
    return SpellApplyResult()


def _apply_swamp_knuckles(t, f, *, mult, **_kw):
    _equip(f, 4, 5, "BT_102", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_pluck(t, f, *, mult, **_kw):
    _equip(f, 4, 4, "CORE_DAL_720", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_smith_hammer(t, f, *, mult, **_kw):
    _equip(f, 3, 4, "TTN_467", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_ref_gloves(t, f, *, mult, **_kw):
    _equip(f, 3, 4, "TOY_641", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_astro_keyboard(t, f, *, mult, **_kw):
    _equip(f, 0, 2, "ETC_521", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_cenarius_axe(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "TIME_020t1", mult=mult, lifesteal=True, **_kw)
    return SpellApplyResult()


def _apply_shepherds(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "EDR_416", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_bear_mace(t, f, *, mult, card=None, **_kw):
    atk, dur = _weapon_stats_from_card(card, 4, 4)
    _equip(f, atk, dur, "EDR_253", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_harpoon(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "TSC_070", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_inspiration(t, f, *, mult, **_kw):
    _equip(f, 2, 2, "CATA_472", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_star_blade(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "GDB_726", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_infused_axe(t, f, *, mult, **_kw):
    _equip(f, 2, 3, "REV_933", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_valiant_sword(t, f, *, mult, **_kw):
    _equip(f, 3, 5, "MEND_803", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_judgment(t, f, *, mult, **_kw):
    _equip(f, 5, 7, "YOP_011", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_virtue_brush(t, f, *, mult, **_kw):
    _equip(f, 2, 4, "TOY_810", mult=mult, lifesteal=True, **_kw)
    return SpellApplyResult()


def _apply_hope(t, f, *, mult, **_kw):
    _equip(f, 4, 6, "RLK_828", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_remote(t, f, *, mult, **_kw):
    _equip(f, 1, 2, "TOY_358", mult=mult, summon_on_attack=(1, 1), **_kw)
    return SpellApplyResult()


def _apply_corpse_cannon(t, f, *, mult, card=None, **_kw):
    """尸骨火炮：英雄攻击后召唤冲锋 1/1 脆弱的食尸鬼。"""
    wa, wd = _weapon_stats_from_card(card, 1, 3)
    _equip(
        f, wa, wd, "JAIL_450", mult=mult,
        summon_on_attack=(1, 1),
        summon_on_attack_charge=True,
        summon_on_attack_card_id="HERO_11bpt",
        **_kw,
    )
    return SpellApplyResult()


def _apply_amplify(t, f, *, mult, **_kw):
    _equip(f, 3, 3, "REV_509", mult=mult, **_kw)
    return SpellApplyResult()


def _apply_hand_of_infinity(t, f, *, mult, **_kw):
    """无穷之手：战吼本回合攻变为无穷；无法攻击英雄。"""
    _equip(f, INFINITE_ATK, 2, "END_012", mult=1, **_kw)
    for i in range(len(f) - 1, -1, -1):
        if f[i].get("kind") == "weapon" and f[i].get("card_id") == "END_012":
            f[i]["can_face"] = False
            f[i]["atk"] = INFINITE_ATK
            break
    return SpellApplyResult()


def _apply_lights_justice(t, f, *, mult, card=None, **_kw):
    """圣光的正义：1/4；手牌可能被 BUFF，读实体当前攻/耐久。"""
    wa, wd = _weapon_stats_from_card(card, 1, 4)
    _equip(f, wa, wd, "CS2_091", mult=mult, **_kw)
    return SpellApplyResult()


_WEAPON_OVERRIDES = {
    "CS2_091": ("圣光的正义", _apply_lights_justice),
    "CORE_CS2_091": ("圣光的正义", _apply_lights_justice),
    "JAM_011": ("风领主的管号", _apply_horn_of_the_windlord),
    "CATA_580": ("灾变战斧", _apply_cata_axe),
    "ETC_423": ("奥金利斧", _apply_ashbringer_lite),
    "RLK_516": ("碎骨手斧", _apply_shatterbone),
    "CATA_467": ("命令之爪", _apply_commanding_claw),
    "EDR_842": ("亵渎之矛", _apply_defiling_spear),
    "BAR_844": ("前锋战斧", _apply_forward_axe),
    "BT_922": ("棕红之翼", _apply_crimson_wings),
    "TLC_478": ("远祖之斧", _apply_ancestral_axe),
    "DMF_705": ("敲狼锤", _apply_hammer),
    "ETC_317": ("迪斯科战槌", _apply_disco_maul),
    "JAIL_329": ("求真之锤", _apply_truth_seeker),
    "BOT_286": ("死金匕首", _apply_plague_knife),
    "TIME_875t1": ("弑君者", _apply_kingslayer),
    "TIME_890t": ("圣杖埃提耶什", _apply_atiesh),
    "TIME_209t": ("高山之王的战锤", _apply_muradin_hammer),
    "BT_102": ("沼泽拳刺", _apply_swamp_knuckles),
    "CORE_DAL_720": ("摇摆矿锄", _apply_pluck),
    "TTN_467": ("匠人之锤", _apply_smith_hammer),
    "TOY_641": ("裁判拳套", _apply_ref_gloves),
    "ETC_521": ("星界键盘", _apply_astro_keyboard),
    "TIME_020t1": ("塞纳留斯之斧", _apply_cenarius_axe),
    "EDR_416": ("牧人之杖", _apply_shepherds),
    "EDR_253": ("巨熊之槌", _apply_bear_mace),
    "TSC_070": ("鱼叉炮", _apply_harpoon),
    "CATA_472": ("灵感之槌", _apply_inspiration),
    "GDB_726": ("斩星巨刃", _apply_star_blade),
    "REV_933": ("灌能战斧", _apply_infused_axe),
    "MEND_803": ("砺胆重剑", _apply_valiant_sword),
    "YOP_011": ("审判圣契", _apply_judgment),
    "TOY_810": ("画师的美德", _apply_virtue_brush),
    "RLK_828": ("奎尔萨拉斯的希望", _apply_hope),
    "TOY_358": ("遥控器", _apply_remote),
    "JAIL_450": ("尸骨火炮", _apply_corpse_cannon),
    "REV_509": ("放大战刃", _apply_amplify),
    "END_012": ("无穷之手", _apply_hand_of_infinity),
}


def _load_arena_weapon_meta() -> List[tuple[str, int, str]]:
    try:
        from pathlib import Path
        import sys

        root = Path(__file__).resolve().parents[2]
        scripts = root / "scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        from generate_arena_weapon_worklist import collect as collect_weapons  # noqa: WPS433

        items, _, _ = collect_weapons()
        return [(it["cid"], it["cost"], it["name_zh"]) for it in items]
    except Exception:
        return [(cid, 0, name) for cid, (name, _) in _WEAPON_OVERRIDES.items()]


def _register_all_weapons() -> None:
    seen: set[str] = set()
    for cid, cost, name in _load_arena_weapon_meta():
        if cid in seen:
            continue
        seen.add(cid)
        if cid in _WEAPON_OVERRIDES:
            zh, fn = _WEAPON_OVERRIDES[cid]
            _register_weapon(BoardSpellDef((cid,), cost, zh, fn))
            continue
        def _fallback(t, f, *, mult, card=None, _cid=cid, **_kw):
            wa, wd = _weapon_stats_from_card(card, 1, 1)
            _equip(
                f, wa, wd, _cid, mult=mult,
                windfury=_card_has_windfury(card), **_kw,
            )
            return SpellApplyResult()

        _register_weapon(BoardSpellDef((cid,), cost or 0, name, _fallback))

    # cards.json / 工作表未收录的覆盖仍需注册（如求真之锤 JAIL_329）
    _override_costs = {
        "CS2_091": 1,
        "CORE_CS2_091": 1,
        "JAM_011": 6,
        "JAIL_329": 7,
        "JAIL_450": 2,
        "END_012": 5,
    }
    for cid, (zh, fn) in _WEAPON_OVERRIDES.items():
        if cid in seen:
            continue
        _register_weapon(
            BoardSpellDef((cid,), _override_costs.get(cid, 0), zh, fn),
        )


_register_all_weapons()
