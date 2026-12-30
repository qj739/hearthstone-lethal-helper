# combat_sim.py - 场面交换 / 清嘲模拟（供 spell_board 与 lethal_checker 共用）

from __future__ import annotations

import copy
from itertools import combinations
from typing import Callable, List, Optional, Tuple

from .board_damage import apply_divine_shield_to_hits
from .deathrattle import on_minion_died, remove_dead_taunts, resolve_minion_death


def _normalize_fighter(f: dict) -> dict:
    """补全 combat_sim 所需字段（兼容缺少 attacks_left 的简化 dict / 测试脚本）。"""
    if "attacks_left" in f and "can_face" in f:
        return f
    out = dict(f)
    out.setdefault("attacks_left", 1)
    out.setdefault("can_face", True)
    out.setdefault("health", 0)
    out.setdefault("kind", "minion")
    return out


def _normalize_fighters(fighters: List[dict]) -> List[dict]:
    return [_normalize_fighter(f) for f in fighters]


def unit_is_dormant(unit: dict) -> bool:
    """休眠随从本回合不参与嘲讽阻挡与交换。"""
    return bool(unit.get("dormant"))


def unit_is_active_minion(unit: dict) -> bool:
    """场上仍参与交互的随从（休眠忽视）。"""
    return (
        unit.get("health", 0) > 0
        and unit.get("kind") != "hero"
        and not unit_is_dormant(unit)
    )


def _friendly_taunt_blocks_face(fighters: List[dict]) -> bool:
    """己方嘲讽从不通用阻挡打脸。

    炉石规则：必须攻击的是敌方嘲讽；己方嘲讽随从仍可（也仍会）打英雄。
    历史上曾误把「己方可攻击嘲讽」当成全场不能打脸，导致骨魇等 buff+嘲讽
    后斩杀漏判。保留函数以免旧调用点报错，恒为 False。
    """
    return False


def fighters_face_hits(fighters: List[dict]) -> List[int]:
    """打脸命中：先结算英雄/武器挥击（触发战斗邪犬等），再算随从。"""
    if _friendly_taunt_blocks_face(fighters):
        return []
    from .rush_combat import buff_battlefiends_after_hero_attack

    hits: List[int] = []
    # 先英雄/武器：每挥一次给战斗邪犬 +1，再计入随从打脸
    for f in fighters:
        if f.get("kind") not in ("weapon", "hero"):
            continue
        if not f.get("can_face", True):
            continue
        if f["health"] <= 0 or f["attacks_left"] <= 0:
            continue
        if f["kind"] == "weapon":
            n = min(f["attacks_left"], f.get("durability", 0))
        else:
            n = f["attacks_left"]
        for _ in range(n):
            hits.append(f["atk"])
            buff_battlefiends_after_hero_attack(fighters)
    for f in fighters:
        if f.get("kind") in ("weapon", "hero"):
            continue
        if not f.get("can_face", True):
            continue
        if f["health"] <= 0 or f["attacks_left"] <= 0:
            continue
        for _ in range(f["attacks_left"]):
            hits.append(f["atk"])
    return hits


def fighters_face_damage(fighters: List[dict], defender_shield: bool = False) -> int:
    from .rush_combat import inquisitor_face_mirror_hits

    hits = list(fighters_face_hits(fighters))
    for f in fighters:
        if f.get("kind") != "weapon" or f.get("health", 0) <= 0:
            continue
        if not f.get("can_face", True):
            continue
        aoe = int(f.get("hero_aoe_on_attack", 0) or 0)
        if aoe <= 0:
            continue
        n = min(f.get("attacks_left", 0), f.get("durability", 0))
        hits.extend([aoe] * n)
    hits = list(hits) + list(inquisitor_face_mirror_hits(fighters, []))
    return apply_divine_shield_to_hits(hits, defender_shield)


# 格罗玛什·地狱咆哮：受伤时 +6 攻（激怒）。场上读到的 ATK 已含加成（DAMAGE>0 时），
# 只在模拟里「从未受伤 → 受伤且存活」那一刻补 +6。
GROMMASH_CARD_IDS = frozenset({"EX1_414", "CORE_EX1_414", "VAN_EX1_414"})
GROMMASH_ENRAGE_ATK = 6


