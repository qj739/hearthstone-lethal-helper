# lethal_checker.py - 斩杀检测器

import random
import threading
import time
from copy import deepcopy
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Dict, List, Tuple, Optional, Set
from .power_parser import GameState
from .board_damage import (
    build_player_board,
    attacks_per_turn,
    attacks_this_turn,
    effective_attacks_this_turn,
    is_silenced,
    is_players_turn,
    hero_can_attack_with_weapon,
    hero_weapon_can_face,
    hero_has_divine_shield,
    hero_weapon_strike_damage,
    apply_divine_shield_to_hits,
    entity_has_taunt,
    entity_zone,
    living_taunt_minions,
    _std_attack,
    collect_hand_charge_minions,
    hand_minion_has_charge,
    hand_minion_cost,
    hand_minion_attack,
    double_agent_summons_copy,
    format_hand_charge_label,
)
from .battlecry_board import hand_all_board_plays
from .interleave_board import (
    interleave_note_suffix,
    sequence_needs_attack_interleave,
    sequence_needs_mid_attack_interleave,
    sequence_has_interleave_spell,
)
from .hero_power_board import (
    has_usable_hero_power,
    usable_hero_power,
    apply_hero_power_to_fighters,
    apply_all_usable_hero_powers,
    hero_power_should_inline_in_sequence,
)
from .spell_board import (
    enumerate_spell_sequences,
    apply_spell_sequence,
    apply_spell_sequence_with_meta,
    spell_effect_multiplier,
    total_spell_power,
    entity_is_dragon,
    entity_is_beast,
    SpellApplyResult,
    spell_sequence_has_unaffordable,
    spell_sequence_transposition_key,
    SpellTargetPlan,
    current_spell_target_plan,
    spell_target_plan,
    get_board_spell_def,
    spell_effective_cost,
    sequence_uses_random,
    split_deterministic_random_sequence,
    sequence_random_spells_all_last,
    merge_spell_apply_results,
    MC_TRIALS,
)
from .deathrattle import on_minion_died, remove_dead_taunts, resolve_minion_death, sim_armor_gain, sim_hero_heal
from .end_turn_board import (
    board_end_turn_face_now,
    end_turn_face_damage,
    end_turn_names_on_board,
    end_turn_uses_random,
    end_turn_uses_random_fighters,
    has_hold_attack_end_turn_in_fighters,
    has_hold_attack_end_turn_on_board,
    sim_end_turn_entities_from_fighters,
)

# Overlay 随机线路：搜索与展示 MC 共用试验次数；每次试验独立种子
OVERLAY_MC_TRIALS = 50
# 预算尾段（距 deadline < 该秒数）时随机线 trials 降级
MC_SOFT_DEGRADE_REMAINING_SEC = 3.0
MC_SOFT_DEGRADE_TRIALS = 5
# 随机斩杀提示/高亮最低概率（低于此值不提示斩杀）
MIN_LETHAL_PROMPT_PROB = 0.2


def _mc_rng(trial_index: int) -> random.Random:
    return random.Random(trial_index * 9973 + 101)


@dataclass
class McLineStats:
    """单次 MC 线路统计：供搜索 max / 打分 mean / Overlay stats 复用。"""
    mean: float
    max_face: int
    lethal_hits: int
    trials: int
    best_outcome: Tuple[int, ...]
    top_outcomes: List[Tuple[int, float]] = field(default_factory=list)


def _clone_combat_state(d: dict) -> dict:
    """复制战斗模拟 dict（仅标量字段，不拷贝 Entity 引用）。"""
    out = dict(d)
    out.pop("original", None)
    return out


def _clone_combat_states(states: List[dict]) -> List[dict]:
    return [_clone_combat_state(s) for s in states]


class DamageSource:
    """伤害来源"""

    def __init__(self, source_type: str, damage: int, description: str, mana_cost: int = 0):
        self.source_type = source_type  # "board", "spell", "weapon", "hero_power", "charge"
        self.damage = damage
        self.description = description
        self.mana_cost = mana_cost

    def __repr__(self):
        if self.mana_cost > 0:
            return f"{self.description}: {self.damage}伤害 ({self.mana_cost}费)"
        return f"{self.description}: {self.damage}伤害"


# 法术伤害数据库（简化版）
# 格式: "CardID": (费用, 基础伤害, 可打脸)
#   can_hit_face=True  — 可对敌方英雄造成直伤（含随机/可选目标）
#   can_hit_face=False — 只能打随从或仅为加攻等，不计入直伤斩杀
SPELL_DAMAGE_DB = {
    # === 法师 ===
    "CS2_029": (4, 6, True),       # 火球术 Fireball
    "EX1_279": (10, 10, True),     # 炎爆术 Pyroblast
    "CS2_024": (2, 3, True),       # 寒冰箭 Frostbolt
    "EX1_173": (6, 5, True),       # 星火术 Starfire
    "VAN_EX1_173": (6, 5, True),   # 星火术（怀旧）
    "CS2_025": (2, 1, False),      # 魔爆术 Arcane Explosion（仅敌方随从）
    "EX1_277": (1, 3, True),       # 奥术飞弹 Arcane Missiles（随机，可打脸）
    "CORE_EX1_277": (1, 3, True),
    "VAN_EX1_277": (1, 3, True),
    "JAIL_881": (3, 5, True),      # 奥术绊索：5 随机所有敌人
    "JAIL_881t": (3, 5, True),     # 抽到再触发的绊索（若进手）
    "JAIL_941t": (2, 4, True),     # 黑暗之拥：4 直伤（埃提耶什翻倍）
    "RLK_843": (1, 2, True),       # 奥术箭（法力渴求8→3伤，快速估算用基底2）
    "EX1_275": (3, 3, True),       # 寒冰枪 Ice Lance

    # === 术士 ===
    "CS2_057": (3, 4, False),      # 暗影箭 Shadow Bolt（只能打随从）
    "EX1_308": (1, 4, True),       # 灵魂之火 Soulfire
    "CORE_EX1_308": (1, 4, True),  # 灵魂之火 Soulfire（核心）

    # === 猎人 ===
    "DS1_185": (1, 2, True),       # 奥术射击 Arcane Shot
    "EX1_539": (3, 5, True),       # 杀戮命令 Kill Command
    "CORE_EX1_539": (3, 5, True),  # 杀戮命令 Kill Command（核心）

    # === 德鲁伊 ===
    "CS2_012": (3, 4, True),       # 横扫 Swipe（主目标4，无嘲讽打脸4）
    "CORE_CS2_012": (3, 4, True),  # 横扫 Swipe（核心）
    "EX1_154": (2, 3, True),       # 愤怒 Wrath

    # === 盗贼 ===
    "CS2_072": (0, 2, False),      # 背刺 Backstab（只能打未受伤随从）
    "CORE_CS2_072": (0, 2, False), # 背刺 Backstab（核心）
    "EX1_278": (2, 1, True),       # 刺骨 Shiv

    # === 萨满 ===
    "EX1_238": (1, 3, True),       # 闪电箭 Lightning Bolt
    "CORE_EX1_238": (1, 3, True),  # 闪电箭 Lightning Bolt（核心）
    "EX1_241": (3, 5, True),       # 熔岩爆裂 Lava Burst
    "CORE_EX1_241": (3, 5, True),  # 熔岩爆裂 Lava Burst（核心）
    "CS2_037": (1, 1, True),       # 冰霜震击 Frost Shock

    # === 牧师 ===
    "CS2_236": (1, 2, False),     # 神圣惩击 Holy Smite（只能打随从）
    "CORE_CS2_236": (1, 2, False), # 神圣惩击 Holy Smite（核心）

    # === 战士 ===
    "EX1_400": (2, 2, True),       # 猛击 Slam
    "CORE_EX1_400": (2, 2, True),  # 猛击 Slam（核心）

    # === 圣骑士 ===
    "CS2_094": (4, 3, True),       # 愤怒之锤 Hammer of Wrath
    "CORE_CS2_094": (4, 3, True),  # 愤怒之锤 Hammer of Wrath（核心）

    # === 恶魔猎手 ===
    "BT_175": (1, 2, False),       # 混乱打击 Chaos Strike（+2攻，非直伤）
    "BT_801": (4, 3, False),       # 眼棱 Eye Beam（默认只能打随从）
}

# 冲锋随从
# 格式: "CardID": (费用, 打脸伤害)
CHARGE_MINIONS_DB = {
    # === 中立 ===
    "CS2_124": (3, 3),   # 狼骑兵 Wolfrider 3/1冲锋
    "CS2_150": (1, 1),   # 石牙野猪 Stonetusk Boar 1/1冲锋
    "EX1_116": (6, 6),   # 雷矛特种兵 Reckless Rocketeer 6/3冲锋
    "WW_364t": (3, 3),   # 狡诈巨龙威拉罗克（威拉罗克变形）

    # === 战士 ===
    "NEW1_011": (5, 5),  # 科拉隆精英 Kor'kron Elite 5/5冲锋
}


# 斩杀 / Overlay 场攻搜索超时（秒）
LETHAL_CALC_TIMEOUT_SEC = 30.0
OVERLAY_FACE_TIMEOUT_SEC = 8.0
# 进入法术序列搜索的手牌上限；超过则按 spell_estimate_trim_damage 裁剪
MAX_HAND_SPELLS_FOR_SEARCH = 7


NEPTULON_IDS = frozenset({"TID_712", "CORE_TID_712"})
# 科隆加恩：攻击随从时把被攻击的随从放入你的手牌（目标直接离场，无反击、无亡语）
KOLOGARN_CARD_IDS = frozenset({"TTN_330"})
NEPTULON_HAND_IDS = frozenset({"TID_712t", "TID_712t2"})


def apply_neptulon_hand_redirect(fighters: List[dict]) -> None:
    """猎潮者耐普图隆：攻击时若控制耐普图隆之手，改为由（所有）手攻击。

    实战 2026-12-29：耐普图隆攻击日斑巨龙 → 两只手（4 攻、攻击时免疫）各打 4，耐普图隆不受反击。
    模拟：耐普图隆每次攻击 = 手的攻击力之和，且不受反击（手攻击时免疫）。手本身的攻击次数不变。
    """
    hands = [
        u for u in fighters
        if u.get("kind") == "minion" and (u.get("card_id") or "") in NEPTULON_HAND_IDS
        and int(u.get("health", 0) or 0) > 0
    ]
    if not hands:
        return
    total = sum(int(h.get("atk", 0) or 0) for h in hands)
    for u in fighters:
        if u.get("kind") == "minion" and (u.get("card_id") or "") in NEPTULON_IDS:
            # 对账比较的是牌面攻击力：记下差值，对账时扣回
            u["redirect_atk_delta"] = total - int(u.get("atk", 0) or 0)
            u["atk"] = total
            u["hero_immune_on_attack"] = True
            u["neptulon_redirect"] = True


