# free_interleave.py — 通用「随从攻击穿插法术」斩杀搜索
#
# 主搜索把攻击和法术分成整段（先法后攻 / 先攻后法 + 少数注册牌的固定穿插），
# 复杂度低。本模块在主搜索没找到确定斩杀、且局面不复杂时补一轮限时深搜：
# 每一步可以是「打出一张手牌 / 技能」「一名攻击者撞一个敌方随从」「一名攻击者打脸」，
# 顺序任意；每打出一张牌后按「剩余攻击最优结算」估值。时限内（默认 3 秒，可在设置里改）找到斩杀即采用，
# 超时或没找到则保留主搜索结果（不会因此误报）。
#
# 只用确定性的牌（随机牌交给主搜索的 MC），找到的线还要过整条序列的法力校验。

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from .lethal_checker import LethalChecker

# 默认时限；实际值来自设置「穿插搜索时间上限」（overlay_settings.interleave_search_sec）
FREE_INTERLEAVE_TIMEOUT_SEC = 3.0
# 可用牌（含技能）上限 / 攻击者上限：超过视为复杂局面，不做穿插深搜
FREE_INTERLEAVE_MAX_POOL = 7
FREE_INTERLEAVE_MAX_ATTACKERS = 8
# 出牌前最多穿插几次攻击（迭代加深 1..N）
FREE_INTERLEAVE_MAX_ATTACK_ACTIONS = 4
_CACHE_MAX = 256

ORDER_FREE_INTERLEAVE = "free_interleave"


@dataclass
class FreeInterleaveLine:
    seq: List  # 按出牌顺序的手牌步骤（SpellPlayStep）
    labels: List[str]  # 每一步的中文描述（攻击 / 出牌）
    outcome: Tuple[int, ...]  # 9 元组，同 _spell_first_face_from_state
    uses_hero_power: bool = False
    hero_power_name: Optional[str] = None
    nodes: int = 0
    elapsed: float = 0.0


@dataclass
class _Node:
    enemy: List[dict]
    fs: List[dict]
    res: object  # SpellApplyResult（累计）
    hero_hp: Optional[int]
    mana: int
    shield: bool
    used: frozenset
    acc_minion: int = 0  # 穿插打脸：随从
    acc_weapon: int = 0  # 穿插打脸：武器 / 英雄
    acc_ls: int = 0  # 穿插攻击吸血（对手回血）
    seq: List = field(default_factory=list)
    labels: List[str] = field(default_factory=list)


class _Timeout(Exception):
    pass


def _fighter_label(f: dict) -> str:
    from .board_damage import card_display_name_zh

    kind = f.get("kind")
    if kind == "hero":
        return "英雄"
    name = card_display_name_zh(f.get("card_id") or "", f.get("card_id") or "随从")
    if kind == "weapon":
        return f"武器{name}"
    return name


def _enemy_label(t: dict) -> str:
    from .board_damage import card_display_name_zh

    return card_display_name_zh(t.get("card_id") or "", t.get("card_id") or "随从")


def _step_key(step) -> object:
    _defn, _cost, card = step
    eid = getattr(card, "entity_id", None) if card is not None else None
    return ("card", eid) if eid is not None else ("hp", id(step[0]))


def _attackable_enemy_indices(enemy: List[dict]) -> List[int]:
    living = [
        i for i, t in enumerate(enemy)
        if t.get("kind") != "hero"
        and int(t.get("health", 0) or 0) > 0
        and not t.get("stealth")
        and not t.get("dormant")
        and not t.get("immune")
    ]
    taunts = [i for i in living if enemy[i].get("taunt")]
    return taunts or living


def _attacker_indices(fs: List[dict]) -> List[int]:
    return [
        i for i, f in enumerate(fs)
        if int(f.get("health", 0) or 0) > 0
        and int(f.get("attacks_left", 0) or 0) > 0
        and int(f.get("atk", 0) or 0) > 0
        and not f.get("dormant")
    ]


def _clone(states: List[dict]) -> List[dict]:
    from .lethal_checker import _clone_combat_states

    return _clone_combat_states(states)