def enrage_pending(unit: dict) -> bool:
    """本次受伤前调用：是否尚未激怒（受伤后需补攻）。"""
    if (unit.get("card_id") or "") not in GROMMASH_CARD_IDS:
        return False
    if unit.get("silenced") or unit.get("enraged"):
        return False
    return int(unit.get("damage", 0) or 0) <= 0


def apply_enrage_if_damaged(unit: dict, hp_before: int, pending: bool) -> None:
    """受伤后调用：存活且掉血 → 激怒 +6 攻。"""
    if not pending:
        return
    hp = int(unit.get("health", 0) or 0)
    if 0 < hp < int(hp_before or 0):
        unit["atk"] = int(unit.get("atk", 0) or 0) + GROMMASH_ENRAGE_ATK
        unit["enraged"] = True


def taunt_is_dead(taunt: dict) -> bool:
    return taunt["health"] <= 0


def apply_single_attack(fighter: dict, taunt: dict) -> int:
    if fighter["attacks_left"] <= 0 or fighter["health"] <= 0:
        return 0

    if taunt["shield"]:
        taunt["shield"] = False
        damage_dealt = 0
    else:
        damage_dealt = min(fighter["atk"], max(taunt["health"], 0))
        taunt["health"] -= fighter["atk"]
        if damage_dealt > 0 and fighter.get("poisonous"):
            taunt["health"] = 0

    if fighter.get("hero_immune_on_attack"):
        pass  # 攻击时免疫：不受反击（含剧毒）
    elif damage_dealt > 0 and taunt.get("poisonous"):
        fighter["health"] = 0
    elif taunt.get("atk", 0) > 0 and damage_dealt > 0:
        if fighter.get("shield"):
            fighter["shield"] = False
        elif not fighter.get("hero_immune_on_attack"):
            fighter["health"] -= taunt["atk"]

    fighter["attacks_left"] -= 1
    if fighter["kind"] == "weapon":
        fighter["durability"] = max(0, fighter.get("durability", 0) - 1)

    return damage_dealt if taunt.get("lifesteal") else 0


def _attack_taunt_until_dead(
    fighters: List[dict],
    taunt: dict,
    other_taunts: List[dict],
    order: Optional[List[int]] = None,
) -> Optional[Tuple[List[dict], int]]:
    """用攻击者打一个嘲讽直到它（含复生）死亡；返回 (攻击后 fighters, 吸血回血)。

    order=None：贪心选攻击者（优先消耗不能打脸的突袭，再低攻，保留高攻打脸）。
    order=[...]：按给定攻击者顺序出手；必须「恰好」用完才打死（提前死 = 有更小组合）。
    """
    from .rush_combat import buff_battlefiends_after_hero_attack

    fs = copy.deepcopy(fighters)
    t = copy.deepcopy(taunt)
    other = copy.deepcopy(other_taunts)
    heal = 0
    queue = list(order) if order is not None else None

    def _swing_key(idx: int) -> tuple:
        f = fs[idx]
        # 不能打脸者优先清嘲（突袭当回合 / 不可挥脸武器），避免浪费可打脸随从
        cant_face = 0 if not f.get("can_face", True) else 1
        # 场上有审判官跟刀时：英雄/武器打嘲讽会顺带跟刀并耗尽挥击，应留给打脸
        hero_swing = 0
        if f.get("kind") in ("weapon", "hero") and any(
            x.get("mirrors_hero_attack") and int(x.get("health", 0) or 0) > 0
            for x in fs
        ):
            hero_swing = 1
        t_atk = int(t.get("atk", 0) or 0)
        t_hp = int(t.get("health", 0) or 0)
        f_atk = int(f.get("atk", 0) or 0)
        f_hp = int(f.get("health", 0) or 0)
        # 会被嘲讽反击打死的随从靠后（保留打脸；武器/英雄用血量池，不在此判死）
        will_die = 0
        if (
            f.get("kind") == "minion"
            and t_atk > 0
            and not f.get("shield")
            and f_hp <= t_atk
        ):
            will_die = 1
        # 战斗邪犬会被反击打死时靠后（留给英雄触发 +1 后再打脸）
        from .rush_combat import is_battlefiend_card_id
        dies = 0
        if (
            is_battlefiend_card_id(str(f.get("card_id") or ""))
            and not f.get("shield")
            and f_hp <= t_atk
        ):
            dies = 1
        # 能一击杀掉（无圣盾）的优先，避免 2 攻磨 4 血再送掉脆皮
        one_shot = 0
        if t.get("shield"):
            one_shot = 1
        elif f_atk < t_hp:
            one_shot = 1
        # 同档优先低攻，减少对高攻打脸的浪费
        return (cant_face, hero_swing, will_die, dies, one_shot, f_atk, idx)

    guard = 0
    while not taunt_is_dead(t):
        guard += 1
        if guard > 64:
            break
        if queue is not None:
            if not queue:
                break
            i = queue.pop(0)
            if fs[i].get("attacks_left", 0) <= 0 or fs[i].get("health", 0) <= 0:
                return None
        else:
            candidates = [
                i for i, f in enumerate(fs)
                if f.get("attacks_left", 0) > 0 and f.get("health", 0) > 0
            ]
            if not candidates:
                break
            i = min(candidates, key=_swing_key)
        heal += apply_single_attack(fs[i], t)
        if fs[i].get("kind") in ("weapon", "hero"):
            buff_battlefiends_after_hero_attack(fs)
        if fs[i].get("kind") == "weapon" and int(fs[i].get("durability", 0) or 0) <= 0:
            from .weapon_p0 import apply_weapon_break_deathrattle
            apply_weapon_break_deathrattle(fs[i], fs)
        if taunt_is_dead(t):
            board2 = other + [t]
            resolve_minion_death(t, board2, fs)
            remove_dead_taunts(board2)
            if fs[i].get("health", 0) <= 0:
                resolve_minion_death(fs[i], board2, fs)
                remove_dead_taunts(board2)
            other[:] = [
                m for m in board2
                if m is not t and m.get("health", 0) > 0 and m.get("kind") != "hero"
            ]
            # 复生后嘲讽仍存活：继续贪心挥击，勿当作已清掉
            if not taunt_is_dead(t):
                continue
            break
        if fs[i].get("health", 0) <= 0:
            board2 = other + [t]
            resolve_minion_death(fs[i], board2, fs)
            remove_dead_taunts(board2)
            other[:] = [
                m for m in board2
                if m is not t and m.get("health", 0) > 0 and m.get("kind") != "hero"
            ]

    if not taunt_is_dead(t):
        return None
    if queue:
        return None  # 没用完就死了：不是最小组合
    return fs, heal