class LethalChecker:
    """
    斩杀检测器
    计算总伤害并判断是否有斩杀
    """

    def __init__(self, game_state: GameState):
        self.game_state = game_state
        self._last_lifesteal_heal = 0
        self._last_deathrattle_armor = 0
        self._overlay_lifesteal_heal = 0
        self._overlay_deathrattle_armor = 0
        self._lethal_deadline: Optional[float] = None
        self._lethal_budget_depth: int = 0
        self._lethal_timed_out: bool = False
        self._mc_cache: Dict[tuple, McLineStats] = {}
        self._mc_run_count: int = 0  # 测试用：实际跑 MC 循环次数
        self._enum_apply_cache: Dict[tuple, Dict[str, Any]] = {}

    def lethal_calc_timed_out(self) -> bool:
        """最近一次斩杀/场攻计算是否因超时而中止。"""
        return self._lethal_timed_out

    def _begin_lethal_budget(self) -> None:
        if self._lethal_budget_depth == 0:
            self._lethal_timed_out = False
            self._lethal_deadline = time.perf_counter() + LETHAL_CALC_TIMEOUT_SEC
            self._mc_cache = {}
            self._mc_run_count = 0
            self._enum_apply_cache = {}
            self._taunt_clear_memo = {}
            self._utility_slack_cache = {}
            self._overlay_best_target_plan = None
            self._branch_pick_cache = {}
            self.game_state._board_memo = {}
            self.game_state._board_memo_thread = threading.get_ident()
        self._lethal_budget_depth += 1

    def _end_lethal_budget(self) -> None:
        self._lethal_budget_depth = max(0, self._lethal_budget_depth - 1)
        if self._lethal_budget_depth == 0:
            self._lethal_deadline = None
            self.game_state._board_memo = None
            self.game_state._board_memo_thread = None

    def _lethal_budget_expired(self) -> bool:
        if self._lethal_timed_out:
            return True
        if self._lethal_deadline is None:
            return False
        if time.perf_counter() >= self._lethal_deadline:
            self._lethal_timed_out = True
            return True
        return False

    def _lethal_budget_remaining(self) -> Optional[float]:
        if self._lethal_deadline is None:
            return None
        return self._lethal_deadline - time.perf_counter()

    def _mc_trials_for_budget(self, default: int = OVERLAY_MC_TRIALS) -> int:
        """预算尾段降低随机线 trials，避免直接 break 丢掉高潜力长 combo。"""
        remaining = self._lethal_budget_remaining()
        if remaining is not None and remaining < MC_SOFT_DEGRADE_REMAINING_SEC:
            return min(default, MC_SOFT_DEGRADE_TRIALS)
        return default

    def is_local_turn(self) -> bool:
        pid = self.game_state.local_player_id
        if pid is None:
            return True
        return is_players_turn(self.game_state, pid)

    def is_opponent_turn(self) -> bool:
        pid = self.game_state.opponent_player_id
        if pid is None:
            return False
        return is_players_turn(self.game_state, pid)

    def _hero_power_next_turn(self) -> bool:
        """对方回合时 Overlay/斩杀按「下回合」估算，英雄技能视为已刷新。"""
        return self.is_opponent_turn()

    def get_my_health(self) -> Tuple[int, int, int]:
        """我方英雄血量（当前血, 护甲, 总计）"""
        if self.game_state.local_player_id is None:
            return 30, 0, 30
        hero = self.game_state.get_hero(self.game_state.local_player_id)
        if not hero:
            return 30, 0, 30
        health = hero.current_health
        if health == 0 and hero.health == 0:
            health = 30
        armor = hero.tags.get("ARMOR", 0)
        return health, armor, health + armor

    def opponent_overlay_threat_stats(self) -> Tuple[int, float, bool]:
        """
        敌方对我方的威胁：(展示打脸, 斩杀概率, 是否含随机)。
        含随机时展示用 MC 最高打脸（不用乐观确定值，避免永世裂痕等误报敌斩）。
        """
        local = self.game_state.local_player_id
        opp = self.game_state.opponent_player_id
        if local is None or opp is None:
            return 0, 0.0, False
        gs = self.game_state
        saved = (gs.local_player_id, gs.opponent_player_id)
        try:
            gs.local_player_id, gs.opponent_player_id = opp, local
            self.clear_overlay_cache()
            face = self.overlay_board_face_damage()
            mc_max, lethal_prob, uses_random, _top = self.overlay_face_stats()
            display = mc_max if uses_random else face
            return display, float(lethal_prob), bool(uses_random)
        finally:
            gs.local_player_id, gs.opponent_player_id = saved
            self.clear_overlay_cache()

    def opponent_overlay_face_damage(self) -> int:
        """敌方对我方的场攻威胁（随机线取 MC 最高打脸）。"""
        threat, _prob, _rand = self.opponent_overlay_threat_stats()
        return threat

    def opponent_lethal_now(self, my_total_hp: int) -> bool:
        """敌方本回合是否构成可提示的斩杀（随机线须达到最低概率）。"""
        if my_total_hp <= 0:
            return False
        if not self.is_opponent_turn():
            return False
        threat, lethal_prob, uses_random = self.opponent_overlay_threat_stats()
        if threat < my_total_hp:
            return False
        if uses_random and lethal_prob < MIN_LETHAL_PROMPT_PROB:
            return False
        return True

    def calculate_lethal(self) -> Tuple[int, List[DamageSource], bool]:
        """计算我方本回合斩杀（仅在我方回合）"""
        if not self.is_local_turn():
            return 0, [], False
        return self.calculate_lethal_potential()

    def calculate_lethal_potential(self) -> Tuple[int, List[DamageSource], bool]:
        """我方斩杀潜力（对方回合按「下回合」场面+法力估算，供 Overlay 高亮）"""
        local = self.game_state.local_player_id
        opp = self.game_state.opponent_player_id
        if local is None or opp is None:
            return 0, [], False
        self._begin_lethal_budget()
        try:
            if self._lethal_budget_expired():
                return 0, [], False
            on_local_turn = self.is_local_turn()
            # 快速斩杀：场面清嘲 + SPELL_DAMAGE_DB 直伤/冲锋累加，不模拟 spell_board 解场顺序
            total_damage, sources, quick_lethal = self._calculate_quick_lethal_for_player(
                local,
                opp,
                include_hand=True,
                board_active_turn=on_local_turn,
                mana_for_hand=None if on_local_turn else self._next_turn_mana(local),
                use_overlay_board=True,
            )
            self._last_quick_lethal_sources = list(sources)
            if self._lethal_budget_expired():
                overlay_lethal, total_damage = self._apply_overlay_board_lethal(
                    total_damage, sources,
                )
                has_lethal = quick_lethal or overlay_lethal
                if has_lethal and not self._turn_lethal_mana_ok(
                    local, sources,
                    quick_lethal=quick_lethal, overlay_lethal=overlay_lethal,
                ):
                    has_lethal = False
                return total_damage, sources, has_lethal
            overlay_lethal, total_damage = self._apply_overlay_board_lethal(
                total_damage, sources,
            )
            has_lethal = quick_lethal or overlay_lethal
            if has_lethal and not self._turn_lethal_mana_ok(
                local, sources,
                quick_lethal=quick_lethal, overlay_lethal=overlay_lethal,
            ):
                has_lethal = False
            if self._lethal_budget_expired():
                return total_damage, sources, has_lethal
            return total_damage, sources, has_lethal
        finally:
            self._end_lethal_budget()

    def _cap_opponent_heal(self, heal: int) -> int:
        """对手回血不能超过已损失的生命值（如 29/30 时吸血 3 只回 1）。"""
        heal = int(heal or 0)
        if heal <= 0:
            return 0
        opp = self.game_state.opponent_player_id
        hero = self.game_state.get_hero(opp) if opp is not None else None
        if hero is None:
            return heal
        max_hp = int(getattr(hero, "health", 0) or 0)
        cur = int(getattr(hero, "current_health", 0) or 0)
        if max_hp <= 0:
            return heal
        return min(heal, max(0, max_hp - cur))

    def get_opponent_effective_hp(self) -> int:
        """对手有效血量（含护甲、清嘲吸血、清嘲/法术触发亡语加甲）"""
        _, _, opp_total = self.get_opponent_health()
        lifesteal_heal = int(getattr(self, "_last_lifesteal_heal", 0) or 0)
        deathrattle_armor = int(getattr(self, "_last_deathrattle_armor", 0) or 0)
        if getattr(self, "_overlay_face_computed", False):
            lifesteal_heal = max(
                lifesteal_heal,
                int(getattr(self, "_overlay_lifesteal_heal", 0) or 0),
            )
            deathrattle_armor = max(
                deathrattle_armor,
                int(getattr(self, "_overlay_deathrattle_armor", 0) or 0),
            )
        return opp_total + self._cap_opponent_heal(lifesteal_heal) + deathrattle_armor

    def _overlay_line_threshold_hp(
        self, *, subtract_overlay_lifesteal: bool = False, frozen: bool = False,
    ) -> int:
        """
        Overlay 最优线专用斩杀血线：只用该线结算的亡语/吸血。
        避免 quick 清嘲 sticky 把「击杀预言师 +6」叠到「红牌休眠」线上导致假漏斩。
        """
        # frozen：用场攻开算时记下的对手血+甲（变红判断专用，见 overlay_board_face_damage）
        opp_total = getattr(self, "_overlay_frozen_opp_total", None) if frozen else None
        if opp_total is None:
            _, _, opp_total = self.get_opponent_health()
        ls = self._cap_opponent_heal(int(getattr(self, "_overlay_lifesteal_heal", 0) or 0))
        dr = int(getattr(self, "_overlay_deathrattle_armor", 0) or 0)
        threshold = opp_total + ls + dr
        if subtract_overlay_lifesteal:
            threshold -= ls
        return max(0, threshold)

    def _opponent_hero_hp_after_face_damage(self, defender_shield: bool, face_damage: int) -> int:
        """先攻/打脸后对手英雄剩余有效生命，供邪能弹幕等「最低血敌人」法术模拟。"""
        del defender_shield  # 打脸分量已由 apply_divine_shield_to_hits 计入
        return max(0, self.get_opponent_effective_hp() - max(0, face_damage))

    @staticmethod
    def _sequence_lowest_enemy_hit_damage(
        seq: List, spell_mult: int = 1,
    ) -> Optional[int]:
        """序列中所有「最低血敌人」效果的总伤害；无此类牌返回 None。"""
        if not seq:
            return None
        from .interleave_board import step_card_id
        from .spell_p0_other import _RED_CARD_REDIRECT_HAND

        total = 0
        found = False
        for defn, _, card in seq:
            cid = step_card_id(defn, card)
            row = _RED_CARD_REDIRECT_HAND.get(cid)
            if not row or row[0] != "lowest":
                base = cid[5:] if cid.startswith("CORE_") else cid
                row = _RED_CARD_REDIRECT_HAND.get(base)
            if not row or row[0] != "lowest":
                continue
            found = True
            _, dmg, hits = row
            total += max(0, int(dmg)) * max(0, int(hits)) * max(int(spell_mult), 1)
        return total if found else None

    def _enemy_minion_hps_before_lowest_hits(
        self,
        seq: List,
        base_enemy_minions: List[dict],
        *,
        spell_mult: int = 1,
        defender_shield: bool = False,
        available_mana: Optional[int] = None,
    ) -> List[int]:
        """红牌等解嘲后、球霸等最低血伤害结算前的敌方随从血量。"""
        from .combat_sim import unit_is_dormant
        from .interleave_board import step_card_id
        from .spell_board import apply_spell_sequence_with_meta
        from .spell_p0_other import _RED_CARD_REDIRECT_HAND

        def _is_lowest(defn, card) -> bool:
            cid = step_card_id(defn, card)
            row = _RED_CARD_REDIRECT_HAND.get(cid)
            if not row or row[0] != "lowest":
                base = cid[5:] if cid.startswith("CORE_") else cid
                row = _RED_CARD_REDIRECT_HAND.get(base)
            return bool(row and row[0] == "lowest")

        pre_seq = [step for step in seq if not _is_lowest(step[0], step[2])]
        enemy = _clone_combat_states(base_enemy_minions)
        if pre_seq:
            apply_spell_sequence_with_meta(
                enemy, [], pre_seq, spell_mult=spell_mult,
                enemy_shield=defender_shield, rng=None,
                gs=self.game_state, player_id=self.game_state.local_player_id,
                mana_budget=available_mana,
                next_turn_preview=self._hero_power_next_turn(),
            )
        return [
            int(m.get("health", 0) or 0)
            for m in enemy
            if int(m.get("health", 0) or 0) > 0 and not unit_is_dormant(m)
        ]

    def _ensure_lowest_hit_face_by_board_plan(
        self,
        seq: List,
        spell_res: SpellApplyResult,
        *,
        board_face: int,
        enemy_board: List[dict],
        defender_shield: bool,
        spell_mult: int = 1,
        enemy_minion_healths: Optional[List[int]] = None,
    ) -> None:
        """
        球霸野猪人等斩杀规划（先攻后法）：
        1) 场攻 + 战吼伤害是否够斩；
        2) 不出该牌，场攻打脸能否把敌方英雄压到最低血；
        3) 可以则把战吼打脸记入结果（防止 merge 漏计）。
        """
        from .combat_sim import unit_is_dormant
        from .spell_board import board_enables_lowest_hit_face_lethal

        hit = self._sequence_lowest_enemy_hit_damage(seq, spell_mult)
        if hit is None or hit <= 0:
            return
        already = (
            int(spell_res.direct_face_damage or 0)
            + int(spell_res.battlecry_face_damage or 0)
        )
        if already >= hit:
            return
        opp0 = self._opponent_hero_hp_after_face_damage(defender_shield, 0)
        if enemy_minion_healths is not None:
            minion_hps = [int(h) for h in enemy_minion_healths if int(h or 0) > 0]
        else:
            minion_hps = [
                int(m.get("health", 0) or 0)
                for m in enemy_board
                if int(m.get("health", 0) or 0) > 0 and not unit_is_dormant(m)
            ]
        if not board_enables_lowest_hit_face_lethal(
            board_face=board_face,
            opponent_hp=opp0,
            enemy_minion_healths=minion_hps,
            hit_damage=hit,
        ):
            return
        # 先攻后法下该伤害应打脸；记入战吼分项
        spell_res.battlecry_face_damage = max(
            int(spell_res.battlecry_face_damage or 0), hit,
        )

    def _opponent_deck_count(self, player_id: Optional[int] = None) -> int:
        """对手牌库剩余张数。"""
        opp = player_id if player_id is not None else self.game_state.opponent_player_id
        if opp is None:
            return 0
        gs = self.game_state
        entities = list(gs.entities.values())
        return sum(
            1
            for e in entities
            if gs.is_entity_controlled_by(e, opp) and entity_zone(e) == "DECK"
        )

    def _opponent_fatigue_counter(self, player_id: Optional[int] = None) -> int:
        """对手 Player 实体 FATIGUE / FATIGUEREFERENCE（已结算的疲劳层数/上次伤害）。"""
        opp = player_id if player_id is not None else self.game_state.opponent_player_id
        if opp is None:
            return 0
        gs = self.game_state
        for eid, pid in gs.player_ids.items():
            if pid != opp:
                continue
            ent = gs.entities.get(eid)
            if not ent:
                continue
            fatigue = int(ent.tags.get("FATIGUE", 0) or 0)
            if fatigue > 0:
                return fatigue
            ref = int(ent.tags.get("FATIGUEREFERENCE", 0) or 0)
            if ref > 0:
                return ref
        opp_name = gs.player_names.get(opp, "")
        if opp_name:
            short = opp_name.split("#")[0]
            for ent in list(gs.entities.values()):
                nm = getattr(ent, "name", "") or ""
                if opp_name in nm or (short and short in nm):
                    fatigue = int(ent.tags.get("FATIGUE", 0) or 0)
                    if fatigue > 0:
                        return fatigue
                    ref = int(ent.tags.get("FATIGUEREFERENCE", 0) or 0)
                    if ref > 0:
                        return ref
        return 0

    def _opponent_upcoming_fatigue_damage(self) -> int:
        """
        对手牌库空时计入的下一次抽牌疲劳伤害（FATIGUE + 1；从未疲劳为 1）。

        - 我方回合：结束回合后对方抽牌会吃疲劳，可与本回合打脸拼斩（通灵最强音+疲劳等）。
        - 对方回合：下回合斩预览同样计入下次疲劳。
        """
        if not self.is_local_turn() and not self.is_opponent_turn():
            return 0
        if self._opponent_deck_count() > 0:
            return 0
        return self._opponent_fatigue_counter() + 1

    def _lethal_threshold_hp(self, *, subtract_overlay_lifesteal: bool = False) -> int:
        """
        斩杀判定用对手有效血量（不含疲劳）。
        疲劳在场攻求和里单独加成（见 overlay_fatigue_face / _reset_overlay_board_breakdown）。
        subtract_overlay_lifesteal：本 combo 内法术/清场触发的吸血已在同一模拟里结算，
        不应再抬高有效血线（否则月亮井等 AOE 会双重计入吸血）。
        """
        threshold = self.get_opponent_effective_hp()
        if subtract_overlay_lifesteal:
            threshold -= self._cap_opponent_heal(
                int(getattr(self, "_overlay_lifesteal_heal", 0) or 0)
            )
        return max(0, threshold)

    def _lethal_search_threshold_hp(self, *, subtract_overlay_lifesteal: bool = False) -> int:
        """
        连招搜索/MC 用阈值：此时场攻尚未加疲劳动，用「有效血−疲劳」与无疲劳场攻比较。
        """
        return max(
            0,
            self._lethal_threshold_hp(
                subtract_overlay_lifesteal=subtract_overlay_lifesteal,
            )
            - self._opponent_upcoming_fatigue_damage(),
        )

    def overlay_fatigue_face(self) -> int:
        """对手回合牌库空时计入总和的疲劳伤害（分项「疲」）。"""
        return getattr(self, "_overlay_fatigue_face", 0)

    def _apply_overlay_board_lethal(
        self, total_damage: int, sources: List[DamageSource]
    ) -> Tuple[bool, int]:
        """与 Overlay 场攻对齐的场面斩杀兜底（含回合结束随机伤害的 MC 概率斩杀）。"""
        if not getattr(self, "_overlay_face_computed", False) or getattr(
            self, "_overlay_incomplete", False
        ):
            if self._lethal_budget_expired():
                self._overlay_incomplete = True
            else:
                self.overlay_board_face_damage()
        face = getattr(self, "_overlay_total_face", 0)
        mc_max, lethal_prob, uses_random, _top = self.overlay_face_stats()
        display = mc_max if uses_random else face
        if display <= 0:
            return False, total_damage
        lethal_hp = self._overlay_line_threshold_hp(subtract_overlay_lifesteal=True)
        boosted_total = max(total_damage, display)
        if uses_random:
            # 与 overlay_red_prompt_ok 一致：不用乐观上限当面确定斩
            has_lethal = (
                mc_max >= lethal_hp
                and lethal_prob >= MIN_LETHAL_PROMPT_PROB
            )
        else:
            has_lethal = face >= lethal_hp
        # 对手仍有嘲讽且纯场面（无模拟清嘲）不足以斩杀 → 抑制误报。
        # 法术/英雄技能等可指定打脸的直伤可穿嘲讽，须一并计入。
        # 回合结束打脸（如侏儒嚼嚼怪打最低生命敌人）已由 end_turn 模拟确认能打到脸，
        # 但不并入 minion_board 分项，须用 total−已归因分量还原后计入穿透。
        if has_lethal and not uses_random:
            opp = self.game_state.opponent_player_id
            if opp is not None:
                taunts_now = living_taunt_minions(
                    self.game_state.get_board(opp), self.game_state,
                )
                if taunts_now:
                    pure, minion_bd, _, spell_bd, _ = self.overlay_board_breakdown()
                    board_from_spells = max(0, minion_bd) + max(
                        0, getattr(self, "_overlay_weapon_face", 0),
                    )
                    # 疲劳在对方抽牌时直伤英雄，可穿嘲讽
                    pierce_face = (
                        max(0, spell_bd)
                        + max(0, getattr(self, "_overlay_hero_power_face", 0))
                        + max(0, getattr(self, "_overlay_hero_buff_face", 0))
                        + max(0, getattr(self, "_overlay_battlecry_face", 0))
                        + max(0, getattr(self, "_overlay_fatigue_face", 0))
                    )
                    attributed = board_from_spells + pierce_face
                    pierce_face += max(0, int(face) - attributed)
                    if (
                        board_from_spells <= 0
                        and pure < lethal_hp
                        and pierce_face < lethal_hp
                    ):
                        has_lethal = False
        if has_lethal and not any(s.source_type == "board" for s in sources):
            label = "场面攻击(Overlay)"
            if uses_random and lethal_prob < 1.0:
                label += f" P≈{lethal_prob:.0%}"
            sources.append(DamageSource("board", display, label))
        if has_lethal and self.is_local_turn():
            from .overlay_combo_format import overlay_combo_mana_affordable

            spent = getattr(self, "_overlay_mana_spent", 0)
            local = self.game_state.local_player_id
            avail = self._available_mana(local) if local is not None else 0
            if spent > avail or not overlay_combo_mana_affordable(self):
                has_lethal = False
        if has_lethal:
            total_damage = boosted_total
        return has_lethal, total_damage

    def overlay_diff_damage(self, total_damage: int, has_lethal: bool) -> int:
        """Overlay「差N」用的伤害：未确认斩杀时不拿 MC 上限凑成差0。"""
        if has_lethal:
            return total_damage
        if getattr(self, "_overlay_face_computed", False):
            face = int(getattr(self, "_overlay_total_face", 0) or 0)
            if face > 0:
                return min(total_damage, face)
        return total_damage

    def _next_turn_mana(self, player_id: int) -> int:
        resources, _, temp = self._hero_mana_tags(player_id)
        if resources > 0:
            return min(10, resources + 1) + temp
        estimated = self._estimate_mana_from_turn(player_id)
        return min(10, estimated + 1) if estimated > 0 else estimated

    def _hero_mana_tags(self, player_id: int) -> Tuple[int, int, int]:
        hero = self.game_state.get_hero(player_id)
        if not hero:
            return 0, 0, 0
        return (
            hero.tags.get("RESOURCES", 0),
            hero.tags.get("RESOURCES_USED", 0),
            hero.tags.get("TEMP_RESOURCES", 0),
        )

    def _estimate_mana_from_turn(self, player_id: int) -> int:
        """RESOURCES 未解析时的回退：按回合数估算水晶上限。"""
        gs = self.game_state
        game = gs.entities.get(gs.game_entity_id) if gs.game_entity_id else None
        if not game:
            return 0
        turn = game.tags.get("TURN", 0)
        if turn <= 0:
            return 0
        first = gs.first_player_id
        if first is None:
            return min(10, (turn + 1) // 2)
        if player_id == first:
            return min(10, (turn + 1) // 2)
        return min(10, turn // 2)

    def _available_mana(self, player_id: int) -> int:
        resources, used, temp = self._hero_mana_tags(player_id)
        if resources > 0 or used > 0 or temp != 0:
            return max(0, resources - used + temp)
        if is_players_turn(self.game_state, player_id):
            return 0
        return self._estimate_mana_from_turn(player_id)

    def _estimate_line_mana_spent(
        self,
        player_id: int,
        available_mana: int,
        *,
        seq: Optional[List] = None,
        hero_power_name: Optional[str] = None,
        hand_charges: Optional[List] = None,
    ) -> int:
        """估算最优打法所需法力（直伤前缀+法术序列含饮品连喝+技能+冲锋）。"""
        from .spell_board import spell_sequence_mana_left

        mana_left = max(0, available_mana)
        spent = 0

        # 技能已作为一步并入序列时，序列计费会算它，不能再单独扣
        if hero_power_name and not self._seq_has_inline_hero_power(seq):
            row = usable_hero_power(
                self.game_state, player_id, mana_left,
                next_turn=self._hero_power_next_turn(),
            )
            if row is not None:
                _, _, cost = row
                if cost <= mana_left:
                    spent += cost
                    mana_left -= cost

        if seq:
            before = mana_left
            mana_left = spell_sequence_mana_left(seq, mana_left)
            if mana_left is not None:
                spent += before - mana_left

        for entity, cost, _ in sorted(hand_charges or [], key=lambda x: -x[2]):
            if cost <= mana_left:
                spent += cost
                mana_left -= cost

        return spent

    def _overlay_line_mana_ok(
        self,
        player_id: int,
        available_mana: int,
        *,
        seq: Optional[List] = None,
        use_hp: bool = False,
        hero_power_name: Optional[str] = None,
        hand_charges: Optional[List] = None,
    ) -> bool:
        """
        场攻/斩杀展示线路法力校验：法术序列须按全额费用计入，
        不可与英雄技能「先扣费后只算部分法术」的估算混用。
        """
        spell_mana = self._estimate_line_mana_spent(
            player_id, available_mana,
            seq=seq,
            hero_power_name=None,
            hand_charges=hand_charges,
        )
        if use_hp and hero_power_name and not self._seq_has_inline_hero_power(seq):
            row = usable_hero_power(
                self.game_state, player_id, available_mana,
                next_turn=self._hero_power_next_turn(),
            )
            hp_cost = row[2] if row else 0
            return spell_mana + hp_cost <= available_mana
        return spell_mana <= available_mana

    @staticmethod
    def _seq_has_inline_hero_power(seq: Optional[List]) -> bool:
        """序列里是否含并入的英雄技能步骤（火冲等，自带费用）。"""
        return any(
            getattr(card, "cardtype", None) == "HERO_POWER"
            for _defn, _cost, card in (seq or [])
        )

    def _turn_lethal_mana_ok(
        self,
        player_id: int,
        sources: List[DamageSource],
        *,
        quick_lethal: bool,
        overlay_lethal: bool,
    ) -> bool:
        """我方回合：斩杀线路所需法力不得超过当前剩余水晶。"""
        if not self.is_local_turn():
            return True
        avail = self._available_mana(player_id)
        if overlay_lethal:
            spent = getattr(self, "_overlay_mana_spent", 0)
            if spent > avail:
                return False
        if quick_lethal:
            quick_spent = sum(s.mana_cost for s in sources if s.mana_cost > 0)
            if quick_spent > avail:
                return False
        return True

    def _overlay_mana_for_spells(self, player_id: int) -> int:
        """Overlay 用法力：我方回合用剩余法力，对方回合用下回合法力（与场面潜力一致）。"""
        if self.is_local_turn():
            return self._available_mana(player_id)
        return self._next_turn_mana(player_id)

    def _hero_power_mana_budget(
        self, available_mana: int, mana_for_spells: int,
    ) -> int:
        """英雄技能可用法力：对方回合按整池下回合水晶，我方回合按扣直伤前缀后的剩余。"""
        if self.is_opponent_turn():
            return available_mana
        return mana_for_spells

    def _my_hero_hp_for_spells(self) -> int:
        _, _, total = self.get_my_health()
        return total

    def _minimum_affordable_board_spell_face(
        self, player_id: int, available_mana: int, defender_shield: bool,
    ) -> int:
        """手牌里在法力允许下，确定性法术直伤的最大值（单张或两张顺序，避免全排列）。"""
        hand_spells = hand_all_board_plays(self.game_state, player_id, available_mana)
        if not hand_spells:
            return 0
        mult = spell_effect_multiplier(self.game_state, player_id)
        hero_hp = self._my_hero_hp_for_spells()
        enemy = self._build_enemy_minion_states(player_id)
        fighters = self._build_fighters(
            self._board_view_for_fighters(player_id), player_id,
        )
        best = 0

        def eval_seq(seq) -> int:
            if seq and min(c for _, c, _ in seq) > available_mana:
                return 0
            if sequence_uses_random(seq):
                return 0
            res, hp_end, _ = apply_spell_sequence_with_meta(
                list(enemy), list(fighters), seq, spell_mult=mult,
                enemy_shield=defender_shield,
                gs=self.game_state, player_id=player_id,
                hero_hp=hero_hp, mana_budget=available_mana,
                next_turn_preview=self._hero_power_next_turn(),
            )
            dmg = res.direct_face_damage
            if self._hero_dead_after_spells(hp_end) and dmg < self.get_opponent_effective_hp():
                return 0
            return dmg

        for i, (card1, d1, c1) in enumerate(hand_spells):
            best = max(best, eval_seq([(d1, c1, card1)]))
            for j, (card2, d2, c2) in enumerate(hand_spells):
                if j == i:
                    continue
                best = max(best, eval_seq([(d1, c1, card1), (d2, c2, card2)]))
                best = max(best, eval_seq([(d2, c2, card2), (d1, c1, card1)]))
        return best

    def _board_view_for_fighters(self, player_id: int):
        """棘嗣幼龙等 HOLD 随从在场时用本回合攻击资格，避免 overlay 下回合潜力误判。"""
        if self._should_consider_hold_attack():
            return self.game_state.get_player_board(player_id, active_turn=True)
        return self.game_state.get_overlay_board(player_id)

    def overlay_board_face_damage(self) -> int:
        """
        Overlay 场攻 = 解场法术后随从/武器打脸 + 解场法术直伤（如月亮井对英雄）。
        无嘲讽且无解场法术时与 get_overlay_board().face_attack_damage_no_taunt 一致。
        """
        from .odyn_p0 import odyn_context

        # 奥丁：亡语等没有局面参数的结算点也能判断「护甲转攻击」
        with odyn_context(self.game_state, self.game_state.local_player_id):
            return self._overlay_board_face_damage_impl()

    def _overlay_board_face_damage_impl(self) -> int:
        local = self.game_state.local_player_id
        if local is None:
            self._reset_overlay_board_breakdown(0, 0, 0, 0)
            return 0

        if self._restore_overlay_prompt_snapshot_if_needed():
            return getattr(self, "_overlay_total_face", 0)

        # 斩杀血线与场攻用同一时刻的局面：开算时记下对手血+甲，变红判断用它，
        # 不在算完后再去读实时血量（解析线程可能已结算了下一张牌，同一张地狱烈焰会被
        # 「模拟里算一次 + 实时血量里扣一次」，2026-12-29 实战 8 打 7 误报）
        try:
            self._overlay_frozen_opp_total = int(self.get_opponent_health()[2])
        except Exception:
            self._overlay_frozen_opp_total = None

        own_budget = self._lethal_budget_depth == 0
        t0 = time.perf_counter() if own_budget else None
        if own_budget:
            self._begin_lethal_budget()
        elif self._lethal_budget_expired():
            # 斩杀搜索耗尽共享预算时，场攻单独续期，避免嵌套调用直接缓存 0
            self._lethal_timed_out = False
            self._lethal_deadline = time.perf_counter() + OVERLAY_FACE_TIMEOUT_SEC
        try:
            if self._lethal_budget_expired():
                self._overlay_incomplete = True
                self._overlay_spell_note = "计算超时"
                return 0

            board_view = self._board_view_for_fighters(local)
            opp = self.game_state.opponent_player_id
            opp_hero = self.game_state.get_hero(opp) if opp is not None else None
            opp_shield = hero_has_divine_shield(opp_hero)
            opp_taunts: list = []
            if opp is not None:
                opp_board = self.game_state.get_board(opp)
                opp_taunts = living_taunt_minions(opp_board, self.game_state)

            mana = self._overlay_mana_for_spells(local)
            self._overlay_mana_budget = mana
            self._overlay_mana_spent = 0
            hand_spells = hand_all_board_plays(self.game_state, local, mana)
            pure_immediate = self._compute_immediate_board_face(
                board_view, local, opp_taunts, opp_shield,
            )
            pure_et = self._board_end_turn_face(local, opp_shield)
            if self._lethal_budget_expired():
                self._reset_overlay_board_breakdown(
                    pure_immediate, pure_immediate, 0,
                    pure_immediate + pure_et,
                )
                self._overlay_spell_note = "计算超时"
                return pure_immediate + pure_et

            min_spell_face = self._minimum_affordable_board_spell_face(
                local, mana, opp_shield,
            )

            hand_charges = collect_hand_charge_minions(self.game_state, local)
            if (
                not opp_taunts
                and not hand_spells
                and min_spell_face <= 0
                and not hand_charges
                and not has_usable_hero_power(
                    self.game_state, local, mana,
                    next_turn=self._hero_power_next_turn(),
                )
            ):
                enemy_states = self._build_enemy_minion_states(local)
                our_board = self.game_state.get_board(local)
                if end_turn_uses_random(our_board):
                    eff = self._lethal_search_threshold_hp()
                    mc_max, prob, top_outcomes, board_part = (
                        self._monte_carlo_pure_board_end_turn(
                            pure_immediate, enemy_states, opp_shield, eff,
                        )
                    )
                    self._reset_overlay_board_breakdown(
                        pure_immediate, board_part, 0, mc_max,
                        mc_max=mc_max, lethal_prob=prob,
                        uses_random=True, top_outcomes=top_outcomes,
                    )
                    self._overlay_best_seq = []
                    self._overlay_best_hp_name = None
                    return mc_max
                pure_fighters = self._build_fighters(board_view, local)
                pure_minion, pure_weapon, _, pure_hp = self._split_fighter_face(
                    pure_fighters, opp_shield,
                )
                pure_stolen = self._stolen_minion_face(pure_fighters, opp_shield)
                pure_total, pure_minion_et, pure_weapon_et, _, pure_hp_et, _ = (
                    self._apply_end_turn_face(
                        enemy_states, opp_shield, pure_immediate,
                        pure_minion, pure_weapon, pure_stolen, pure_hp,
                        fighters=pure_fighters,
                    )
                )
                self._reset_overlay_board_breakdown(
                    pure_immediate, pure_minion_et, pure_stolen, pure_total,
                    weapon_board=pure_weapon_et,
                    hero_power_face=pure_hp_et,
                )
                self._overlay_best_seq = []
                self._overlay_best_hp_name = None
                return pure_total

            face, spell_note = self._best_face_with_board_spells(
                board_view, local, opp_taunts, opp_shield, hand_spells, mana,
                pure_immediate=pure_immediate,
                pure_et=pure_et,
                effective_hp=self._lethal_search_threshold_hp(),
                hand_charges=hand_charges,
            )
            if self._lethal_budget_expired():
                self._overlay_spell_note = "计算超时"
            elif (
                min_spell_face > face
                and not getattr(self, "_overlay_uses_random", False)
            ):
                face = min_spell_face
                self._reset_overlay_board_breakdown(pure_immediate, 0, min_spell_face, face)
                if not spell_note and min_spell_face > 0:
                    spell_note = "法术:月亮井"
            self._overlay_spell_note = spell_note if not self._lethal_timed_out else "计算超时"
            return face
        finally:
            if own_budget:
                if t0 is not None:
                    self._overlay_calc_ms = (time.perf_counter() - t0) * 1000.0
                self._end_lethal_budget()
            if not self.overlay_spell_resolving():
                self._save_overlay_prompt_snapshot_if_lethal()

    def overlay_face_stats(self) -> Tuple[int, float, bool, List[Tuple[int, float]]]:
        """Overlay 场攻：(MC最高打脸, 斩杀概率, 是否含随机法术, 按伤害降序的前两种结果及概率)。"""
        max_face = getattr(self, "_overlay_mc_max", getattr(self, "_overlay_total_face", 0))
        prob = getattr(self, "_overlay_lethal_prob", 0.0)
        uses_random = getattr(self, "_overlay_uses_random", False)
        top_outcomes = getattr(self, "_overlay_top_outcomes", [])
        return max_face, prob, uses_random, top_outcomes

    def overlay_board_breakdown(self) -> Tuple[int, int, int, int, int]:
        """
        (纯场面打脸, 解场后随从打脸, 解场后武器打脸, 法术直伤打脸, 英雄技能打脸)。
        战吼打脸见 overlay_battlecry_face()；法术英雄攻见 overlay_hero_buff_face()。
        展示场攻 = 随从 + 英 + 武器 + 法术 + 战吼 + 技能。
        """
        pure = getattr(self, "_overlay_pure_board_face", 0)
        minion = getattr(self, "_overlay_board_face", 0)
        weapon = getattr(self, "_overlay_weapon_face", 0)
        spell = getattr(self, "_overlay_spell_face", 0)
        hero_power = getattr(self, "_overlay_hero_power_face", 0)
        return pure, minion, weapon, spell, hero_power

    def overlay_battlecry_face(self) -> int:
        """战吼随从等造成的打脸分量（不计入法术分项）。"""
        return getattr(self, "_overlay_battlecry_face", 0)

    def overlay_hero_buff_face(self) -> int:
        """法术/战吼等赋予的当回合英雄攻击力打脸分量。"""
        return getattr(self, "_overlay_hero_buff_face", 0)

    def overlay_calc_elapsed_ms(self) -> Optional[float]:
        """最近一次顶层场攻(Overlay)计算耗时（毫秒）。"""
        ms = getattr(self, "_overlay_calc_ms", None)
        return ms if ms is not None else None

    @staticmethod
    def format_overlay_calc_ms(ms: Optional[float]) -> str:
        if ms is None:
            return ""
        if ms >= 1000:
            return f"{ms / 1000:.2f}s"
        if ms >= 100:
            return f"{ms:.0f}ms"
        if ms >= 10:
            return f"{ms:.0f}ms"
        return f"{ms:.1f}ms"

    _OVERLAY_PROMPT_SNAPSHOT_KEYS = (
        "_overlay_frozen_opp_total",
        "_overlay_best_seq",
        "_overlay_best_hp_name",
        "_overlay_best_order",
        "_overlay_face_computed",
        "_overlay_incomplete",
        "_overlay_pure_board_face",
        "_overlay_board_face",
        "_overlay_weapon_face",
        "_overlay_spell_face",
        "_overlay_battlecry_face",
        "_overlay_hero_power_face",
        "_overlay_hero_buff_face",
        "_overlay_fatigue_face",
        "_overlay_lifesteal_heal",
        "_overlay_deathrattle_armor",
        "_overlay_total_face",
        "_overlay_mc_max",
        "_overlay_lethal_prob",
        "_overlay_uses_random",
        "_overlay_top_outcomes",
        "_overlay_spell_note",
        "_overlay_mana_budget",
        "_overlay_mana_spent",
        "_overlay_free_interleave_labels",
    )

    def overlay_spell_resolving(self) -> bool:
        """我方法术仍在 PLAY 区结算（手牌已扣、效果未入账）。"""
        local = self.game_state.local_player_id
        if local is None or not self.is_local_turn():
            return False
        from .spell_board import BOARD_CLEAR_SPELLS

        for entity in list(self.game_state.entities.values()):
            if entity.zone != "PLAY":
                continue
            if not self.game_state.is_entity_controlled_by(entity, local):
                continue
            cid = entity.card_id or ""
            if entity.cardtype == "SPELL" or cid in BOARD_CLEAR_SPELLS:
                return True
        return False

    def _save_overlay_prompt_snapshot_if_lethal(self) -> None:
        """本地回合斩杀可成立时缓存 Overlay，供法术结算动画期间恢复。"""
        if not self.is_local_turn():
            return
        if not getattr(self, "_overlay_face_computed", False):
            return
        if getattr(self, "_overlay_incomplete", False):
            return
        face = getattr(self, "_overlay_total_face", 0)
        eff = self._lethal_threshold_hp(subtract_overlay_lifesteal=True)
        if face < eff:
            return
        snap: dict = {}
        for key in self._OVERLAY_PROMPT_SNAPSHOT_KEYS:
            value = getattr(self, key, None)
            if key == "_overlay_best_seq":
                value = list(value) if value else []
            elif key == "_overlay_top_outcomes":
                value = list(value) if value else []
            snap[key] = value
        self._overlay_prompt_snapshot = snap

    def _restore_overlay_prompt_snapshot_if_needed(self) -> bool:
        """法术结算中且重算场攻为 0/骤降时，恢复打出前的斩杀 Overlay。"""
        if not self.overlay_spell_resolving():
            return False
        snap = getattr(self, "_overlay_prompt_snapshot", None)
        if not snap:
            return False
        for key, value in snap.items():
            if key == "_overlay_best_seq":
                value = list(value) if value else []
            elif key == "_overlay_top_outcomes":
                value = list(value) if value else []
            setattr(self, key, value)
        return True

    def clear_overlay_cache(self) -> None:
        """对局结束/空闲时清空斩杀步骤与场攻缓存，避免浮层残留上一场数据。"""
        self._overlay_prompt_snapshot = None
        self._overlay_frozen_opp_total = None
        self._overlay_best_seq = []
        self._overlay_best_hp_name = None
        self._overlay_best_order = "spell_first"
        self._overlay_free_interleave_labels = []
        self._overlay_face_computed = False
        self._overlay_incomplete = False
        self._overlay_pure_board_face = 0
        self._overlay_board_face = 0
        self._overlay_weapon_face = 0
        self._overlay_spell_face = 0
        self._overlay_battlecry_face = 0
        self._overlay_hero_power_face = 0
        self._overlay_hero_buff_face = 0
        self._overlay_fatigue_face = 0
        self._overlay_lifesteal_heal = 0
        self._overlay_deathrattle_armor = 0
        self._overlay_total_face = 0
        self._overlay_mc_max = 0
        self._overlay_lethal_prob = 0.0
        self._overlay_uses_random = False
        self._overlay_top_outcomes = []
        self._overlay_spell_note = ""
        self._overlay_mana_budget = 0
        self._overlay_mana_spent = 0
        self._overlay_calc_ms = None

    def cached_overlay_face(self) -> int:
        """返回本轮已算好的场攻（含回合结束），用于斩杀判定。"""
        if (
            getattr(self, "_overlay_face_computed", False)
            and not getattr(self, "_overlay_incomplete", False)
        ):
            return getattr(self, "_overlay_total_face", 0)
        return self.overlay_board_face_damage()

    def overlay_hand_charge_face(self) -> int:
        """手牌冲锋打出后的打脸分量（单独分项；不进场攻主数字、不算「含BUFF」）。"""
        if not getattr(self, "_overlay_face_computed", False):
            return 0
        local = self.game_state.local_player_id
        if local is None:
            return 0
        if not collect_hand_charge_minions(self.game_state, local):
            return 0
        # 残差公式不可用：冲锋伤害已并入 _overlay_board_face。
        # 按最优连招剩余法力内可打出的冲锋攻击力直接合计（含双面间谍复制）。
        from .overlay_combo_format import playable_hand_charges_for_overlay

        total = 0
        for entity, _cost, atk in playable_hand_charges_for_overlay(self):
            from .board_damage import attacks_per_turn, is_silenced

            copies = 2 if double_agent_summons_copy(self.game_state, local, entity) else 1
            swings = max(1, attacks_per_turn(entity, is_silenced(entity)))
            total += max(0, int(atk)) * swings * copies
        # 不超过场面随从分项（冲锋清嘲耗尽时不上溢）
        return min(total, max(0, int(getattr(self, "_overlay_board_face", 0) or 0)))

    def overlay_display_face(self) -> int:
        """Overlay 场攻主数字：法术后场面+法术/技能/战吼，不含手牌冲锋与休眠回合结束。"""
        if not getattr(self, "_overlay_face_computed", False):
            return self.cached_overlay_face()
        hand_charge = self.overlay_hand_charge_face()
        minion_board = max(
            0,
            getattr(self, "_overlay_board_face", 0) - hand_charge,
        )
        return (
            minion_board
            + getattr(self, "_overlay_weapon_face", 0)
            + getattr(self, "_overlay_spell_face", 0)
            + getattr(self, "_overlay_hero_power_face", 0)
            + getattr(self, "_overlay_hero_buff_face", 0)
            + getattr(self, "_overlay_battlecry_face", 0)
            + getattr(self, "_overlay_fatigue_face", 0)
        )

    def overlay_dormant_end_turn_face(self) -> int:
        """休眠随从等回合结束打脸（计入斩杀总数，分项单独显示「回」）。"""
        return self.overlay_end_turn_face_for_display(dormant_only=True)

    def overlay_end_turn_face_for_display(self, *, dormant_only: bool = False) -> int:
        """场上已注册回合结束源的打脸（非残差估算）。"""
        if not getattr(self, "_overlay_face_computed", False):
            return 0
        local = self.game_state.local_player_id
        if local is None:
            return 0
        opp = self.game_state.opponent_player_id
        opp_hero = self.game_state.get_hero(opp) if opp is not None else None
        from .board_damage import hero_has_divine_shield

        shield = hero_has_divine_shield(opp_hero)
        enemy_board = self._build_enemy_minion_states(local)
        if dormant_only:
            return self._board_dormant_end_turn_face(
                local, shield, enemy_board=enemy_board,
            )
        return self._board_end_turn_face(
            local, shield, enemy_board=enemy_board,
        )

    def _reset_overlay_board_breakdown(
        self,
        pure: int,
        minion_board: int,
        spell_direct: int,
        total: int,
        *,
        weapon_board: int = 0,
        hero_power_face: int = 0,
        hero_buff_face: int = 0,
        battlecry_face: int = 0,
        mc_max: Optional[int] = None,
        lethal_prob: Optional[float] = None,
        uses_random: bool = False,
        top_outcomes: Optional[List[Tuple[int, float]]] = None,
    ) -> None:
        fatigue = self._opponent_upcoming_fatigue_damage()
        self._overlay_fatigue_face = fatigue
        if fatigue > 0:
            total = int(total) + fatigue
            if mc_max is not None:
                mc_max = int(mc_max) + fatigue
            if top_outcomes:
                top_outcomes = [
                    (int(dmg) + fatigue, prob) for dmg, prob in top_outcomes
                ]
        self._overlay_pure_board_face = pure
        self._overlay_board_face = minion_board
        self._overlay_weapon_face = weapon_board
        self._overlay_spell_face = spell_direct
        self._overlay_battlecry_face = battlecry_face
        self._overlay_hero_power_face = hero_power_face
        self._overlay_hero_buff_face = hero_buff_face
        self._overlay_total_face = total
        self._overlay_mc_max = mc_max if mc_max is not None else total
        if lethal_prob is not None:
            self._overlay_lethal_prob = lethal_prob
        else:
            # 最优线的吸血回血 / 亡语加甲要算进血线。_lethal_threshold_hp 在 _overlay_face_computed
            # 置位前不含它们：清掉 3 攻吸血嘲讽后对手回到 8 血，5 点场攻曾被判为斩杀。
            eff = max(self._lethal_threshold_hp(), self._overlay_line_threshold_hp())
            self._overlay_lethal_prob = 1.0 if total >= eff else 0.0
        self._overlay_uses_random = uses_random
        self._overlay_top_outcomes = top_outcomes or []
        self._overlay_face_computed = True
        self._overlay_incomplete = False

    @staticmethod
    def _mana_after_spell_sequence(seq: List, available_mana: Optional[int]) -> Optional[int]:
        from .spell_board import spell_sequence_mana_left

        return spell_sequence_mana_left(seq, available_mana)

    @staticmethod
    def _hand_charge_fighter(entity, atk: int, *, entity_id: Optional[int] = None) -> dict:
        from .board_damage import attacks_per_turn, is_silenced

        hp = entity.current_health if entity.current_health > 0 else entity.health
        swings = max(1, attacks_per_turn(entity, is_silenced(entity)))
        return {
            "kind": "minion",
            "entity_id": entity.entity_id if entity_id is None else entity_id,
            "card_id": entity.card_id or "",
            "atk": atk,
            "health": max(hp, 1),
            "shield": entity.tags.get("DIVINE_SHIELD", 0) == 1,
            "poisonous": entity.tags.get("POISONOUS", 0) == 1,
            "hero_immune_on_attack": entity.tags.get("IMMUNE_WHILE_ATTACKING", 0) == 1,
            "attacks_left": swings,
            "can_face": True,
            "charge": True,
            "windfury": swings >= 2,
            "from_hand": True,
        }

    def _append_hand_charge_fighters(
        self,
        fighters: List[dict],
        entity,
        atk: int,
        player_id: Optional[int],
    ) -> None:
        from .spell_board import apply_leokk_aura_on_minion_added

        from .spell_board import friendly_board_has_room

        if not friendly_board_has_room(fighters):
            return  # 场面已满（含地标占格）：打不出手牌冲锋随从
        unit = self._hand_charge_fighter(entity, atk)
        fighters.append(unit)
        apply_leokk_aura_on_minion_added(fighters, unit)
        if (
            player_id is not None
            and double_agent_summons_copy(self.game_state, player_id, entity)
        ):
            if not friendly_board_has_room(fighters):
                return
            copy_unit = self._hand_charge_fighter(
                entity, atk, entity_id=-entity.entity_id,
            )
            fighters.append(copy_unit)
            apply_leokk_aura_on_minion_added(fighters, copy_unit)

    def _add_playable_hand_charges(
        self,
        fighters: List[dict],
        hand_charges: List,
        mana_left: Optional[int],
        *,
        player_id: Optional[int] = None,
    ) -> List[Tuple]:
        """在剩余法力内把手牌冲锋加入攻击者列表。返回实际打出的 (entity, cost, atk)。"""
        if not hand_charges:
            return []
        pid = player_id if player_id is not None else self.game_state.local_player_id
        played: List[Tuple] = []
        budget = mana_left
        for entity, cost, atk in sorted(hand_charges, key=lambda x: -x[2]):
            if budget is not None and cost > budget:
                continue
            self._append_hand_charge_fighters(fighters, entity, atk, pid)
            played.append((entity, cost, atk))
            if budget is not None:
                budget -= cost
        return played

    def _prepare_line_with_hero_power(
        self,
        fighters: List[dict],
        player_id: int,
        mana: Optional[int],
        *,
        use_hp: bool,
        defender_shield: bool = False,
        enemy: Optional[List[dict]] = None,
        hp_mode: str = "face",
    ) -> Tuple[List[dict], Optional[int], Optional[str], SpellApplyResult, List[dict]]:
        """可选：先使用英雄技能，返回 (fighters, 剩余法力, 技能名, 技能结果, 技能后敌方场面)。"""
        base_enemy = _clone_combat_states(enemy or [])
        self._line_hp_corpses_left = None
        if not use_hp:
            return (
                _clone_combat_states(fighters), mana, None,
                SpellApplyResult(), base_enemy,
            )
        fs = _clone_combat_states(fighters)
        next_turn = self._hero_power_next_turn()
        if hp_mode == "setup":
            from .damaged_spell_power import apply_mage_fireblast_setup
            row = usable_hero_power(
                self.game_state, player_id, mana or 0, next_turn=next_turn,
            )
            if row is None:
                return (
                    _clone_combat_states(fighters), mana, None,
                    SpellApplyResult(), base_enemy,
                )
            _hp, defn, cost = row
            if not apply_mage_fireblast_setup(fs):
                return (
                    _clone_combat_states(fighters), mana, None,
                    SpellApplyResult(), base_enemy,
                )
            mana_left = None if mana is None else mana - cost
            return fs, mana_left, defn.name, SpellApplyResult(), base_enemy
        applied, mana_left, names, hp_res, corpses_left = apply_all_usable_hero_powers(
            self.game_state, player_id, fs, mana, enemy_shield=defender_shield,
            next_turn=next_turn, taunts=base_enemy,
        )
        if not applied:
            return fs, mana, None, SpellApplyResult(), _clone_combat_states(enemy or [])
        self._line_hp_corpses_left = corpses_left
        return fs, mana_left, "+".join(names), hp_res, base_enemy

    def _reapply_hero_powers_after_refresh(
        self,
        fighters: List[dict],
        mana_left: Optional[int],
        *,
        defender_shield: bool = False,
        enemy: Optional[List[dict]] = None,
        refresh_count: int = 0,
    ) -> Tuple[Optional[int], int]:
        """饮血术等刷新后，再点一轮可用英雄技能。返回 (剩余法力, 本轮直伤)。"""
        if refresh_count <= 0:
            return mana_left, 0
        local = self.game_state.local_player_id
        if local is None:
            return mana_left, 0
        corpses = getattr(self, "_line_hp_corpses_left", None)
        direct = 0
        for _ in range(max(1, refresh_count)):
            applied, mana_left, _names, hp_res, corpses = apply_all_usable_hero_powers(
                self.game_state, local, fighters, mana_left,
                enemy_shield=defender_shield,
                next_turn=self._hero_power_next_turn(),
                taunts=enemy,
                corpses_budget=corpses,
            )
            if not applied:
                break
            direct += int(hp_res.direct_face_damage or 0)
            self._line_hp_corpses_left = corpses
        return mana_left, direct

    @staticmethod
    def _stolen_minion_face(fighters: List[dict], defender_shield: bool = False) -> int:
        """疯狂药水等偷来的随从打脸：计入法术分项，不算场面随从。

        与场面随从共用武器攻击后 buff（求真之锤等），避免只对偷来的随从单独枚举漏增益。
        """
        _m, _w, _h, _hp, stolen_hits = LethalChecker._face_hit_buckets(fighters)
        return apply_divine_shield_to_hits(stolen_hits, defender_shield)

    @staticmethod
    def _category_face_hits(fighters: List[dict]) -> List[int]:
        """单类攻击者的打脸命中列表（不含圣盾）。"""
        hits = list(LethalChecker._fighters_face_hits(fighters))
        for f in fighters:
            if f.get("kind") != "weapon" or f.get("health", 0) <= 0:
                continue
            if not f.get("can_face", True):
                continue
            n = min(f.get("attacks_left", 0), f.get("durability", 0))
            aoe = int(f.get("hero_aoe_on_attack", 0) or 0)
            if aoe > 0:
                hits.extend([aoe] * n)
            low = int(f.get("lowest_enemy_after_attack", 0) or 0)
            if low > 0 and n > 0:
                # 雷霆之锤：对方无随从或英雄生命最低时，攻击后 3 点必打脸
                from .odyn_p0 import _ctx
                from .weapon_p0 import lowest_after_attack_hits_face

                ctx = _ctx()
                if ctx and lowest_after_attack_hits_face(*ctx):
                    hits.extend([low] * n)
        return hits

    @staticmethod
    def _face_hit_buckets(
        fighters: List[dict],
    ) -> Tuple[List[int], List[int], List[int], List[int], List[int]]:
        """按来源拆打脸命中：(场面随从, 武器, 法术英雄攻, 英雄技能, 偷来的随从)。

        武器挥击后的友方增益（求真之锤等）先作用于随从拷贝，再算随从打脸；
        不可对随从/武器分项各自独立枚举（否则会漏掉攻击后 buff）。
        """
        from .combat_sim import _friendly_taunt_blocks_face, _normalize_fighters
        from .rush_combat import (
            buff_battlefiends_after_hero_attack,
            simulate_minion_face_hits,
        )
        from .weapon_p0 import apply_after_attack_friendly_buffs, apply_summon_on_attack

        empty: Tuple[List[int], List[int], List[int], List[int], List[int]] = (
            [], [], [], [], [],
        )
        normed = _normalize_fighters(fighters)
        if _friendly_taunt_blocks_face(normed):
            return empty

        minion_fs: List[dict] = []
        minion_meta: List[str] = []
        for f in normed:
            if f.get("kind") != "minion":
                continue
            if f.get("health", 0) <= 0 or f.get("attacks_left", 0) <= 0:
                continue
            if not f.get("can_face", True):
                continue
            minion_fs.append(dict(f))
            if f.get("from_hero_power"):
                minion_meta.append("hp")
            elif f.get("stolen_turn"):
                minion_meta.append("stolen")
            else:
                minion_meta.append("board")

        weapon_hits: List[int] = []
        hero_buff_hits: List[int] = []
        hp_hits: List[int] = []
        for f in normed:
            if f.get("kind") == "minion":
                continue
            if not f.get("can_face", True):
                continue
            attacks_left = f.get("attacks_left", 0)
            if f.get("health", 0) <= 0 or attacks_left <= 0:
                continue
            if f.get("kind") == "weapon":
                n = min(attacks_left, f.get("durability", 0))
            else:
                n = attacks_left
            dur_left = int(f.get("durability", 0) or 0) if f.get("kind") == "weapon" else 0
            for _ in range(n):
                if f.get("from_hero_power"):
                    hp_hits.append(f["atk"])
                elif f.get("kind") == "weapon":
                    weapon_hits.append(f["atk"])
                    apply_after_attack_friendly_buffs(f, minion_fs)
                    # 尸骨火炮等：攻击后召唤冲锋随从，须并入后续打脸
                    n_before = len(minion_fs)
                    apply_summon_on_attack(f, minion_fs)
                    for _new in range(n_before, len(minion_fs)):
                        minion_meta.append("board")
                    # 邪犬 buff 在 minion 拷贝上；「英雄已攻击」标记须写回 fighters，供刃缚等战吼
                    buff_battlefiends_after_hero_attack(minion_fs, mark_on=fighters)
                    # 仅用局部耐久推演破斧亡语，勿写回 fighters：
                    # 否则后续审判官跟刀按已扣耐久会算成 0 次英雄挥击
                    dur_left = max(0, dur_left - 1)
                    if dur_left <= 0:
                        from .weapon_p0 import apply_weapon_break_deathrattle
                        apply_weapon_break_deathrattle(f, minion_fs)
                        break
                    continue
                else:
                    hero_buff_hits.append(f["atk"])
                # 英雄/技能挥击：战斗邪犬 +1（再算随从打脸）；武器分支已 continue
                buff_battlefiends_after_hero_attack(minion_fs, mark_on=fighters)

        board_fs = [m for m, meta in zip(minion_fs, minion_meta) if meta == "board"]
        hp_minion_fs = [m for m, meta in zip(minion_fs, minion_meta) if meta == "hp"]
        stolen_fs = [m for m, meta in zip(minion_fs, minion_meta) if meta == "stolen"]
        minion_hits = list(simulate_minion_face_hits(board_fs))
        hp_hits.extend(simulate_minion_face_hits(hp_minion_fs))
        stolen_hits = list(simulate_minion_face_hits(stolen_fs))
        return minion_hits, weapon_hits, hero_buff_hits, hp_hits, stolen_hits

    @staticmethod
    def _weapon_aoe_face_hits(fighters: List[dict]) -> List[int]:
        hits: List[int] = []
        for f in fighters:
            if f.get("kind") != "weapon" or f.get("health", 0) <= 0:
                continue
            if not f.get("can_face", True):
                continue
            n = min(f.get("attacks_left", 0), f.get("durability", 0))
            aoe = int(f.get("hero_aoe_on_attack", 0) or 0)
            if aoe > 0:
                hits.extend([aoe] * n)
            low = int(f.get("lowest_enemy_after_attack", 0) or 0)
            if low > 0 and n > 0:
                # 雷霆之锤：对方无随从或英雄生命最低时，攻击后 3 点必打脸
                from .odyn_p0 import _ctx
                from .weapon_p0 import lowest_after_attack_hits_face

                ctx = _ctx()
                if ctx and lowest_after_attack_hits_face(*ctx):
                    hits.extend([low] * n)
        return hits

    @staticmethod
    def _split_fighter_face(fighters: List[dict], defender_shield: bool = False) -> Tuple[int, int, int, int]:
        """将剩余可打脸伤害拆为 (随从, 武器, 法术英雄攻, 英雄技能)。

        对手英雄圣盾只破一次：必须合并所有命中后再扣最小一击，
        不可对随从/武器分项各自扣圣盾（否则会重复浪费破盾）。
        """
        from .rush_combat import inquisitor_face_mirror_hits

        # 跟刀次数须在 face_hit_buckets 之前按当前耐久计算（buckets 内会局部推演破斧）
        mirror_hits = inquisitor_face_mirror_hits(fighters, [])
        minion_hits, weapon_hits, hero_buff_hits, hp_hits, _stolen = (
            LethalChecker._face_hit_buckets(fighters)
        )
        weapon_hits = list(weapon_hits) + LethalChecker._weapon_aoe_face_hits(fighters)
        # 跟刀按全场英雄挥击次数计，并入随从分项
        minion_hits = list(minion_hits) + list(mirror_hits)

        buckets = [minion_hits, weapon_hits, hero_buff_hits, hp_hits]
        if not defender_shield:
            return (
                sum(minion_hits),
                sum(weapon_hits),
                sum(hero_buff_hits),
                sum(hp_hits),
            )

        all_hits: List[int] = []
        owners: List[int] = []
        for i, hits in enumerate(buckets):
            for h in hits:
                all_hits.append(h)
                owners.append(i)
        if not all_hits:
            return (0, 0, 0, 0)

        soak = min(all_hits)
        soak_at = all_hits.index(soak)
        soaked_bucket = owners[soak_at]
        out = [sum(b) for b in buckets]
        out[soaked_bucket] = max(0, out[soaked_bucket] - soak)
        return (out[0], out[1], out[2], out[3])

    @staticmethod
    def _spell_face_including_stolen(
        fs: List[dict],
        spell_face: int,
        defender_shield: bool,
    ) -> int:
        return spell_face + LethalChecker._stolen_minion_face(fs, defender_shield)

    @staticmethod
    def _face_parts_from_fighters(
        fs: List[dict],
        spell_face: int,
        hp_direct: int,
        defender_shield: bool,
    ) -> Tuple[int, int, int, int, int, int]:
        minion_f, weapon_f, hero_buff_f, hp_f = LethalChecker._split_fighter_face(
            fs, defender_shield,
        )
        spell_face = LethalChecker._spell_face_including_stolen(
            fs, spell_face, defender_shield,
        )
        hp_total = hp_direct + hp_f
        total = minion_f + weapon_f + hero_buff_f + spell_face + hp_total
        return total, minion_f, weapon_f, spell_face, hp_total, hero_buff_f

    def _should_consider_hold_attack(self, fighters: Optional[List[dict]] = None) -> bool:
        """棘嗣幼龙等 HOLD 随从在场/手牌可打出/本回合 sim 打出时，评估攻击子集。"""
        local = self.game_state.local_player_id
        if local is None:
            return False
        if has_hold_attack_end_turn_on_board(self.game_state.get_board(local)):
            return True
        if fighters and has_hold_attack_end_turn_in_fighters(fighters):
            return True
        mana = self._overlay_mana_for_spells(local)
        from .end_turn_hand_board import hand_hold_attack_minions
        if hand_hold_attack_minions(self.game_state, local, mana or 0):
            return True
        return False

    def _attack_subset_eids_list(self, fighters: List[dict]) -> List[Set[int]]:
        """可攻击随从的全部攻击子集（含空集=全不攻、全集=全攻）。"""
        eids: List[int] = []
        for f in fighters:
            if f.get("attacks_left", 0) <= 0 or f.get("health", 0) <= 0:
                continue
            eid = f.get("entity_id")
            if eid is not None:
                eids.append(eid)
        if not eids:
            return [set()]
        return [
            {eids[i] for i in range(len(eids)) if mask & (1 << i)}
            for mask in range(1 << len(eids))
        ]

    def _run_masked_attack_phase(
        self,
        fighters: List[dict],
        enemy: List[dict],
        allowed_eids: Set[int],
        defender_shield: bool,
        *,
        rng: Optional[random.Random] = None,
    ) -> Tuple[List[dict], List[dict], int]:
        """仅 allowed_eids 中的随从参与当回合攻击，返回 (敌方场面, 己方 fighters, 打脸)。"""
        fs = _clone_combat_states(fighters)
        enemy_board = _clone_combat_states(enemy)
        fs, _ = self._mask_fighter_attacks(fs, allowed_eids)
        taunts = self._living_taunt_states(enemy_board)
        if taunts:
            self._exhaust_attacks_on_taunts(
                fs, taunts, enemy_board=enemy_board, rng=rng,
            )
        face = 0
        if not self._living_taunt_states(enemy_board):
            face = self._fighters_face_damage(fs, defender_shield)
        return enemy_board, fs, face

    def _finish_hold_after_attacks(
        self,
        enemy: List[dict],
        fs: List[dict],
        spell_face: int,
        hp_direct: int,
        defender_shield: bool,
        *,
        rng: Optional[random.Random] = None,
        fighters_for_et: Optional[List[dict]] = None,
    ) -> Tuple[int, int, int, int, int, int]:
        """攻击阶段已结束（可部分随从未攻），结算剩余打脸 + 回合结束。"""
        if self._living_taunt_states(enemy):
            minion_board = 0
            weapon_board = 0
            hero_buff_board = 0
            hp_board = hp_direct
        else:
            minion_board, weapon_board, hero_buff_board, remain_hp = (
                self._split_fighter_face(fs, defender_shield)
            )
            hp_board = hp_direct + remain_hp
            spell_face = self._spell_face_including_stolen(fs, spell_face, defender_shield)
        total_before_et = (
            minion_board + weapon_board + hero_buff_board + spell_face + hp_board
        )
        return self._apply_end_turn_face(
            enemy, defender_shield, total_before_et,
            minion_board, weapon_board, spell_face, hp_board,
            hero_buff_board=hero_buff_board,
            rng=rng, fighters=fighters_for_et or fs,
        )

    def _peak_line_face_after_state(
        self,
        enemy: List[dict],
        fs: List[dict],
        spell_face: int,
        hp_direct: int,
        defender_shield: bool,
        *,
        rng: Optional[random.Random] = None,
    ) -> int:
        """当前场面下最优攻击/打脸 + 回合结束的上界总伤（供突袭换随从择优）。"""
        if self._should_consider_hold_attack(fs):
            return self._decide_then_roll(
                lambda subset, r: self._finish_hold_attack_subset_line_inner(
                    enemy, fs, subset, spell_face, hp_direct, defender_shield, rng=r,
                ),
                self._attack_subset_eids_list(fs),
                rng,
            )[0]
        living_taunts = self._living_taunt_states(enemy)
        if living_taunts:
            clear_face, _, can_clear = self._simulate_taunt_clear_from_state(
                fs, living_taunts, defender_shield, enemy_board=enemy,
            )
            if not can_clear:
                total = spell_face + hp_direct
            else:
                # clear_face 已含清嘲后剩余打脸；fs 攻击已耗尽，勿再 split
                spell_face = self._spell_face_including_stolen(
                    fs, spell_face, defender_shield,
                )
                total = clear_face + spell_face + hp_direct
        else:
            total, _, _, _, _, _ = self._face_parts_from_fighters(
                fs, spell_face, hp_direct, defender_shield,
            )
        return self._apply_end_turn_face(
            enemy, defender_shield, total, 0, 0, spell_face, hp_direct,
            rng=rng, fighters=fs,
        )[0]

    def _exhaust_rush_on_enemies(
        self,
        fs: List[dict],
        enemy: List[dict],
        defender_shield: bool,
        *,
        spell_face: int = 0,
        hp_direct: int = 0,
        rng: Optional[random.Random] = None,
    ) -> Tuple[List[dict], List[dict]]:
        """法术/战吼后：突袭随从先换敌方随从，再进入常规攻击阶段。"""
        from .combat_sim import exhaust_rush_on_enemy_minions

        # 选突袭目标是「掷骰前」的决定：打分用确定性结算（rng=None），
        # 既不偷看随机结果，也免得每次 MC 试验重复跑带随机的打分
        del rng
        return exhaust_rush_on_enemy_minions(
            fs, enemy, defender_shield,
            score_after=lambda f, e: self._peak_line_face_after_state(
                e, f, spell_face, hp_direct, defender_shield, rng=None,
            ),
        )

    def _finish_hold_attack_subset_line(
        self,
        enemy: List[dict],
        fs: List[dict],
        allowed_eids: Set[int],
        spell_face: int,
        hp_direct: int,
        defender_shield: bool,
        *,
        rng: Optional[random.Random] = None,
    ) -> Tuple[int, int, int, int, int, int]:
        """先法后攻：法术已打完，突袭换随从，再按子集攻击，最后回合结束。"""
        fs, enemy = self._exhaust_rush_on_enemies(
            fs, enemy, defender_shield,
            spell_face=spell_face, hp_direct=hp_direct, rng=rng,
        )
        return self._finish_hold_attack_subset_line_inner(
            enemy, fs, allowed_eids, spell_face, hp_direct, defender_shield, rng=rng,
        )

    def _finish_hold_attack_subset_line_inner(
        self,
        enemy: List[dict],
        fs: List[dict],
        allowed_eids: Set[int],
        spell_face: int,
        hp_direct: int,
        defender_shield: bool,
        *,
        rng: Optional[random.Random] = None,
    ) -> Tuple[int, int, int, int, int, int]:
        """先法后攻：法术已打完，再按子集攻击，最后回合结束。"""
        enemy_work, fs_work, _ = self._run_masked_attack_phase(
            fs, enemy, allowed_eids, defender_shield, rng=rng,
        )
        return self._finish_hold_after_attacks(
            enemy_work, fs_work, spell_face, hp_direct, defender_shield,
            rng=rng, fighters_for_et=fs,
        )

    def _apply_end_turn_face(
        self,
        enemy: List[dict],
        defender_shield: bool,
        total: int,
        minion_board: int,
        weapon_board: int,
        spell_face: int,
        hp_board: int,
        *,
        hero_buff_board: int = 0,
        rng: Optional[random.Random] = None,
        fighters: Optional[List[dict]] = None,
    ) -> Tuple[int, int, int, int, int, int]:
        """在当回合攻击/法术结算后追加回合结束打脸。"""
        local = self.game_state.local_player_id
        if local is None:
            return (
                total, minion_board, weapon_board, spell_face, hp_board, hero_buff_board,
            )
        our_board = self.game_state.get_board(local)
        # 随机回合结束：rng=None 时仍用乐观溢出打分（如棘嗣幼龙 atk−最低血随从），
        # 否则 CAP_801 等只抬高溢出攻的法术在搜索里会被当成 0 伤丢掉。
        # 最终斩杀提示仍走 MC 概率门闩（MIN_LETHAL_PROMPT_PROB）。
        extra = sim_end_turn_entities_from_fighters(fighters)
        eff_hp = self._lethal_search_threshold_hp()
        hero_hp_after = max(0, eff_hp - max(0, int(total)))
        et_face, _ = end_turn_face_damage(
            our_board, enemy, defender_shield,
            game_state=self.game_state, player_id=local, rng=rng,
            extra_board_entities=extra or None,
            opponent_hero_hp=hero_hp_after,
        )
        if et_face <= 0:
            return (
                total, minion_board, weapon_board, spell_face, hp_board, hero_buff_board,
            )
        # 回合结束打脸计入 total（斩杀），但不并入 minion_board（场攻分项只含可攻击随从）
        return (
            total + et_face,
            minion_board,
            weapon_board,
            spell_face,
            hp_board,
            hero_buff_board,
        )

    @staticmethod
    def _unpack_face_outcome(
        outcome: Tuple[int, ...],
    ) -> Tuple[int, int, int, int, int, int, int, int, int]:
        if len(outcome) >= 9:
            return (
                outcome[0], outcome[1], outcome[2], outcome[3],
                outcome[4], outcome[5], outcome[6], outcome[7], outcome[8],
            )
        if len(outcome) >= 8:
            return (
                outcome[0], outcome[1], outcome[2], outcome[3],
                outcome[4], outcome[5], outcome[6], outcome[7], 0,
            )
        if len(outcome) >= 7:
            return (
                outcome[0], outcome[1], outcome[2], outcome[3],
                outcome[4], outcome[5], outcome[6], 0, 0,
            )
        if len(outcome) >= 6:
            return (
                outcome[0], outcome[1], outcome[2], outcome[3],
                outcome[4], outcome[5], 0, 0, 0,
            )
        return outcome[0], outcome[1], outcome[2], outcome[3], outcome[4], outcome[5], 0, 0, 0

    def _attach_lifesteal(
        self,
        outcome: Tuple[int, ...],
        lifesteal_heal: int,
        *,
        enemy_board: Optional[List[dict]] = None,
        deathrattle_armor: Optional[int] = None,
        battlecry_face: Optional[int] = None,
    ) -> Tuple[int, int, int, int, int, int, int, int, int]:
        (
            total, minion_board, weapon_board, spell_face, hp_board,
            hero_buff_board, _, _, bc_unpacked,
        ) = self._unpack_face_outcome(outcome)
        bc = bc_unpacked if battlecry_face is None else battlecry_face
        if deathrattle_armor is None:
            deathrattle_armor = 0
            if enemy_board:
                # 亡语护甲 + 亡语英雄回血：都抬高有效血，且不走「吸血双重扣除」
                deathrattle_armor = sim_armor_gain(enemy_board) + sim_hero_heal(enemy_board)
        return (
            total, minion_board, weapon_board, spell_face, hp_board,
            hero_buff_board, lifesteal_heal, deathrattle_armor, bc,
        )

    @staticmethod
    def _hero_dead_after_spells(hero_hp_after: Optional[int]) -> bool:
        return hero_hp_after is not None and hero_hp_after <= 0

    def _face_outcome_hero_dead_after_spells(
        self,
        enemy: List[dict],
        spell_res: SpellApplyResult,
        defender_shield: bool,
        hp_direct: int = 0,
        *,
        board_face: int = 0,
        lifesteal_heal: int = 0,
        rng: Optional[random.Random] = None,
    ) -> Tuple[int, int, int, int, int, int, int, int, int]:
        """法术自伤致死后不再随从攻击；同回合先攻打脸仍计入。"""
        spell_face = spell_res.direct_face_damage
        battlecry_face = spell_res.battlecry_face_damage
        total = board_face + spell_face + battlecry_face + hp_direct
        return self._attach_lifesteal(
            self._apply_end_turn_face(
                enemy, defender_shield, total,
                board_face, 0, spell_face, hp_direct,
                rng=rng,
            ),
            lifesteal_heal,
            enemy_board=enemy,
            battlecry_face=battlecry_face,
        )

    def _spell_first_face_from_state(
        self,
        enemy: List[dict],
        fs: List[dict],
        spell_res: SpellApplyResult,
        mana_left: Optional[int],
        charges: List,
        defender_shield: bool,
        hp_direct: int = 0,
        *,
        rng: Optional[random.Random] = None,
        hero_hp_after_spells: Optional[int] = None,
    ) -> Tuple[int, int, int, int, int, int, int, int, int]:
        """法术已全部打完后的随从/武器打脸 + 法术直伤 + 技能直伤 + 清嘲吸血/亡语加甲。"""
        if self._hero_dead_after_spells(hero_hp_after_spells):
            return self._face_outcome_hero_dead_after_spells(
                enemy, spell_res, defender_shield, hp_direct,
                lifesteal_heal=int(spell_res.opponent_lifesteal_heal or 0),
                rng=rng,
            )
        self._add_playable_hand_charges(fs, charges, mana_left)
        spell_face, hp_direct = self._split_inline_hero_power_face(spell_res, hp_direct)
        battlecry_face = spell_res.battlecry_face_damage
        spell_component = spell_face + battlecry_face
        spell_ls = int(spell_res.opponent_lifesteal_heal or 0)
        if self._should_consider_hold_attack(fs):
            return self._decide_then_roll(
                lambda subset, r: self._attach_lifesteal(
                    self._finish_hold_attack_subset_line(
                        enemy, fs, subset, spell_component, hp_direct, defender_shield, rng=r,
                    ),
                    spell_ls, enemy_board=enemy, battlecry_face=battlecry_face,
                ),
                self._attack_subset_eids_list(fs),
                rng,
            )

        fs, enemy = self._exhaust_rush_on_enemies(
            fs, enemy, defender_shield,
            spell_face=spell_component, hp_direct=hp_direct, rng=rng,
        )
        from .combat_sim import rush_enable_face_if_no_enemy_minions

        rush_enable_face_if_no_enemy_minions(fs, enemy)
        living_taunts = self._living_taunt_states(enemy)
        if living_taunts:
            clear_face, clear_ls, can_clear = self._simulate_taunt_clear_from_state(
                fs, living_taunts, defender_shield,
                extra_lifesteal_heal=spell_ls,
                enemy_board=enemy,
            )
            line_ls = clear_ls
            if not can_clear:
                line_ls = max(spell_ls, clear_ls)
                if spell_component <= 0 and hp_direct <= 0:
                    return self._attach_lifesteal(
                        self._apply_end_turn_face(
                            enemy, defender_shield, 0, 0, 0, 0, 0, rng=rng, fighters=fs,
                        ),
                        line_ls,
                        enemy_board=enemy,
                        battlecry_face=battlecry_face,
                    )
                return self._attach_lifesteal(
                    self._apply_end_turn_face(
                        enemy, defender_shield,
                        spell_component + hp_direct, 0, 0, spell_face, hp_direct,
                        rng=rng, fighters=fs,
                    ),
                    line_ls,
                    enemy_board=enemy,
                    battlecry_face=battlecry_face,
                )
            # clear_face 已是清嘲后最优剩余打脸；攻击已耗尽，勿再 split 重算。
            # 按清嘲搜索记下的来源拆分（旧实现整笔记入随从：武器/偷来的随从打脸显示错位）
            parts = getattr(self, "_last_taunt_clear_parts", None)
            if parts is not None and sum(parts) == clear_face:
                minion_board, weapon_board, hero_buff_board, hp_part, stolen_part = parts
                spell_face = spell_face + stolen_part
                hp_board = hp_direct + hp_part
            else:
                spell_face = self._spell_face_including_stolen(fs, spell_face, defender_shield)
                minion_board = clear_face
                weapon_board = 0
                hero_buff_board = 0
                hp_board = hp_direct
            total = (
                minion_board + weapon_board + hero_buff_board
                + spell_face + battlecry_face + hp_board
            )
            return self._attach_lifesteal(
                self._apply_end_turn_face(
                    enemy, defender_shield, total,
                    minion_board, weapon_board, spell_face, hp_board,
                    hero_buff_board=hero_buff_board,
                    rng=rng, fighters=fs,
                ),
                line_ls,
                enemy_board=enemy,
                battlecry_face=battlecry_face,
            )
        total, minion_board, weapon_board, spell_face, hp_board, hero_buff_board = (
            self._face_parts_from_fighters(
                fs, spell_component, hp_direct, defender_shield,
            )
        )
        spell_face -= battlecry_face
        return self._attach_lifesteal(
            self._apply_end_turn_face(
                enemy, defender_shield, total,
                minion_board, weapon_board, spell_face, hp_board,
                hero_buff_board=hero_buff_board,
                rng=rng, fighters=fs,
            ),
            spell_ls,
            enemy_board=enemy,
            battlecry_face=battlecry_face,
        )

    def _seq_card_ids(self, seq: List) -> set:
        from .interleave_board import step_card_id

        return {step_card_id(defn, card) for defn, _, card in seq}

    def _sacrifice_charger_for_boneblade(
        self,
        enemy: List[dict],
        fighters: List[dict],
        seq: List,
    ) -> bool:
        """
        骨刃乱舞未亮边时：用 1 攻冲锋随从撞死在敌方随从上（友方死亡亮边 +3），
        再靠序列里的点杀清掉残血，使 6 点都打脸。
        只牺牲 1 攻，且点杀足够收掉残血，避免白丢打脸。
        """
        from .spell_board import friendly_minion_died_this_turn

        if friendly_minion_died_this_turn(
            self.game_state, self.game_state.local_player_id,
        ):
            return False
        ids = self._seq_card_ids(seq)
        if "JAIL_445" not in ids and "CORE_JAIL_445" not in ids:
            return False
        removal = 5 if ("TIME_216" in ids or "CORE_TIME_216" in ids) else 0
        best: Optional[Tuple[dict, dict]] = None
        for fighter in fighters:
            if fighter.get("kind") != "minion":
                continue
            if int(fighter.get("health", 0) or 0) <= 0:
                continue
            if int(fighter.get("attacks_left", 0) or 0) <= 0:
                continue
            if int(fighter.get("atk", 0) or 0) != 1:
                continue
            if fighter.get("shield"):
                continue
            for target in enemy:
                if int(target.get("health", 0) or 0) <= 0 or target.get("shield"):
                    continue
                if target.get("kind") == "hero":
                    continue
                hp = int(fighter.get("health", 0) or 0)
                if int(target.get("atk", 0) or 0) < hp and not target.get("poisonous"):
                    continue
                remain = int(target.get("health", 0) or 0) - 1
                if remain > removal:
                    continue
                best = (fighter, target)
                break
            if best is not None:
                break
        if best is None:
            return False
        fighter, target = best
        self._apply_single_attack(
            fighter, target, enemy_board=enemy, fighters=fighters,
        )
        return int(fighter.get("health", 0) or 0) <= 0

    def _simulate_line_outcome(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        order: str,
        *,
        spell_mult: int,
        defender_shield: bool,
        rng: Optional[random.Random] = None,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        hp_direct: int = 0,
        extra_spell_face: int = 0,
        _return_all: bool = False,
    ) -> Tuple[int, int, int, int, int, int, int, int, int]:
        """返回 (总打脸, 随从打脸, 武器打脸, 法术直伤, 英雄技能, 法术英雄攻, 清嘲吸血, 亡语加甲, 战吼打脸)。"""
        sim_args = (base_enemy_minions, fighters, seq, order)
        sim_kwargs = dict(
            spell_mult=spell_mult, defender_shield=defender_shield,
            available_mana=available_mana, hand_charges=hand_charges,
            hp_direct=hp_direct, extra_spell_face=extra_spell_face,
        )
        enemy = _clone_combat_states(base_enemy_minions)
        fs = _clone_combat_states(fighters)
        hero_hp = self._my_hero_hp_for_spells()
        charges = hand_charges or []

        def _add_extra(res: SpellApplyResult) -> SpellApplyResult:
            if extra_spell_face:
                res.direct_face_damage += extra_spell_face
            return res

        def _shield_after_spells(res: SpellApplyResult, shield: bool) -> bool:
            if shield and res.broke_enemy_hero_shield:
                return False
            return shield

        def _shield_after_board_face(
            *,
            had_open_face: bool,
            board_face: int,
            shield: bool,
        ) -> bool:
            """攻击阶段打过脸（含圣盾吸收）后，后续法术按无盾。"""
            if not shield:
                return False
            if board_face > 0 or had_open_face:
                return False
            return True

        if order == "spell_first":
            self._rush_clear_before_random(enemy, fs, seq, rng=rng)
            sacrificed = self._sacrifice_charger_for_boneblade(enemy, fs, seq)
            spell_res, hp_end, mana_end = apply_spell_sequence_with_meta(
                enemy, fs, seq, spell_mult=spell_mult,
                enemy_shield=defender_shield, rng=rng,
                gs=self.game_state, player_id=self.game_state.local_player_id,
                hero_hp=hero_hp, mana_budget=available_mana,
                next_turn_preview=self._hero_power_next_turn(),
                assume_friendly_minion_died=sacrificed,
            )
            mana_end, refresh_direct = self._reapply_hero_powers_after_refresh(
                fs, mana_end, defender_shield=defender_shield, enemy=enemy,
                refresh_count=int(getattr(spell_res, "refresh_hero_powers", 0) or 0),
            )
            if refresh_direct:
                hp_direct += refresh_direct
            after_shield = _shield_after_spells(spell_res, defender_shield)
            spell_res = _add_extra(spell_res)
            # 红牌解嘲后：场攻能否把英雄压到唯一最低血 → 球霸等记入打脸
            remain_m, remain_w, remain_hb, remain_hp = self._split_fighter_face(
                fs, after_shield,
            )
            plan_hps = self._enemy_minion_hps_before_lowest_hits(
                seq, base_enemy_minions,
                spell_mult=spell_mult,
                defender_shield=defender_shield,
                available_mana=available_mana,
            )
            self._ensure_lowest_hit_face_by_board_plan(
                seq, spell_res,
                board_face=remain_m + remain_w + remain_hb + remain_hp,
                enemy_board=enemy,
                defender_shield=defender_shield,
                spell_mult=spell_mult,
                enemy_minion_healths=plan_hps,
            )
            return self._spell_first_face_from_state(
                enemy, fs, spell_res, mana_end, charges, after_shield, hp_direct,
                rng=rng, hero_hp_after_spells=hp_end,
            )
        else:
            outcomes: List[Tuple[int, int, int, int, int, int, int, int]] = []
            if self._should_consider_hold_attack(fs):
                for subset in self._attack_subset_eids_list(fighters):
                    enemy_hold = _clone_combat_states(base_enemy_minions)
                    fs_hold = _clone_combat_states(fighters)
                    open_face = (
                        defender_shield
                        and not self._living_taunt_states(enemy_hold)
                        and bool(self._fighters_face_hits(
                            self._mask_fighter_attacks(
                                _clone_combat_states(fighters), subset,
                            )[0]
                        ))
                    )
                    enemy_hold, fs_hold, face_hold = self._run_masked_attack_phase(
                        fs_hold, enemy_hold, subset, defender_shield, rng=rng,
                    )
                    hold_shield = _shield_after_board_face(
                        had_open_face=open_face,
                        board_face=face_hold,
                        shield=defender_shield,
                    )
                    opp_hp_hold = self._opponent_hero_hp_after_face_damage(
                        hold_shield, face_hold,
                    )
                    spell_res_hold, hp_end_hold, _ = apply_spell_sequence_with_meta(
                        enemy_hold, fs_hold, seq, spell_mult=spell_mult,
                        enemy_shield=hold_shield, rng=rng,
                        gs=self.game_state, player_id=self.game_state.local_player_id,
                        hero_hp=hero_hp, mana_budget=available_mana,
                        opponent_hero_hp=opp_hp_hold,
                        next_turn_preview=self._hero_power_next_turn(),
                    )
                    mana_end, refresh_direct = self._reapply_hero_powers_after_refresh(
                        fs_hold, available_mana, defender_shield=hold_shield,
                        enemy=enemy_hold,
                        refresh_count=int(getattr(spell_res_hold, "refresh_hero_powers", 0) or 0),
                    )
                    hold_hp_direct = hp_direct + refresh_direct
                    hold_shield = _shield_after_spells(spell_res_hold, hold_shield)
                    spell_res_hold.direct_face_damage += extra_spell_face
                    if mana_end is None:
                        mana_end = self._mana_after_spell_sequence(seq, available_mana)
                    if self._hero_dead_after_spells(hp_end_hold):
                        outcomes.append(self._face_outcome_hero_dead_after_spells(
                            enemy_hold, spell_res_hold, hold_shield, hold_hp_direct,
                            lifesteal_heal=int(spell_res_hold.opponent_lifesteal_heal or 0),
                            rng=rng,
                        ))
                        continue
                    self._add_playable_hand_charges(fs_hold, charges, mana_end)
                    bc_hold = int(spell_res_hold.battlecry_face_damage or 0)
                    spell_comp_hold = (
                        int(spell_res_hold.direct_face_damage or 0) + bc_hold
                    )
                    outcomes.append(self._attach_lifesteal(
                        self._finish_hold_after_attacks(
                            enemy_hold, fs_hold, spell_comp_hold, hold_hp_direct,
                            hold_shield, rng=rng, fighters_for_et=fs_hold,
                        ),
                        int(spell_res_hold.opponent_lifesteal_heal or 0),
                        enemy_board=enemy_hold,
                        battlecry_face=bc_hold,
                    ))

            taunts = self._living_taunt_states(enemy)
            open_face = (
                defender_shield
                and not taunts
                and bool(self._fighters_face_hits(fs))
            )
            board_face, attack_heal, fs, taunts_after = self._run_attack_phase(
                fs, taunts, defender_shield, enemy_board=enemy, rng=rng,
            )
            self._sync_taunt_states_after_attack(enemy, taunts_after)
            atk_shield = _shield_after_board_face(
                had_open_face=open_face,
                board_face=board_face,
                shield=defender_shield,
            )
            # 清嘲后打脸也会破盾：攻击后已无嘲讽且 board_face>0，或开打前无嘲讽
            if defender_shield and board_face > 0:
                atk_shield = False
            if defender_shield and open_face:
                atk_shield = False
            opp_hp_for_spell = self._opponent_hero_hp_after_face_damage(
                defender_shield, board_face,
            )
            spell_res, hp_end, mana_after_spells = apply_spell_sequence_with_meta(
                enemy, fs, seq, spell_mult=spell_mult,
                enemy_shield=atk_shield, rng=rng,
                gs=self.game_state, player_id=self.game_state.local_player_id,
                hero_hp=hero_hp, mana_budget=available_mana,
                opponent_hero_hp=opp_hp_for_spell,
                next_turn_preview=self._hero_power_next_turn(),
            )
            mana_after_refresh, refresh_direct = self._reapply_hero_powers_after_refresh(
                fs, mana_after_spells, defender_shield=atk_shield, enemy=enemy,
                refresh_count=int(getattr(spell_res, "refresh_hero_powers", 0) or 0),
            )
            if refresh_direct:
                hp_direct += refresh_direct
            atk_shield = _shield_after_spells(spell_res, atk_shield)
            spell_res.direct_face_damage += extra_spell_face
            # 球霸等：红牌解嘲后用「剩余打脸」判断能否把英雄压到唯一最低血
            remain_m, remain_w, remain_hb, remain_hp = self._split_fighter_face(
                fs, atk_shield,
            )
            plan_face = max(
                board_face,
                remain_m + remain_w + remain_hb + remain_hp,
            )
            plan_hps = self._enemy_minion_hps_before_lowest_hits(
                seq, base_enemy_minions,
                spell_mult=spell_mult,
                defender_shield=defender_shield,
                available_mana=available_mana,
            )
            self._ensure_lowest_hit_face_by_board_plan(
                seq, spell_res,
                board_face=plan_face,
                enemy_board=enemy,
                defender_shield=defender_shield,
                spell_mult=spell_mult,
                enemy_minion_healths=plan_hps,
            )
            if self._hero_dead_after_spells(hp_end):
                return self._face_outcome_hero_dead_after_spells(
                    enemy, spell_res, atk_shield, hp_direct,
                    board_face=board_face,
                    lifesteal_heal=attack_heal + int(spell_res.opponent_lifesteal_heal or 0),
                    rng=rng,
                )
            mana_left = self._mana_after_spell_sequence(seq, available_mana)
            self._add_playable_hand_charges(fs, charges, mana_left)
            taunts2 = self._living_taunt_states(enemy)
            # 战吼打脸在 merge 时进 battlecry_face_damage，先攻后法须与 spell_first 一样并入总伤
            spell_face, hp_direct = self._split_inline_hero_power_face(spell_res, hp_direct)
            battlecry_face = int(spell_res.battlecry_face_damage or 0)
            spell_component = spell_face + battlecry_face
            spell_ls = int(spell_res.opponent_lifesteal_heal or 0)
            if taunts2:
                clear_face, clear_ls, can_clear = self._simulate_taunt_clear_from_state(
                    fs, taunts2, atk_shield,
                    extra_lifesteal_heal=spell_ls,
                    enemy_board=enemy, rng=rng,
                )
                line_ls = attack_heal + clear_ls
                spell_face = self._spell_face_including_stolen(
                    fs, spell_face, atk_shield,
                )
                spell_component = spell_face + battlecry_face
                clear_board_total = 0
                if can_clear:
                    clear_board_total = (
                        clear_face + spell_component + hp_direct
                    )
                elif spell_component > 0 or hp_direct > 0:
                    clear_board_total = spell_component + hp_direct
                board_path_total = board_face + spell_component + hp_direct
                if board_face > 0 and board_path_total >= clear_board_total:
                    outcomes.append(self._attach_lifesteal(
                        self._apply_end_turn_face(
                            enemy, atk_shield, board_path_total,
                            board_face, 0, spell_face, hp_direct,
                            rng=rng, fighters=fs,
                        ),
                        attack_heal + spell_ls,
                        enemy_board=enemy,
                        battlecry_face=battlecry_face,
                    ))
                elif not can_clear:
                    line_ls = attack_heal + max(spell_ls, clear_ls)
                    if spell_component <= 0 and hp_direct <= 0:
                        outcomes.append(self._attach_lifesteal(
                            self._apply_end_turn_face(
                                enemy, atk_shield, 0, 0, 0, 0, 0, rng=rng, fighters=fs,
                            ),
                            line_ls,
                            enemy_board=enemy,
                            battlecry_face=battlecry_face,
                        ))
                    else:
                        outcomes.append(self._attach_lifesteal(
                            self._apply_end_turn_face(
                                enemy, atk_shield,
                                spell_component + hp_direct, 0, 0, spell_face, hp_direct,
                                rng=rng, fighters=fs,
                            ),
                            line_ls,
                            enemy_board=enemy,
                            battlecry_face=battlecry_face,
                        ))
                else:
                    minion_board = clear_face
                    weapon_board = 0
                    hero_buff_board = 0
                    hp_board = hp_direct
                    spell_face = self._spell_face_including_stolen(
                        fs, spell_face, atk_shield,
                    )
                    total = (
                        minion_board + weapon_board + hero_buff_board
                        + spell_face + battlecry_face + hp_board
                    )
                    outcomes.append(self._attach_lifesteal(
                        self._apply_end_turn_face(
                            enemy, atk_shield, total,
                            minion_board, weapon_board, spell_face, hp_board,
                            hero_buff_board=hero_buff_board,
                            rng=rng, fighters=fs,
                        ),
                        line_ls,
                        enemy_board=enemy,
                        battlecry_face=battlecry_face,
                    ))
            else:
                minion_board, weapon_board, hero_buff_board, remain_hp = (
                    self._split_fighter_face(fs, atk_shield)
                )
                spell_face = self._spell_face_including_stolen(
                    fs, spell_face, atk_shield,
                )
                if minion_board + weapon_board + hero_buff_board + remain_hp > 0:
                    hp_board = hp_direct + remain_hp
                else:
                    minion_board, weapon_board, hero_buff_board, hp_board = (
                        board_face, 0, 0, hp_direct,
                    )
                total = (
                    minion_board + weapon_board + hero_buff_board
                    + spell_face + battlecry_face + hp_board
                )
                outcomes.append(self._attach_lifesteal(
                    self._apply_end_turn_face(
                        enemy, atk_shield, total,
                        minion_board, weapon_board, spell_face, hp_board,
                        hero_buff_board=hero_buff_board,
                        rng=rng, fighters=fs,
                    ),
                    attack_heal + spell_ls,
                    enemy_board=enemy,
                    battlecry_face=battlecry_face,
                ))
            if _return_all:
                return outcomes
            if rng is None:
                return max(outcomes, key=lambda x: x[0])
            # 随机试验：先按确定性结算选定打法，再取该打法的随机结果。
            # 旧实现每种打法各掷一次随机再取最大，等于「看到骰子再决定」，
            # 棘嗣幼龙溢出等斩杀概率被高估（2/3 算成 0.89）。
            pick = self._deterministic_branch_pick(sim_args, sim_kwargs)
            if pick is not None and 0 <= pick < len(outcomes):
                return outcomes[pick]
            return max(outcomes, key=lambda x: x[0])

    def _deterministic_branch_pick(self, sim_args: tuple, sim_kwargs: dict) -> Optional[int]:
        """不掷骰时 _simulate_line_outcome 各打法中总伤最高者的下标（同一次 MC 内缓存）。"""
        cache = getattr(self, "_branch_pick_cache", None)
        if cache is None:
            cache = self._branch_pick_cache = {}
        plan = current_spell_target_plan()
        key = (
            tuple(id(a) for a in sim_args[:3]), sim_args[3],
            tuple(sorted((k, repr(v)) for k, v in sim_kwargs.items() if k != "hand_charges")),
            id(sim_kwargs.get("hand_charges")),
            plan.key() if plan is not None else (),
        )
        if key in cache:
            return cache[key]
        det = self._simulate_line_outcome(*sim_args, rng=None, _return_all=True, **sim_kwargs)
        pick = None
        if isinstance(det, list) and det:
            pick = max(range(len(det)), key=lambda i: det[i][0])
        cache[key] = pick
        return pick

    @staticmethod
    def _decide_then_roll(make_outcome, branches: List, rng: Optional[random.Random]):
        """多种打法取最优：不掷骰时直接取最大；随机试验时先按确定性结果选打法再掷骰。"""
        if rng is None or len(branches) <= 1:
            outs = [make_outcome(b, rng) for b in branches]
            return max(outs, key=lambda x: x[0])
        det = [make_outcome(b, None) for b in branches]
        pick = max(range(len(det)), key=lambda i: det[i][0])
        return make_outcome(branches[pick], rng)

    def _simulate_line_face_total(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        order: str,
        *,
        spell_mult: int,
        defender_shield: bool,
        rng: Optional[random.Random] = None,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        extra_spell_face: int = 0,
        hp_direct: int = 0,
    ) -> Tuple[int, int, int]:
        outcome = self._simulate_line_outcome(
            base_enemy_minions, fighters, seq, order,
            spell_mult=spell_mult, defender_shield=defender_shield, rng=rng,
            available_mana=available_mana, hand_charges=hand_charges,
            extra_spell_face=extra_spell_face, hp_direct=hp_direct,
        )
        total, _, _, _, _, _, ls, armor, _ = self._unpack_face_outcome(outcome)
        return total, ls, armor

    @staticmethod
    def _top_two_damage_outcomes(counts: dict, trials: int) -> List[Tuple[int, float]]:
        if not counts or trials <= 0:
            return []
        ranked = sorted(counts.keys(), reverse=True)
        return [(dmg, counts[dmg] / trials) for dmg in ranked[:2]]

    @staticmethod
    def _mc_seq_entity_key(seq: List) -> tuple:
        return tuple(
            (getattr(card, "entity_id", None), getattr(defn, "name", None), cost)
            for defn, cost, card in seq
        )

    @staticmethod
    def _mc_fighters_key(fighters: List[dict]) -> tuple:
        return tuple(
            (
                f.get("entity_id"),
                f.get("kind"),
                int(f.get("atk", 0) or 0),
                int(f.get("attacks_left", 0) or 0),
                int(f.get("health", 0) or 0),
                bool(f.get("can_face", True)),
                bool(f.get("rush", False)),
            )
            for f in fighters
        )

    def _mc_cache_key(
        self,
        seq: List,
        order: str,
        *,
        spell_mult: int,
        defender_shield: bool,
        available_mana: Optional[int],
        hp_direct: int,
        extra_spell_face: int,
        fighters: List[dict],
        trials: int,
    ) -> tuple:
        return (
            order,
            self._mc_seq_entity_key(seq),
            spell_mult,
            bool(defender_shield),
            available_mana,
            int(hp_direct or 0),
            int(extra_spell_face or 0),
            self._mc_fighters_key(fighters),
            int(trials),
            # 指定目标方案不同，随机结果分布也不同
            (current_spell_target_plan() or SpellTargetPlan()).key(),
        )

    def _run_mc_line_stats(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        order: str,
        *,
        spell_mult: int,
        defender_shield: bool,
        trials: int = OVERLAY_MC_TRIALS,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        hp_direct: int = 0,
        extra_spell_face: int = 0,
        ignore_budget: bool = False,
        use_cache: bool = True,
    ) -> McLineStats:
        """单次 MC：同时累计 mean / max / lethal / top / best_outcome；可缓存。"""
        key = self._mc_cache_key(
            seq, order,
            spell_mult=spell_mult, defender_shield=defender_shield,
            available_mana=available_mana, hp_direct=hp_direct,
            extra_spell_face=extra_spell_face, fighters=fighters, trials=trials,
        )
        if use_cache and key in self._mc_cache:
            return self._mc_cache[key]

        self._mc_run_count += 1
        _, _, static_hp = self.get_opponent_health()
        counts: dict = {}
        lethal_hits = 0
        face_sum = 0.0
        best_outcome: Tuple[int, ...] = (0, 0, 0, 0, 0, 0, 0, 0, 0)
        actual = 0

        det_seq, rand_seq = split_deterministic_random_sequence(seq)
        hero_hp = self._my_hero_hp_for_spells()
        local_id = self.game_state.local_player_id
        use_det_rand_mc = (
            order == "spell_first"
            and bool(rand_seq)
            and sequence_random_spells_all_last(seq)
            and not end_turn_uses_random_fighters(fighters)
            and (
                local_id is None
                or not end_turn_uses_random(self.game_state.get_board(local_id))
            )
        )

        for i in range(trials):
            if not ignore_budget and self._lethal_budget_expired():
                break
            if use_det_rand_mc:
                enemy = _clone_combat_states(base_enemy_minions)
                fs = _clone_combat_states(fighters)
                self._rush_clear_before_random(enemy, fs, seq)
                sacrificed = self._sacrifice_charger_for_boneblade(enemy, fs, seq)
                spell_parts: List[SpellApplyResult] = []
                mana_end = available_mana
                hero_end = hero_hp
                if det_seq:
                    det_res, hero_end, mana_end = apply_spell_sequence_with_meta(
                        enemy, fs, det_seq, spell_mult=spell_mult,
                        enemy_shield=defender_shield, rng=None,
                        gs=self.game_state, player_id=local_id,
                        hero_hp=hero_end, mana_budget=mana_end,
                        next_turn_preview=self._hero_power_next_turn(),
                        assume_friendly_minion_died=sacrificed,
                    )
                    spell_parts.append(det_res)
                    # 确定性步骤召出的突袭随从（意志熔炉巨人等）也可先清场
                    self._rush_clear_before_random(enemy, fs, rand_seq)
                rand_res, hero_end, mana_end = apply_spell_sequence_with_meta(
                    enemy, fs, rand_seq, spell_mult=spell_mult,
                    enemy_shield=defender_shield, rng=_mc_rng(i),
                    gs=self.game_state, player_id=local_id,
                    hero_hp=hero_end, mana_budget=mana_end,
                    next_turn_preview=self._hero_power_next_turn(),
                    assume_friendly_minion_died=sacrificed,
                )
                spell_parts.append(rand_res)
                spell_res = merge_spell_apply_results(*spell_parts)
                if extra_spell_face:
                    spell_res.direct_face_damage += extra_spell_face
                outcome = self._spell_first_face_from_state(
                    enemy, fs, spell_res, mana_end, hand_charges or [],
                    defender_shield, hp_direct, rng=_mc_rng(i),
                    hero_hp_after_spells=hero_end,
                )
            else:
                outcome = self._simulate_line_outcome(
                    base_enemy_minions, fighters, seq, order,
                    spell_mult=spell_mult, defender_shield=defender_shield,
                    rng=_mc_rng(i), available_mana=available_mana,
                    hand_charges=hand_charges, hp_direct=hp_direct,
                    extra_spell_face=extra_spell_face,
                )
            total, _, _, _, _, _, line_ls, line_armor, _ = (
                self._unpack_face_outcome(outcome)
            )
            counts[total] = counts.get(total, 0) + 1
            face_sum += total
            actual += 1
            if total >= static_hp + line_ls + line_armor:
                lethal_hits += 1
            if total > best_outcome[0]:
                best_outcome = outcome

        if actual <= 0:
            stats = McLineStats(
                mean=0.0, max_face=0, lethal_hits=0, trials=0,
                best_outcome=best_outcome, top_outcomes=[],
            )
        else:
            stats = McLineStats(
                mean=face_sum / actual,
                max_face=max(counts.keys()),
                lethal_hits=lethal_hits,
                trials=actual,
                best_outcome=best_outcome,
                top_outcomes=self._top_two_damage_outcomes(counts, actual),
            )
        if use_cache:
            self._mc_cache[key] = stats
        return stats

    def _mc_mean_line_face_total(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        order: str,
        *,
        spell_mult: int,
        defender_shield: bool,
        trials: int = OVERLAY_MC_TRIALS,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        hp_direct: int = 0,
        extra_spell_face: int = 0,
    ) -> float:
        stats = self._run_mc_line_stats(
            base_enemy_minions, fighters, seq, order,
            spell_mult=spell_mult, defender_shield=defender_shield,
            trials=trials, available_mana=available_mana,
            hand_charges=hand_charges, hp_direct=hp_direct,
            extra_spell_face=extra_spell_face,
        )
        return stats.mean

    def _sequence_sim_needs_mc(self, seq: List, fighters: List[dict]) -> bool:
        """仅序列/攻击随机性需要 MC；场面随机回合结束不影响确定法术线打分。"""
        from .end_turn_hand_board import sequence_has_random_end_turn_hand
        from .rush_combat import fighters_need_random_attacks, sequence_has_ogre

        return (
            sequence_uses_random(seq)
            or sequence_has_random_end_turn_hand(seq)
            or sequence_has_ogre(seq)
            or fighters_need_random_attacks(fighters)
        )

    def _seq_random_only_lowest_hit(self, seq: List) -> bool:
        """序列里 uses_random 的牌是否全是「最低血敌人」类（球霸/弹幕等）。"""
        if not seq or not sequence_uses_random(seq):
            return False
        from .interleave_board import step_card_id
        from .spell_p0_other import _RED_CARD_REDIRECT_HAND

        for defn, _, card in seq:
            if not defn.uses_random:
                continue
            cid = step_card_id(defn, card)
            row = _RED_CARD_REDIRECT_HAND.get(cid)
            if not row or row[0] != "lowest":
                base = cid[5:] if cid.startswith("CORE_") else cid
                row = _RED_CARD_REDIRECT_HAND.get(base)
            if not row or row[0] != "lowest":
                return False
        return True

    def _line_needs_random(self, seq: List, fighters: List[dict]) -> bool:
        local = self.game_state.local_player_id
        if local is not None:
            if end_turn_uses_random(self.game_state.get_board(local)):
                return True
        if end_turn_uses_random_fighters(fighters):
            return True
        return self._sequence_sim_needs_mc(seq, fighters)

    def _prefer_spell_line(
        self,
        score: float,
        best_score: float,
        seq: List,
        best_seq: List,
        fighters: List[dict],
        order: str,
        best_order: str,
        *,
        effective_hp: int = 999,
        cand_total: int = 0,
        best_total_int: int = 0,
        cand_mana: int = 0,
        best_mana: int = 0,
        cand_lifesteal: int = 0,
        cand_armor: int = 0,
        best_lifesteal: int = 0,
        best_armor: int = 0,
        cand_prob: Optional[float] = None,
        best_prob: Optional[float] = None,
    ) -> bool:
        """均可斩杀时先比斩杀概率，再优先更短、更省、确定性的序列。

        cand_prob / best_prob：P(总打脸 ≥ 对手有效血)。随机线峰值都够斩时，旧实现直接按序列
        长短取舍，会选 34% 的「只打幼龙」而不是 67% 的「凋零打 5/5 + 幼龙」。
        """
        cand_penalty = max(0, cand_lifesteal) + max(0, cand_armor)
        best_penalty = max(0, best_lifesteal) + max(0, best_armor)
        # 吸血/亡语加甲已在 cand_total 模拟流程中体现，勿再加到有效血线
        cand_lethal = cand_total >= effective_hp > 0
        best_lethal = best_total_int >= effective_hp > 0
        if cand_lethal and not best_lethal:
            return True
        if best_lethal and not cand_lethal:
            return False
        if cand_lethal and best_lethal:
            # MC 有抽样误差：差距超过 5 个百分点才算概率不同
            if (
                cand_prob is not None and best_prob is not None
                and abs(cand_prob - best_prob) > 0.05
            ):
                return cand_prob > best_prob
            if len(seq) != len(best_seq):
                return len(seq) < len(best_seq)
            from .spell_board import sequence_damages_friendly_minions
            cand_self_aoe = sequence_damages_friendly_minions(seq)
            best_self_aoe = sequence_damages_friendly_minions(best_seq)
            if cand_self_aoe != best_self_aoe:
                return not cand_self_aoe
            if cand_penalty != best_penalty:
                return cand_penalty < best_penalty
            if cand_mana != best_mana:
                return cand_mana < best_mana
            cand_rand = self._line_needs_random(seq, fighters)
            best_rand = self._line_needs_random(best_seq, fighters) if best_seq else False
            if cand_rand != best_rand:
                return not cand_rand
            if cand_total != best_total_int:
                return cand_total < best_total_int

        if score > best_score:
            return True
        if score < best_score:
            return False
        if cand_penalty != best_penalty:
            return cand_penalty < best_penalty
        cand_rand = self._line_needs_random(seq, fighters)
        best_rand = self._line_needs_random(best_seq, fighters) if best_seq else False
        if cand_rand != best_rand:
            return not cand_rand
        # 同分：更短序列优先（避免空场麦迪文的胜利等误伤牌抢展示）
        if len(seq) != len(best_seq):
            return len(seq) < len(best_seq)
        return order == "attack_interleaved" and best_order != "attack_interleaved"

    def _simulate_random_line_mc_best(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        orders: List[str],
        *,
        spell_mult: int,
        defender_shield: bool,
        available_mana: Optional[int],
        hand_charges: List,
        hp_direct: int,
        trials: int = OVERLAY_MC_TRIALS,
        extra_spell_face: int = 0,
    ) -> Tuple[str, Tuple[int, ...]]:
        """随机法术线路：对各 order 跑统一 MC，取 max_face 最优 outcome。"""
        best_order = orders[0] if orders else "spell_first"
        best_outcome: Tuple[int, ...] = (0, 0, 0, 0, 0, 0, 0, 0, 0)
        for order in orders:
            if self._lethal_budget_expired():
                break
            stats = self._run_mc_line_stats(
                base_enemy_minions, fighters, seq, order,
                spell_mult=spell_mult, defender_shield=defender_shield,
                trials=trials, available_mana=available_mana,
                hand_charges=hand_charges, hp_direct=hp_direct,
                extra_spell_face=extra_spell_face,
            )
            if stats.best_outcome[0] > best_outcome[0]:
                best_outcome = stats.best_outcome
                best_order = order
        return best_order, best_outcome

    def _monte_carlo_line_stats(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        order: str,
        *,
        spell_mult: int,
        defender_shield: bool,
        effective_hp: int,
        trials: int = OVERLAY_MC_TRIALS,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        ignore_budget: bool = False,
        hp_direct: int = 0,
    ) -> Tuple[int, float, List[Tuple[int, float]]]:
        """返回 (样本最高总打脸, P(总打脸 >= 有效血量), 按伤害降序前两种结果及概率)。"""
        del effective_hp  # 斩杀判定用 static_hp+吸血/加甲（与历史行为一致）
        extra_spell_face = int(getattr(self, "_overlay_direct_face", 0) or 0)
        _, _, static_hp = self.get_opponent_health()
        needs_random = self._line_needs_random(seq, fighters)
        if not needs_random:
            total, line_ls, line_armor = self._simulate_line_face_total(
                base_enemy_minions, fighters, seq, order,
                spell_mult=spell_mult, defender_shield=defender_shield,
                available_mana=available_mana, hand_charges=hand_charges,
                extra_spell_face=extra_spell_face, hp_direct=hp_direct,
            )
            line_eff = static_hp + line_ls + line_armor
            prob = 1.0 if total >= line_eff else 0.0
            top = [(total, 1.0)] if total > 0 else []
            return total, prob, top

        stats = self._run_mc_line_stats(
            base_enemy_minions, fighters, seq, order,
            spell_mult=spell_mult, defender_shield=defender_shield,
            trials=trials, available_mana=available_mana,
            hand_charges=hand_charges, hp_direct=hp_direct,
            extra_spell_face=extra_spell_face, ignore_budget=ignore_budget,
        )
        if stats.trials <= 0:
            return 0, 0.0, []
        return stats.max_face, stats.lethal_hits / stats.trials, stats.top_outcomes

    def _enemy_board_after_exhaust_taunts(
        self,
        board_view,
        player_id: int,
        opp_taunts: list,
        defender_shield: bool,
    ) -> Tuple[int, List[dict], bool]:
        """
        用完随从攻击解嘲（可部分清嘲），返回 (可打脸伤害, 解嘲后敌方场面, 是否清完嘲讽)。
        """
        fighters = self._build_fighters(board_view, player_id)
        enemy_board = self._build_enemy_minion_states(player_id)
        taunts = self._living_taunt_states(enemy_board)
        if not taunts:
            fb = board_view.face_attack_damage_no_taunt(defender_shield)
            return fb, enemy_board, True

        board = _clone_combat_states(enemy_board)
        self._exhaust_attacks_on_taunts(
            fighters, taunts, enemy_board=board,
        )
        can_clear = not self._living_taunt_states(board)
        face, _, can_clear2 = self._calculate_board_damage_with_taunts(
            board_view, player_id, opp_taunts, defender_shield=defender_shield,
        )
        fb = face if (can_clear and can_clear2) else 0
        return fb, board, can_clear and can_clear2

    def _best_fallback_board_line(
        self,
        board_view,
        player_id: int,
        opp_taunts: list,
        defender_shield: bool,
    ) -> Tuple[int, List[dict], int]:
        """纯场面回退：棘嗣幼龙在场时枚举攻击子集。返回 (fb, enemy_after, board_part)。"""
        enemy_base = self._build_enemy_minion_states(player_id)
        fighters = self._build_fighters(board_view, player_id)
        minion_fb, weapon_fb, _, _ = self._split_fighter_face(fighters, defender_shield)

        if self._should_consider_hold_attack(fighters):
            candidates: List[Tuple[int, List[dict], int, int]] = []
            for subset in self._attack_subset_eids_list(fighters):
                outcome = self._finish_hold_attack_subset_line(
                    enemy_base, fighters, subset, 0, 0, defender_shield,
                )
                total, minion_part, weapon_part, _, _, _ = outcome
                enemy_work, _, _ = self._run_masked_attack_phase(
                    fighters, enemy_base, subset, defender_shield,
                )
                candidates.append((total, enemy_work, minion_part + weapon_part, 0))
            _, best_enemy, best_board, best_fb = max(candidates, key=lambda x: x[0])
            return best_fb, best_enemy, best_board

        candidates: List[Tuple[int, List[dict], int, int]] = []
        if opp_taunts:
            fb, enemy_after, _ = self._enemy_board_after_exhaust_taunts(
                board_view, player_id, opp_taunts, defender_shield,
            )
            total, board_part, _, _, _, _ = self._apply_end_turn_face(
                _clone_combat_states(enemy_after), defender_shield,
                fb, minion_fb, weapon_fb, 0, 0,
            )
            candidates.append((total, enemy_after, board_part, fb))
        else:
            fb = board_view.face_attack_damage_no_taunt(defender_shield)
            total, board_part, _, _, _, _ = self._apply_end_turn_face(
                _clone_combat_states(enemy_base), defender_shield,
                fb, minion_fb, weapon_fb, 0, 0,
            )
            candidates.append((total, enemy_base, board_part, fb))

        _, best_enemy, best_board, best_fb = max(candidates, key=lambda x: x[0])
        return best_fb, best_enemy, best_board

    def _monte_carlo_pure_board_end_turn(
        self,
        fb: int,
        enemy_after: List[dict],
        defender_shield: bool,
        effective_hp: int,
        *,
        trials: int = OVERLAY_MC_TRIALS,
    ) -> Tuple[int, float, List[Tuple[int, float]], int]:
        """
        纯场面 + 回合结束随机攻击的 MC。
        返回 (峰值总打脸, 斩杀概率, top_outcomes, 解场后随从+回合结束打脸分量)。
        """
        local = self.game_state.local_player_id
        our_board = self.game_state.get_board(local) if local is not None else []
        if not end_turn_uses_random(our_board):
            total, board_part, _, _, _, _ = self._apply_end_turn_face(
                _clone_combat_states(enemy_after), defender_shield, fb, fb, 0, 0, 0,
                fighters=None,
            )
            prob = 1.0 if total >= effective_hp else 0.0
            top = [(total, 1.0)] if total > 0 else []
            return total, prob, top, board_part

        counts: dict = {}
        lethal_hits = 0
        for i in range(trials):
            if self._lethal_budget_expired():
                break
            eb = _clone_combat_states(enemy_after)
            et, _ = end_turn_face_damage(
                our_board, eb, defender_shield,
                game_state=self.game_state, player_id=local,
                rng=random.Random(i + 401),
                opponent_hero_hp=max(0, effective_hp - fb),
            )
            total = fb + et
            counts[total] = counts.get(total, 0) + 1
            if total >= effective_hp:
                lethal_hits += 1
        if not counts:
            return fb, 0.0, [], fb
        actual_trials = sum(counts.values())
        peak = max(counts.keys())
        top = self._top_two_damage_outcomes(counts, actual_trials)
        return peak, lethal_hits / actual_trials, top, peak

    def _board_end_turn_face(
        self,
        player_id: int,
        defender_shield: bool,
        enemy_board: Optional[List[dict]] = None,
    ) -> int:
        """当前场面回合结束可预估打脸（变形/召唤后立即计入）。"""
        if enemy_board is None:
            enemy_board = self._build_enemy_minion_states(player_id)
        return board_end_turn_face_now(
            self.game_state.get_board(player_id),
            enemy_board,
            defender_shield,
            game_state=self.game_state,
            player_id=player_id,
        )

    def _board_dormant_end_turn_face(
        self,
        player_id: int,
        defender_shield: bool,
        enemy_board: Optional[List[dict]] = None,
    ) -> int:
        """休眠随从回合结束打脸（如玛瑟里顿），不计入 Overlay 场攻展示。"""
        from .end_turn_board import board_dormant_end_turn_face_now

        if enemy_board is None:
            enemy_board = self._build_enemy_minion_states(player_id)
        return board_dormant_end_turn_face_now(
            self.game_state.get_board(player_id),
            enemy_board,
            defender_shield,
            game_state=self.game_state,
            player_id=player_id,
        )

    def _overlay_board_floor_outcome(
        self,
        *,
        pure_immediate: int,
        player_id: int,
        defender_shield: bool,
        fighters: List[dict],
        base_enemy_minions: List[dict],
        available_mana: Optional[int] = None,
    ) -> Tuple[int, int, int, int]:
        """
        下回合保底场攻（随从/武器 + 回合结束 + 可用英雄技能），不含手牌法术。
        对方回合 overlay 与法术搜索分离时，避免漏计嚼嚼怪/敲狼锤等场面潜力。
        """
        fs = _clone_combat_states(fighters)
        if available_mana is not None and has_usable_hero_power(
            self.game_state,
            player_id,
            self._hero_power_mana_budget(available_mana, available_mana),
            next_turn=self._hero_power_next_turn(),
        ):
            fs, _, hp_name, _, _ = self._prepare_line_with_hero_power(
                fs,
                player_id,
                self._hero_power_mana_budget(available_mana, available_mana),
                use_hp=True,
                defender_shield=defender_shield,
                enemy=base_enemy_minions,
            )
            if not hp_name:
                fs = _clone_combat_states(fighters)
        minion, weapon, _, hp = self._split_fighter_face(fs, defender_shield)
        stolen = self._stolen_minion_face(fighters, defender_shield)
        total, minion_bd, weapon_bd, _, hp_bd, _ = self._apply_end_turn_face(
            _clone_combat_states(base_enemy_minions),
            defender_shield,
            pure_immediate,
            minion,
            weapon,
            stolen,
            hp,
            fighters=fighters,
        )
        if (
            total <= pure_immediate
            and has_hold_attack_end_turn_on_board(
                self.game_state.get_board(player_id),
            )
        ):
            et_now = self._board_end_turn_face(
                player_id, defender_shield, base_enemy_minions,
            )
            if et_now > 0:
                total = pure_immediate + et_now
                minion_bd = minion
        return total, minion_bd, weapon_bd, hp_bd

    def _compute_immediate_board_face(
        self,
        board_view,
        player_id: int,
        opp_taunts: list,
        defender_shield: bool,
    ) -> int:
        """不用手牌：仅随从/武器当回合可执行的打脸（不含回合结束）。"""
        if opp_taunts:
            face, _, can_clear = self._calculate_board_damage_with_taunts(
                board_view, player_id, opp_taunts, defender_shield=defender_shield,
            )
            return face if can_clear else 0
        return board_view.face_attack_damage_no_taunt(defender_shield)

    def _compute_pure_board_face(
        self,
        board_view,
        player_id: int,
        opp_taunts: list,
        defender_shield: bool,
    ) -> int:
        """场面打脸 = 当回合攻击 + 回合结束可预估伤害。"""
        immediate = self._compute_immediate_board_face(
            board_view, player_id, opp_taunts, defender_shield,
        )
        et_face = self._board_end_turn_face(player_id, defender_shield)
        return immediate + et_face

    def overlay_spell_note(self) -> str:
        """最近一次场攻计算使用的法术说明（供 Overlay 显示）。"""
        return getattr(self, "_overlay_spell_note", "")

    def _estimate_taunt_unlock_face(
        self,
        defn,
        card,
        enemy_minions: list,
        fighters: list,
        *,
        defender_shield: bool,
        player_id: Optional[int],
    ) -> int:
        """沉默/消灭嘲讽后能多打出的场面脸伤（满手裁剪用）。"""
        from .combat_sim import project_board_face_after_spell

        if not enemy_minions or not any(
            m.get("taunt") and int(m.get("health", 0) or 0) > 0
            and m.get("kind") != "hero"
            for m in enemy_minions
        ):
            return 0
        before = project_board_face_after_spell(
            deepcopy(enemy_minions), deepcopy(fighters), defender_shield,
        )
        ts = deepcopy(enemy_minions)
        fs = deepcopy(fighters)
        self._preview_ghoul_for_toxic_breath(fs, card, player_id)
        try:
            defn.apply(
                ts, fs, mult=1, enemy_shield=defender_shield,
                card=card, gs=self.game_state, player_id=player_id,
                spell_power=0,
            )
        except Exception:
            return 0
        after = project_board_face_after_spell(ts, fs, defender_shield)
        return max(0, int(after) - int(before))

    def _preview_ghoul_for_toxic_breath(self, fighters: list, card, player_id) -> None:
        """满手裁剪时，毒性吐息要算上技能即将召出的冲锋食尸鬼。"""
        cid = (getattr(card, "card_id", None) or "") if card is not None else ""
        if cid not in ("CORE_EDR_002", "EDR_002"):
            return
        from .hero_power_board import dk_ghoul_charge_stats, usable_hero_power
        from .spell_board import _summon_friendly_fighter, unit_is_undead

        if any(
            unit_is_undead(f)
            and int(f.get("health", 0) or 0) > 0
            and int(f.get("attacks_left", 0) or 0) > 0
            and not f.get("poisonous")
            for f in fighters
        ):
            return
        pid = player_id if player_id is not None else self.game_state.local_player_id
        if pid is None:
            return
        hero = self.game_state.get_hero(pid)
        if hero is None:
            return
        mana = int(hero.tags.get("RESOURCES", 0) or 0) - int(
            hero.tags.get("RESOURCES_USED", 0) or 0
        )
        spell_cost = int(getattr(card, "cost", 2) or 2)
        if mana < spell_cost + 2:
            return
        row = usable_hero_power(self.game_state, pid, mana, next_turn=False)
        if row is None:
            return
        ent = row[0]
        stats = dk_ghoul_charge_stats(getattr(ent, "card_id", "") or "")
        if not stats:
            return
        _summon_friendly_fighter(
            fighters, stats[0], stats[1], charge=True,
            card_id="HERO_11bpt", from_hero_power=True, undead=True,
        )

    def _trim_hand_spells_for_search(
        self,
        hand_spells,
        available_mana: int,
        player_id: Optional[int],
        *,
        enemy_minions: Optional[list] = None,
        fighters: Optional[list] = None,
        defender_shield: bool = False,
    ):
        """满手牌时只保留高价值法术，避免组合爆炸（同名牌保留多张实体）。"""
        affordable = [
            item for item in hand_spells
            if item[2] <= available_mana
        ]
        if len(affordable) <= MAX_HAND_SPELLS_FOR_SEARCH:
            return affordable

        from .spell_board import spell_estimate_trim_damage

        enemy = enemy_minions or []
        ours = fighters or []

        def priority(item) -> tuple:
            card, defn, cost = item
            dmg = spell_estimate_trim_damage(
                card, defn, gs=self.game_state, player_id=player_id,
            )
            # 对面有嘲讽时：沉默/消灭等 trim 估 0，但会解锁整块场攻
            unlock = self._estimate_taunt_unlock_face(
                defn, card, enemy, ours,
                defender_shield=defender_shield, player_id=player_id,
            )
            score = max(int(dmg or 0), int(unlock or 0))
            return (score / max(cost, 1), score, -cost)

        affordable.sort(key=priority, reverse=True)
        return affordable[:MAX_HAND_SPELLS_FOR_SEARCH]

    # 指定目标方案：最多展开几张指向性牌 / 最多几种方案
    _TARGET_PLAN_MAX_CARDS = 2
    _TARGET_PLAN_MAX_PLANS = 12

    def _target_plan_variants(
        self,
        seq: List,
        enemy: List[dict],
        fighters: List[dict],
        *,
        spell_mult: int,
        defender_shield: bool,
        available_mana: Optional[int],
        hero_hp: Optional[int],
    ) -> List[SpellTargetPlan]:
        """为序列里会「选敌方随从目标」的牌生成指定目标方案（每个可选随从一种）。

        先用一次确定性结算探测哪些牌真的走了选随从目标（plan.used），
        不选目标的牌（打脸法术、无目标战吼等）不展开。
        """
        from .combat_sim import unit_is_dormant

        targets = [
            m.get("entity_id") for m in enemy
            if m.get("entity_id") is not None
            and int(m.get("health", 0) or 0) > 0
            and m.get("kind") != "hero"
            and not unit_is_dormant(m)
            and not m.get("spell_immune")
        ]
        if not targets:
            return []
        local_id = self.game_state.local_player_id
        cards: List[int] = []
        for _defn, _cost, card in seq:
            eid = getattr(card, "entity_id", None)
            if eid is None or eid in cards:
                continue
            probe = SpellTargetPlan({eid: targets[0]})
            try:
                with spell_target_plan(probe):
                    apply_spell_sequence_with_meta(
                        _clone_combat_states(enemy), _clone_combat_states(fighters), seq,
                        spell_mult=spell_mult, enemy_shield=defender_shield,
                        gs=self.game_state, player_id=local_id,
                        hero_hp=hero_hp, mana_budget=available_mana,
                        next_turn_preview=self._hero_power_next_turn(),
                    )
            except Exception:
                continue
            if eid in probe.used:
                cards.append(eid)
            if len(cards) >= self._TARGET_PLAN_MAX_CARDS:
                break
        plans = [SpellTargetPlan({c: t}) for c in cards for t in targets]
        if len(cards) == 2:
            plans += [
                SpellTargetPlan({cards[0]: t0, cards[1]: t1})
                for t0 in targets for t1 in targets
            ]
        return plans[:self._TARGET_PLAN_MAX_PLANS]

    @staticmethod
    def _split_inline_hero_power_face(spell_res, hp_direct: int) -> Tuple[int, int]:
        """并入法术序列的英雄技能伤害从法术分项挪回技能分项（总伤不变）。"""
        inline_hp = int(getattr(spell_res, "hero_power_face_damage", 0) or 0)
        spell_face = int(spell_res.direct_face_damage or 0) - inline_hp
        return spell_face, int(hp_direct or 0) + inline_hp

    @staticmethod
    def _upper_prune_floor(best_total: int, effective_hp: int) -> int:
        """上界剪枝门槛：上界低于它的线不可能更优。

        未斩杀时按「伤害更高」比较，门槛 = 当前最优总伤。
        已斩杀时还要比较「更短/更省/确定性」，任何上界够斩杀的线都可能更优，
        门槛降为对手有效血（否则 15 伤随机线会剪掉 6 伤确定斩杀线）。
        """
        if effective_hp > 0 and best_total >= effective_hp:
            return min(best_total, effective_hp)
        return best_total

    def _estimate_combo_line_upper(
        self,
        seq: List,
        fighters: List[dict],
        *,
        player_id: int,
        spell_mult: int,
        defender_shield: bool,
        hp_direct: int = 0,
        extra_spell_face: int = 0,
    ) -> int:
        """
        Combo 层乐观上界（只剪数学上不可能更优的线）。
        场面忽略嘲讽/突袭禁脸；须含武器攻击后友方加攻（命令之爪等），
        否则会把「武器+爪子+技能」线剪掉造成假漏斩。
        法术用 trim 估计（随机牌偏高默认）；trim=0 功能牌加宽松余量。
        """
        from .spell_board import CONSUME_ALL_MANA_IDS, spell_estimate_trim_damage

        board = self._estimate_fighters_face_upper(fighters)
        et = self._board_end_turn_face(player_id, defender_shield)
        # 「随机攻击随从、溢出打脸」类回合结束（棘嗣幼龙）：本回合从手牌打出的不在 et 里；
        # 场上的在 et 里按当前随从血量估，法术削血后会更高。两者都按攻击力补足上界。
        et += self._end_turn_overflow_upper(seq, fighters)
        spell = int(extra_spell_face or 0) + int(hp_direct or 0)
        utility_slack = 0
        for defn, _cost, card in seq:
            cid = getattr(card, "card_id", None) or (defn.card_ids[0] if defn.card_ids else "")
            if cid in CONSUME_ALL_MANA_IDS:
                # 禁忌之果：英雄攻击 = 剩余法力，上界取全部可用法力
                spell += max(0, int(self._available_mana(player_id) or 0))
                continue
            dmg = spell_estimate_trim_damage(
                card, defn, gs=self.game_state, player_id=player_id,
            )
            dmg_i = max(0, int(dmg))
            if dmg_i <= 0:
                # 功能牌（加攻/召唤/偷随从/刷新技能…）：按实际模拟出的打脸潜力增量给余量。
                # 旧实现每张固定 +20，两三张功能牌就让上界接近无穷，剪枝失效。
                utility_slack += self._utility_card_slack(
                    defn, card, fighters, player_id=player_id, spell_mult=spell_mult,
                )
            else:
                spell += dmg_i * max(1, int(spell_mult))
        return board + et + spell + utility_slack

    _OVERFLOW_END_TURN_KINDS = ("attack_random_minion_overflow", "attack_lowest_enemy")

    def _end_turn_overflow_upper(self, seq: List, fighters: List[dict]) -> int:
        """溢出打脸型回合结束效果的打脸上限：每个来源最多等于其攻击力。"""
        from .end_turn_board import _resolve_end_turn_def

        def is_overflow(card_id: str) -> bool:
            et_def = _resolve_end_turn_def(card_id or "")
            kind = getattr(getattr(et_def, "kind", None), "value", None)
            return kind in self._OVERFLOW_END_TURN_KINDS

        total = 0
        for _defn, _cost, card in seq:
            cid = getattr(card, "card_id", None) or ""
            if cid and getattr(card, "is_minion", False) and is_overflow(cid):
                total += max(0, int(hand_minion_attack(card) or 0))
        for f in fighters:
            if int(f.get("health", 0) or 0) > 0 and is_overflow(str(f.get("card_id") or "")):
                total += max(0, int(f.get("atk", 0) or 0))
        return total

    # 无法可靠估算时的保守余量（与旧实现一致）
    _UTILITY_SLACK_FALLBACK = 20

    def _utility_card_slack(
        self,
        defn,
        card,
        fighters: List[dict],
        *,
        player_id: int,
        spell_mult: int,
    ) -> int:
        """功能牌对打脸上界的乐观增量。

        分别对「空敌方场面」（测加攻/召唤冲锋/英雄加攻）和「真实敌方场面」（测偷随从等）
        各模拟一次，取较大者；刷新英雄技能按技能增量另加。解场本身不加余量：
        场面上界本就忽略嘲讽。随机效果、衍生手牌或模拟异常时退回保守值。
        """
        cache = getattr(self, "_utility_slack_cache", None)
        key = (
            id(defn), getattr(card, "entity_id", None), getattr(card, "card_id", None),
            self._mc_fighters_key(fighters), int(spell_mult or 1),
        )
        if cache is not None and key in cache:
            return cache[key]
        slack = self._measure_card_face_gain(
            defn, card, fighters, player_id=player_id, spell_mult=spell_mult,
        )
        if cache is not None:
            cache[key] = slack
        return slack

    def _measure_card_face_gain(
        self,
        defn,
        card,
        fighters: List[dict],
        *,
        player_id: int,
        spell_mult: int,
        allow_refresh: bool = True,
    ) -> int:
        fallback = self._UTILITY_SLACK_FALLBACK
        if getattr(defn, "uses_random", False):
            return fallback
        gs = self.game_state
        before = self._estimate_fighters_face_upper(fighters)
        best = 0
        for enemy in ([], self._build_enemy_minion_states(player_id)):
            fs = _clone_combat_states(fighters)
            en = _clone_combat_states(enemy)
            try:
                res = defn.apply(
                    en, fs, mult=max(1, int(spell_mult or 1)), enemy_shield=False,
                    card=card, gs=gs, player_id=player_id,
                    spell_power=total_spell_power(gs, player_id),
                    rng=random.Random(0),
                )
            except Exception:
                return fallback
            if not isinstance(res, SpellApplyResult):
                res = SpellApplyResult()
            if res.add_hand_spell_id or res.add_hand_pending:
                return fallback  # 衍生手牌后续伤害看不出来
            gain = max(0, self._estimate_fighters_face_upper(fs) - before)
            gain += max(0, int(res.direct_face_damage or 0))
            gain += max(0, int(res.battlecry_face_damage or 0))
            refresh = int(res.refresh_hero_powers or 0)
            if refresh > 0:
                if not allow_refresh:
                    return fallback
                gain += refresh * self._hero_power_face_gain(fighters, player_id)
            best = max(best, gain)
        return best

    def _hero_power_face_gain(self, fighters: List[dict], player_id: int) -> int:
        """再点一次英雄技能的打脸增量上限（饮血术等刷新用）。"""
        row = usable_hero_power(
            self.game_state, player_id, 10**6,
            next_turn=self._hero_power_next_turn(),
        )
        if row is None:
            return 0
        hp_ent, hp_defn, _cost = row
        return self._measure_card_face_gain(
            hp_defn, hp_ent, fighters, player_id=player_id, spell_mult=1,
            allow_refresh=False,
        )

    @staticmethod
    def _estimate_fighters_face_upper(fighters: List[dict]) -> int:
        """乐观场面打脸上界：含武器攻击后加攻/召唤冲锋，忽略突袭禁脸与友方嘲讽。"""
        board = 0
        for f in fighters:
            if int(f.get("health", 0) or 0) <= 0:
                continue
            atk = int(f.get("atk", 0) or 0)
            al = max(0, int(f.get("attacks_left", 0) or 0))
            if f.get("kind") == "weapon":
                n = min(al, max(0, int(f.get("durability", al) or 0)))
                board += atk * n
                board += int(f.get("buff_friendly_atk_after", 0) or 0) * n
                bstats = f.get("buff_friendly_stats_after")
                if bstats:
                    board += int(bstats[0] or 0) * n
                all_pal = f.get("buff_all_paladin_stats_after")
                if all_pal:
                    ba = int(all_pal[0] or 0)
                    if ba > 0:
                        n_pal = sum(
                            1 for m in fighters
                            if m.get("kind") == "minion"
                            and int(m.get("health", 0) or 0) > 0
                            and (m.get("paladin") or m.get("card_class") == "PALADIN")
                        )
                        board += ba * n_pal * n
                summon = f.get("summon_on_attack")
                if summon and f.get("summon_on_attack_charge"):
                    board += int(summon[0] or 0) * n
                if (
                    f.get("deathrattle_buff_friendly_from_script")
                    and n > 0
                    and n >= max(0, int(f.get("durability", 0) or 0))
                ):
                    board += max(1, int(f.get("script_data_num_1", 1) or 1))
                continue
            board += atk * al
            # 十字军 / 军情七处杀手：攻击时额外伤害（上界按每次攻击 +2）
            if f.get("crusader_aura_on_attack"):
                board += 2 * al
            if f.get("si7_slayer_on_attack") and f.get("stealth"):
                board += 2
        return board

    def _no_taunt_direct_face_setup(
        self,
        hand_spells,
        available_mana: int,
        *,
        spell_mult: int,
        defender_shield: bool,
        player_id: int,
        opp_taunts: list,
    ) -> Tuple[List, List, int, int, int, int]:
        """
        无嘲讽时拆出直伤固定前缀。
        返回 (combo手牌, direct前缀步骤, direct打脸(含圣盾), combo可用法力, direct已耗法力, direct原始打脸)。
        """
        from .spell_board import partition_hand_spells_by_tier, pack_no_taunt_direct_face_spells

        if opp_taunts:
            return hand_spells, [], 0, available_mana, 0, 0
        # 我方有「点死有利」的亡语随从（萨恩诺斯巨兽）：直伤可能打自己，不能当固定打脸前缀
        from .spell_board import FRIENDLY_SACRIFICE_DR_IDS
        try:
            own_ids = {(m.card_id or "") for m in self.game_state.get_board(player_id)}
        except Exception:
            own_ids = set()
        if own_ids & FRIENDLY_SACRIFICE_DR_IDS:
            return hand_spells, [], 0, available_mana, 0, 0
        combo_hand, direct_hand = partition_hand_spells_by_tier(hand_spells)
        direct_prefix, direct_face, direct_mana, direct_raw = pack_no_taunt_direct_face_spells(
            direct_hand, available_mana,
            spell_mult=spell_mult, enemy_shield=defender_shield,
            gs=self.game_state, player_id=player_id,
        )
        combo_mana = max(0, available_mana - direct_mana)
        return combo_hand, direct_prefix, direct_face, combo_mana, direct_mana, direct_raw

    def _combo_seq_for_simulation(self, best_seq: List) -> List:
        """展示序列含直伤前缀时，模拟/MC 只跑 combo 部分（直伤已用 extra_spell_face 计入）。"""
        prefix = getattr(self, "_overlay_direct_prefix", None) or []
        n = len(prefix)
        if n and len(best_seq) >= n:
            tail = best_seq[-n:]
            if tail == prefix:
                return best_seq[:-n]
        return best_seq

    def _enumerate_spells_for_search(
        self,
        hand_spells,
        available_mana: int,
        *,
        enemy_minions: Optional[List[dict]] = None,
        fighters: Optional[List[dict]] = None,
        spell_mult: int = 1,
        defender_shield: bool = False,
        player_id: Optional[int] = None,
    ):
        """
        枚举手牌法术打出序列。
        组合规模由 max_combo_len(7) + 法力剪枝 + 分层枚举 + 场面置换剪枝控制。
        """
        hand_spells = self._trim_hand_spells_for_search(
            hand_spells, available_mana, player_id,
            enemy_minions=enemy_minions,
            fighters=fighters,
            defender_shield=defender_shield,
        )
        return enumerate_spell_sequences(
            hand_spells,
            mana_budget=available_mana,
            max_combo_len=7,
            enemy_minions=enemy_minions,
            fighters=fighters,
            spell_mult=spell_mult,
            enemy_shield=defender_shield,
            gs=self.game_state,
            player_id=player_id,
            next_turn_preview=self._hero_power_next_turn(),
            outcome_cache=self._enum_apply_cache,
        )

    # 我方已点结束回合：MAIN_END / MAIN_CLEANUP / MAIN_NEXT 期间 CURRENT_PLAYER 仍是我方，
    # 但已不能再出牌 / 攻击。冻结在 MAIN_CLEANUP 解除，曾让被冻结的随从被算成可攻击、短暂误报变红
    # （实战 2026-12-24：白骨卫士指挥官冻结，回合结束时闪出 24 vs 20）
    _TURN_ENDING_STEPS = frozenset({"MAIN_END", "MAIN_CLEANUP", "MAIN_NEXT"})

    def local_turn_ending(self) -> bool:
        """我方回合正在结束（已点结束回合）：此时不再提示本回合斩杀。"""
        gs = self.game_state
        ge = gs.entities.get(gs.game_entity_id) if gs.game_entity_id is not None else None
        if ge is None:
            return False
        step = ge.tags.get("STEP")
        return self.is_local_turn() and str(step) in self._TURN_ENDING_STEPS

    def overlay_red_prompt_ok(self, *, opp_lethal_now: bool = False) -> bool:
        """
        Overlay 是否应变红：仅看场攻模拟总伤 vs 对手有效血，不受法力校验影响。
        我方回合=本回合斩；对方回合=下回合斩预览（与 calculate_lethal_potential 一致）。
        """
        if opp_lethal_now:
            return False
        if self.local_turn_ending():
            return False
        if not self.is_local_turn() and not self.is_opponent_turn():
            return False
        if not getattr(self, "_overlay_face_computed", False):
            return False
        if getattr(self, "_overlay_incomplete", False):
            return False
        face = int(getattr(self, "_overlay_total_face", 0) or 0)
        mc_max, lethal_prob, uses_random, _top = self.overlay_face_stats()
        threshold = self._overlay_line_threshold_hp(subtract_overlay_lifesteal=True, frozen=True)
        if threshold <= 0:
            return False
        if uses_random:
            # 随机线：total_face 常为乐观上限，不可单独当确定斩杀
            # （夕阳漫射等：max=刚好斩、但 P≈0 时会误红）
            return (
                mc_max >= threshold
                and lethal_prob >= MIN_LETHAL_PROMPT_PROB
            )
        return face >= threshold

    def overlay_lethal_prompt_ok(
        self,
        has_lethal: bool,
        *,
        opp_lethal_now: bool = False,
    ) -> bool:
        """是否向用户展示斩杀提示（含随机线概率阈值）。"""
        if opp_lethal_now:
            return False
        if self.local_turn_ending():
            return False
        if self.overlay_red_prompt_ok(opp_lethal_now=False):
            return True
        if not has_lethal:
            return False
        _mc_max, lethal_prob, uses_random, _top = self.overlay_face_stats()
        if not uses_random:
            return True
        return lethal_prob >= MIN_LETHAL_PROMPT_PROB

    def overlay_lethal_diff_note(
        self,
        total_damage: int,
        opp_total: int,
        *,
        has_lethal: bool,
        prompt_lethal: bool,
    ) -> Optional[str]:
        """未亮红但伤害数字贴脸时的补充说明（如随机斩杀低于阈值）。"""
        if prompt_lethal or has_lethal:
            return None
        _mc_max, lethal_prob, uses_random, _top = self.overlay_face_stats()
        if uses_random and _mc_max >= opp_total and lethal_prob < MIN_LETHAL_PROMPT_PROB:
            return f"随机最高{_mc_max} 概率{lethal_prob * 100:.0f}%<20%不提斩"
        diff_damage = self.overlay_diff_damage(total_damage, has_lethal=False)
        if diff_damage < opp_total:
            return None
        if total_damage >= opp_total:
            return "伤害够但未确认斩杀"
        return None

    def overlay_combo_display_lines(self) -> List[str]:
        """斩杀步骤面板文案（法术/战吼/技能/场面攻击；含快速斩杀回退）。"""
        from .overlay_combo_format import build_combo_lines_for_display
        # 与最优线相同的指定目标（如「凋零打击 → 5/5」），步骤才与推荐一致
        with spell_target_plan(getattr(self, "_overlay_best_target_plan", None)):
            return build_combo_lines_for_display(self)

    def _apply_overlay_stats_from_best_line(
        self,
        *,
        pure_immediate: int,
        pure_et: int = 0,
        best_board: int,
        best_weapon_board: int = 0,
        best_spell_face: int,
        best_total: int,
        best_hero_power_face: int,
        best_hero_buff_face: int = 0,
        best_battlecry_face: int = 0,
        best_seq: List,
        best_order: str,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        spell_mult: int,
        defender_shield: bool,
        effective_hp: int,
        available_mana: int,
        charges: List,
        board_view=None,
        player_id: Optional[int] = None,
        opp_taunts: Optional[list] = None,
        ignore_budget: bool = False,
        hero_power_name: Optional[str] = None,
    ) -> int:
        """将当前最优打法写入 Overlay 统计；含随机/回合结束时跑 MC。"""
        pure_board = pure_immediate
        if not best_seq and best_total <= 0:
            return best_total
        sim_seq = self._combo_seq_for_simulation(best_seq)
        sim_mana = available_mana - int(getattr(self, "_overlay_direct_mana", 0) or 0)
        needs_random = self._line_needs_random(sim_seq, fighters)
        if best_order == "spell_mid_attack":
            # 法间穿插仅在随机后缀已退化为必中时胜出
            needs_random = False
        # 球霸等：场攻计划已使英雄成唯一最低血 → 战吼打脸确定，勿走 MC 把 P 打成 0
        if (
            needs_random
            and best_battlecry_face > 0
            and self._seq_random_only_lowest_hit(sim_seq)
        ):
            from .spell_board import board_enables_lowest_hit_face_lethal

            hit = self._sequence_lowest_enemy_hit_damage(sim_seq, spell_mult) or 0
            plan_face = (
                best_board + best_weapon_board
                + best_hero_buff_face + best_hero_power_face
            )
            plan_hps = self._enemy_minion_hps_before_lowest_hits(
                sim_seq, base_enemy_minions,
                spell_mult=spell_mult,
                defender_shield=defender_shield,
                available_mana=sim_mana,
            )
            # 必须用真实对手血量，不能用含疲劳的搜索阈值（否则 2 血并列会被误判成确定打脸）
            opp_hp_plan = self.get_opponent_effective_hp()
            if hit > 0 and best_battlecry_face >= hit and board_enables_lowest_hit_face_lethal(
                board_face=plan_face,
                opponent_hp=opp_hp_plan,
                enemy_minion_healths=plan_hps,
                hit_damage=hit,
            ):
                needs_random = False
        if needs_random:
            mc_enemy = base_enemy_minions
            mc_fighters = fighters
            # 食尸鬼冲锋等是先召唤再攻击，不在法术序列里。
            # 重放 MC 时要用同一批随从，否则技能那 1 点、以及拿它撞死亮骨刃的线都会丢。
            if hero_power_name and player_id is not None:
                prepared, _, prepared_name, _, prepared_enemy = (
                    self._prepare_line_with_hero_power(
                        fighters, player_id, available_mana,
                        use_hp=True, defender_shield=defender_shield,
                        enemy=base_enemy_minions, hp_mode="face",
                    )
                )
                if prepared_name:
                    mc_fighters = prepared
                    mc_enemy = prepared_enemy
            if sim_seq:
                mc_max, prob, top_outcomes = self._monte_carlo_line_stats(
                    mc_enemy, mc_fighters, sim_seq, best_order,
                    spell_mult=spell_mult,
                    defender_shield=defender_shield,
                    effective_hp=effective_hp,
                    available_mana=sim_mana,
                    hand_charges=charges,
                    ignore_budget=ignore_budget,
                )
            elif board_view is not None and player_id is not None:
                fb, enemy_after, board_part = self._best_fallback_board_line(
                    board_view, player_id, opp_taunts or [], defender_shield,
                )
                mc_max, prob, top_outcomes, board_part = (
                    self._monte_carlo_pure_board_end_turn(
                        fb, enemy_after, defender_shield, effective_hp,
                    )
                )
                best_board = board_part
            else:
                mc_max, prob, top_outcomes = best_total, 0.0, []
            display_total = max(mc_max, best_total)
            if mc_max > best_total:
                non_board = (
                    best_spell_face + best_battlecry_face + best_weapon_board
                    + best_hero_power_face + best_hero_buff_face
                )
                best_board = max(best_board, max(0, mc_max - non_board))
            self._reset_overlay_board_breakdown(
                pure_board, best_board, best_spell_face, display_total,
                weapon_board=best_weapon_board,
                hero_power_face=best_hero_power_face,
                hero_buff_face=best_hero_buff_face,
                battlecry_face=best_battlecry_face,
                mc_max=mc_max, lethal_prob=prob,
                uses_random=True, top_outcomes=top_outcomes,
            )
            return int(getattr(self, "_overlay_total_face", display_total) or 0)
        self._reset_overlay_board_breakdown(
            pure_board, best_board, best_spell_face, best_total,
            weapon_board=best_weapon_board,
            hero_power_face=best_hero_power_face,
            hero_buff_face=best_hero_buff_face,
            battlecry_face=best_battlecry_face,
        )
        return int(getattr(self, "_overlay_total_face", best_total) or 0)

    def _best_face_with_board_spells(
        self,
        board_view,
        player_id: int,
        opp_taunts: list,
        defender_shield: bool,
        hand_spells,
        available_mana: int,
        *,
        pure_immediate: int = 0,
        pure_et: int = 0,
        effective_hp: int = 30,
        hand_charges: Optional[List] = None,
    ) -> Tuple[int, str]:
        fighters = self._build_fighters(board_view, player_id)
        spell_mult = spell_effect_multiplier(self.game_state, player_id)
        base_enemy_minions = self._build_enemy_minion_states(player_id)
        combo_hand, direct_prefix, direct_face, combo_mana, direct_mana, direct_raw = (
            self._no_taunt_direct_face_setup(
                hand_spells, available_mana,
                spell_mult=spell_mult, defender_shield=defender_shield,
                player_id=player_id, opp_taunts=opp_taunts,
            )
        )
        sequences = self._enumerate_spells_for_search(
            combo_hand, combo_mana,
            enemy_minions=base_enemy_minions,
            fighters=fighters,
            spell_mult=spell_mult,
            defender_shield=defender_shield,
            player_id=player_id,
        )
        # 乐观上界降序；次键：确定优先于随机、短优先
        sequences = sorted(
            sequences,
            key=lambda seq: (
                -self._estimate_combo_line_upper(
                    seq, fighters,
                    player_id=player_id, spell_mult=spell_mult,
                    defender_shield=defender_shield,
                    extra_spell_face=direct_face,
                ),
                1 if self._line_needs_random(seq, fighters) else 0,
                len(seq),
            ),
        )
        charges = hand_charges or []
        fighter_atk = sum(
            f.get("atk", 0) * f.get("attacks_left", 0)
            for f in fighters
            if f.get("health", 0) > 0
        )
        # 有嘲讽且需穷举交换时保留 attack_first；无嘲讽但有法术时也在循环内按序列决定
        search_orders = ("spell_first", "attack_first")

        best_total = 0
        best_board = 0
        best_weapon_board = 0
        best_spell_face = 0
        best_battlecry_face = 0
        best_hero_power_face = 0
        best_hero_buff_face = 0
        best_lifesteal_heal = 0
        best_deathrattle_armor = 0
        best_note = ""
        best_seq: List = []
        best_plan: Optional[SpellTargetPlan] = None
        best_prob: Optional[float] = None
        best_order = "spell_first"
        best_hp_name: Optional[str] = None
        best_mana_spent = 0
        best_score = -1.0
        # Overlay 场攻分项：取最高总伤（含法术），与连招择优（已斩杀时更短更省）分离
        display_total = 0
        display_board = 0
        display_weapon_board = 0
        display_spell_face = 0
        display_battlecry_face = 0
        display_hero_power_face = 0
        display_hero_buff_face = 0
        display_note = ""
        display_score = -1.0
        display_seq: List = []
        display_plan: Optional[SpellTargetPlan] = None
        display_order = "spell_first"
        display_hp_name: Optional[str] = None
        display_mana_spent = 0
        seen_fp: set = set()
        hero_hp = self._my_hero_hp_for_spells()
        local_id = self.game_state.local_player_id
        mana_for_spells = max(0, available_mana - direct_mana)
        hp_budget = self._hero_power_mana_budget(available_mana, mana_for_spells)
        from .damaged_spell_power import (
            hand_has_damaged_spellpower_card,
            has_undamaged_spellpower_on_fighters,
        )
        hp_modes: List[Tuple[bool, str]] = [(False, "face")]
        if has_usable_hero_power(
            self.game_state, player_id, hp_budget,
            next_turn=self._hero_power_next_turn(),
        ):
            hp_modes.append((True, "face"))
            if (
                has_undamaged_spellpower_on_fighters(fighters)
                or hand_has_damaged_spellpower_card(self.game_state, player_id)
            ):
                hp_modes.append((True, "setup"))

        for seq in sequences:
            if self._lethal_budget_expired():
                break
            if seq and min(c for _, c, _ in seq) > combo_mana:
                continue
            # 已有确定性斩杀：不再跑夕阳漫射等随机线的 MC（浪费且会污染步骤展示）
            if (
                effective_hp > 0
                and best_total >= effective_hp
                and best_seq is not None
                and (
                    not self._line_needs_random(best_seq, fighters)
                    or best_order == "spell_mid_attack"
                )
                and self._line_needs_random(seq, fighters)
            ):
                continue
            # Combo 层乐观上界剪枝：不可能超过当前最优则跳过。
            # 该上界不含英雄技能，有可用技能时留给下面逐线（含技能伤害）的剪枝。
            has_hp_mode = any(u for u, _ in hp_modes)
            prune_floor = self._upper_prune_floor(best_total, effective_hp)
            if prune_floor > 0 and not has_hp_mode:
                upper0 = self._estimate_combo_line_upper(
                    seq, fighters,
                    player_id=player_id, spell_mult=spell_mult,
                    defender_shield=defender_shield,
                    extra_spell_face=direct_face,
                )
                if upper0 < prune_floor:
                    continue

            full_seq = seq + direct_prefix
            # 无对手嘲讽时，若仍有解场/直伤法术，须比较先攻后法（地狱烈焰等会先伤己方随从）
            if not opp_taunts and not full_seq:
                search_orders = ("spell_first",)
            elif not opp_taunts:
                search_orders = ("spell_first", "attack_first")
            elif opp_taunts and hand_spells and (
                (pure_immediate <= 0 and fighter_atk <= 2) or len(hand_spells) >= 5
            ):
                search_orders = ("spell_first",)
            else:
                search_orders = ("spell_first", "attack_first")

            for use_hp, hp_mode in hp_modes:
                line_fighters, line_mana, hp_name, hp_res, line_enemy = (
                    self._prepare_line_with_hero_power(
                        fighters, player_id, hp_budget, use_hp=use_hp,
                        defender_shield=defender_shield,
                        enemy=base_enemy_minions,
                        hp_mode=hp_mode,
                    )
                )
                if use_hp and not hp_name:
                    continue
                inline_hp_step = None
                if use_hp and hp_name and hp_mode == "face":
                    row = usable_hero_power(
                        self.game_state, player_id, hp_budget,
                        next_turn=self._hero_power_next_turn(),
                    )
                    if row is not None and hero_power_should_inline_in_sequence(row[1]):
                        # 点伤技能并入序列末尾，保留换血/解嘲后再点的顺序
                        _hp_ent, hp_defn, hp_cost = row
                        inline_hp_step = (hp_defn, hp_cost, _hp_ent)
                        line_fighters = _clone_combat_states(fighters)
                        line_enemy = _clone_combat_states(base_enemy_minions)
                        # 技能作为序列里的一步，会在序列结算时自己扣费；这里再扣会扣两次，
                        # 「光速抢购(4)+火冲(2)」在 6 费时被当成买不起火冲。
                        line_mana = mana_for_spells
                        hp_res = SpellApplyResult()
                if use_hp and hp_name and inline_hp_step is None:
                    if self.is_opponent_turn():
                        row = usable_hero_power(
                            self.game_state, player_id, hp_budget,
                            next_turn=self._hero_power_next_turn(),
                        )
                        hp_cost = row[2] if row else 0
                        line_mana = max(0, available_mana - direct_mana - hp_cost)
                elif inline_hp_step is None:
                    line_mana = mana_for_spells
                hp_direct = hp_res.direct_face_damage
                # 火冲等打脸破盾后，后续法术/场面按无盾结算；直伤前缀改用原始伤害
                line_shield = defender_shield
                line_direct = direct_face
                if (
                    use_hp and hp_mode == "face" and inline_hp_step is None
                    and hp_res.broke_enemy_hero_shield
                ):
                    line_shield = False
                    line_direct = direct_raw
                # 英雄技能对随从的伤害须保留到后续法术/攻击模拟
                line_base_enemy = (
                    line_enemy if (use_hp and inline_hp_step is None) else base_enemy_minions
                )
                line_seq = list(seq) + ([inline_hp_step] if inline_hp_step else [])
                line_full_seq = line_seq + direct_prefix
                prune_floor = self._upper_prune_floor(best_total, effective_hp)
                if prune_floor > 0:
                    line_upper = self._estimate_combo_line_upper(
                        line_seq, line_fighters,
                        player_id=player_id, spell_mult=spell_mult,
                        defender_shield=line_shield,
                        hp_direct=hp_direct, extra_spell_face=line_direct,
                    )
                    if line_upper < prune_floor:
                        continue

                def sim_attack_first(
                    _lf=line_fighters, _lm=line_mana, _hd=hp_direct,
                    _ls=line_shield, _ld=line_direct, _le=line_base_enemy,
                    _lsq=line_seq,
                ) -> Tuple[int, int, int, int, int, int, int]:
                    return self._simulate_line_outcome(
                        _le, _lf, _lsq, "attack_first",
                        spell_mult=spell_mult, defender_shield=_ls,
                        rng=None,
                        available_mana=_lm, hand_charges=charges, hp_direct=_hd,
                        extra_spell_face=_ld,
                    )

                if not line_seq:
                    candidates = [
                        (order, self._simulate_line_outcome(
                            line_base_enemy, line_fighters, line_seq, order,
                            spell_mult=spell_mult, defender_shield=line_shield,
                            available_mana=line_mana, hand_charges=charges,
                            hp_direct=hp_direct, extra_spell_face=line_direct,
                        ))
                        for order in search_orders
                    ]
                elif self._sequence_sim_needs_mc(line_seq, line_fighters):
                    mid_forced = False
                    if (
                        sequence_needs_mid_attack_interleave(line_seq)
                        and opp_taunts
                        and self._board_minion_attack_eids(line_fighters)
                    ):
                        mid_out, mid_det = self._simulate_spell_mid_attack_outcome(
                            line_base_enemy, line_fighters, line_seq,
                            spell_mult=spell_mult, defender_shield=line_shield,
                            available_mana=line_mana, hand_charges=charges,
                            hp_direct=hp_direct, extra_spell_face=line_direct,
                        )
                        if (
                            mid_det
                            and effective_hp > 0
                            and mid_out[0] >= effective_hp
                        ):
                            candidates = [("spell_mid_attack", mid_out)]
                            mid_forced = True
                    if not mid_forced:
                        mc_orders = list(search_orders)
                        mc_trials = self._mc_trials_for_budget(OVERLAY_MC_TRIALS)
                        best_order, sf = self._simulate_random_line_mc_best(
                            line_base_enemy, line_fighters, line_seq, mc_orders,
                            spell_mult=spell_mult, defender_shield=line_shield,
                            available_mana=line_mana, hand_charges=charges,
                            hp_direct=hp_direct, extra_spell_face=line_direct,
                            trials=mc_trials,
                        )
                        candidates = [(best_order, sf)]
                else:
                    seq_key = tuple(
                        (d, c, card.entity_id if card else None)
                        for d, c, card in line_seq
                    )
                    reused_enum = False
                    if (
                        not use_hp
                        and inline_hp_step is None
                        and line_shield == defender_shield
                        and seq_key in self._enum_apply_cache
                    ):
                        snap = self._enum_apply_cache[seq_key]
                        enemy = _clone_combat_states(snap["enemy"])
                        fs = _clone_combat_states(snap["fighters"])
                        spell_res = deepcopy(snap["spell_res"])
                        enum_fp = snap.get("fp")
                        cached_mana = snap.get("mana_left")
                        live_fp = spell_sequence_transposition_key(
                            enemy, fs, spell_res,
                            hero_hp=None, mana_left=cached_mana,
                        )
                        # 仅当缓存按相同法力预算结算时才复用（含星体平衡衍生星火等）
                        if enum_fp is not None and live_fp == enum_fp:
                            from .spell_board import spell_sequence_mana_left

                            expected_mana = spell_sequence_mana_left(
                                line_seq, line_mana,
                            )
                            if (
                                line_mana is None
                                or (
                                    cached_mana is not None
                                    and expected_mana is not None
                                    and int(cached_mana) == int(expected_mana)
                                )
                            ):
                                mana_end = (
                                    expected_mana if expected_mana is not None
                                    else cached_mana
                                )
                                hp_end = hero_hp
                                if hp_end is not None:
                                    hp_end = (
                                        hp_end
                                        - int(getattr(spell_res, "self_hero_damage", 0) or 0)
                                        + int(getattr(spell_res, "self_hero_heal", 0) or 0)
                                    )
                                reused_enum = True
                    if not reused_enum:
                        enemy = _clone_combat_states(line_base_enemy)
                        fs = _clone_combat_states(line_fighters)
                        spell_res, hp_end, mana_end = apply_spell_sequence_with_meta(
                            enemy, fs, line_seq, spell_mult=spell_mult,
                            enemy_shield=line_shield,
                            gs=self.game_state, player_id=local_id,
                            hero_hp=hero_hp, mana_budget=line_mana,
                            next_turn_preview=self._hero_power_next_turn(),
                            inline_hero_power_used=use_hp,
                        )
                    mana_end, refresh_direct = self._reapply_hero_powers_after_refresh(
                        fs, mana_end, defender_shield=line_shield, enemy=enemy,
                        refresh_count=int(getattr(spell_res, "refresh_hero_powers", 0) or 0),
                    )
                    line_hp_direct = hp_direct + refresh_direct
                    if line_direct:
                        spell_res.direct_face_damage += line_direct
                    after_shield = (
                        False if spell_res.broke_enemy_hero_shield else line_shield
                    )
                    fp = (
                        use_hp,
                        spell_sequence_transposition_key(
                            enemy, fs, spell_res, hero_hp=hp_end, mana_left=mana_end,
                        ),
                        # 随机线：默认结算下「凋零打击」等可能是空操作，终态与不打它相同，
                        # 但指定非嘲讽目标后结果不同——按用到的手牌区分，别被当成重复剪掉
                        (
                            tuple(sorted(
                                getattr(c, "entity_id", None) or 0 for _d, _c, c in line_seq
                            ))
                            if self._line_needs_random(line_seq, line_fighters) else ()
                        ),
                    )
                    if fp in seen_fp:
                        continue
                    # 含「买不起而空过」的牌：结果可能被法力校验丢弃，不能用它的指纹挡掉合法子序列
                    if not spell_sequence_has_unaffordable(line_seq, line_mana):
                        seen_fp.add(fp)
                    sf = self._spell_first_face_from_state(
                        enemy, fs, spell_res, mana_end, charges, after_shield,
                        line_hp_direct,
                        hero_hp_after_spells=hp_end,
                    )
                    candidates = [("spell_first", sf)]
                    if "attack_first" in search_orders:
                        af = sim_attack_first()
                        total_af, _, _, _, _, _, _, _, _ = self._unpack_face_outcome(af)
                        total_sf, _, _, _, _, _, _, _, _ = self._unpack_face_outcome(sf)
                        if total_af > total_sf:
                            candidates = [("attack_first", af)]
                    if sequence_needs_attack_interleave(line_seq):
                        fi = self._simulate_attack_interleaved_outcome(
                            line_base_enemy, line_fighters, line_seq,
                            spell_mult=spell_mult, defender_shield=line_shield,
                            available_mana=line_mana, hand_charges=charges,
                            hp_direct=hp_direct,
                        )
                        candidates.append(("attack_interleaved", fi))

                # 有「随机打敌方随从」收益时：指向性法术也试非嘲讽目标（每个目标一条候选线）
                target_variants: List[Tuple[str, Any, SpellTargetPlan]] = []
                if self._line_needs_random(line_seq, line_fighters):
                    for plan in self._target_plan_variants(
                        line_seq, line_base_enemy, line_fighters,
                        spell_mult=spell_mult, defender_shield=line_shield,
                        available_mana=line_mana, hero_hp=hero_hp,
                    ):
                        if self._lethal_budget_expired():
                            break
                        with spell_target_plan(plan):
                            # 与基础线一致：先攻后法只有确定性总伤更高时才取代先法后攻，
                            # 每个方案只对一种顺序跑 MC
                            v_best = None
                            for v_order in ("spell_first", "attack_first"):
                                if v_order != "spell_first" and v_order not in search_orders:
                                    continue
                                v_out = self._simulate_line_outcome(
                                    line_base_enemy, line_fighters, line_seq, v_order,
                                    spell_mult=spell_mult, defender_shield=line_shield,
                                    rng=None, available_mana=line_mana,
                                    hand_charges=charges, hp_direct=hp_direct,
                                    extra_spell_face=line_direct,
                                )
                                if v_best is None or v_out[0] > v_best[1][0]:
                                    v_best = (v_order, v_out)
                            if v_best is not None:
                                target_variants.append((v_best[0], v_best[1], plan))
                # 一旦比较目标方案，同一条线的所有候选都按 MC 分布打分，才可比
                compare_by_mc = bool(target_variants)

                note_hp_name = None if inline_hp_step else (hp_name if use_hp else None)
                for cand in list(candidates) + target_variants:
                    order, outcome = cand[0], cand[1]
                    cand_plan = cand[2] if len(cand) > 2 else None
                    line_random = (
                        (
                            self._sequence_sim_needs_mc(line_seq, line_fighters)
                            or compare_by_mc
                        )
                        and order != "spell_mid_attack"
                    )
                    (
                        total, minion_face, weapon_face, spell_face,
                        hero_power_face, hero_buff_face, line_ls, line_armor,
                        battlecry_face,
                    ) = self._unpack_face_outcome(outcome)
                    if total <= 0 and opp_taunts and not line_random:
                        continue
                    cand_prob: Optional[float] = None
                    if line_random:
                        with spell_target_plan(cand_plan):
                            mc_stats = self._run_mc_line_stats(
                                line_base_enemy, line_fighters, line_seq, order,
                                spell_mult=spell_mult, defender_shield=line_shield,
                                available_mana=line_mana, hand_charges=charges,
                                trials=self._mc_trials_for_budget(OVERLAY_MC_TRIALS),
                                hp_direct=hp_direct,
                                extra_spell_face=line_direct,
                            )
                        score = mc_stats.mean
                        if mc_stats.trials > 0:
                            cand_prob = mc_stats.lethal_hits / mc_stats.trials
                    else:
                        score = float(
                            total - max(0, line_ls) - max(0, line_armor),
                        )
                        if effective_hp > 0:
                            cand_prob = 1.0 if total >= effective_hp else 0.0

                    cand_mana = self._estimate_line_mana_spent(
                        player_id, available_mana,
                        seq=line_full_seq,
                        hero_power_name=note_hp_name,
                        hand_charges=charges,
                    )
                    if not self._overlay_line_mana_ok(
                        player_id, available_mana,
                        seq=line_full_seq,
                        use_hp=use_hp,
                        hero_power_name=hp_name if use_hp else None,
                        hand_charges=charges,
                    ):
                        continue
                    if self._prefer_spell_line(
                        score, best_score, line_full_seq, best_seq, fighters, order, best_order,
                        effective_hp=effective_hp,
                        cand_total=total,
                        best_total_int=best_total,
                        cand_mana=cand_mana,
                        best_mana=best_mana_spent,
                        cand_lifesteal=line_ls,
                        cand_armor=line_armor,
                        best_lifesteal=best_lifesteal_heal,
                        best_armor=best_deathrattle_armor,
                        cand_prob=cand_prob,
                        best_prob=best_prob,
                    ):
                        best_score = score
                        best_prob = cand_prob
                        best_plan = cand_plan
                        best_total = total
                        best_board = minion_face
                        best_weapon_board = weapon_face
                        best_spell_face = spell_face
                        best_battlecry_face = battlecry_face
                        best_hero_power_face = hero_power_face
                        best_hero_buff_face = hero_buff_face
                        best_lifesteal_heal = line_ls
                        best_deathrattle_armor = line_armor
                        best_note = self._format_spell_note(
                            line_full_seq, spell_mult, order, hand_charges=charges,
                            available_mana=available_mana,
                            hero_power_name=note_hp_name,
                        )
                        best_seq = line_full_seq
                        best_order = order
                        best_hp_name = hp_name
                        best_mana_spent = self._estimate_line_mana_spent(
                            player_id, available_mana,
                            seq=line_full_seq,
                            hero_power_name=note_hp_name,
                            hand_charges=charges,
                        )

                    if line_random:
                        if score > display_score:
                            display_score = score
                        # 随机线 MC 分数更高时，勿用较低的确定性 total 覆盖动情狂想曲等已算清的更高伤
                        if total > display_total:
                            display_total = total
                            display_board = minion_face
                            display_weapon_board = weapon_face
                            display_spell_face = spell_face
                            display_battlecry_face = battlecry_face
                            display_hero_power_face = hero_power_face
                            display_hero_buff_face = hero_buff_face
                            display_seq = line_full_seq
                            display_plan = cand_plan
                            display_order = order
                            display_hp_name = hp_name
                            display_mana_spent = cand_mana
                            display_note = self._format_spell_note(
                                line_full_seq, spell_mult, order, hand_charges=charges,
                                available_mana=available_mana,
                                hero_power_name=note_hp_name,
                            )
                    elif total > display_total or (
                        total == display_total
                        and (
                            spell_face > display_spell_face
                            or hero_buff_face > display_hero_buff_face
                            # 同分且法术不增伤：更短序列（避免空场误伤牌抢展示）
                            or (
                                spell_face == display_spell_face
                                and hero_buff_face == display_hero_buff_face
                                and len(line_full_seq) < len(display_seq)
                            )
                        )
                    ):
                        display_total = total
                        display_board = minion_face
                        display_weapon_board = weapon_face
                        display_spell_face = spell_face
                        display_battlecry_face = battlecry_face
                        display_hero_power_face = hero_power_face
                        display_hero_buff_face = hero_buff_face
                        display_seq = line_full_seq
                        display_plan = cand_plan
                        display_order = order
                        display_hp_name = hp_name
                        display_mana_spent = cand_mana
                        display_note = self._format_spell_note(
                            line_full_seq, spell_mult, order, hand_charges=charges,
                            available_mana=available_mana,
                            hero_power_name=note_hp_name,
                        )

        # 主搜索（整段先法后攻 / 先攻后法）没找到确定斩杀：限时（设置项，默认 3 秒）试任意穿插顺序
        self._overlay_free_interleave_labels = []
        best_sure = (
            effective_hp > 0
            and best_total >= effective_hp
            and (best_prob is None or best_prob >= 1.0)
        )
        if not best_sure and not self._lethal_budget_expired():
            fi_line = self._try_free_interleave(
                hand_spells=hand_spells,
                sequences=sequences,
                fighters=fighters,
                base_enemy_minions=base_enemy_minions,
                spell_mult=spell_mult,
                defender_shield=defender_shield,
                available_mana=available_mana,
                charges=charges,
                effective_hp=effective_hp,
                hero_hp=hero_hp,
                player_id=player_id,
                hp_budget=hp_budget,
                direct_face=direct_face,
            )
            if fi_line is not None:
                from .free_interleave import ORDER_FREE_INTERLEAVE

                (
                    total, minion_face, weapon_face, spell_face,
                    hero_power_face, hero_buff_face, line_ls, line_armor,
                    battlecry_face,
                ) = self._unpack_face_outcome(fi_line.outcome)
                note = self._format_free_interleave_note(fi_line)
                best_score = float(total - max(0, line_ls) - max(0, line_armor))
                best_prob = 1.0
                best_plan = None
                best_total = display_total = total
                best_board = display_board = minion_face
                best_weapon_board = display_weapon_board = weapon_face
                best_spell_face = display_spell_face = spell_face
                best_battlecry_face = display_battlecry_face = battlecry_face
                best_hero_power_face = display_hero_power_face = hero_power_face
                best_hero_buff_face = display_hero_buff_face = hero_buff_face
                best_lifesteal_heal = line_ls
                best_deathrattle_armor = line_armor
                best_note = display_note = note
                best_seq = display_seq = list(fi_line.seq)
                best_order = display_order = ORDER_FREE_INTERLEAVE
                best_hp_name = display_hp_name = None
                display_plan = None
                best_mana_spent = display_mana_spent = self._estimate_line_mana_spent(
                    player_id, available_mana, seq=best_seq,
                    hero_power_name=None, hand_charges=charges,
                )
                display_score = best_score
                # 已不在 direct_prefix 结构里：整条线就是 best_seq
                direct_face = 0
                direct_prefix = []
                direct_mana = 0
                self._overlay_free_interleave_labels = list(fi_line.labels)

        floor_total, floor_board, floor_weapon, floor_hp = (
            self._overlay_board_floor_outcome(
                pure_immediate=pure_immediate,
                player_id=player_id,
                defender_shield=defender_shield,
                fighters=fighters,
                base_enemy_minions=base_enemy_minions,
                available_mana=available_mana,
            )
        )
        if floor_total > display_total:
            display_total = floor_total + floor_hp
            display_board = floor_board
            display_weapon_board = floor_weapon
            display_hero_power_face = floor_hp
            display_score = float(floor_total)
            if not display_note and self.is_opponent_turn():
                names = end_turn_names_on_board(
                    self.game_state.get_board(player_id),
                    game_state=self.game_state,
                    player_id=player_id,
                )
                if names:
                    display_note = f"下回合+{'+'.join(names)}"

        if (
            display_total > 0
            and display_hero_power_face > 0
            and display_hp_name
            # 技能已并入序列时序列计费已含技能费，不能再加一次
            and not self._seq_has_inline_hero_power(display_seq)
        ):
            spell_mana = self._estimate_line_mana_spent(
                player_id, available_mana,
                seq=display_seq,
                hero_power_name=None,
                hand_charges=charges,
            )
            row = usable_hero_power(
                self.game_state, player_id, available_mana,
                next_turn=self._hero_power_next_turn(),
            )
            hp_cost = row[2] if row else 0
            if spell_mana + hp_cost > available_mana:
                display_total -= display_hero_power_face
                display_hero_power_face = 0
                display_hp_name = None
                display_mana_spent = spell_mana

        timed_out = self._lethal_budget_expired()

        if best_total > 0 or best_score > 0:
            self._overlay_lifesteal_heal = best_lifesteal_heal
            self._overlay_deathrattle_armor = best_deathrattle_armor
            self._overlay_direct_face = direct_face
            self._overlay_direct_prefix = direct_prefix
            self._overlay_direct_mana = direct_mana
            # 最优线或峰值线含随机时，展示最优线：它是按「能斩比斩杀概率、斩不了比平均伤害」
            # 选出的（如「凋零打击 → 5/5 + 幼龙」），不能被峰值更高、但概率/均值更低的随机线
            # （21 伤 50%）或夕阳漫射盖掉。两条都确定时仍展示最大值
            # （炽热火炭+愤怒之锤+绝望哀歌 15 不应因哀歌+锤 13 已斩而显示 13）。
            # 只看「出牌序列本身」的随机（随机法术、打出棘嗣幼龙等）；场上已有的随机来源
            # （食人魔帮歹徒误击等）两条线一样，不影响取舍，仍应展示最大值。
            use_display = display_total > 0 and not (
                self._sequence_sim_needs_mc(display_seq, [])
                or self._sequence_sim_needs_mc(best_seq, [])
            )
            show_total = display_total if use_display else best_total
            show_board = display_board if use_display else best_board
            show_weapon = display_weapon_board if use_display else best_weapon_board
            show_spell = display_spell_face if use_display else best_spell_face
            show_battlecry = display_battlecry_face if use_display else best_battlecry_face
            show_hp = display_hero_power_face if use_display else best_hero_power_face
            show_buff = display_hero_buff_face if use_display else best_hero_buff_face
            show_seq = display_seq if use_display else best_seq
            show_order = display_order if use_display else best_order
            show_hp_name = display_hp_name if use_display else best_hp_name
            show_mana_spent = display_mana_spent if use_display else best_mana_spent
            show_note = display_note if use_display else best_note
            show_plan = display_plan if use_display else best_plan
            # 重放 MC / 展示步骤须用同一套指定目标，否则分布与推荐对不上
            self._overlay_best_target_plan = show_plan
            with spell_target_plan(show_plan):
                overlay_face = self._apply_overlay_stats_from_best_line(
                    pure_immediate=pure_immediate,
                    pure_et=pure_et,
                    best_board=show_board,
                    best_weapon_board=show_weapon,
                    best_spell_face=show_spell,
                    best_battlecry_face=show_battlecry,
                    best_total=show_total,
                    best_hero_power_face=show_hp,
                    best_hero_buff_face=show_buff,
                    best_seq=show_seq,
                    best_order=show_order,
                    base_enemy_minions=base_enemy_minions,
                    fighters=fighters,
                    spell_mult=spell_mult,
                    defender_shield=defender_shield,
                    effective_hp=effective_hp,
                    available_mana=available_mana,
                    charges=charges,
                    board_view=board_view,
                    player_id=player_id,
                    opp_taunts=opp_taunts,
                    ignore_budget=timed_out,
                    hero_power_name=show_hp_name,
                )
            self._overlay_best_seq = show_seq
            self._overlay_best_order = show_order
            self._overlay_best_hp_name = show_hp_name
            self._overlay_mana_spent = show_mana_spent
            if timed_out:
                return overlay_face if overlay_face > 0 else 0, "计算超时"
            return overlay_face, show_note

        # 回退：纯随从交换 / 无法术场攻
        fb, enemy_after, board_part_hint = self._best_fallback_board_line(
            board_view, player_id, opp_taunts, defender_shield,
        )
        self._overlay_lifesteal_heal = 0
        self._overlay_deathrattle_armor = (
            sim_armor_gain(enemy_after or []) + sim_hero_heal(enemy_after or [])
        )

        mc_max, prob, top_outcomes, board_part = self._monte_carlo_pure_board_end_turn(
            fb, enemy_after, defender_shield, effective_hp,
        )
        floor_total, floor_board, floor_weapon, floor_hp = (
            self._overlay_board_floor_outcome(
                pure_immediate=pure_immediate,
                player_id=player_id,
                defender_shield=defender_shield,
                fighters=fighters,
                base_enemy_minions=base_enemy_minions,
                available_mana=available_mana,
            )
        )
        if floor_total > mc_max:
            mc_max = floor_total
            board_part = floor_board
            weapon_part = floor_weapon
            hp_part = floor_hp
        else:
            weapon_part = 0
            hp_part = 0
        uses_random = end_turn_uses_random(
            self.game_state.get_board(player_id),
        )
        self._reset_overlay_board_breakdown(
            pure_immediate, board_part, 0, mc_max,
            weapon_board=weapon_part,
            hero_power_face=hp_part,
            mc_max=mc_max, lethal_prob=prob,
            uses_random=uses_random, top_outcomes=top_outcomes,
        )
        self._overlay_best_seq = []
        self._overlay_best_hp_name = None
        return mc_max, ""

    def _finale_filler_note(self, seq, available_mana, hero_power_name) -> str:
        """压轴要花光法力：说明先用什么垫费（无战吼小随从 / 英雄技能）。"""
        from .spell_board import finale_filler_label, finale_gap_plan

        mana = int(available_mana)
        gs = self.game_state
        local = gs.local_player_id
        if hero_power_name and local is not None:
            from .hero_power_board import usable_hero_power

            row = usable_hero_power(gs, local, mana, next_turn=self._hero_power_next_turn())
            if row is not None:
                mana -= int(row[2] or 0)
        before = LethalChecker._mana_after_spell_sequence(seq[:-1], mana)
        gap = (before or 0) - int(seq[-1][1] or 0)
        if gap <= 0 or local is None:
            return ""
        plan = finale_gap_plan(
            gs, local, gap, seq, [], set(), seq[-1][2],
            hero_power_free=not hero_power_name, next_turn=self._hero_power_next_turn(),
        )
        if not plan:
            return f"(先垫{gap}费再压轴)"
        return f"(先用{finale_filler_label(plan)}垫{gap}费再压轴)"

    def _format_spell_note(
        self,
        seq,
        spell_mult: int = 1,
        order: str = "spell_first",
        *,
        hand_charges: Optional[List] = None,
        available_mana: Optional[int] = None,
        hero_power_name: Optional[str] = None,
    ) -> str:
        parts: List[str] = []
        if hero_power_name:
            parts.append(f"技能:{hero_power_name}")
        if seq:
            names = "+".join(d.name for d, _, _ in seq)
            from .spell_board import FINALE_GAP_FILL_IDS, _spell_card_id, card_has_finale
            last_card = seq[-1][2]
            if (
                available_mana is not None and card_has_finale(last_card)
                and _spell_card_id(last_card) in FINALE_GAP_FILL_IDS
            ):
                names += self._finale_filler_note(seq, available_mana, hero_power_name)
            parts.append(f"法术:{names}")
        if hand_charges and available_mana is not None:
            mana_left = LethalChecker._mana_after_spell_sequence(seq, available_mana)
            playable = []
            budget = mana_left
            local = self.game_state.local_player_id
            for entity, cost, atk in sorted(hand_charges, key=lambda x: -x[2]):
                if cost <= budget:
                    if local is not None:
                        playable.append(
                            format_hand_charge_label(
                                self.game_state, local, entity, atk, prefix="",
                            )
                        )
                    else:
                        playable.append(f"{atk}攻冲锋")
                    budget -= cost
            if playable:
                parts.append("手牌冲锋:" + "+".join(playable))
        if not parts:
            return ""
        note = " ".join(parts)
        if spell_mult > 1:
            note += " x2埃提耶识"
        note += interleave_note_suffix(seq, order)
        if order not in (
            "attack_interleaved", "faceless_interleaved", "spell_mid_attack",
        ):
            if order == "attack_first":
                note += " 先攻后法"
            else:
                note += " 先法后攻"
        return note

    def _simulate_taunt_clear_from_state(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool,
        *,
        extra_lifesteal_heal: int = 0,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> Tuple[int, int, bool]:
        """从已施法后的模拟状态继续清嘲（写回最优解后的 fighters / 敌方场面）。"""
        if not taunts:
            return self._fighters_face_damage(fighters, defender_shield), extra_lifesteal_heal, True
        if not any(f["attacks_left"] > 0 and f["health"] > 0 for f in fighters):
            return 0, extra_lifesteal_heal, False

        total_face, lifesteal_heal, best_fs, best_board, parts = self._find_best_taunt_clear_full(
            fighters, taunts, defender_shield,
            enemy_board=enemy_board, rng=rng,
        )
        # 供调用方按来源拆分场攻分项（随从/武器/英雄加攻/技能/偷来的随从）
        self._last_taunt_clear_parts = parts if total_face is not None else None
        if total_face is None:
            return 0, extra_lifesteal_heal, False
        if best_fs is not None:
            fighters[:] = best_fs
        if enemy_board is not None and best_board is not None:
            self._apply_sim_board_to_enemy(enemy_board, best_board)
        return total_face, lifesteal_heal + extra_lifesteal_heal, True

    @staticmethod
    def _consume_attacks(fighters: List[dict]) -> None:
        for f in fighters:
            if f["kind"] == "weapon":
                f["attacks_left"] = 0
                f["durability"] = 0
            else:
                f["attacks_left"] = 0

    def _run_attack_phase(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool,
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> Tuple[int, int, List[dict], List[dict]]:
        """
        完整攻击阶段：先消耗所有随从/武器攻击（不在攻击中间插法术）。
        Returns: (打脸伤害, 吸血回血, 攻击后 fighters, 剩余 taunts)
        """
        fs = _clone_combat_states(fighters)
        ts = _clone_combat_states(taunts)

        if not ts:
            face = self._fighters_face_damage(fs, defender_shield)
            self._consume_attacks(fs)
            return face, 0, fs, []

        board = _clone_combat_states(enemy_board if enemy_board is not None else ts)
        face, heal, best_fs, best_board = self._find_best_taunt_clear_state(
            fs, ts, defender_shield, enemy_board=board, rng=rng,
        )
        if face is not None:
            if enemy_board is not None:
                self._apply_sim_board_to_enemy(enemy_board, best_board or board)
            return face, heal, best_fs or [], self._living_taunt_states(best_board or board)

        fs2, _, heal2 = self._exhaust_attacks_on_taunts(
            fs, ts, enemy_board=board, rng=rng,
        )
        if enemy_board is not None:
            self._apply_sim_board_to_enemy(enemy_board, board)
        return 0, heal2, fs2, self._living_taunt_states(board)

    def _mask_fighter_attacks(
        self, fighters: List[dict], allowed_eids: Set[int],
    ) -> Tuple[List[dict], dict]:
        """仅 allowed_eids 保留 attacks_left，其余暂存为 0。返回 (fighters, 还原表)。"""
        saved: dict = {}
        for f in fighters:
            eid = f.get("entity_id")
            if eid is None:
                continue
            saved[eid] = f.get("attacks_left", 0)
            if eid not in allowed_eids:
                f["attacks_left"] = 0
        return fighters, saved

    @staticmethod
    def _restore_fighter_attacks(fighters: List[dict], saved: dict) -> None:
        for f in fighters:
            eid = f.get("entity_id")
            if eid is not None and eid in saved:
                f["attacks_left"] = saved[eid]

    @staticmethod
    def _restore_fighter_attacks_except(
        fighters: List[dict], saved: dict, skip_eids: Set[int],
    ) -> None:
        """仅恢复 skip_eids 以外随从的攻击次数（先攻者已消耗攻击）。"""
        for f in fighters:
            eid = f.get("entity_id")
            if eid is not None and eid in saved and eid not in skip_eids:
                f["attacks_left"] = saved[eid]

    def _run_partial_attack_phase(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool,
        *,
        allowed_eids: Set[int],
        consume_allowed_attacks: bool = False,
        enemy_board: Optional[List[dict]] = None,
    ) -> Tuple[int, int, List[dict], List[dict]]:
        """
        仅指定场面随从参与攻击。
        consume_allowed_attacks=False（默认）：先攻后还原攻击次数（无面穿插模拟换怪）。
        consume_allowed_attacks=True：先攻真实消耗攻击次数（法术穿插）。
        enemy_board：完整敌方场面，用于亡语召唤等写回。
        """
        fs = _clone_combat_states(fighters)
        ts = _clone_combat_states(taunts)
        if not allowed_eids:
            return 0, 0, fs, ts
        fs, saved = self._mask_fighter_attacks(fs, allowed_eids)
        board = _clone_combat_states(enemy_board if enemy_board is not None else taunts)
        face, heal, fs_out, ts_out = self._run_attack_phase(
            fs, ts, defender_shield, enemy_board=board,
        )
        if enemy_board is not None:
            self._apply_sim_board_to_enemy(enemy_board, board)
        if consume_allowed_attacks:
            self._restore_fighter_attacks_except(fs_out, saved, allowed_eids)
        else:
            self._restore_fighter_attacks(fs_out, saved)
        return face, heal, fs_out, ts_out

    def _optimal_partial_state_before_battlecry(
        self,
        enemy: List[dict],
        fighters: List[dict],
        allowed_eids: Set[int],
        seq: List,
        *,
        spell_mult: int,
        defender_shield: bool,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
    ) -> Tuple[List[dict], List[dict]]:
        """
        战吼 AOE 穿插（入侵者 / 碉堡中士等）：枚举允许先攻随从的所有解嘲分配，
        按「先攻 → 打出序列（含战吼）→ 再解嘲/打脸」选最优场面。
        """
        hero_hp = self._my_hero_hp_for_spells()
        charges = hand_charges or []
        best_enemy = _clone_combat_states(enemy)
        best_fs = _clone_combat_states(fighters)
        best_total = -1

        def _board_face_after_sequence(enemy_state: List[dict], fs_state: List[dict]) -> Tuple[int, int]:
            spell_res = apply_spell_sequence(
                enemy_state, fs_state, seq, spell_mult=spell_mult,
                enemy_shield=defender_shield,
                gs=self.game_state, player_id=self.game_state.local_player_id,
                hero_hp=hero_hp, mana_budget=available_mana,
                next_turn_preview=self._hero_power_next_turn(),
            )
            mana_left = self._mana_after_spell_sequence(seq, available_mana)
            fs_eval = _clone_combat_states(fs_state)
            self._add_playable_hand_charges(fs_eval, charges, mana_left)
            taunts2 = self._living_taunt_states(enemy_state)
            if taunts2:
                board_face, _, can_clear = self._simulate_taunt_clear_from_state(
                    fs_eval, taunts2, defender_shield,
                    extra_lifesteal_heal=spell_res.opponent_lifesteal_heal,
                    enemy_board=enemy_state,
                )
                if not can_clear:
                    board_face = 0
            else:
                board_face = self._fighters_face_damage(fs_eval, defender_shield)
            return board_face + spell_res.direct_face_damage, board_face

        def _evaluate(enemy_state: List[dict], fs_state: List[dict]) -> None:
            nonlocal best_total, best_enemy, best_fs
            total, _ = _board_face_after_sequence(
                _clone_combat_states(enemy_state),
                _clone_combat_states(fs_state),
            )
            if total > best_total:
                best_total = total
                best_enemy = _clone_combat_states(enemy_state)
                best_fs = _clone_combat_states(fs_state)

        def _dfs(enemy_state: List[dict], fs_state: List[dict], taunts: List[dict]) -> None:
            if self._lethal_budget_expired():
                _evaluate(enemy_state, fs_state)
                return
            has_action = False
            for f in fs_state:
                eid = f.get("entity_id")
                if eid not in allowed_eids:
                    continue
                if f.get("attacks_left", 0) <= 0 or f.get("health", 0) <= 0:
                    continue
                if not taunts:
                    break
                for t in taunts:
                    if t.get("health", 0) <= 0:
                        continue
                    fs2 = _clone_combat_states(fs_state)
                    ts2 = _clone_combat_states(taunts)
                    enemy2 = _clone_combat_states(enemy_state)
                    f2 = next(x for x in fs2 if x.get("entity_id") == eid)
                    t2 = next(x for x in ts2 if x.get("entity_id") == t.get("entity_id"))
                    self._apply_single_attack(
                        f2, t2, enemy_board=enemy2, fighters=fs2,
                    )
                    if self._taunt_is_dead(t2):
                        resolve_minion_death(t2, enemy2, fs2)
                        remove_dead_taunts(ts2)
                        remove_dead_taunts(enemy2)
                    self._sync_taunt_states_after_attack(enemy2, ts2)
                    has_action = True
                    _dfs(enemy2, fs2, self._living_taunt_states(enemy2))
            if not has_action:
                _evaluate(enemy_state, fs_state)

        _dfs(
            _clone_combat_states(enemy),
            _clone_combat_states(fighters),
            self._living_taunt_states(enemy),
        )
        return best_enemy, best_fs

    _optimal_partial_state_before_hostile = _optimal_partial_state_before_battlecry

    def _rush_clear_before_random(
        self, enemy: List[dict], fs: List[dict], seq: List,
        *, rng: Optional[random.Random] = None,
    ) -> None:
        """随机伤害前：本回合不能打脸的突袭随从先撞死对方（非嘲讽）随从，少一个分走随机伤害的目标。

        实战 2027-01-01：意志熔炉召出 3/5 突袭巨人，对手 10 血 + 2 血治疗图腾；
        巨人先撞死图腾，宝石投掷者压轴 10 点随机伤害全部打脸。
        有嘲讽时不动（突袭攻击留给法术后解嘲）。只做能撞死的攻击。
        """
        if not seq or not sequence_uses_random(seq):
            return
        from .combat_sim import unit_is_dormant
        from .deathrattle import remove_dead_taunts

        def _living():
            return [
                m for m in enemy
                if m.get("kind") != "sim_meta" and int(m.get("health", 0) or 0) > 0
                and not unit_is_dormant(m) and not m.get("immune")
            ]

        if self._living_taunt_states(enemy):
            return
        for f in fs:
            if f.get("kind") != "minion" or f.get("can_face"):
                continue
            while int(f.get("attacks_left", 0) or 0) > 0 and int(f.get("health", 0) or 0) > 0:
                atk = int(f.get("atk", 0) or 0)
                if atk <= 0:
                    break
                killable = [
                    m for m in _living()
                    if not m.get("shield") and not m.get("stealth")
                    and (int(m.get("health", 0) or 0) <= atk or f.get("poisonous"))
                ]
                if not killable:
                    break
                target = max(killable, key=lambda m: (
                    int(m.get("health", 0) or 0), int(m.get("atk", 0) or 0),
                ))
                self._apply_single_attack(f, target, enemy_board=enemy, fighters=fs, rng=rng)
                remove_dead_taunts(enemy)

    def _exhaust_rush_on_taunts(
        self, fighters: List[dict], taunts: List[dict],
    ) -> Tuple[List[dict], List[dict], int]:
        """仅突袭随从解嘲讽（当回合不能打脸）。"""
        fs = _clone_combat_states(fighters)
        saved: dict = {}
        for f in fs:
            eid = f.get("entity_id")
            if eid is None:
                continue
            saved[eid] = f.get("attacks_left", 0)
            if not f.get("rush"):
                f["attacks_left"] = 0
        fs_out, ts_out, heal = self._exhaust_attacks_on_taunts(fs, taunts)
        self._restore_fighter_attacks(fs_out, saved)
        return fs_out, ts_out, heal

    def _board_minion_attack_eids(self, fighters: List[dict]) -> List[int]:
        out: List[int] = []
        for f in fighters:
            if f.get("kind") != "minion":
                continue
            if f.get("health", 0) <= 0 or f.get("attacks_left", 0) <= 0:
                continue
            eid = f.get("entity_id")
            if eid is not None:
                out.append(eid)
        return out

    def _attack_interleave_subsets(self, fighters: List[dict]) -> List[Set[int]]:
        eids = self._board_minion_attack_eids(fighters)
        subsets: List[Set[int]] = []
        for r in range(len(eids) + 1):
            for combo in combinations(eids, r):
                subsets.append(set(combo))
        return subsets or [set()]

    def _simulate_attack_interleaved_outcome(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        *,
        spell_mult: int,
        defender_shield: bool,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        hp_direct: int = 0,
    ) -> Tuple[int, int, int, int, int, int]:
        """
        无面 / 战吼 AOE / 法术穿插：枚举「哪些场面随从先攻」→ 打出序列 → 再解嘲/打脸。
        无面：突袭解嘲后非突袭打脸；入侵者/碉堡中士等：战吼后剩余随从解嘲并打脸；
        穿插法术：部分先攻改变场面后再施法（如疯狂药水偷亡语随从）。
        """
        from .interleave_board import (
            sequence_has_interleave_spell,
            sequence_has_pre_play_battlecry,
            sequence_is_faceless_only,
        )

        faceless_only = sequence_is_faceless_only(seq)
        has_pre_play = sequence_has_pre_play_battlecry(seq)
        hero_hp = self._my_hero_hp_for_spells()
        charges = hand_charges or []
        best_total = 0
        best_minion = 0
        best_weapon = 0
        best_spell = 0
        best_hp = 0
        best_hero_buff = 0

        for pre_attack_eids in self._attack_interleave_subsets(fighters):
            enemy = _clone_combat_states(base_enemy_minions)
            fs = _clone_combat_states(fighters)
            taunts = self._living_taunt_states(enemy)
            pre_board_face = 0
            pre_parts = (0, 0, 0, 0)  # (随从, 武器, 英雄加攻, 英雄技能) 法术前已打出的脸
            opp_hp_for_spell = None

            if pre_attack_eids and taunts:
                if faceless_only:
                    _, _, fs, taunts_after = self._run_partial_attack_phase(
                        fs, taunts, defender_shield, allowed_eids=pre_attack_eids,
                        enemy_board=enemy,
                    )
                    self._sync_taunt_states_after_attack(enemy, taunts_after)
                elif has_pre_play:
                    enemy, fs = self._optimal_partial_state_before_battlecry(
                        enemy, fs, pre_attack_eids, seq,
                        spell_mult=spell_mult,
                        defender_shield=defender_shield,
                        available_mana=available_mana,
                        hand_charges=charges,
                    )
                else:
                    _, _, fs, taunts_after = self._run_partial_attack_phase(
                        fs, taunts, defender_shield, allowed_eids=pre_attack_eids,
                        consume_allowed_attacks=True, enemy_board=enemy,
                    )
                    self._sync_taunt_states_after_attack(enemy, taunts_after)
            elif not taunts and sequence_has_interleave_spell(seq):
                if pre_attack_eids:
                    _, _, fs, _ = self._run_partial_attack_phase(
                        fs, [], defender_shield, allowed_eids=pre_attack_eids,
                        consume_allowed_attacks=not faceless_only and not has_pre_play,
                    )
                pre_parts = self._split_fighter_face(fs, defender_shield)
                pre_board_face, _, fs, _ = self._run_attack_phase(
                    fs, [], defender_shield,
                )
                opp_hp_for_spell = self._opponent_hero_hp_after_face_damage(
                    defender_shield, pre_board_face,
                )
            elif pre_attack_eids and not taunts:
                _, _, fs, _ = self._run_partial_attack_phase(
                    fs, [], defender_shield, allowed_eids=pre_attack_eids,
                    consume_allowed_attacks=not faceless_only and not has_pre_play,
                )

            spell_res = apply_spell_sequence(
                enemy, fs, seq, spell_mult=spell_mult,
                enemy_shield=defender_shield,
                gs=self.game_state, player_id=self.game_state.local_player_id,
                hero_hp=hero_hp, mana_budget=available_mana,
                opponent_hero_hp=opp_hp_for_spell,
                next_turn_preview=self._hero_power_next_turn(),
            )
            mana_left = self._mana_after_spell_sequence(seq, available_mana)
            self._add_playable_hand_charges(fs, charges, mana_left)

            spell_face = (
                int(spell_res.direct_face_damage or 0)
                + int(spell_res.battlecry_face_damage or 0)
            )
            taunts2 = self._living_taunt_states(enemy)
            if faceless_only:
                if taunts2:
                    fs, taunts_after, _ = self._exhaust_rush_on_taunts(fs, taunts2)
                    self._sync_taunt_states_after_attack(enemy, taunts_after)
                    if self._living_taunt_states(enemy):
                        if spell_face <= 0 and hp_direct <= 0:
                            total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                                0, 0, 0, 0, 0, 0,
                            )
                        else:
                            total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                                spell_face + hp_direct, 0, 0, spell_face, hp_direct, 0,
                            )
                    else:
                        total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                            self._face_parts_from_fighters(
                                fs, spell_face, hp_direct, defender_shield,
                            )
                        )
                else:
                    total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                        self._face_parts_from_fighters(
                            fs, spell_face, hp_direct, defender_shield,
                        )
                    )
            elif taunts2:
                board_face, _, can_clear = self._simulate_taunt_clear_from_state(
                    fs, taunts2, defender_shield,
                    extra_lifesteal_heal=spell_res.opponent_lifesteal_heal,
                    enemy_board=enemy,
                )
                if not can_clear:
                    if spell_face <= 0 and hp_direct <= 0:
                        total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                            0, 0, 0, 0, 0, 0,
                        )
                    else:
                        total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                            spell_face + hp_direct, 0, 0, spell_face, hp_direct, 0,
                        )
                else:
                    parts = getattr(self, "_last_taunt_clear_parts", None)
                    if parts is not None and sum(parts) == board_face:
                        # 按清嘲搜索记下的来源拆分（偷来的随从计入法术分项）
                        minion_board, weapon_board, hero_buff_board, hp_part, stolen_part = parts
                        spell_face = spell_face + stolen_part
                        hp_face = hp_direct + hp_part
                    else:
                        spell_face = self._spell_face_including_stolen(
                            fs, spell_face, defender_shield,
                        )
                        minion_board = board_face
                        weapon_board = 0
                        hero_buff_board = 0
                        hp_face = hp_direct
                    total = (
                        minion_board + weapon_board + hero_buff_board
                        + spell_face + hp_face
                    )
            else:
                total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                    self._face_parts_from_fighters(
                        fs, spell_face, hp_direct, defender_shield,
                    )
                )

            if pre_board_face > 0:
                # 法术前的打脸按来源计入分项（旧实现整笔记入英雄加攻，随从分项显示 0）
                total += pre_board_face
                pre_minion, pre_weapon, pre_hero_buff, pre_hp = pre_parts
                if pre_minion + pre_weapon + pre_hero_buff + pre_hp != pre_board_face:
                    # 拆分与实际攻击结算不一致（攻击触发等）：差额记入随从
                    pre_minion = max(
                        0, pre_board_face - pre_weapon - pre_hero_buff - pre_hp,
                    )
                minion_board += pre_minion
                weapon_board += pre_weapon
                hero_buff_board += pre_hero_buff
                hp_face += pre_hp

            total, minion_board, weapon_board, spell_face, hp_face, hero_buff_board = (
                self._apply_end_turn_face(
                    enemy, defender_shield, total,
                    minion_board, weapon_board, spell_face, hp_face,
                    hero_buff_board=hero_buff_board,
                )
            )
            if total > best_total:
                best_total = total
                best_minion = minion_board
                best_weapon = weapon_board
                best_spell = spell_face
                best_hp = hp_face
                best_hero_buff = hero_buff_board

        return best_total, best_minion, best_weapon, best_spell, best_hp, best_hero_buff

    def _simulate_spell_mid_attack_outcome(
        self,
        base_enemy_minions: List[dict],
        fighters: List[dict],
        seq: List,
        *,
        spell_mult: int,
        defender_shield: bool,
        available_mana: Optional[int] = None,
        hand_charges: Optional[List] = None,
        hp_direct: int = 0,
        extra_spell_face: int = 0,
    ) -> Tuple[Tuple[int, int, int, int, int, int], bool]:
        """
        法间穿插：法术前缀 → 部分随从解嘲 → 法术后缀 → 再打脸。
        若后缀随机消灭在施放时至多 1 个有效目标，则视为确定线（mid_det=True）。
        """
        from .spell_board import _living_enemy_board_minions

        charges = hand_charges or []
        hero_hp = self._my_hero_hp_for_spells()
        local_id = self.game_state.local_player_id
        best_outcome = (0, 0, 0, 0, 0, 0)
        best_det = False
        n = len(seq)
        if n < 2:
            return best_outcome, False

        # 控制组合爆炸：序列过长或可攻随从过多时仍枚举，但子集已有限制
        max_split = min(n, 4)
        for k in range(1, max_split):
            prefix, suffix = seq[:k], seq[k:]
            if not suffix:
                continue
            if self._lethal_budget_expired():
                break

            enemy0 = _clone_combat_states(base_enemy_minions)
            fs0 = _clone_combat_states(fighters)
            pre_res, hero_end, mana_end = apply_spell_sequence_with_meta(
                enemy0, fs0, prefix, spell_mult=spell_mult,
                enemy_shield=defender_shield, rng=None,
                gs=self.game_state, player_id=local_id,
                hero_hp=hero_hp, mana_budget=available_mana,
                next_turn_preview=self._hero_power_next_turn(),
            )
            after_shield = False if pre_res.broke_enemy_hero_shield else defender_shield
            taunts0 = self._living_taunt_states(enemy0)
            attack_eids = self._board_minion_attack_eids(fs0)
            if not taunts0 or not attack_eids:
                continue

            for trade_eids in self._attack_interleave_subsets(fs0):
                if not trade_eids:
                    continue
                if self._lethal_budget_expired():
                    break
                enemy = _clone_combat_states(enemy0)
                fs = _clone_combat_states(fs0)
                _, _, fs, taunts_after = self._run_partial_attack_phase(
                    fs, self._living_taunt_states(enemy), after_shield,
                    allowed_eids=trade_eids,
                    consume_allowed_attacks=True,
                    enemy_board=enemy,
                )
                self._sync_taunt_states_after_attack(enemy, taunts_after)

                living_before_suffix = _living_enemy_board_minions(enemy)
                suffix_det = True
                for defn, _, _ in suffix:
                    if defn.uses_random and len(living_before_suffix) > 1:
                        suffix_det = False
                        break

                suf_res, hero_end2, mana_end2 = apply_spell_sequence_with_meta(
                    enemy, fs, suffix, spell_mult=spell_mult,
                    enemy_shield=after_shield, rng=None,
                    gs=self.game_state, player_id=local_id,
                    hero_hp=hero_end, mana_budget=mana_end,
                    next_turn_preview=self._hero_power_next_turn(),
                )
                spell_res = merge_spell_apply_results(pre_res, suf_res)
                if extra_spell_face:
                    spell_res.direct_face_damage += extra_spell_face
                final_shield = (
                    False if spell_res.broke_enemy_hero_shield else after_shield
                )
                outcome = self._spell_first_face_from_state(
                    enemy, fs, spell_res, mana_end2, charges, final_shield,
                    hp_direct,
                    hero_hp_after_spells=hero_end2,
                )
                total = outcome[0]
                packed = (
                    outcome[0], outcome[1], outcome[2], outcome[3],
                    outcome[4], outcome[5] if len(outcome) > 5 else 0,
                )
                if total > best_outcome[0] or (
                    total == best_outcome[0] and suffix_det and not best_det
                ):
                    best_outcome = packed
                    best_det = suffix_det

        return best_outcome, best_det

    def _try_free_interleave(
        self,
        *,
        hand_spells,
        sequences: List,
        fighters: List[dict],
        base_enemy_minions: List[dict],
        spell_mult: int,
        defender_shield: bool,
        available_mana: int,
        charges: List,
        effective_hp: int,
        hero_hp: Optional[int],
        player_id: int,
        hp_budget: int,
        direct_face: int = 0,
    ):
        """主搜索没斩杀时的通用穿插深搜（限时见设置，默认 3 秒；结果按局面缓存）。"""
        from .free_interleave import (
            FREE_INTERLEAVE_TIMEOUT_SEC,
            cache_get,
            cache_put,
            free_interleave_cache_key,
            search_free_interleave,
        )

        if not getattr(self, "free_interleave_enabled", True):
            return None
        if effective_hp <= 0 or not hand_spells:
            return None
        if not self._board_minion_attack_eids(fighters) and not any(
            f.get("kind") in ("weapon", "hero") and f.get("attacks_left", 0) > 0
            for f in fighters
        ):
            return None
        if self._line_needs_random([], fighters):
            return None
        # hand_spells 是 (牌, 定义, 费用)；序列步骤是 (定义, 费用, 牌)
        steps_all = [(defn, cost, card) for card, defn, cost in hand_spells]
        pool = [
            step for step in steps_all
            if not getattr(step[0], "uses_random", False)
            and not self._sequence_sim_needs_mc([step], fighters)
        ]
        hp_step = None
        hp_name = None
        if has_usable_hero_power(
            self.game_state, player_id, hp_budget,
            next_turn=self._hero_power_next_turn(),
        ):
            row = usable_hero_power(
                self.game_state, player_id, hp_budget,
                next_turn=self._hero_power_next_turn(),
            )
            if row is not None and hero_power_should_inline_in_sequence(row[1]):
                hp_ent, hp_defn, hp_cost = row
                if not getattr(hp_defn, "uses_random", False):
                    hp_step = (hp_defn, hp_cost, hp_ent)
                    hp_name = hp_defn.name
        if not pool and hp_step is None:
            return None
        # 粗剪：整段线的乐观上界 + 「每个攻击者在被牺牲/AOE 前多打一轮」都够不着，就不搜
        # （上界不含技能，有技能时不剪）
        if hp_step is None and sequences:
            upper = self._estimate_combo_line_upper(
                sequences[0], fighters,
                player_id=player_id, spell_mult=spell_mult,
                defender_shield=defender_shield,
                extra_spell_face=direct_face,
            )
            slack = sum(
                int(f.get("atk", 0) or 0) * int(f.get("attacks_left", 0) or 0)
                for f in fighters
                if int(f.get("health", 0) or 0) > 0
            )
            if upper + slack < effective_hp:
                return None
        key = free_interleave_cache_key(
            pool=pool, fighters=fighters, enemy=base_enemy_minions,
            mana=available_mana, shield=defender_shield,
            effective_hp=effective_hp, charges=charges, hero_power_step=hp_step,
        )
        hit, cached = cache_get(self, key)
        if hit:
            return cached
        line = search_free_interleave(
            self,
            pool=pool,
            fighters=fighters,
            enemy=base_enemy_minions,
            spell_mult=spell_mult,
            defender_shield=defender_shield,
            mana=available_mana,
            charges=charges,
            effective_hp=effective_hp,
            hero_hp=hero_hp,
            player_id=player_id,
            hero_power_step=hp_step,
            hero_power_name=hp_name,
            timeout=float(
                getattr(self, "free_interleave_timeout", FREE_INTERLEAVE_TIMEOUT_SEC)
            ),
        )
        cache_put(self, key, line)
        return line

    def apply_search_settings(self, settings) -> None:
        """从 Overlay 设置读取穿插搜索开关与时限（秒）。"""
        self.free_interleave_enabled = bool(getattr(settings, "interleave_search", True))
        self.free_interleave_timeout = float(getattr(settings, "interleave_search_sec", 3) or 3)

    def _format_free_interleave_note(self, line) -> str:
        steps = " → ".join(line.labels)
        return f"穿插:{steps} → 其余攻击"

    _simulate_faceless_interleaved_outcome = _simulate_attack_interleaved_outcome
    _faceless_interleave_subsets = _attack_interleave_subsets

    def _exhaust_attacks_on_taunts(
        self,
        fighters: List[dict],
        taunts: List[dict],
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> Tuple[List[dict], List[dict], int]:
        """无法清完嘲讽时，仍模拟用完所有攻击（用于先攻后法）。"""
        from .deathrattle import remove_dead_taunts

        fs = _clone_combat_states(fighters)
        board = _clone_combat_states(enemy_board if enemy_board is not None else taunts)
        heal = 0
        made_progress = True
        while made_progress:
            made_progress = False
            living = self._living_taunt_states(board)
            if not living:
                break
            for f in fs:
                if f["attacks_left"] <= 0 or f["health"] <= 0:
                    continue
                target = living[0]
                h = self._apply_single_attack(
                    f, target, enemy_board=board, fighters=fs, rng=rng,
                )
                heal += h
                remove_dead_taunts(board)
                made_progress = True
                break
        if enemy_board is not None:
            self._apply_sim_board_to_enemy(enemy_board, board)
        return fs, self._living_taunt_states(board), heal

    def _calculate_quick_lethal_for_player(
        self,
        attacker_id: int,
        defender_id: int,
        *,
        include_hand: bool,
        board_active_turn: bool = True,
        mana_for_hand: Optional[int] = None,
        use_overlay_board: bool = False,
    ) -> Tuple[int, List[DamageSource], bool]:
        """
        快速斩杀估算：场面交换清嘲 + 手牌直伤/冲锋静态累加。
        不搜索 spell_board 解场顺序，非最优解；完整斩杀见 overlay_board_face_damage。
        """
        if defender_id is None:
            return 0, [], False

        damage_sources = []
        total_damage = 0

        atk_hero = self.game_state.get_hero(attacker_id)
        atk_board = self.game_state.get_board(attacker_id)
        atk_hand = self.game_state.get_hand(attacker_id) if include_hand else []

        opp_hero = self.game_state.get_hero(defender_id)
        if opp_hero:
            opp_health = opp_hero.current_health
            if opp_health == 0 and opp_hero.health == 0:
                opp_health = 30
            opp_armor = opp_hero.tags.get("ARMOR", 0)
            opp_total_hp = opp_health + opp_armor
            opp_shield = hero_has_divine_shield(opp_hero)
        else:
            opp_health, opp_armor, opp_total_hp = self._defender_health_tuple(defender_id)
            opp_shield = False

        spell_damage = total_spell_power(self.game_state, attacker_id)

        if atk_hero:
            if mana_for_hand is not None:
                available_mana = mana_for_hand
            else:
                available_mana = self._available_mana(attacker_id)
        else:
            available_mana = mana_for_hand if mana_for_hand is not None else 10

        def_board = self.game_state.get_board(defender_id)
        if use_overlay_board and attacker_id == self.game_state.local_player_id:
            atk_board_view = self.game_state.get_overlay_board(attacker_id)
        else:
            atk_board_view = build_player_board(
                self.game_state, attacker_id, active_turn=board_active_turn
            )

        opp_taunts = living_taunt_minions(def_board, self.game_state)

        board_damage = 0
        attackers = []

        if opp_taunts:
            # 先清 sticky，避免上次击杀预言师等亡语回血污染「本回合清不掉嘲」的判定
            self._last_lifesteal_heal = 0
            self._last_deathrattle_armor = 0
            total_face, lifesteal_heal, can_bypass = self._calculate_board_damage_with_taunts(
                atk_board_view, attacker_id, opp_taunts, defender_shield=opp_shield
            )
            self._last_lifesteal_heal = lifesteal_heal
            if can_bypass and total_face > 0:
                board_damage = total_face
                desc = "场面攻击（清嘲讽后剩余，含模拟交换）"
                if lifesteal_heal > 0:
                    desc += f" [对手吸血+{lifesteal_heal}]"
                damage_sources.append(DamageSource("board", board_damage, desc))
                total_damage += board_damage
        else:
            self._last_lifesteal_heal = 0
            self._last_deathrattle_armor = 0
            board_damage = atk_board_view.face_attack_damage_no_taunt(opp_shield)
            for card in atk_board_view.cards:
                if not card.entity.is_minion or not card.can_attack_hero:
                    continue
                remaining = max(card.attacks_per_turn - card.attacks_this_turn, 0)
                suffix = f"x{remaining}" if remaining > 1 else ""
                attackers.append(f"{card.entity.card_id or '随从'}({card.std_attack}{suffix})")

            if board_damage > 0:
                desc = f"场面攻击 [{', '.join(attackers)}]"
                if atk_board_view.hero_damage > 0:
                    desc += f" +英雄{atk_board_view.hero_damage}"
                damage_sources.append(DamageSource("board", board_damage, desc))
                total_damage += board_damage

        enemy_board = self._build_enemy_minion_states(attacker_id)
        et_face = board_end_turn_face_now(
            self.game_state.get_board(attacker_id),
            enemy_board,
            opp_shield,
            game_state=self.game_state,
            player_id=attacker_id,
        )
        if et_face > 0:
            names = end_turn_names_on_board(
                self.game_state.get_board(attacker_id),
                game_state=self.game_state,
                player_id=attacker_id,
            )
            label = names[0] if len(names) == 1 else "回合结束"
            damage_sources.append(
                DamageSource("board", et_face, f"回合结束:{label}+{et_face}"),
            )
            total_damage += et_face

        for card in atk_hand:
            if card.card_id in SPELL_DAMAGE_DB:
                cost, base_damage, can_hit_face = SPELL_DAMAGE_DB[card.card_id]
                if not can_hit_face:
                    continue
                actual_cost = card.cost if card.cost > 0 else cost

                if actual_cost <= available_mana:
                    from .spell_board import manathirst_spell_face_damage
                    mt_dmg = manathirst_spell_face_damage(
                        card.card_id, self.game_state, attacker_id, card=card,
                    )
                    actual_damage = (
                        mt_dmg if mt_dmg is not None else base_damage
                    ) + spell_damage
                    desc = f"法术 {card.card_id}"
                    damage_sources.append(DamageSource("spell", actual_damage, desc, actual_cost))
                    total_damage += actual_damage
                    available_mana -= actual_cost

        # 手牌冲锋随从（静态表 + CHARGE 标签 / 黑暗之赐冲锋）
        for card in atk_hand:
            if not card.is_minion:
                continue
            charge_damage = None
            if card.card_id in CHARGE_MINIONS_DB:
                _, charge_damage = CHARGE_MINIONS_DB[card.card_id]
            elif hand_minion_has_charge(self.game_state, card):
                charge_damage = hand_minion_attack(card)
            else:
                continue
            if charge_damage > 0:
                # 手牌里的 ATK 不含「你的随从 +N 攻」常驻加成，上场后才生效
                from .spell_board import count_persistent_minion_atk_aura

                charge_damage += count_persistent_minion_atk_aura(self.game_state, attacker_id)
            actual_cost = hand_minion_cost(card, self.game_state, attacker_id)
            if actual_cost <= available_mana and charge_damage > 0:
                from .board_damage import attacks_per_turn, is_silenced

                copies = 1
                if double_agent_summons_copy(self.game_state, attacker_id, card):
                    copies = 2
                swings = max(1, attacks_per_turn(card, is_silenced(card)))
                hit = charge_damage * swings
                desc = f"冲锋 {card.card_id}"
                for _ in range(copies):
                    damage_sources.append(
                        DamageSource("charge", hit, desc, actual_cost),
                    )
                    total_damage += hit
                available_mana -= actual_cost

        fatigue = self._opponent_upcoming_fatigue_damage()
        if fatigue > 0:
            damage_sources.append(
                DamageSource("fatigue", fatigue, "疲劳"),
            )
            total_damage += fatigue

        # 判断是否有斩杀（吸血嘲讽、亡语加甲抬高有效血量；英雄圣盾在场面伤害里已计）
        opp_effective_hp = self._lethal_threshold_hp()
        board_only = sum(s.damage for s in damage_sources if s.source_type == "board")
        other_hits = [s.damage for s in damage_sources if s.source_type != "board"]
        if opp_shield and board_only <= 0 and other_hits:
            effective_damage = apply_divine_shield_to_hits(other_hits, True)
        else:
            effective_damage = total_damage
        has_lethal = effective_damage >= opp_effective_hp

        return total_damage, damage_sources, has_lethal

    def _defender_health_tuple(self, defender_id: int) -> Tuple[int, int, int]:
        """对手英雄未解析时的血量回退（与 get_opponent_health 一致）"""
        if defender_id == self.game_state.opponent_player_id:
            return self.get_opponent_health()
        return 30, 0, 30

    @staticmethod
    def _has_lifesteal(entity) -> bool:
        return entity.tags.get("LIFESTEAL", 0) == 1

    @staticmethod
    def _has_poisonous(entity) -> bool:
        return entity.tags.get("POISONOUS", 0) == 1

    def _build_fighters(self, board_view, player_id: int) -> List[dict]:
        """构建可参与交换的攻击者（随从 + 英雄武器），含血量与剩余攻击次数。"""
        by_id: dict = {}

        for card in board_view.cards:
            if not card.entity.is_minion:
                continue
            ent = card.entity
            # 0 攻但本回合具备攻击资格：求真之锤等挥击加攻后可出刀
            from .board_damage import (
                _minion_ready_ignoring_attack,
                _can_attack_hero_ignoring_attack,
            )
            include = card.can_attack_minion
            if not include and int(card.std_attack or 0) <= 0:
                include = _minion_ready_ignoring_attack(
                    ent, board_view.active_turn, self.game_state,
                )
            if not include:
                continue
            eid = card.entity.entity_id
            if eid not in by_id:
                from .rush_combat import stamp_fighter_attack_effects

                from .board_damage import (
                    entity_spell_immune,
                    is_dormant,
                    _minion_summoned_this_turn,
                    is_potion_madness_stolen,
                )
                from .hero_power_board import is_dk_ghoul_board_token
                from .spell_board import entity_is_paladin

                cid = card.entity.card_id or ""
                from_hp = (
                    is_dk_ghoul_board_token(cid)
                    and _minion_summoned_this_turn(card.entity)
                )
                stolen_turn = is_potion_madness_stolen(self.game_state, card.entity)
                can_face = card.can_attack_hero
                if not can_face and int(card.std_attack or 0) <= 0:
                    can_face = _can_attack_hero_ignoring_attack(
                        ent, board_view.active_turn, self.game_state,
                    )
                fighter = {
                    "kind": "minion",
                    "entity_id": eid,
                    "card_id": cid,
                    "atk": card.std_attack,
                    "health": card.entity.current_health,
                    "shield": card.entity.tags.get("DIVINE_SHIELD", 0) == 1,
                    "poisonous": self._has_poisonous(card.entity),
                    "hero_immune_on_attack": card.entity.tags.get("IMMUNE_WHILE_ATTACKING", 0) == 1,
                    "lifesteal": self._has_lifesteal(card.entity),
                    "spell_immune": entity_spell_immune(
                        card.entity, self.game_state,
                    ),
                    "attacks_left": 0,
                    "can_face": can_face,
                    "rush": card.entity.tags.get("RUSH", 0) == 1,
                    "stealth": card.entity.tags.get("STEALTH", 0) == 1,
                    "dormant": is_dormant(card.entity, self.game_state),
                    # 纯净龙巢等「不可被影响」：友方群体增益（栽培）也不加（2027-01-01 对账）
                    "untouchable": card.entity.tags.get("UNTOUCHABLE", 0) == 1,
                    "silenced": is_silenced(card.entity),
                    "from_hero_power": from_hp,
                    "stolen_turn": stolen_turn,
                }
                fighter["dragon"] = entity_is_dragon(card.entity)
                fighter["beast"] = entity_is_beast(card.entity)
                if entity_is_paladin(card.entity):
                    fighter["paladin"] = True
                    fighter["card_class"] = "PALADIN"
                from .damaged_spell_power import fighter_spell_power_from_entity

                fighter["damage"] = int(card.entity.damage or 0)
                fighter["max_health"] = int(card.entity.health or card.entity.current_health or 0)
                fighter["spellpower"] = fighter_spell_power_from_entity(card.entity)
                stamp_fighter_attack_effects(
                    fighter, cid,
                    infused_cleave=False,
                )
                from .secret_attack_board import (
                    stamp_crusader_aura_on_fighter,
                    stamp_si7_slayer_on_fighter,
                )

                stamp_crusader_aura_on_fighter(fighter, self.game_state, player_id)
                stamp_si7_slayer_on_fighter(fighter, self.game_state, player_id)
                by_id[eid] = fighter
            used = (
                effective_attacks_this_turn(card.entity, active_turn=card.active_turn)
                if card.active_turn else 0
            )
            by_id[eid]["attacks_left"] += max(card.attacks_per_turn - used, 0)

        from .spell_board import (
            count_board_leokk,
            count_persistent_minion_atk_aura,
            stamp_board_leokk_aura,
            stamp_persistent_minion_atk_aura,
        )

        leokk_n = count_board_leokk(self.game_state, player_id)
        stamp_board_leokk_aura(list(by_id.values()), leokk_n)
        persistent_atk = count_persistent_minion_atk_aura(self.game_state, player_id)
        stamp_persistent_minion_atk_aura(list(by_id.values()), persistent_atk)
        # 地标占场面格子：召唤上限 = 7 - 地标数（实战 2026-12-25：1 地标 + 2 随从，亡者大军只召出 4 个）
        from .location_board import get_board_locations

        n_locations = len(get_board_locations(self.game_state, player_id))
        for f in by_id.values():
            f["_board_locations"] = n_locations

        fighters = [
            f for f in by_id.values()
            if f["attacks_left"] > 0 and (f["atk"] > 0 or f.get("can_face"))
        ]
        # 场上有雷欧克 / 常驻加攻但无人可攻击时，保留光环计数供手牌冲锋/召唤挂载
        need_leokk = leokk_n > 0 and not any(
            int(f.get("_board_leokk_count", 0) or 0) for f in fighters
        )
        need_persistent = persistent_atk > 0 and not any(
            int(f.get("_persistent_minion_atk", 0) or 0) for f in fighters
        )
        need_slots = n_locations > 0 and not fighters
        if need_leokk or need_persistent or need_slots:
            fighters.append({
                "kind": "minion",
                "card_id": "",
                "atk": 0,
                "health": 1,
                "attacks_left": 0,
                "can_face": False,
                "_board_leokk_count": leokk_n,
                "_persistent_minion_atk": persistent_atk,
                "_persistent_atk_applied": True,
                "_board_locations": n_locations,
                "_placeholder": True,  # 只用来携带光环 / 地标计数，不占场面格子
            })

        # 本回合不能攻击的友方随从仍须进入 fighters，否则全体 AOE
        # （混搭狂想曲等）打不到 0 攻/疲劳随从，团队之灵光环会假留。
        present_eids = {
            f.get("entity_id") for f in fighters if f.get("entity_id") is not None
        }
        for card in board_view.cards:
            ent = card.entity
            if not ent.is_minion or int(ent.current_health or 0) <= 0:
                continue
            eid = ent.entity_id
            if eid in present_eids:
                continue
            if eid in by_id:
                passive = dict(by_id[eid])
                passive["attacks_left"] = 0
                fighters.append(passive)
            else:
                from .rush_combat import stamp_fighter_attack_effects
                from .board_damage import (
                    entity_spell_immune,
                    is_dormant,
                    _minion_summoned_this_turn,
                    is_potion_madness_stolen,
                )
                from .hero_power_board import is_dk_ghoul_board_token
                from .damaged_spell_power import fighter_spell_power_from_entity
                from .secret_attack_board import (
                    stamp_crusader_aura_on_fighter,
                    stamp_si7_slayer_on_fighter,
                )
                from .spell_board import entity_is_paladin

                cid = ent.card_id or ""
                from_hp = (
                    is_dk_ghoul_board_token(cid)
                    and _minion_summoned_this_turn(ent)
                )
                passive = {
                    "kind": "minion",
                    "entity_id": eid,
                    "card_id": cid,
                    "atk": card.std_attack,
                    "health": ent.current_health,
                    "shield": ent.tags.get("DIVINE_SHIELD", 0) == 1,
                    "poisonous": self._has_poisonous(ent),
                    "hero_immune_on_attack": ent.tags.get("IMMUNE_WHILE_ATTACKING", 0) == 1,
                    "lifesteal": self._has_lifesteal(ent),
                    "spell_immune": entity_spell_immune(ent, self.game_state),
                    "attacks_left": 0,
                    "can_face": False,
                    "rush": ent.tags.get("RUSH", 0) == 1,
                    "stealth": ent.tags.get("STEALTH", 0) == 1,
                    "dormant": is_dormant(ent, self.game_state),
                    "untouchable": ent.tags.get("UNTOUCHABLE", 0) == 1,
                    "silenced": is_silenced(ent),
                    "from_hero_power": from_hp,
                    "stolen_turn": is_potion_madness_stolen(
                        self.game_state, ent,
                    ),
                    "dragon": entity_is_dragon(ent),
                    "beast": entity_is_beast(ent),
                    "damage": int(ent.damage or 0),
                    "max_health": int(ent.health or ent.current_health or 0),
                    "spellpower": fighter_spell_power_from_entity(ent),
                }
                if entity_is_paladin(ent):
                    passive["paladin"] = True
                    passive["card_class"] = "PALADIN"
                stamp_fighter_attack_effects(passive, cid, infused_cleave=False)
                stamp_crusader_aura_on_fighter(
                    passive, self.game_state, player_id,
                )
                stamp_si7_slayer_on_fighter(
                    passive, self.game_state, player_id,
                )
                fighters.append(passive)
            present_eids.add(eid)

        hero = self.game_state.get_hero(player_id)
        weapon = self.game_state.get_weapon(player_id)
        active = board_view.active_turn
        from .board_damage import (
            TEAM_SPIRIT_ATK_BONUS,
            count_board_team_spirit,
            stamp_team_spirit_bonus,
        )

        spirit_n = count_board_team_spirit(self.game_state, player_id)
        spirit_bonus = TEAM_SPIRIT_ATK_BONUS * spirit_n
        if hero and weapon and hero_can_attack_with_weapon(
            hero, weapon, active, team_spirit_count=spirit_n,
        ):
            silenced = is_silenced(hero)
            max_a = attacks_per_turn(hero, silenced)
            used = attacks_this_turn(hero) if active else 0
            hero_attacks = max(max_a - used, 0)
            hero_attacks = min(hero_attacks, weapon.current_durability)
            w_atk = hero_weapon_strike_damage(
                hero, weapon, team_spirit_count=spirit_n,
            )
            if hero_attacks > 0 and w_atk > 0:
                w_fighter = {
                    "kind": "weapon",
                    "card_id": weapon.card_id or "",
                    "atk": w_atk,
                    "health": hero.current_health + hero.tags.get("ARMOR", 0),
                    "shield": hero.tags.get("DIVINE_SHIELD", 0) == 1,
                    "attacks_left": hero_attacks,
                    "durability": weapon.current_durability,
                    "can_face": hero_weapon_can_face(hero, weapon),
                    "script_data_num_1": int(
                        weapon.tags.get("TAG_SCRIPT_DATA_NUM_1", 0) or 0
                    ),
                }
                from .weapon_p0 import stamp_equipped_weapon_effects
                from .odyn_p0 import odyn_weapon_attack_bonus
                stamp_equipped_weapon_effects(w_fighter, weapon.card_id or "")
                # 奥丁 + 匠人之锤：攻击时先获得 4 甲 → 这一刀 +4
                w_fighter["atk"] += odyn_weapon_attack_bonus(
                    self.game_state, player_id, weapon.card_id or "",
                )
                if spirit_bonus > 0:
                    stamp_team_spirit_bonus(w_fighter, spirit_bonus)
                fighters.append(w_fighter)
        elif hero and hero_can_attack_with_weapon(
            hero, None, active, team_spirit_count=spirit_n,
        ):
            silenced = is_silenced(hero)
            max_a = attacks_per_turn(hero, silenced)
            used = attacks_this_turn(hero) if active else 0
            hero_attacks = max(max_a - used, 0)
            h_atk = hero_weapon_strike_damage(
                hero, None, team_spirit_count=spirit_n,
            )
            if hero_attacks > 0 and h_atk > 0:
                from .odyn_p0 import odyn_weapon_attack_bonus

                # 奥丁 + 场上重甲暴徒：空手攻击时获得的护甲也算进这一刀
                h_atk += odyn_weapon_attack_bonus(self.game_state, player_id, "")
                h_fighter = {
                    "kind": "hero",
                    "atk": h_atk,
                    "health": hero.current_health + hero.tags.get("ARMOR", 0),
                    "shield": hero.tags.get("DIVINE_SHIELD", 0) == 1,
                    "attacks_left": hero_attacks,
                    "can_face": hero_weapon_can_face(hero, None),
                }
                if spirit_bonus > 0:
                    stamp_team_spirit_bonus(h_fighter, spirit_bonus)
                fighters.append(h_fighter)

        apply_neptulon_hand_redirect(fighters)
        # 奥丁 + 米诺陶牛头人等「造成伤害时获得等量护甲」：随从先攻击，护甲转成英雄攻击
        from .odyn_p0 import odyn_board_damage_dealers

        odyn_board_damage_dealers(fighters, self.game_state, player_id)
        return fighters

    @staticmethod
    def _fighters_face_hits(fighters: List[dict]) -> List[int]:
        """无嘲讽打脸命中（含武器攻击后友方 buff；不含武器 AOE / 审判官跟刀）。"""
        minion_hits, weapon_hits, hero_buff_hits, hp_hits, stolen_hits = (
            LethalChecker._face_hit_buckets(fighters)
        )
        return (
            list(weapon_hits) + hero_buff_hits + hp_hits + minion_hits + stolen_hits
        )

    @staticmethod
    def _fighters_face_damage(
        fighters: List[dict],
        defender_shield: bool = False,
        *,
        include_inquisitor_mirror: bool = True,
    ) -> int:
        """存活攻击者剩余可打脸伤害（含未用于清嘲的武器；可选防守方英雄圣盾）"""
        from .rush_combat import inquisitor_face_mirror_hits

        mirror_hits = (
            inquisitor_face_mirror_hits(fighters, [])
            if include_inquisitor_mirror else []
        )
        base_hits = LethalChecker._fighters_face_hits(fighters)
        hits = list(base_hits) + LethalChecker._weapon_aoe_face_hits(fighters)
        if include_inquisitor_mirror:
            hits = list(hits) + list(mirror_hits)
        return apply_divine_shield_to_hits(hits, defender_shield)

    @staticmethod
    def _taunt_combat_state(entity, gs: Optional["GameState"] = None) -> dict:
        from .board_damage import entity_spell_immune, is_dormant

        state = {
            "entity_id": entity.entity_id,
            "health": entity.current_health,
            "atk": _std_attack(entity),
            "damage": getattr(entity, "damage", 0) or entity.tags.get("DAMAGE", 0),
            "zone_pos": entity.tags.get("ZONE_POSITION", 0) or getattr(entity, "zone_pos", 0),
            "shield": entity.tags.get("DIVINE_SHIELD", 0) == 1,
            "poisonous": LethalChecker._has_poisonous(entity),
            "hero_immune_on_attack": entity.tags.get("IMMUNE_WHILE_ATTACKING", 0) == 1,
            "lifesteal": LethalChecker._has_lifesteal(entity),
            "spell_immune": entity_spell_immune(entity, gs),
            "taunt": entity_has_taunt(entity, gs),
            "card_id": entity.card_id or "",
            "cost": int(getattr(entity, "cost", 0) or entity.tags.get("COST", 0) or 0),
            "script_data_num_1": int(entity.tags.get("TAG_SCRIPT_DATA_NUM_1", 0) or 0),
            "charge": entity.tags.get("CHARGE", 0) == 1,
            "rush": entity.tags.get("RUSH", 0) == 1,
            "legendary": entity.tags.get("RARITY") in ("LEGENDARY", 5),
            "frozen": entity.tags.get("FROZEN", 0) == 1,
            "dormant": is_dormant(entity, gs),
            "assembled": int(entity.tags.get("ASSEMBLED_MINION", 0) or 0) == 1,
        }
        state["dragon"] = entity_is_dragon(entity)
        if gs is not None:
            from .reborn import entity_reborn_flags

            reborn, full_hp, max_hp = entity_reborn_flags(gs, entity)
            state["reborn"] = reborn
            state["reborn_full_health"] = full_hp
            state["reborn_used"] = not reborn and entity.tags.get("HAS_BEEN_REBORN", 0) == 1
            state["max_health"] = max_hp
        return state

    @staticmethod
    def _normalize_taunt_combat_state(taunt: dict) -> dict:
        """补全模拟嘲讽 dict 的缺省字段（手测/法术解场后的精简 dict 也可安全清嘲）。"""
        t = dict(taunt)
        t.setdefault("health", 0)
        t.setdefault("atk", 0)
        t.setdefault("damage", 0)
        t.setdefault("shield", False)
        t.setdefault("poisonous", False)
        t.setdefault("lifesteal", False)
        t.setdefault("spell_immune", False)
        t.setdefault("taunt", True)
        t.setdefault("card_id", "")
        t.setdefault("cost", 0)
        t.setdefault("charge", False)
        t.setdefault("rush", False)
        t.setdefault("frozen", False)
        t.setdefault("dormant", False)
        t.setdefault("dragon", False)
        t.setdefault("reborn", False)
        t.setdefault("reborn_full_health", False)
        t.setdefault("reborn_used", False)
        t.setdefault("max_health", max(int(t.get("health", 0) or 0), 1))
        return t

    @staticmethod
    def _living_taunt_states(enemy_minions: List[dict]) -> List[dict]:
        from .combat_sim import unit_is_dormant

        return [
            t for t in enemy_minions
            if t.get("health", 0) > 0 and t.get("taunt")
            and t.get("kind") not in ("hero", "sim_meta")
            and not unit_is_dormant(t)
        ]

    @staticmethod
    def _apply_sim_board_to_enemy(enemy_minions: List[dict], sim_board: List[dict]) -> None:
        """将模拟后的敌方场面写回列表（含亡语召唤的新随从）。"""
        enemy_minions[:] = _clone_combat_states(sim_board)

    @staticmethod
    def _sync_taunt_states_after_attack(
        enemy_minions: List[dict], taunts_after: List[dict],
    ) -> None:
        """攻击阶段后把嘲讽随从血量写回完整敌方场面列表。"""
        if not taunts_after:
            return
        by_id = {t["entity_id"]: t for t in taunts_after if t.get("entity_id") is not None}
        alive_ids = set(by_id.keys())
        for m in enemy_minions:
            if not m.get("taunt"):
                continue
            eid = m.get("entity_id")
            if eid in by_id:
                m["health"] = by_id[eid]["health"]
                m["shield"] = by_id[eid].get("shield", False)
            elif eid is not None and eid not in alive_ids and m.get("health", 0) > 0:
                m["health"] = 0

    def _build_enemy_minion_states(self, player_id: int) -> List[dict]:
        opp = self.game_state.opponent_player_id
        if opp is None:
            return []
        board = self.game_state.get_board(opp)
        return [
            self._taunt_combat_state(m, self.game_state)
            for m in board
            if m.current_health > 0
        ]

    @staticmethod
    def _apply_single_attack_core(fighter: dict, taunt: dict) -> int:
        """
        模拟一次攻击。更新 fighter / taunt 状态。
        Returns: 本次对目标造成的血量伤害（用于吸血回血）。
        """
        if fighter["attacks_left"] <= 0 or fighter["health"] <= 0:
            return 0

        from .secret_attack_board import crusader_strike_attack, apply_crusader_buff_after_strike

        from .board_damage import cap_hit_damage

        from .combat_sim import apply_enrage_if_damaged, enrage_pending

        strike_atk = cap_hit_damage(taunt, crusader_strike_attack(fighter))
        taunt_enrage = enrage_pending(taunt)
        taunt_hp_before = int(taunt.get("health", 0) or 0)
        fighter_enrage = enrage_pending(fighter)
        fighter_hp_before = int(fighter.get("health", 0) or 0)
        if taunt.get("shield"):
            taunt["shield"] = False
            damage_dealt = 0
        else:
            damage_dealt = min(strike_atk, max(taunt.get("health", 0), 0))
            taunt["health"] = taunt.get("health", 0) - strike_atk
            if damage_dealt > 0 and fighter.get("poisonous"):
                taunt["health"] = 0

        # 反击：被攻击的随从总会对攻击者造成等同其攻击力的伤害——即使它的圣盾挡掉了这次攻击
        # （旧逻辑只在「我方打出了伤害」时才反击，攻击圣盾随从的攻击者会被错误地当成没受伤）
        counter = int(taunt.get("atk", 0) or 0)
        if fighter.get("kind") == "minion":
            counter = cap_hit_damage(fighter, counter)
        counter_dealt = 0  # 反击实际造成的伤害（圣盾 / 免疫挡掉则为 0）
        if counter > 0:
            if fighter.get("hero_immune_on_attack"):
                pass  # 攻击时免疫（愤怒的小鸟 / 耐普图隆之手等）：不掉血、圣盾也不破、剧毒无效
            elif fighter.get("shield"):
                fighter["shield"] = False
            else:
                counter_dealt = counter
                if taunt.get("poisonous") and fighter.get("kind") == "minion":
                    fighter["health"] = 0  # 剧毒只对随从生效
                else:
                    fighter["health"] -= counter
        apply_enrage_if_damaged(taunt, taunt_hp_before, taunt_enrage)
        apply_enrage_if_damaged(fighter, fighter_hp_before, fighter_enrage)

        fighter["attacks_left"] -= 1
        if fighter.get("kind") == "weapon":
            fighter["durability"] = max(0, fighter.get("durability", 0) - 1)
            if fighter.get("durability", 0) <= 0:
                from .weapon_p0 import apply_weapon_break_deathrattle
                # 清嘲路径：fighters 列表在外层；此处仅有当前 fighter，
                # 亡语 buff 由调用方在完整 fighters 上补结算（见 _apply_single_attack）
                fighter["_weapon_broke"] = True
        elif damage_dealt > 0 or not taunt.get("shield"):
            apply_crusader_buff_after_strike(fighter)

        # 对方吸血随从：按它自己造成的伤害（反击）给对手英雄回血，不是它受到的伤害。
        # 实战：1/1 攻击 3/4 吸血随从，对手回 3（旧逻辑按我方打出的 1 算，低估回血 → 可能误报斩杀）
        return counter_dealt if taunt.get("lifesteal") else 0

    @staticmethod
    def _apply_mirror_attack_core(fighter: dict, target: dict) -> int:
        """审判官跟刀：造成伤害但不消耗 attacks_left / 武器耐久。"""
        if fighter.get("health", 0) <= 0 or target.get("health", 0) <= 0:
            return 0

        from .secret_attack_board import crusader_strike_attack

        strike_atk = crusader_strike_attack(fighter)
        if target.get("shield"):
            target["shield"] = False
            damage_dealt = 0
        else:
            damage_dealt = min(strike_atk, max(target.get("health", 0), 0))
            target["health"] = target.get("health", 0) - strike_atk
            if damage_dealt > 0 and fighter.get("poisonous"):
                target["health"] = 0

        if damage_dealt > 0 and target.get("poisonous"):
            fighter["health"] = 0
        elif target.get("atk", 0) > 0 and target.get("health", 0) > 0:
            if fighter.get("shield"):
                fighter["shield"] = False
            else:
                fighter["health"] -= target["atk"]

        return damage_dealt if target.get("lifesteal") else 0

    def _apply_single_attack(
        self,
        fighter: dict,
        target: dict,
        *,
        enemy_board: Optional[List[dict]] = None,
        fighters: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> int:
        from .deathrattle import resolve_minion_death, remove_dead_taunts
        from .rush_combat import after_hero_attack, after_minion_attack

        if self._kologarn_take_attacked_minion(fighter, target, enemy_board):
            return 0

        was_alive = target.get("health", 0) > 0
        hp_before = int(target.get("health", 0) or 0)
        attacker_hp_before = int(fighter.get("health", 0) or 0)
        heal = self._apply_single_attack_core(fighter, target)
        if (
            fighters is not None and fighter.get("kind") == "minion"
            and int(fighter.get("health", 0) or 0) < attacker_hp_before
        ):
            # 奥丁：友方随从受到伤害获得护甲（合金顾问、铸甲师等）
            from .odyn_p0 import odyn_on_friendly_damaged

            odyn_on_friendly_damaged(
                fighter, fighters, self.game_state, self.game_state.local_player_id,
            )
        if enemy_board is not None and int(target.get("health", 0) or 0) < hp_before:
            from .deathrattle import note_enemy_minion_damaged

            note_enemy_minion_damaged(target, enemy_board)

        if (
            fighter.get("kind") in ("weapon", "hero")
            and enemy_board is not None
            and fighters is not None
        ):
            if self._taunt_is_dead(target):
                resolve_minion_death(target, enemy_board, fighters)
                remove_dead_taunts(enemy_board)
            heal += after_hero_attack(
                self, target, enemy_board=enemy_board, fighters=fighters,
                defender_shield=False,
            )
            if fighter.get("kind") == "weapon":
                from .weapon_p0 import after_hero_weapon_attack
                heal += after_hero_weapon_attack(
                    fighter, target, enemy_board, fighters, enemy_shield=False,
                    gs=self.game_state, player_id=self.game_state.local_player_id,
                )
                if fighter.get("_weapon_broke") or int(fighter.get("durability", 0) or 0) <= 0:
                    from .weapon_p0 import apply_weapon_break_deathrattle
                    apply_weapon_break_deathrattle(fighter, fighters, rng=rng)
                    fighter.pop("_weapon_broke", None)
                aoe = int(fighter.get("hero_aoe_on_attack", 0) or 0)
                if aoe > 0:
                    from .eudora_loot import apply_hero_aoe_after_attack
                    heal += apply_hero_aoe_after_attack(
                        enemy_board, fighters, aoe,
                    )
            return heal

        if enemy_board is not None and fighters is not None and fighter.get("kind") == "minion":
            heal += after_minion_attack(
                self, fighter, target,
                enemy_board=enemy_board, fighters=fighters,
                was_alive_before=was_alive,
            )
            if self._taunt_is_dead(target):
                resolve_minion_death(target, enemy_board, fighters)
                remove_dead_taunts(enemy_board)
            if fighter.get("health", 0) <= 0:
                resolve_minion_death(fighter, enemy_board, fighters)

        return heal

    @staticmethod
    def _kologarn_take_attacked_minion(
        fighter: dict, target: dict, enemy_board: Optional[List[dict]],
    ) -> bool:
        """科隆加恩：攻击随从时先把被攻击的随从放入我方手牌（无战斗伤害、不触发亡语）。"""
        if fighter.get("kind") != "minion" or fighter.get("silenced"):
            return False
        if (fighter.get("card_id") or "") not in KOLOGARN_CARD_IDS:
            return False
        if fighter.get("attacks_left", 0) <= 0 or fighter.get("health", 0) <= 0:
            return False
        if target.get("kind") == "hero" or int(target.get("health", 0) or 0) <= 0:
            return False
        fighter["attacks_left"] -= 1
        target["health"] = 0
        target["returned_to_hand"] = True
        if enemy_board is not None:
            from .deathrattle import remove_dead_taunts

            remove_dead_taunts(enemy_board)
        return True

    @staticmethod
    def _taunt_is_dead(taunt: dict) -> bool:
        return taunt.get("health", 0) <= 0

    # 单个嘲讽保留的候选结果数（按嘲讽数量递减，控制递归规模）
    _TAUNT_OUTCOMES_BY_COUNT = {1: 8, 2: 8, 3: 4}
    _TAUNT_OUTCOMES_MANY = 2
    # 单个嘲讽最多几名攻击者参与组合枚举 / 最多模拟多少种组合
    _TAUNT_COMBO_MAX_ATTACKERS = 4
    _TAUNT_COMBO_MAX_SIMS = 160

    def _kill_taunt_outcomes(
        self,
        fighters: List[dict],
        taunt: dict,
        other_taunts: List[dict],
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> List[Tuple[List[dict], List[dict], int]]:
        """清掉单个嘲讽的候选结果 [(攻击者, 敌方场面, 吸血回血)]。

        旧实现只返回一种贪心结果：排序规则一调（如 5af9f3e 让不可打脸者优先）就会
        顾此失彼（折纸仙鹤、红牌两嘲等漏斩）。现在枚举「能打死它的攻击者组合」，
        按剩余打脸潜力保留前若干种，且始终保留贪心结果，所以结果只会更好不会更差。
        """
        greedy = self._kill_taunt_greedy(
            fighters, taunt, other_taunts, enemy_board=enemy_board, rng=rng,
        )
        # 随机（MC）或奥格误导等不确定攻击：只用贪心，保证可复现
        if rng is not None or any(f.get("ogre_misdirect") for f in fighters):
            return greedy
        n_taunts = 1 + len(other_taunts)
        keep = self._TAUNT_OUTCOMES_BY_COUNT.get(n_taunts, self._TAUNT_OUTCOMES_MANY)
        extra = self._kill_taunt_combos(
            fighters, taunt, other_taunts, enemy_board=enemy_board,
        )
        outcomes: List[Tuple[List[dict], List[dict], int]] = []
        seen: set = set()
        for out in greedy + extra:
            key = self._combat_state_key(out[0], out[1])
            if key in seen:
                continue
            seen.add(key)
            outcomes.append(out)
        if len(outcomes) <= keep:
            return outcomes
        head = outcomes[:len(greedy)]
        rest = sorted(
            outcomes[len(greedy):],
            key=lambda o: (-self._remaining_face_potential(o[0]), o[2]),
        )
        return head + rest[:max(0, keep - len(head))]

    @staticmethod
    def _remaining_face_potential(fighters: List[dict]) -> int:
        """清嘲后还能打脸的攻击力总和（候选结果排序用）。"""
        return sum(
            int(f.get("atk", 0) or 0) * max(0, int(f.get("attacks_left", 0) or 0))
            for f in fighters
            if int(f.get("health", 0) or 0) > 0 and f.get("can_face", True)
        )

    @staticmethod
    def _combat_state_key(fighters: List[dict], board: List[dict]) -> tuple:
        """攻击者 + 敌方场面的可哈希指纹（去重与缓存用）。"""
        def one(u: dict) -> tuple:
            return tuple(sorted((k, repr(v)) for k, v in u.items()))
        return (
            tuple(sorted(one(f) for f in fighters)),
            tuple(sorted(one(b) for b in board)),
        )

    def _kill_taunt_combos(
        self,
        fighters: List[dict],
        taunt: dict,
        other_taunts: List[dict],
        *,
        enemy_board: Optional[List[dict]] = None,
    ) -> List[Tuple[List[dict], List[dict], int]]:
        """枚举恰好打死该嘲讽的攻击者组合（组合而非排列；同属性攻击者只试一个）。"""
        from .deathrattle import remove_dead_taunts

        all_taunts = [taunt] + list(other_taunts)
        base_board = enemy_board if enemy_board is not None else all_taunts
        t_eid = taunt.get("entity_id")
        # 每次挥击一个槽位（风怒 = 两个槽位）
        slots: List[int] = []
        for i, f in enumerate(fighters):
            if f.get("health", 0) > 0:
                slots.extend([i] * max(0, int(f.get("attacks_left", 0) or 0)))
        if not slots:
            return []

        def fighter_sig(i: int) -> tuple:
            f = fighters[i]
            return tuple(sorted(
                (k, repr(v)) for k, v in f.items() if k not in ("entity_id", "zone_pos")
            ))

        sigs = [fighter_sig(i) for i in range(len(fighters))]
        results: List[Tuple[List[dict], List[dict], int]] = []
        tried: set = set()
        sims = 0
        max_k = min(self._TAUNT_COMBO_MAX_ATTACKERS, len(slots))
        for k in range(1, max_k + 1):
            for combo in combinations(range(len(slots)), k):
                if self._lethal_budget_expired() or sims >= self._TAUNT_COMBO_MAX_SIMS:
                    return results
                picked = [slots[j] for j in combo]
                # 对称：同属性攻击者的不同组合视为同一种
                sym = tuple(sorted(
                    (sigs[i], picked.count(i)) for i in set(picked)
                ))
                if sym in tried:
                    continue
                tried.add(sym)
                sims += 1
                board = _clone_combat_states(base_board)
                fs = _clone_combat_states(fighters)
                target = next(
                    (m for m in board
                     if m.get("entity_id") == t_eid and m.get("health", 0) > 0),
                    None,
                )
                if target is None:
                    return results
                # 攻击力升序出手：有圣盾时用最低攻破盾，最后一击落在高攻上
                order = sorted(picked, key=lambda i: (int(fs[i].get("atk", 0) or 0), i))
                heal = 0
                dead_early = False
                for i in order:
                    if self._taunt_is_dead(target):
                        dead_early = True
                        break
                    if fs[i].get("attacks_left", 0) <= 0 or fs[i].get("health", 0) <= 0:
                        break
                    heal += self._apply_single_attack(
                        fs[i], target, enemy_board=board, fighters=fs, rng=None,
                    )
                    remove_dead_taunts(board)
                # 只要「恰好」打死：提前死了说明有更小的组合；没打死则不是解
                if dead_early or not self._taunt_is_dead(target):
                    continue
                remove_dead_taunts(board)
                results.append((fs, board, heal))
        return results

    def _kill_taunt_greedy(
        self,
        fighters: List[dict],
        taunt: dict,
        other_taunts: List[dict],
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> List[Tuple[List[dict], List[dict], int]]:
        """贪心清掉单个嘲讽：优先消耗不能打脸的突袭，再低攻，保留高攻打脸。

        旧实现对每次挥击做全排列 DFS，亡者大军等召出多个突袭后会指数爆炸卡死，
        所以组合枚举（_kill_taunt_combos）有攻击者数与模拟次数上限。
        """
        from .deathrattle import remove_dead_taunts
        from .rush_combat import ogre_pick_target

        all_taunts = [taunt] + list(other_taunts)
        board = _clone_combat_states(
            enemy_board if enemy_board is not None else all_taunts
        )
        fs = _clone_combat_states(fighters)
        t_eid = taunt.get("entity_id")
        heal = 0

        def _pick_on_board(board2: List[dict]) -> Optional[dict]:
            if t_eid is not None:
                for m in board2:
                    if m.get("entity_id") == t_eid and m.get("health", 0) > 0:
                        return m
            return None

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
            t_atk = int(target.get("atk", 0) or 0) if target is not None else 0
            t_hp = int(target.get("health", 0) or 0) if target is not None else 0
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
                target is not None
                and is_battlefiend_card_id(str(f.get("card_id") or ""))
                and not f.get("shield")
                and f_hp <= t_atk
            ):
                dies = 1
            # 能一击杀掉（无圣盾）的优先，避免 2 攻磨 4 血再送掉脆皮
            one_shot = 0
            if target is not None and target.get("shield"):
                one_shot = 1
            elif f_atk < t_hp:
                one_shot = 1
            return (cant_face, hero_swing, will_die, dies, one_shot, f_atk, idx)

        guard = 0
        while True:
            if self._lethal_budget_expired():
                return []
            guard += 1
            if guard > 64:
                break
            target = _pick_on_board(board)
            if target is None or self._taunt_is_dead(target):
                remove_dead_taunts(board)
                return [(fs, board, heal)]
            candidates = [
                i for i, f in enumerate(fs)
                if f.get("attacks_left", 0) > 0 and f.get("health", 0) > 0
            ]
            if not candidates:
                break
            i = min(candidates, key=_swing_key)
            if fs[i].get("ogre_misdirect"):
                living = self._living_taunt_states(board)
                wrong = ogre_pick_target(target, living, rng)
                wrong2 = next(
                    (x for x in board if x.get("entity_id") == wrong.get("entity_id")),
                    None,
                )
                if wrong2 is not None:
                    target = wrong2
            heal += self._apply_single_attack(
                fs[i], target, enemy_board=board, fighters=fs, rng=rng,
            )
            remove_dead_taunts(board)

        return []

    def _calculate_board_damage_with_taunts(
        self, board_view, player_id: int, opp_taunts: list, *, defender_shield: bool = False
    ) -> Tuple[int, int, bool]:
        """
        模拟交换清嘲讽，计算剩余打脸伤害（含武器参与清嘲）。

        Returns:
            (打脸伤害, 吸血回血, 是否清得掉所有嘲讽)
        """
        fighters = self._build_fighters(board_view, player_id)
        if not fighters:
            return 0, 0, False

        taunts = [self._taunt_combat_state(t, self.game_state) for t in opp_taunts]
        opp = self.game_state.opponent_player_id
        def_board = self.game_state.get_board(opp) if opp is not None else []
        enemy_board = [
            self._taunt_combat_state(m, self.game_state)
            for m in def_board
            if m.current_health > 0
        ]
        total_face, lifesteal_heal, best_fs, best_board = self._find_best_taunt_clear_state(
            fighters, taunts, defender_shield, enemy_board=enemy_board,
        )

        if total_face is None:
            return 0, 0, False

        self._last_deathrattle_armor = (
            sim_armor_gain(best_board or []) + sim_hero_heal(best_board or [])
        )
        can_clear = not self._living_taunt_states(best_board)
        return total_face, lifesteal_heal, can_clear

    def _find_best_taunt_clear(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool = False,
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> Tuple[Optional[int], int]:
        face, heal, _, _ = self._find_best_taunt_clear_state(
            fighters, taunts, defender_shield,
            enemy_board=enemy_board, rng=rng,
        )
        if face is None:
            return None, 0
        return face, heal

    def _find_best_taunt_clear_state(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool = False,
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> Tuple[Optional[int], int, Optional[List[dict]], List[dict]]:
        face, heal, fs, board, _parts = self._find_best_taunt_clear_full(
            fighters, taunts, defender_shield, enemy_board=enemy_board, rng=rng,
        )
        return face, heal, fs, board

    def _find_best_taunt_clear_full(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool = False,
        *,
        enemy_board: Optional[List[dict]] = None,
        rng: Optional[random.Random] = None,
    ) -> Tuple[Optional[int], int, Optional[List[dict]], List[dict], Tuple[int, ...]]:
        """清嘲最优解；第 5 项为清嘲后打脸的来源拆分 (随从, 武器, 英雄加攻, 技能, 偷来的随从)。"""
        taunts = [self._normalize_taunt_combat_state(t) for t in taunts]
        board = _clone_combat_states(enemy_board if enemy_board is not None else taunts)
        memo = getattr(self, "_taunt_clear_memo", None)
        memo_key = None
        if rng is None and memo is not None and taunts:
            memo_key = (
                self._combat_state_key(fighters, board),
                self._combat_state_key([], taunts)[1],
                bool(defender_shield),
            )
            hit = memo.get(memo_key)
            if hit is not None:
                face, heal, fs_hit, board_hit, parts = hit
                return (
                    face, heal,
                    _clone_combat_states(fs_hit) if fs_hit is not None else None,
                    _clone_combat_states(board_hit),
                    parts,
                )
        result = self._find_best_taunt_clear_state_uncached(
            fighters, taunts, defender_shield, board=board, rng=rng,
        )
        if memo_key is not None and not self._lethal_budget_expired():
            face, heal, fs_res, board_res, parts = result
            memo[memo_key] = (
                face, heal,
                _clone_combat_states(fs_res) if fs_res is not None else None,
                _clone_combat_states(board_res),
                parts,
            )
        return result

    def _find_best_taunt_clear_state_uncached(
        self,
        fighters: List[dict],
        taunts: List[dict],
        defender_shield: bool,
        *,
        board: List[dict],
        rng: Optional[random.Random] = None,
    ) -> Tuple[Optional[int], int, Optional[List[dict]], List[dict], Tuple[int, ...]]:
        no_parts: Tuple[int, ...] = (0, 0, 0, 0, 0)
        if not taunts:
            fs = _clone_combat_states(fighters)
            face = self._fighters_face_damage(fs, defender_shield)
            minion_f, weapon_f, hero_buff_f, hp_f = self._split_fighter_face(fs, defender_shield)
            stolen_f = self._stolen_minion_face(fs, defender_shield)
            parts = (minion_f, weapon_f, hero_buff_f, hp_f, stolen_f)
            # 打脸模拟会叠影犬等攻击时 buff，但不会扣 attacks_left；
            # 必须耗尽，避免调用方再 _split_fighter_face 把同一批打脸算两遍。
            self._consume_attacks(fs)
            return face, 0, fs, board, parts

        if not any(f["attacks_left"] > 0 and f["health"] > 0 for f in fighters):
            return None, 0, None, board, no_parts

        best_face: Optional[int] = None
        best_heal = 0
        best_armor = 0
        best_fighters: Optional[List[dict]] = None
        best_board: List[dict] = board
        best_parts: Tuple[int, ...] = no_parts

        # 少量嘲讽时尝试不同「先打谁」，兼顾亡语顺序；过多则只按当前顺序
        order_indices = list(range(len(taunts)))
        if len(taunts) > 4:
            order_indices = [0]

        for first in order_indices:
            if self._lethal_budget_expired():
                break
            ordered = [taunts[first]] + [taunts[j] for j in range(len(taunts)) if j != first]
            for fs_after, board_after, heal_here in self._kill_taunt_outcomes(
                fighters, ordered[0], ordered[1:],
                enemy_board=board, rng=rng,
            ):
                if self._lethal_budget_expired():
                    break
                remaining = self._living_taunt_states(board_after)
                sub_face, sub_heal, sub_fighters, sub_board, sub_parts = (
                    self._find_best_taunt_clear_full(
                        fs_after, remaining, defender_shield,
                        enemy_board=board_after, rng=rng,
                    )
                )
                if sub_face is None:
                    continue
                total_heal = heal_here + sub_heal
                sub_armor = sim_armor_gain(sub_board) + sim_hero_heal(sub_board)
                if best_face is None or sub_face > best_face or (
                    sub_face == best_face and (
                        total_heal < best_heal
                        or (total_heal == best_heal and sub_armor < best_armor)
                    )
                ):
                    best_face = sub_face
                    best_heal = total_heal
                    best_armor = sub_armor
                    best_fighters = sub_fighters
                    best_board = sub_board
                    best_parts = sub_parts

        if best_face is None:
            return None, 0, None, board, no_parts
        return best_face, best_heal, best_fighters, best_board, best_parts

    def get_opponent_health(self) -> Tuple[int, int, int]:
        """
        获取对手血量信息

        Returns:
            (当前血量, 护甲, 总血量)
        """
        if self.game_state.opponent_player_id is None:
            return 30, 0, 30

        opp_hero = self.game_state.get_hero(self.game_state.opponent_player_id)
        if not opp_hero:
            return 30, 0, 30

        # 获取当前血量（如果还没设置，使用默认值30）
        health = opp_hero.current_health
        if health == 0 and opp_hero.health == 0:
            # HEALTH 标签还没有被应用，使用默认值
            health = 30

        armor = opp_hero.tags.get("ARMOR", 0)
        total = health + armor

        return health, armor, total

    def print_lethal_info(self):
        """打印斩杀信息"""
        total_damage, sources, has_lethal = self.calculate_lethal()
        health, armor, total_hp = self.get_opponent_health()
        lifesteal_heal = getattr(self, "_last_lifesteal_heal", 0)
        deathrattle_armor = getattr(self, "_last_deathrattle_armor", 0)
        effective_hp = self.get_opponent_effective_hp()

        # 检查对手嘲讽
        opp_board = self.game_state.get_board(self.game_state.opponent_player_id) if self.game_state.opponent_player_id else []
        opp_taunts = living_taunt_minions(opp_board, self.game_state)

        print("\n" + "=" * 60)
        if has_lethal:
            print("⚔️  斩杀！有斩杀机会！ ⚔️")
        else:
            if lifesteal_heal > 0 or deathrattle_armor > 0:
                extra = []
                if lifesteal_heal > 0:
                    extra.append(f"吸血+{lifesteal_heal}")
                if deathrattle_armor > 0:
                    extra.append(f"亡语+{deathrattle_armor}")
                print(
                    f"总伤害: {total_damage} / 对手有效血量: {effective_hp} "
                    f"(含{', '.join(extra)}, 还差 {effective_hp - total_damage})"
                )
            else:
                print(f"总伤害: {total_damage} / 对手血量: {total_hp} (还差 {total_hp - total_damage})")

        print("=" * 60)
        if lifesteal_heal > 0 or deathrattle_armor > 0:
            parts = [f"对手血量: {health} + 护甲: {armor}"]
            if lifesteal_heal > 0:
                parts.append(f"清嘲吸血: {lifesteal_heal}")
            if deathrattle_armor > 0:
                parts.append(f"亡语加血/甲: {deathrattle_armor}")
            print(f"{' + '.join(parts)} = 有效: {effective_hp}")
        else:
            print(f"对手血量: {health} + 护甲: {armor} = 总计: {total_hp}")

        # 显示嘲讽信息
        if opp_taunts:
            print(f"⚠️  对手嘲讽: {len(opp_taunts)} 个")
            for taunt in opp_taunts:
                shield = "🛡️" if taunt.tags.get("DIVINE_SHIELD", 0) else ""
                ls = "💚吸血" if self._has_lifesteal(taunt) else ""
                ps = "☠️剧毒" if self._has_poisonous(taunt) else ""
                print(
                    f"     {shield}{ls}{ps} {taunt.card_id or '随从'} "
                    f"({taunt.atk}/{taunt.current_health})"
                )

        print(f"我方总伤害: {total_damage}")
        print("\n伤害来源:")

        if sources:
            for source in sources:
                print(f"  • {source}")
        else:
            print("  无可用伤害来源")

        print("=" * 60)