def search_free_interleave(
    checker: "LethalChecker",
    *,
    pool: List,
    fighters: List[dict],
    enemy: List[dict],
    spell_mult: int,
    defender_shield: bool,
    mana: int,
    charges: List,
    effective_hp: int,
    hero_hp: Optional[int],
    player_id: int,
    hero_power_step=None,
    hero_power_name: Optional[str] = None,
    timeout: float = FREE_INTERLEAVE_TIMEOUT_SEC,
) -> Optional[FreeInterleaveLine]:
    """限时深搜任意穿插顺序；找到「总伤 − 吸血 − 亡语加甲 ≥ 有效血」的确定线就返回。"""
    from .spell_board import (
        SpellApplyResult,
        apply_spell_sequence_with_meta,
        merge_spell_apply_results,
        spell_sequence_has_unaffordable,
        spell_sequence_transposition_key,
    )

    if effective_hp <= 0:
        return None
    steps = list(pool)
    if hero_power_step is not None:
        steps.append(hero_power_step)
    if not steps or len(steps) > FREE_INTERLEAVE_MAX_POOL:
        return None
    attackers = _attacker_indices(fighters)
    if not attackers or len(attackers) > FREE_INTERLEAVE_MAX_ATTACKERS:
        return None

    t0 = time.perf_counter()
    deadline = t0 + max(0.0, timeout)
    budget_deadline = getattr(checker, "_lethal_deadline", None)
    if budget_deadline is not None:
        deadline = min(deadline, budget_deadline)
    next_turn = checker._hero_power_next_turn()
    hp_key = _step_key(hero_power_step) if hero_power_step is not None else None
    nodes = 0
    found: List[FreeInterleaveLine] = []

    def check_time() -> None:
        if time.perf_counter() >= deadline:
            raise _Timeout()

    def evaluate(node: _Node) -> Optional[FreeInterleaveLine]:
        out = checker._spell_first_face_from_state(
            _clone(node.enemy), _clone(node.fs), deepcopy(node.res),
            node.mana, charges, node.shield, 0,
            hero_hp_after_spells=node.hero_hp,
        )
        (
            total, minion_face, weapon_face, spell_face, hp_face,
            hero_buff_face, line_ls, line_armor, bc_face,
        ) = checker._unpack_face_outcome(out)
        total += node.acc_minion + node.acc_weapon
        line_ls = int(line_ls or 0) + node.acc_ls
        line_armor = int(line_armor or 0)
        if total - line_ls - line_armor < effective_hp:
            return None
        seq = list(node.seq)
        uses_hp = hp_key is not None and hp_key in node.used
        if spell_sequence_has_unaffordable(seq, mana):
            return None
        if not checker._overlay_line_mana_ok(
            player_id, mana, seq=seq, use_hp=uses_hp,
            hero_power_name=hero_power_name if uses_hp else None,
            hand_charges=charges,
        ):
            return None
        if checker._line_needs_random(seq, fighters):
            return None
        return FreeInterleaveLine(
            seq=seq,
            labels=list(node.labels),
            outcome=(
                total, minion_face + node.acc_minion, weapon_face + node.acc_weapon,
                spell_face, hp_face, hero_buff_face, line_ls, line_armor, bc_face,
            ),
            uses_hero_power=uses_hp,
            hero_power_name=hero_power_name if uses_hp else None,
        )

    def affordable(node: _Node) -> List:
        return [
            s for s in steps
            if _step_key(s) not in node.used and int(s[1] or 0) <= node.mana
        ]

    def play(node: _Node, step) -> Optional[_Node]:
        enemy2 = _clone(node.enemy)
        fs2 = _clone(node.fs)
        hp_used = hp_key is not None and (hp_key in node.used or _step_key(step) == hp_key)
        res, hero_end, mana_end = apply_spell_sequence_with_meta(
            enemy2, fs2, [step], spell_mult=spell_mult,
            enemy_shield=node.shield, rng=None,
            gs=checker.game_state, player_id=player_id,
            hero_hp=node.hero_hp, mana_budget=node.mana,
            next_turn_preview=next_turn,
            inline_hero_power_used=hp_used,
        )
        if mana_end is None:
            mana_end = node.mana - int(step[1] or 0)
        if mana_end < 0:
            return None
        shield = node.shield and not res.broke_enemy_hero_shield
        return _Node(
            enemy=enemy2, fs=fs2,
            res=merge_spell_apply_results(node.res, res),
            hero_hp=hero_end, mana=int(mana_end), shield=shield,
            used=node.used | {_step_key(step)},
            acc_minion=node.acc_minion, acc_weapon=node.acc_weapon, acc_ls=node.acc_ls,
            seq=node.seq + [step],
            labels=node.labels + [step[0].name],
        )

    def trade(node: _Node, fi: int, ti: int) -> _Node:
        enemy2 = _clone(node.enemy)
        fs2 = _clone(node.fs)
        f, t = fs2[fi], enemy2[ti]
        label = f"{_fighter_label(f)}攻击{_enemy_label(t)}"
        heal = checker._apply_single_attack(f, t, enemy_board=enemy2, fighters=fs2)
        from .deathrattle import remove_dead_taunts

        remove_dead_taunts(enemy2)
        return _Node(
            enemy=enemy2, fs=fs2, res=node.res, hero_hp=node.hero_hp,
            mana=node.mana, shield=node.shield, used=node.used,
            acc_minion=node.acc_minion, acc_weapon=node.acc_weapon,
            acc_ls=node.acc_ls + int(heal or 0),
            seq=node.seq, labels=node.labels + [label],
        )

    def face(node: _Node, fi: int) -> Optional[_Node]:
        fs2 = _clone(node.fs)
        f = fs2[fi]
        if not f.get("can_face", True):
            return None
        solo = _clone(fs2)
        for j, g in enumerate(solo):
            if j != fi:
                g["attacks_left"] = 0
        hits = checker._fighters_face_hits(solo)
        if not hits:
            return None
        dmg = checker._fighters_face_damage(solo, node.shield)
        f["attacks_left"] = 0
        is_minion = f.get("kind") == "minion"
        return _Node(
            enemy=node.enemy, fs=fs2, res=node.res, hero_hp=node.hero_hp,
            mana=node.mana, shield=False, used=node.used,
            acc_minion=node.acc_minion + (dmg if is_minion else 0),
            acc_weapon=node.acc_weapon + (0 if is_minion else dmg),
            acc_ls=node.acc_ls,
            seq=node.seq, labels=node.labels + [f"{_fighter_label(f)}打脸{dmg}"],
        )

    def key_of(node: _Node) -> tuple:
        return (
            spell_sequence_transposition_key(
                node.enemy, node.fs, node.res, hero_hp=node.hero_hp, mana_left=node.mana,
            ),
            node.used, node.shield, node.acc_minion, node.acc_weapon, node.acc_ls,
        )

    def dfs(node: _Node, attack_budget: int, attacked_since_play: bool,
            seen: Dict[tuple, int]) -> Optional[FreeInterleaveLine]:
        nonlocal nodes
        check_time()
        nodes += 1
        k = key_of(node)
        if seen.get(k, -1) >= attack_budget:
            return None
        seen[k] = attack_budget
        playable = affordable(node)
        for step in playable:
            child = play(node, step)
            if child is None:
                continue
            # 只有「出牌前穿插过攻击」的线才是新线；纯先法后攻已由主搜索覆盖
            if attacked_since_play or len(child.labels) > len(child.seq):
                hit = evaluate(child)
                if hit is not None:
                    return hit
            got = dfs(child, attack_budget, False, seen)
            if got is not None:
                return got
        # 攻击只在之后还能出牌时才有意义（否则等同于末尾的最优攻击结算）
        if attack_budget <= 0 or not playable:
            return None
        for fi in _attacker_indices(node.fs):
            for ti in _attackable_enemy_indices(node.enemy):
                got = dfs(trade(node, fi, ti), attack_budget - 1, True, seen)
                if got is not None:
                    return got
            if not any(
                node.enemy[i].get("taunt") for i in _attackable_enemy_indices(node.enemy)
            ):
                child = face(node, fi)
                if child is not None:
                    got = dfs(child, attack_budget - 1, True, seen)
                    if got is not None:
                        return got
        return None

    root = _Node(
        enemy=_clone(enemy), fs=_clone(fighters), res=SpellApplyResult(),
        hero_hp=hero_hp, mana=int(mana), shield=defender_shield, used=frozenset(),
    )
    result: Optional[FreeInterleaveLine] = None
    try:
        for budget in range(1, FREE_INTERLEAVE_MAX_ATTACK_ACTIONS + 1):
            result = dfs(root, budget, False, {})
            if result is not None:
                break
    except _Timeout:
        result = None
    if result is not None:
        result.nodes = nodes
        result.elapsed = time.perf_counter() - t0
    return result


def free_interleave_cache_key(
    *, pool, fighters, enemy, mana, shield, effective_hp, charges, hero_power_step,
) -> tuple:
    from .spell_board import SpellApplyResult, spell_sequence_transposition_key

    return (
        spell_sequence_transposition_key(
            enemy, fighters, SpellApplyResult(), hero_hp=None, mana_left=mana,
        ),
        tuple((_step_key(s), int(s[1] or 0), s[0].name) for s in pool),
        hero_power_step is not None,
        shield, effective_hp,
        tuple(sorted((getattr(e, "entity_id", 0) or 0, c, a) for e, c, a in (charges or []))),
    )


def cache_get(checker, key):
    cache = getattr(checker, "_free_interleave_cache", None)
    if cache is None:
        return False, None
    if key in cache:
        return True, cache[key]
    return False, None


def cache_put(checker, key, value) -> None:
    cache = getattr(checker, "_free_interleave_cache", None)
    if cache is None:
        cache = {}
        checker._free_interleave_cache = cache
    if len(cache) >= _CACHE_MAX:
        cache.clear()
    cache[key] = value