# 单个嘲讽：组合枚举的攻击者上限 / 模拟次数上限 / 保留结果数
_COMBO_MAX_ATTACKERS = 4
_COMBO_MAX_SIMS = 160
_COMBO_KEEP = 8


def _state_sig(units: List[dict]) -> tuple:
    return tuple(sorted(
        tuple(sorted((k, repr(v)) for k, v in u.items())) for u in units
    ))


def kill_taunt_outcomes(
    fighters: List[dict],
    taunt: dict,
    other_taunts: List[dict],
) -> List[Tuple[List[dict], int]]:
    """击杀单个嘲讽后的候选场面 [(fighters, 吸血回血)]。

    旧实现只返回贪心结果，排序规则一调（5af9f3e）就顾此失彼；法术/战吼选目标都靠
    project_board_face_after_spell 打分，贪心低估会让折纸仙鹤等选错目标。
    现在额外枚举「恰好打死它」的攻击者组合（同属性攻击者只试一个），按剩余打脸潜力
    保留前若干种，并始终保留贪心结果，所以只会更好不会更差。
    """
    outcomes: List[Tuple[List[dict], int]] = []
    greedy = _attack_taunt_until_dead(fighters, taunt, other_taunts)
    if greedy is not None:
        outcomes.append(greedy)
    if any(f.get("ogre_misdirect") for f in fighters):
        return outcomes

    slots: List[int] = []
    for i, f in enumerate(fighters):
        if f.get("health", 0) > 0:
            slots.extend([i] * max(0, int(f.get("attacks_left", 0) or 0)))
    sigs = [
        tuple(sorted((k, repr(v)) for k, v in f.items() if k not in ("entity_id", "zone_pos")))
        for f in fighters
    ]
    seen = {_state_sig(o[0]) for o in outcomes}
    tried: set = set()
    extra: List[Tuple[List[dict], int]] = []
    sims = 0
    for k in range(1, min(_COMBO_MAX_ATTACKERS, len(slots)) + 1):
        for combo in combinations(range(len(slots)), k):
            if sims >= _COMBO_MAX_SIMS:
                break
            picked = [slots[j] for j in combo]
            sym = tuple(sorted((sigs[i], picked.count(i)) for i in set(picked)))
            if sym in tried:
                continue
            tried.add(sym)
            sims += 1
            # 攻击力升序：有圣盾用最低攻破盾，最后一击落在高攻上
            order = sorted(picked, key=lambda i: (int(fighters[i].get("atk", 0) or 0), i))
            out = _attack_taunt_until_dead(fighters, taunt, other_taunts, order)
            if out is None:
                continue
            sig = _state_sig(out[0])
            if sig in seen:
                continue
            seen.add(sig)
            extra.append(out)

    def potential(fs: List[dict]) -> int:
        return sum(
            int(f.get("atk", 0) or 0) * max(0, int(f.get("attacks_left", 0) or 0))
            for f in fs
            if int(f.get("health", 0) or 0) > 0 and f.get("can_face", True)
        )

    extra.sort(key=lambda o: (-potential(o[0]), o[1]))
    # 嘲讽越多递归越深：保留数随嘲讽数递减（1~2 个: 8，3 个: 4，更多: 2）
    n_taunts = 1 + len(other_taunts)
    keep = _COMBO_KEEP if n_taunts <= 2 else (4 if n_taunts == 3 else 2)
    return outcomes + extra[:max(0, keep - len(outcomes))]



def find_best_taunt_clear_face(
    fighters: List[dict],
    taunts: List[dict],
    defender_shield: bool = False,
) -> Optional[int]:
    face, _, _, _ = find_best_taunt_clear_state(fighters, taunts, defender_shield)
    return face


def find_best_taunt_clear_state(
    fighters: List[dict],
    taunts: List[dict],
    defender_shield: bool = False,
) -> Tuple[Optional[int], int, Optional[List[dict]], List[dict]]:
    fighters = _normalize_fighters(fighters)
    if not taunts:
        fs = copy.deepcopy(fighters)
        return fighters_face_damage(fs, defender_shield), 0, fs, []

    if not any(f["attacks_left"] > 0 and f["health"] > 0 for f in fighters):
        return None, 0, None, taunts

    best_face: Optional[int] = None
    best_heal = 0
    best_fighters: Optional[List[dict]] = None

    # 嘲讽数量通常很少：尝试每一种「先打哪个」以兼顾亡语顺序，避免只打 list[0]
    order_indices = list(range(len(taunts)))
    if len(taunts) > 4:
        # 极端多嘲讽时只按当前顺序清，避免 k! 
        order_indices = [0]

    for first in order_indices:
        ordered = [taunts[first]] + [taunts[j] for j in range(len(taunts)) if j != first]
        for fs_after, heal_here in kill_taunt_outcomes(fighters, ordered[0], ordered[1:]):
            sub_face, sub_heal, sub_fighters, _sub_taunts = find_best_taunt_clear_state(
                fs_after, ordered[1:], defender_shield,
            )
            if sub_face is None:
                continue
            total_heal = heal_here + sub_heal
            if best_face is None or sub_face > best_face or (
                sub_face == best_face and total_heal < best_heal
            ):
                best_face = sub_face
                best_heal = total_heal
                best_fighters = sub_fighters

    if best_face is None:
        return None, 0, None, taunts
    return best_face, best_heal, best_fighters, []


def living_taunt_units(units: List[dict]) -> List[dict]:
    """存活且带嘲讽的敌方随从（休眠随从本回合忽视）。"""
    return [
        t for t in units
        if t.get("health", 0) > 0 and t.get("taunt") and not unit_is_dormant(t)
    ]


def rush_enable_face_if_no_enemy_minions(
    fighters: List[dict], enemy_board: List[dict],
) -> None:
    """突袭当回合不能打脸（即使对手场上无随从）。

    旧实现曾在空场开放打脸，会把火箭跳蛙等误算成冲锋；保留函数名供调用点兼容。
    """
    _ = fighters, enemy_board


def project_board_face_after_spell(
    taunts: List[dict],
    fighters: List[dict],
    defender_shield: bool,
) -> int:
    """法术已结算后的场面：清嘲则取最优剩余打脸，否则 0。"""
    fighters = _normalize_fighters(fighters)
    alive_taunts = living_taunt_units(taunts)
    if not alive_taunts:
        fs, board = exhaust_rush_on_enemy_minions(
            fighters, taunts, defender_shield,
        )
        rush_enable_face_if_no_enemy_minions(fs, board)
        return fighters_face_damage(fs, defender_shield)
    face = find_best_taunt_clear_face(fighters, alive_taunts, defender_shield)
    return face if face is not None else 0


def _rush_fighters(fighters: List[dict]) -> List[dict]:
    """仅本回合不能打脸的突袭（can_face=False）；上场已满一回合的突袭可直攻。"""
    return [
        f for f in _normalize_fighters(fighters)
        if f.get("rush")
        and not f.get("can_face", True)
        and f.get("attacks_left", 0) > 0
        and f.get("health", 0) > 0
        and f.get("kind") == "minion"
    ]


def rush_attack_targets(enemy_board: List[dict]) -> List[dict]:
    """突袭合法目标：有嘲讽必须先打嘲讽，否则任意存活敌方随从。"""
    taunts = living_taunt_units(enemy_board)
    if taunts:
        return taunts
    return [
        m for m in enemy_board
        if unit_is_active_minion(m) and m.get("kind") != "hero"
    ]


def _sync_minion_death_on_boards(
    fighter: dict,
    target: dict,
    fighters: List[dict],
    enemy_board: List[dict],
) -> None:
    if target.get("health", 0) <= 0:
        resolve_minion_death(target, enemy_board, fighters)
        remove_dead_taunts(enemy_board)
    if fighter.get("health", 0) <= 0:
        resolve_minion_death(fighter, enemy_board, fighters)
        remove_dead_taunts(enemy_board)


def exhaust_rush_on_enemy_minions(
    fighters: List[dict],
    enemy_board: List[dict],
    defender_shield: bool = False,
    *,
    score_after: Optional[Callable[[List[dict], List[dict]], int]] = None,
) -> Tuple[List[dict], List[dict]]:
    """
    让当回合突袭随从攻击敌方随从（不能打脸）。
    有 score_after 时贪心选得分最高的单次攻击；否则优先打剩余血量最高的随从。

    仅在能提高评分时才出手：否则保留审判官等跟刀体，避免无嘲时去撞高攻怪送死丢跟刀。
    """
    fs = copy.deepcopy(_normalize_fighters(fighters))
    board = copy.deepcopy(enemy_board)

    def _score(f_state: List[dict], b_state: List[dict]) -> int:
        if score_after is not None:
            return int(score_after(f_state, b_state) or 0)
        return int(fighters_face_damage(f_state, defender_shield) or 0)

    while True:
        rushes = _rush_fighters(fs)
        targets = rush_attack_targets(board)
        if not rushes or not targets:
            break

        # 无嘲讽：基线为「不出手」，避免审判官等去撞高攻怪送死丢跟刀。
        # 有嘲讽：必须推进解场（旧行为），否则会死锁在 face=0。
        has_taunt = bool(living_taunt_units(board))
        if has_taunt:
            best_score = -1
        else:
            best_score = _score(fs, board)
        best_pair: Optional[Tuple[List[dict], List[dict]]] = None

        for rush in rushes:
            rid = rush.get("entity_id")
            for target in targets:
                fs2 = copy.deepcopy(fs)
                board2 = copy.deepcopy(board)
                r2 = next(
                    (f for f in fs2 if f.get("entity_id") == rid),
                    None,
                )
                tid = target.get("entity_id")
                t2 = next(
                    (m for m in board2 if m.get("entity_id") == tid),
                    None,
                )
                if r2 is None or t2 is None or t2.get("health", 0) <= 0:
                    continue
                was_alive_before = t2.get("health", 0) > 0
                apply_single_attack(r2, t2)
                _sync_minion_death_on_boards(r2, t2, fs2, board2)
                # 顺劈/溅射/影犬等：与 lethal_checker._apply_single_attack 一致
                # （旧逻辑只用 apply_single_attack，镂骨恶犬等漏掉相邻嘲讽）
                from .rush_combat import (
                    apply_buff_other_beasts_after_attack,
                    apply_rush_attack_side_effects,
                )

                apply_rush_attack_side_effects(
                    r2, t2, board2, fs2, was_alive_before=was_alive_before,
                )
                apply_buff_other_beasts_after_attack(r2, fs2)
                # 评分不得污染候选局面（否则后续攻击会在已被评分吞掉的状态上继续）
                score = _score(copy.deepcopy(fs2), copy.deepcopy(board2))
                if score > best_score:
                    best_score = score
                    best_pair = (fs2, board2)

        if best_pair is None:
            break
        fs, board = best_pair
        if not _rush_fighters(fs):
            break

    return fs, board
