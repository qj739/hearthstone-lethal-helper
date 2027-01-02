# spell_board.py - 手牌法术解场 / 直伤，参与场攻与清嘲讽模拟

from __future__ import annotations

import contextvars
import json
import random
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from enum import IntEnum
from functools import lru_cache
from pathlib import Path

from hdt_python.app_paths import resource_path
from typing import Callable, Dict, List, Optional, Tuple, TYPE_CHECKING

from .board_damage import apply_divine_shield_to_hits
from .combat_sim import project_board_face_after_spell
from .deathrattle import on_minion_died, remove_dead_taunts, resolve_minion_death

if TYPE_CHECKING:
    from .power_parser import Entity, GameState

MC_TRIALS = 2000
# 法术 combo 搜索上限；None = 全枚举（子集+排列+空序列，仍受 mana_budget 剪枝）
MAX_SPELL_SEQUENCES: Optional[int] = None
# 单条 combo 最多几张法术；None = 不限制
MAX_SPELL_COMBO_LEN: Optional[int] = 7
# 己方场面最多 7 个随从；满场时法术/技能/战吼都不能再召唤
MAX_BOARD_MINIONS = 7


def _rng_or_default(rng: Optional[random.Random] = None) -> random.Random:
    """分层推断等无显式 RNG 时用固定种子，保证结果稳定。"""
    return rng if rng is not None else random.Random(0)


# 圣杖埃提耶识：法术伤害与治疗翻倍
ATIESH_WEAPON_IDS = frozenset({
    "TIME_890t",   # 圣杖埃提耶识（Medivh the Hallowed 衍生）
    "TIME_890t1",
})


@dataclass
class SpellApplyResult:
    """法术模拟结果。"""
    opponent_lifesteal_heal: int = 0
    direct_face_damage: int = 0  # 对敌方英雄的直接伤害（如月亮井）
    battlecry_face_damage: int = 0  # 战吼随从造成的打脸（与法术分项分开）
    self_hero_damage: int = 0  # 对我方英雄的自伤（如夜影花茶）
    self_hero_heal: int = 0  # 法术吸血等为我方英雄回复
    drinks_after: int = 0  # 打出后剩余杯数；0 表示不回手
    add_hand_spell_id: Optional[str] = None  # 置入手的衍生法术 card_id
    add_hand_spell_damage: int = 0  # 衍生法术的动态伤害（如影叶瓶子）
    add_hand_pending: List[Tuple[str, int, int]] = field(default_factory=list)
    # (card_id, cost, override_damage)；override_damage>0 时覆盖默认伤害
    mana_crystal_gain: int = 0  # 野性成长等：增加剩余可用法力
    consume_hand_entity_ids: Tuple[int, ...] = ()
    # 本步是否对敌方英雄造成过伤害（含圣盾吸收）：后续步骤应按无盾结算
    broke_enemy_hero_shield: bool = False
    # 饮血术等：刷新英雄技能（含双英雄技能），序列后可再点一次
    refresh_hero_powers: int = 0
    # direct_face_damage 中由并入序列的英雄技能（火冲等）造成的部分，供分项归入「技能」
    hero_power_face_damage: int = 0


@dataclass(frozen=True)
class BoardSpellDef:
    card_ids: Tuple[str, ...]
    base_cost: int
    name: str
    apply: Callable[..., SpellApplyResult]
    cost_fn: Optional[Callable[["GameState", int], int]] = None
    uses_random: bool = False


# 会对己方随从造成伤害的法术（先打会清掉场面场攻）
SPELLS_DAMAGE_ALL_MINIONS = frozenset({
    "CATA_581",   # 屠灭
    "CS2_062",    # 地狱烈焰
    "CORE_CS2_062",
    "LOOT_417",   # 大灾变
    "GDB_301",    # 超级新星
})


def has_atiesh_weapon(gs: "GameState", player_id: int) -> bool:
    weapon = gs.get_weapon(player_id)
    if not weapon or weapon.current_durability <= 0:
        return False
    cid = weapon.card_id or ""
    return cid in ATIESH_WEAPON_IDS


def total_spell_power(gs: Optional["GameState"], player_id: Optional[int]) -> int:
    """场面法强 + 英雄 CURRENT_SPELLPOWER_BASE（如艾杰斯亚导师 +2）。"""
    if gs is None or player_id is None:
        return 0
    total = 0
    for entity in gs.get_board(player_id):
        if entity.current_health > 0:
            total += int(entity.tags.get("SPELLPOWER", 0) or 0)
    hero = gs.get_hero(player_id)
    if hero:
        total += int(hero.tags.get("CURRENT_SPELLPOWER_BASE", 0) or 0)
    return total


def scaled_spell_damage(base: int, *, mult: int = 1, spell_power: int = 0) -> int:
    """炉石法术伤害：(基础 + 法强) × 埃提耶识翻倍。"""
    return (max(base, 0) + spell_power) * mult


def spell_effect_multiplier(gs: "GameState", player_id: int) -> int:
    """埃提耶识翻倍；场面/英雄法强见 total_spell_power + scaled_spell_damage。"""
    return 2 if has_atiesh_weapon(gs, player_id) else 1


def _dragon_race_value(tags: dict) -> object:
    return (
        tags.get("CARDRACE")
        or tags.get("RACE")
        or tags.get("516")
    )


# cards.json 未收录的已知野兽 token（如鼠吻贮藏者 JAIL_877t）
_KNOWN_BEAST_CARD_IDS = frozenset({
    "JAIL_877t",
})

# CardClass.PALADIN；日志里可能是字符串或枚举数值
_PALADIN_CLASS_VALUES = frozenset({"PALADIN", 5, "5"})


def entity_is_dragon(entity) -> bool:
    """随从实体是否为龙（CARDRACE / DRAGON 标签）。"""
    if entity is None:
        return False
    tags = getattr(entity, "tags", {}) or {}
    if tags.get("DRAGON"):
        return True
    if _dragon_race_value(tags) in ("DRAGON", 24):
        return True
    return card_id_is_dragon(getattr(entity, "card_id", "") or "")


_DRAGON_CARD_IDS: Optional[set] = None


def card_id_is_dragon(card_id: str) -> bool:
    """cards.json 牌面种族是否为龙。"""
    global _DRAGON_CARD_IDS
    if not card_id:
        return False
    if _DRAGON_CARD_IDS is None:
        ids: set = set()
        cards_path = resource_path("json", "cards.json")
        if cards_path.is_file():
            try:
                with open(cards_path, encoding="utf-8") as f:
                    for card in json.load(f):
                        cid = card.get("id") or ""
                        race = card.get("race") or ""
                        races = card.get("races") or []
                        if race == "DRAGON" or "DRAGON" in races:
                            ids.add(cid)
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                ids = set()
        _DRAGON_CARD_IDS = ids
    return card_id in _DRAGON_CARD_IDS


@lru_cache(maxsize=4096)
def card_id_is_beast(card_id: str) -> bool:
    """cards.json 牌面种族是否为野兽。"""
    if not card_id:
        return False
    if card_id in _KNOWN_BEAST_CARD_IDS:
        return True
    cards_path = resource_path("json", "cards.json")
    if not cards_path.is_file():
        return False
    try:
        with open(cards_path, encoding="utf-8") as f:
            for card in json.load(f):
                if card.get("id") == card_id:
                    race = card.get("race") or ""
                    races = card.get("races") or []
                    return race == "BEAST" or "BEAST" in races
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return False
    return False


def entity_is_beast(entity) -> bool:
    """随从实体是否为野兽（CARDRACE / BEAST 标签）。"""
    if entity is None:
        return False
    tags = getattr(entity, "tags", {}) or {}
    if tags.get("BEAST"):
        return True
    return _dragon_race_value(tags) in ("BEAST", 20)


def unit_is_beast(unit: dict) -> bool:
    """模拟场面 dict 是否为野兽。"""
    if unit.get("beast"):
        return True
    tags = unit.get("tags") or {}
    if tags.get("BEAST"):
        return True
    race = unit.get("cardrace") or _dragon_race_value(tags)
    if race in ("BEAST", 20):
        return True
    return card_id_is_beast(unit.get("card_id") or "")


def unit_is_dragon(unit: dict) -> bool:
    """模拟场面 dict 是否为龙。"""
    if unit.get("dragon"):
        return True
    tags = unit.get("tags") or {}
    if tags.get("DRAGON"):
        return True
    race = unit.get("cardrace") or _dragon_race_value(tags)
    return race in ("DRAGON", 24)


_UNDEAD_CARD_IDS: Optional[set] = None
_KNOWN_UNDEAD_CARD_IDS = frozenset({"HERO_11bpt"})


def card_id_is_undead(card_id: str) -> bool:
    """cards.json 牌面种族是否为亡灵。"""
    global _UNDEAD_CARD_IDS
    if not card_id:
        return False
    if card_id in _KNOWN_UNDEAD_CARD_IDS:
        return True
    if _UNDEAD_CARD_IDS is None:
        ids: set = set(_KNOWN_UNDEAD_CARD_IDS)
        cards_path = resource_path("json", "cards.json")
        if cards_path.is_file():
            try:
                with open(cards_path, encoding="utf-8") as f:
                    for card in json.load(f):
                        cid = card.get("id") or ""
                        race = card.get("race") or ""
                        races = card.get("races") or []
                        if race == "UNDEAD" or "UNDEAD" in races:
                            ids.add(cid)
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                ids = set(_KNOWN_UNDEAD_CARD_IDS)
        _UNDEAD_CARD_IDS = ids
    return card_id in _UNDEAD_CARD_IDS


def unit_is_undead(unit: dict) -> bool:
    """模拟场面 dict 是否为亡灵。"""
    if unit.get("undead"):
        return True
    tags = unit.get("tags") or {}
    if tags.get("UNDEAD"):
        return True
    race = unit.get("cardrace") or _dragon_race_value(tags)
    if race in ("UNDEAD", 11, "11"):
        return True
    return card_id_is_undead(unit.get("card_id") or "")


@lru_cache(maxsize=4096)
def card_id_is_paladin(card_id: str) -> bool:
    """cards.json 牌面职业是否为圣骑士。"""
    if not card_id:
        return False
    cards_path = resource_path("json", "cards.json")
    if not cards_path.is_file():
        return False
    try:
        with open(cards_path, encoding="utf-8") as f:
            for card in json.load(f):
                if card.get("id") == card_id:
                    return card.get("cardClass") == "PALADIN"
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return False
    return False


def entity_is_paladin(entity) -> bool:
    """随从实体是否为圣骑士职业牌。"""
    if entity is None:
        return False
    tags = getattr(entity, "tags", {}) or {}
    cls = tags.get("CLASS") or tags.get("CARDCLASS")
    if cls in _PALADIN_CLASS_VALUES:
        return True
    return card_id_is_paladin(getattr(entity, "card_id", None) or "")


def unit_is_paladin(unit: dict) -> bool:
    """模拟场面 dict 是否为圣骑士随从。"""
    if unit.get("paladin") or unit.get("card_class") == "PALADIN":
        return True
    tags = unit.get("tags") or {}
    cls = tags.get("CLASS") or tags.get("CARDCLASS") or unit.get("card_class")
    if cls in _PALADIN_CLASS_VALUES:
        return True
    return card_id_is_paladin(unit.get("card_id") or "")


def _apply_damage(
    unit: dict,
    amount: int,
    *,
    taunts: Optional[List[dict]] = None,
    fighters: Optional[List[dict]] = None,
) -> int:
    """对模拟单位造成伤害。击杀时触发亡语。

    返回值曾表示「对手因吸血回复」，但法术/效果打到吸血随从上并不会触发吸血
    （吸血只在随从造成伤害时触发），故恒为 0；交换反击吸血见 combat_sim。
    """
    if amount <= 0 or unit.get("health", 0) <= 0:
        return 0
    was_alive = unit.get("health", 0) > 0
    if unit.get("shield"):
        # 圣盾挡掉整次伤害（旧逻辑只挡 1 点：2 伤打 2/2 圣盾算成剩 1 血，对账发现）
        unit["shield"] = False
        return 0
    from .board_damage import cap_hit_damage
    from .combat_sim import apply_enrage_if_damaged, enrage_pending
    from .deathrattle import note_enemy_minion_damaged

    amount = cap_hit_damage(unit, amount)
    enrage = enrage_pending(unit)
    hp_before = int(unit.get("health", 0) or 0)
    unit["health"] -= amount
    apply_enrage_if_damaged(unit, hp_before, enrage)
    if taunts is not None and any(u is unit for u in taunts):
        note_enemy_minion_damaged(unit, taunts)
    if was_alive and unit.get("health", 0) <= 0 and taunts is not None and fighters is not None:
        resolve_minion_death(unit, taunts, fighters)
    return 0


def _heal_unit(unit: dict, amount: int) -> None:
    if amount <= 0 or unit.get("health", 0) <= 0:
        return
    unit["health"] += amount


def _remove_dead_taunts(taunts: List[dict]) -> None:
    remove_dead_taunts(taunts)


def _is_unit_frozen(unit: dict) -> bool:
    return bool(unit.get("frozen", False))


def _steal_enemy_minion_to_fighter(
    unit: dict,
    taunts: List[dict],
    fighters: List[dict],
) -> bool:
    """
    疯狂药水：移出敌方场面，加入己方可攻击列表（不触发亡语）。
    未冰冻则可当回合攻击打脸。
    """
    if unit.get("health", 0) <= 0 or unit.get("kind") == "hero":
        return False
    if int(unit.get("atk", 0) or 0) > 2:
        return False
    if unit.get("spell_immune"):
        return False
    frozen = _is_unit_frozen(unit)
    fighters.append({
        "kind": "minion",
        "entity_id": unit.get("entity_id"),
        "card_id": unit.get("card_id", ""),
        "atk": int(unit.get("atk", 0) or 0),
        "health": int(unit.get("health", 0) or 0),
        "shield": bool(unit.get("shield")),
        "poisonous": bool(unit.get("poisonous")),
        "lifesteal": bool(unit.get("lifesteal")),
        "taunt": bool(unit.get("taunt")),
        "stolen_turn": True,
        "frozen": frozen,
        "attacks_left": 0 if frozen else 1,
        "can_face": not frozen,
        "rush": False,
        "charge": False,
    })
    apply_leokk_aura_on_minion_added(fighters, fighters[-1])
    unit["health"] = 0
    _remove_dead_taunts(taunts)
    return True


def _living_enemy_board_minions(taunts: List[dict]) -> List[dict]:
    """模拟中的敌方场面随从（休眠随从本回合忽视）。"""
    from .combat_sim import unit_is_active_minion

    return [t for t in taunts if unit_is_active_minion(t)]


def _living_enemy_taunts(taunts: List[dict]) -> List[dict]:
    """存活且带嘲讽的敌方随从（休眠忽视）。

    斩杀模拟默认：单体法术点敌方随从时仅用此列表（卡牌另有说明的除外）。
    """
    from .combat_sim import unit_is_dormant

    return [
        t for t in _living_enemy_board_minions(taunts)
        if t.get("taunt") and not unit_is_dormant(t)
    ]


def _spell_blocking_taunts(taunts: List[dict]) -> List[dict]:
    """存活的非魔免嘲讽随从（仅供调试/列举；嘲讽不阻挡法术选脸）。"""
    return [t for t in _living_enemy_taunts(taunts) if not t.get("spell_immune")]


def _can_spell_hit_enemy_face(taunts: List[dict]) -> bool:
    """指向性法术可否对敌方英雄造成直伤。

    炉石规则：嘲讽只限制攻击目标，不阻止法术/英雄技能选脸。
    （须指定「敌方随从」的牌走 `_apply_targeted_minion` 等分支，不会调用本函数。）
    """
    _ = taunts
    return True


# 表一「清场指向性法术」：无嘲讽时可遍历敌方随从（见 CLEAR_TARGETED_SPELL_TABLE.md）
CLEAR_TARGETED_POINTED_SPELL_IDS = frozenset({
    "CATA_303", "CATA_978", "CFM_662", "CORE_EX1_309", "CORE_EX1_391",
    "CORE_RLK_087", "CORE_SW_108", "DAL_716", "DED_517", "DMF_117",
    "DMF_117t", "DMF_117t2", "DREAM_01", "EDR_262", "EDR_460", "ETC_394",
    "FIR_954", "GDB_460", "GDB_902", "JAM_002", "MIS_903", "NX2_020",
    "REV_239", "REV_249", "REV_939", "RLK_018", "SCH_512", "SW_090",
    "SW_108", "SW_108t", "TIME_216", "TIME_433", "TIME_712", "TLC_901",
    "ULD_714", "UNG_955", "VAC_404", "VAC_404t1", "VAC_404t2", "VAC_951",
    "VAC_951t", "VAC_951t2", "WC_021", "WORK_014", "WW_393",
})


# 须指定敌方随从方可打出（无随从时不可对英雄单独使用）
SPELL_REQUIRES_ENEMY_MINION = frozenset({
    "TTN_853",  # 审判恶徒
    "CS1_130", "CORE_CS1_130",  # 神圣惩击：只能打随从
    "ICC_055", "CORE_ICC_055",  # 吸取灵魂：只能打随从
    "REV_369", "CORE_REV_369",  # 间接伤害：须有敌方随从
})

# 须指定友方随从方可打出
SPELL_REQUIRES_FRIENDLY_MINION = frozenset({
    "WW_027",  # 可靠陪伴
    "BE_152t",  # 太阳的祝福（太阳舞者衍生）
    "MAW_021",  # 问心无愧
    "CORE_MAW_021",
    "CORE_BT_292", "BT_292",  # 阿达尔之手（斩杀搜索只对友方）
    "JAIL_913",  # 拦住他们！
    "ETC_201", "ETC_201t", "ETC_201t2",  # 一串香蕉
    "REV_842", "CORE_REV_842",  # 晋升：白银之手新兵
    "KAR_077", "CORE_KAR_077", "WON_309",  # 银月城传送门（斩杀只 buff 友方）
    "CAP_801",  # 幽魂不散
    "CATA_306", "CATA_306t1", "CATA_306t2",  # 教派分歧（合体 / 已裂变）
    "DINO_432",  # 奔行豹面具：指定友方设为 5/4（斩杀只 buff 友方）
})

# 须指定友方白银之手新兵方可打出
SPELL_REQUIRES_SILVER_HAND_RECRUIT = frozenset({
    "REV_842", "CORE_REV_842",  # 晋升
})


def is_silver_hand_recruit_card_id(card_id: Optional[str]) -> bool:
    """白银之手新兵：CS2_101t / CS2_101t2…（含 CORE_/VAN_ 前缀）。"""
    cid = (card_id or "").strip()
    if not cid:
        return False
    for prefix in ("CORE_", "VAN_"):
        if cid.startswith(prefix):
            cid = cid[len(prefix):]
            break
    return cid.startswith("CS2_101t")



def enemy_board_has_targetable_minion(
    gs: "GameState",
    player_id: int,
) -> bool:
    """对手场面是否存在可被法术指定的随从（非魔免）。"""
    board = _sim_enemy_board_for_apply(gs, player_id)
    return bool([
        t for t in _living_enemy_board_minions(board)
        if not t.get("spell_immune")
    ])


def friendly_board_has_spell_target_minion(
    gs: "GameState",
    player_id: int,
) -> bool:
    """己方场面是否存在可被法术指定的随从（非魔免）。"""
    from .lethal_checker import LethalChecker

    lc = LethalChecker(gs)
    board_view = gs.get_overlay_board(player_id)
    fighters = lc._build_fighters(board_view, player_id)
    return bool(_friendly_spell_target_minions(fighters, gs, player_id))


def friendly_board_has_silver_hand_recruit(
    gs: "GameState",
    player_id: int,
) -> bool:
    """己方场面是否存在可被法术指定的白银之手新兵。"""
    from .lethal_checker import LethalChecker

    lc = LethalChecker(gs)
    board_view = gs.get_overlay_board(player_id)
    fighters = lc._build_fighters(board_view, player_id)
    for _src, _key, unit in _friendly_spell_target_minions(fighters, gs, player_id):
        if is_silver_hand_recruit_card_id(unit.get("card_id")):
            return True
    return False


def pick_judge_unworthy_target(taunts: List[dict]) -> Optional[dict]:
    """审判恶徒点选：优先最高生命，其次最高攻击的敌方随从。"""
    living = [
        t for t in _living_enemy_board_minions(taunts)
        if not t.get("spell_immune")
    ]
    if not living:
        return None
    return max(
        living,
        key=lambda t: (int(t.get("health", 0) or 0), int(t.get("atk", 0) or 0)),
    )


def clear_targeted_pointed_allows_no_taunt_minion(
    *,
    card: Optional["Entity"] = None,
    card_id: Optional[str] = None,
    defn: Optional[BoardSpellDef] = None,
) -> bool:
    """清场指向性法术：无嘲讽时允许点敌方随从。"""
    cid = card_id or (getattr(card, "card_id", None) if card else None)
    if cid and cid in CLEAR_TARGETED_POINTED_SPELL_IDS:
        return True
    if defn is not None:
        return any(c in CLEAR_TARGETED_POINTED_SPELL_IDS for c in defn.card_ids)
    return False


def _resolve_allow_no_taunt_minion_targets(
    *,
    allow_no_taunt_minion_targets: bool = False,
    card: Optional["Entity"] = None,
) -> bool:
    return allow_no_taunt_minion_targets or clear_targeted_pointed_allows_no_taunt_minion(
        card=card,
    )


# 指定目标方案：{手牌实体 id: 目标随从实体 id}。由 LethalChecker 在「有随机打敌方随从
# 收益」的线里设置（棘嗣幼龙回合结束随机攻击、随机分配伤害的法术等）：此时削减/清掉
# 非嘲讽随从能提高打脸期望，而默认规则「无嘲讽不点非嘲讽随从」会让这类法术什么都不做。
_SPELL_TARGET_PLAN: contextvars.ContextVar = contextvars.ContextVar(
    "spell_target_plan", default=None,
)


# 指定目标为「敌方英雄」（对账：日志里 Target 是对手英雄时）
SPELL_TARGET_FACE = -1

# 序列结算中「当前这一步」的牌：很多卡的 apply 调用选目标辅助函数时没把 card 传下去
# （火球术等），选目标函数取不到 card 时用它，指定目标方案才能对所有卡生效。
_CURRENT_STEP_CARD: contextvars.ContextVar = contextvars.ContextVar(
    "current_step_card", default=None,
)
# 当前这步之后还要打的牌 (steps, 打完这步后剩余法力)：抉择类效果（克苏恩技能）据此往后看
_REMAINING_STEPS: contextvars.ContextVar = contextvars.ContextVar(
    "remaining_steps", default=None,
)


# 「消耗你所有的法力值」：打出后剩余法力归零（禁忌之果）
CONSUME_ALL_MANA_IDS = frozenset({"YOG_529"})


def remaining_steps_after_current():
    """返回 (后续步骤列表, 剩余法力) 或 None。"""
    return _REMAINING_STEPS.get()


class SpellTargetPlan:
    """一条候选线的指定目标；used 记录哪些手牌确实走了「选随从目标」。"""

    def __init__(self, targets: Optional[Dict[int, int]] = None):
        self.targets: Dict[int, int] = dict(targets or {})
        self.used: set = set()

    def key(self) -> tuple:
        return tuple(sorted(self.targets.items()))


@contextmanager
def spell_target_plan(plan: Optional[SpellTargetPlan]):
    """在 with 块内让指定手牌只打指定目标（plan 为 None 时不改变任何行为）。"""
    token = _SPELL_TARGET_PLAN.set(plan)
    try:
        yield plan
    finally:
        _SPELL_TARGET_PLAN.reset(token)


def current_spell_target_plan() -> Optional[SpellTargetPlan]:
    return _SPELL_TARGET_PLAN.get()


# 对账：日志里已选定的抉择分支（SubOption），有此值时抉择牌按它结算而不是挑最优分支
_FORCED_CHOICE: contextvars.ContextVar = contextvars.ContextVar("forced_choice", default=None)


@contextmanager
def forced_choose_one(card_entity_id: Optional[int], index: Optional[int]):
    token = _FORCED_CHOICE.set(
        (card_entity_id, index) if card_entity_id is not None and index is not None and index >= 0
        else None
    )
    try:
        yield
    finally:
        _FORCED_CHOICE.reset(token)


def forced_choice_index(card=None) -> Optional[int]:
    """当前这张牌被指定的抉择分支（0=第一项），无指定返回 None。"""
    v = _FORCED_CHOICE.get()
    if v is None:
        return None
    eid, idx = v
    if card is None:
        card = _CURRENT_STEP_CARD.get()
    if card is not None and getattr(card, "entity_id", None) not in (None, eid):
        return None
    return idx


def forced_spell_target(card: Optional["Entity"]) -> Optional[int]:
    """当前方案给这张牌指定的目标实体 id（无方案或未指定时为 None）。"""
    plan = _SPELL_TARGET_PLAN.get()
    if plan is None:
        return None
    if card is None:
        card = _CURRENT_STEP_CARD.get()
    if card is None:
        return None
    eid = getattr(card, "entity_id", None)
    if eid is None or eid not in plan.targets:
        return None
    plan.used.add(eid)
    return plan.targets[eid]


def forced_friendly_fighter_index(card: Optional["Entity"], fighters: List[dict]) -> Optional[int]:
    """方案指定这张牌打我方某个随从时（对账：日志里实际点了自己的随从），返回它在 fighters 的下标。"""
    plan = _SPELL_TARGET_PLAN.get()
    if plan is None:
        return None
    if card is None:
        card = _CURRENT_STEP_CARD.get()
    eid = getattr(card, "entity_id", None) if card is not None else None
    if eid is None or eid not in plan.targets:
        return None
    tid = plan.targets[eid]
    for i, u in enumerate(fighters):
        if u.get("kind") == "minion" and u.get("entity_id") == tid and int(u.get("health", 0) or 0) > 0:
            plan.used.add(eid)
            return i
    return None


def _step_is_minion_battlecry(card: Optional["Entity"] = None) -> bool:
    """当前结算的是随从（战吼）：扰魔只挡法术 / 英雄技能，战吼仍可指定扰魔随从。"""
    if card is None:
        card = _CURRENT_STEP_CARD.get()
    if card is None:
        return False
    if getattr(card, "is_minion", False):
        return True
    return str(getattr(card, "cardtype", "") or "").upper() == "MINION"


def _untargetable(t: dict, card: Optional["Entity"] = None) -> bool:
    return bool(t.get("spell_immune")) and not _step_is_minion_battlecry(card)


def _iter_spell_minion_target_indices(
    taunts: List[dict],
    *,
    allow_all_without_taunt: bool = False,
    card: Optional["Entity"] = None,
) -> List[int]:
    """
    斩杀模拟：单体法术点随从时，场上仍有嘲讽则只试嘲讽随从；
    无嘲讽时默认不用法术点随从；清场指向性法术可遍历存活敌方随从。
    指定目标方案（spell_target_plan）给这张牌指定了目标时，只返回该目标（不受上述限制）。
    """
    forced = forced_spell_target(card)
    if forced == SPELL_TARGET_FACE:
        return []  # 指定打脸：不点任何随从
    if forced is not None:
        for i, t in enumerate(taunts):
            if (
                t.get("entity_id") == forced
                and t.get("health", 0) > 0
                and t.get("kind") != "hero"
                and not _untargetable(t, card)
            ):
                return [i]
        return []
    allow_all_without_taunt = _resolve_allow_no_taunt_minion_targets(
        allow_no_taunt_minion_targets=allow_all_without_taunt,
        card=card,
    )
    if _living_enemy_taunts(taunts):
        out: List[int] = []
        for i, t in enumerate(taunts):
            if t.get("health", 0) <= 0 or t.get("kind") == "hero":
                continue
            if not t.get("taunt") or _untargetable(t, card):
                continue
            out.append(i)
        return out
    if not allow_all_without_taunt:
        return []
    out: List[int] = []
    for i, t in enumerate(taunts):
        if t.get("health", 0) <= 0 or t.get("kind") == "hero":
            continue
        if _untargetable(t, card):
            continue
        out.append(i)
    return out


def _lethal_target_enemy_minions(
    taunts: List[dict],
    *,
    allow_all_without_taunt: bool = False,
    card: Optional["Entity"] = None,
) -> List[dict]:
    """消灭/沉默等点选随从：有嘲讽只选嘲讽；清场指向性无嘲讽时可点任意敌方随从。"""
    allow_all_without_taunt = _resolve_allow_no_taunt_minion_targets(
        allow_no_taunt_minion_targets=allow_all_without_taunt,
        card=card,
    )
    if not _living_enemy_taunts(taunts):
        if not allow_all_without_taunt:
            return []
        return [
            t for t in _living_enemy_board_minions(taunts)
            if not _untargetable(t, card)
        ]
    return [
        t for t in _living_enemy_board_minions(taunts)
        if t.get("taunt") and not _untargetable(t, card)
    ]


def _strip_enemy_minion_keywords(unit: dict) -> None:
    """衰变简化：去关键词与亡语标识，保留攻血/圣盾等身材。"""
    if unit.get("kind") == "hero" or unit.get("health", 0) <= 0:
        return
    unit["taunt"] = False
    unit["lifesteal"] = False
    unit["poisonous"] = False
    unit["spell_immune"] = False
    unit["charge"] = False
    unit["rush"] = False
    unit["card_id"] = ""


def _destroy_enemy_minion(
    unit: dict,
    taunts: List[dict],
    fighters: List[dict],
) -> None:
    """消灭敌方随从（非伤害），触发亡语。"""
    if unit.get("kind") == "hero" or unit.get("health", 0) <= 0:
        return
    unit["health"] = 0
    on_minion_died(unit, taunts, fighters)
    _remove_dead_taunts(taunts)


def _apply_random_destroy_enemy_minions(
    taunts: List[dict],
    fighters: List[dict],
    *,
    count: int,
    rng: Optional[random.Random] = None,
) -> SpellApplyResult:
    """随机消灭 count 个敌方随从（可重复随机直到不足）。"""
    roll = _rng_or_default(rng)
    for _ in range(max(count, 0)):
        living = _living_enemy_board_minions(taunts)
        if not living:
            break
        target = roll.choice(living)
        _destroy_enemy_minion(target, taunts, fighters)
    return SpellApplyResult()


def _hero_unit(enemy_shield: bool, *, hero_hp: Optional[int] = None) -> dict:
    """hero_hp 未知时用极大值，避免无场面上下文时误判「最低血=英雄」。"""
    hp = hero_hp if hero_hp is not None else 10**9
    return {
        "kind": "hero",
        "health": hp,
        "shield": enemy_shield,
        "lifesteal": False,
        "atk": 0,
        "poisonous": False,
    }


def _resolve_opponent_hero_hp(
    gs: Optional["GameState"],
    player_id: Optional[int],
) -> Optional[int]:
    """对手英雄有效生命（血+甲），用于「最低血量敌人」比较。"""
    if gs is None or player_id is None:
        return None
    opp = gs.opponent_player_id
    if opp is None or player_id != gs.local_player_id:
        if gs.local_player_id is not None and player_id == gs.opponent_player_id:
            opp = gs.local_player_id
        else:
            return None
    hero = gs.get_hero(opp)
    if hero is None:
        return None
    hp = hero.current_health + int(hero.tags.get("ARMOR", 0) or 0)
    if hp <= 0 and hero.health == 0:
        hp = 30
    return max(hp, 0)


def _hero_health_for_lowest(
    gs: Optional["GameState"],
    player_id: Optional[int],
    effective_hp: Optional[int],
) -> Optional[int]:
    """
    「生命值最低的敌人」只比较生命值，不含护甲（4 血 2 甲 vs 6 血随从 → 打英雄）。
    effective_hp 为线内已扣伤后的血+甲；伤害先扣甲，故剩余生命 = min(开局生命, 有效生命)。
    """
    if effective_hp is None:
        return None
    if gs is None or player_id is None:
        return effective_hp
    opp = gs.opponent_player_id if player_id == gs.local_player_id else gs.local_player_id
    hero = gs.get_hero(opp) if opp is not None else None
    if hero is None or (hero.current_health <= 0 and hero.health == 0):
        return effective_hp
    return max(0, min(int(hero.current_health), int(effective_hp)))


def _sim_enemy_board_for_apply(
    gs: Optional["GameState"],
    player_id: Optional[int],
) -> List[dict]:
    """从 GameState 构建敌方随从模拟列表（与 LethalChecker._build_enemy_minion_states 一致）。"""
    if gs is None or player_id is None:
        return []
    from .lethal_checker import LethalChecker

    return LethalChecker(gs)._build_enemy_minion_states(player_id)


def _target_key(unit: dict):
    if unit.get("kind") == "hero":
        return ("hero",)
    eid = unit.get("entity_id")
    if eid is not None:
        return ("minion", eid)
    return ("minion", id(unit))


def _apply_direct_face(damage: int, enemy_shield: bool) -> SpellApplyResult:
    dmg = max(damage, 0)
    face = apply_divine_shield_to_hits([dmg], enemy_shield)
    return SpellApplyResult(
        direct_face_damage=face,
        broke_enemy_hero_shield=bool(enemy_shield and dmg > 0),
    )


# 我方随从被自己的伤害打死后亡语对我方有利（萨恩诺斯巨兽：我方随从 +3 攻）：单体伤害可考虑点自己
FRIENDLY_SACRIFICE_DR_IDS = frozenset({"BE_749"})


def damage_friendly_minion(
    unit: dict, amount: int, *, taunts: List[dict], fighters: List[dict], enemy_shield: bool,
    rng: Optional[random.Random] = None,
) -> int:
    """伤害我方随从（圣盾挡一次），打死时结算复生 / 亡语。返回亡语打脸伤害。"""
    from .board_damage import cap_hit_damage
    from .deathrattle import resolve_minion_death

    if amount <= 0 or int(unit.get("health", 0) or 0) <= 0:
        return 0
    if unit.get("shield"):
        unit["shield"] = False
        return 0
    unit["health"] = int(unit.get("health", 0) or 0) - cap_hit_damage(unit, amount)
    if unit["health"] > 0:
        return 0
    dr = resolve_minion_death(unit, taunts, fighters, enemy_shield=enemy_shield, rng=rng)
    _remove_dead_taunts(taunts)
    return int(getattr(dr, "face_damage", 0) or 0)


def _friendly_sacrifice_indices(fighters: List[dict], amount: int) -> List[int]:
    """能被 amount 点伤害打死、且亡语对我方有利的我方随从。"""
    out = []
    for i, u in enumerate(fighters):
        if u.get("kind") != "minion" or (u.get("card_id") or "") not in FRIENDLY_SACRIFICE_DR_IDS:
            continue
        hp = int(u.get("health", 0) or 0)
        if 0 < hp <= amount and not u.get("shield"):
            out.append(i)
    return out


def _apply_optimal_single_target_damage(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    enemy_shield: bool,
    return_primary_key: bool = False,
    **_kw,
):
    """
    可选目标「造成 N 点伤害」：斩杀模拟考虑「打脸」或「点嘲讽随从」
   （无嘲讽时默认不点非嘲讽随从，见 `_iter_spell_minion_target_indices`）。
    在脸与各可点嘲讽之间选「法术直伤 + 解嘲后随从打脸」最大的目标。
    return_primary_key=True 时返回 (SpellApplyResult, primary_target_key)。
    """
    amount = max(damage, 0)
    if amount <= 0:
        empty = SpellApplyResult()
        return (empty, ("hero",)) if return_primary_key else empty

    own_idx = forced_friendly_fighter_index(_kw.get("card"), fighters)
    if own_idx is not None:
        face = damage_friendly_minion(
            fighters[own_idx], amount, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
        )
        res = SpellApplyResult(direct_face_damage=face)
        return (res, ("friendly", own_idx)) if return_primary_key else res

    best_score = -1
    best_face_hit = False
    best_minion_idx: Optional[int] = None
    best_own_idx: Optional[int] = None

    def _score_own(j: int) -> int:
        ts = deepcopy(taunts)
        fs = deepcopy(fighters)
        face = damage_friendly_minion(fs[j], amount, taunts=ts, fighters=fs, enemy_shield=enemy_shield)
        return face + project_board_face_after_spell(ts, fs, enemy_shield)

    def _score(hit_face: bool, minion_idx: Optional[int]) -> int:
        ts = deepcopy(taunts)
        fs = deepcopy(fighters)
        direct = 0
        board_shield = enemy_shield
        if hit_face:
            direct = apply_divine_shield_to_hits([amount], enemy_shield)
            # 打脸破盾后，场面打脸按无盾计算
            if enemy_shield and amount > 0:
                board_shield = False
        else:
            assert minion_idx is not None
            target = ts[minion_idx]
            _, direct, _ = _apply_damage_to_unit(
                target, amount, taunts=ts, fighters=fs, enemy_shield=enemy_shield,
            )
            _remove_dead_taunts(ts)
        return direct + project_board_face_after_spell(ts, fs, board_shield)

    if _can_spell_hit_enemy_face(taunts) and forced_spell_target(_kw.get("card")) in (
        None, SPELL_TARGET_FACE,
    ):
        face_score = _score(True, None)
        best_score = face_score
        best_face_hit = True

    for i in _iter_spell_minion_target_indices(taunts, card=_kw.get("card")):
        s = _score(False, i)
        if s > best_score:
            best_score = s
            best_face_hit = False
            best_minion_idx = i

    if forced_spell_target(_kw.get("card")) is None:
        for j in _friendly_sacrifice_indices(fighters, amount):
            s = _score_own(j)
            if s > best_score:
                best_score = s
                best_face_hit = False
                best_minion_idx = None
                best_own_idx = j

    if best_score < 0:
        empty = SpellApplyResult()
        return (empty, ("hero",)) if return_primary_key else empty

    if best_own_idx is not None:
        face = damage_friendly_minion(
            fighters[best_own_idx], amount, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
        )
        res = SpellApplyResult(direct_face_damage=face)
        return (res, ("friendly", best_own_idx)) if return_primary_key else res

    if best_face_hit:
        res = _apply_direct_face(amount, enemy_shield)
        return (res, ("hero",)) if return_primary_key else res

    assert best_minion_idx is not None
    res = SpellApplyResult()
    target = taunts[best_minion_idx]
    heal, face, _ = _apply_damage_to_unit(
        target, amount, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
    )
    res.opponent_lifesteal_heal = heal
    res.direct_face_damage = face
    _remove_dead_taunts(taunts)
    if return_primary_key:
        return res, _target_key(target)
    return res


def _effective_health(unit: dict) -> int:
    return max(int(unit.get("health", 0) or 0), 0)


def _pick_lowest_unit(
    units: List[dict],
    rng: Optional[random.Random] = None,
) -> Optional[dict]:
    alive = [
        u for u in units
        if u.get("kind") == "hero" or _effective_health(u) > 0
    ]
    if not alive:
        return None
    lowest = min(_effective_health(u) for u in alive)
    tied = [u for u in alive if _effective_health(u) == lowest]
    # 并列最低血时实战随机；无 rng 时不偏英雄，避免误报 100% 打脸斩杀
    if len(tied) == 1:
        return tied[0]
    if rng is not None:
        return rng.choice(tied)
    return next((u for u in tied if u.get("kind") != "hero"), tied[0])


def board_enables_lowest_hit_face_lethal(
    *,
    board_face: int,
    opponent_hp: int,
    enemy_minion_healths: List[int],
    hit_damage: int,
) -> bool:
    """
    球霸等「对生命值最低的敌人造成伤害」斩杀判定（先攻后法）：

    1) 先看：场攻 + 该伤害 是否足以斩杀；
    2) 若可以：再看出不打出该牌、仅用场攻打脸，能否把敌方英雄压到
       **严格**生命值最低（并列不算，实战随机，非 100%）；
    3) 两者皆可 ⇒ 可用该牌打脸斩杀。
    """
    board = max(0, int(board_face or 0))
    opp = max(0, int(opponent_hp or 0))
    hit = max(0, int(hit_damage or 0))
    if opp <= 0 or hit <= 0:
        return False
    # 1) 加上这 N 点能不能杀
    if board + hit < opp:
        return False
    # 2) 不出该牌：场攻全打脸后，英雄是否成为唯一最低血敌人
    living = [max(0, int(h)) for h in enemy_minion_healths if int(h or 0) > 0]
    hero_after = opp - board
    if hero_after <= 0:
        return True
    if not living:
        return True
    return hero_after < min(living)


def _living_enemy_units(
    taunts: List[dict],
    enemy_shield: bool,
    *,
    spell_targetable_only: bool = False,
    hero_hp: Optional[int] = None,
) -> List[dict]:
    from .combat_sim import unit_is_dormant

    units: List[dict] = []
    for t in taunts:
        if t.get("health", 0) <= 0:
            continue
        # 休眠/不可碰：球霸等「最低血敌人」与实战一致，跳过
        if unit_is_dormant(t):
            continue
        if spell_targetable_only and t.get("spell_immune"):
            continue
        units.append(t)
    units.append(_hero_unit(enemy_shield, hero_hp=hero_hp))
    return units


def _damage_dealt_preview(unit: dict, amount: int) -> int:
    """预估对随从造成的伤害量（含破圣盾的 1 点），用于法术吸血。"""
    if amount <= 0 or unit.get("health", 0) <= 0:
        return 0
    amt = amount
    dealt = 0
    if unit.get("shield"):
        dealt += 1
        amt -= 1
        if amt <= 0:
            return dealt
    dealt += min(amt, max(unit.get("health", 0), 0))
    return dealt


def _apply_damage_to_unit(
    unit: dict,
    amount: int,
    *,
    taunts: List[dict],
    fighters: List[dict],
    enemy_shield: bool,
) -> Tuple[int, int, int]:
    """返回 (对手随从吸血回复, 对英雄直伤, 实际伤害量)。"""
    if amount <= 0:
        return 0, 0, 0
    if unit.get("kind") == "hero":
        face = apply_divine_shield_to_hits([amount], enemy_shield)
        unit["shield"] = False
        return 0, face, 0
    from .board_damage import cap_hit_damage

    amount = cap_hit_damage(unit, amount)
    dealt = _damage_dealt_preview(unit, amount)
    heal = _apply_damage(unit, amount, taunts=taunts, fighters=fighters)
    return heal, 0, dealt


def _apply_lowest_enemy_hits(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    hits: int,
    enemy_shield: bool,
    self_lifesteal: bool = False,
    rng: Optional[random.Random] = None,
    **kw,
) -> SpellApplyResult:
    gs = kw.get("gs")
    player_id = kw.get("player_id")
    opp_hp_kw = kw.get("opponent_hero_hp")
    hero_hp = (
        opp_hp_kw if opp_hp_kw is not None
        else _resolve_opponent_hero_hp(gs, player_id)
    )
    shield = enemy_shield
    roll = rng if rng is not None else kw.get("rng")
    res = SpellApplyResult()
    for _ in range(hits):
        units = _living_enemy_units(
            taunts, shield, spell_targetable_only=True,
            hero_hp=_hero_health_for_lowest(gs, player_id, hero_hp),
        )
        target = _pick_lowest_unit(units, rng=roll)
        if target is None:
            break
        heal, face, dealt = _apply_damage_to_unit(
            target, damage, taunts=taunts, fighters=fighters, enemy_shield=shield,
        )
        res.opponent_lifesteal_heal += heal
        res.direct_face_damage += face
        if self_lifesteal and target.get("kind") != "hero":
            res.self_hero_heal += dealt
        if target.get("kind") == "hero":
            if enemy_shield and damage > 0:
                res.broke_enemy_hero_shield = True
            if shield and damage > 0:
                shield = False
            elif face > 0 and hero_hp is not None:
                hero_hp = max(0, hero_hp - face)
    _remove_dead_taunts(taunts)
    return res


def _apply_split_to_lowest(
    taunts: List[dict],
    fighters: List[dict],
    total_damage: int,
    *,
    enemy_shield: bool,
    rng: Optional[random.Random] = None,
) -> SpellApplyResult:
    res = SpellApplyResult()
    remaining = total_damage
    while remaining > 0:
        units = _living_enemy_units(taunts, enemy_shield, spell_targetable_only=True)
        target = _pick_lowest_unit(units, rng=rng)
        if target is None:
            break
        heal, face, _ = _apply_damage_to_unit(
            target, 1, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
        )
        res.opponent_lifesteal_heal += heal
        res.direct_face_damage += face
        remaining -= 1
    _remove_dead_taunts(taunts)
    return res


def _apply_random_enemy_hits(
    taunts: List[dict],
    fighters: List[dict],
    *,
    hits: int,
    damage: int,
    enemy_shield: bool,
    rng: Optional[random.Random] = None,
    exclude_hero: bool = False,
    distinct_targets: bool = False,
    exclude_keys: Optional[set] = None,
) -> SpellApplyResult:
    """distinct_targets=True 时各次伤害不能重复命中同一单位；exclude_keys 预先排除（如奥术弹幕主目标）。"""
    from .combat_sim import unit_is_dormant

    res = SpellApplyResult()
    roll = _rng_or_default(rng)
    used: set = set(exclude_keys or ())
    shield = enemy_shield
    hero = None if exclude_hero else _hero_unit(shield)
    for _ in range(hits):
        # 休眠随从不可被随机点名（灭绝圣物等）
        units = [
            t for t in taunts
            if t.get("health", 0) > 0 and not unit_is_dormant(t)
        ]
        if hero is not None:
            hero["shield"] = shield
            units.append(hero)
        units = [u for u in units if _target_key(u) not in used]
        if not units:
            break
        target = roll.choice(units)
        if distinct_targets:
            used.add(_target_key(target))
        heal, face, _ = _apply_damage_to_unit(
            target, damage, taunts=taunts, fighters=fighters, enemy_shield=shield,
        )
        res.opponent_lifesteal_heal += heal
        res.direct_face_damage += face
        if target.get("kind") == "hero" and shield and damage > 0:
            shield = False
            res.broke_enemy_hero_shield = True
    _remove_dead_taunts(taunts)
    return res


def _apply_random_minion_hits(
    taunts: List[dict],
    fighters: List[dict],
    *,
    hits: int,
    damage: int,
    enemy_shield: bool,
    rng: Optional[random.Random] = None,
) -> SpellApplyResult:
    return _apply_random_enemy_hits(
        taunts, fighters, hits=hits, damage=damage,
        enemy_shield=enemy_shield, rng=rng, exclude_hero=True,
    )


def _next_summon_entity_id(fighters: List[dict]) -> int:
    used = {
        f.get("entity_id")
        for f in fighters
        if f.get("kind") == "minion" and f.get("entity_id") is not None
    }
    eid = -1
    while eid in used:
        eid -= 1
    return eid


# 雷欧克：你的其他随从拥有 +1 攻击力（光环）
LEOKK_CARD_IDS = frozenset({"NEW1_033", "VAN_NEW1_033", "CORE_NEW1_033"})


def _is_leokk_card_id(card_id: str) -> bool:
    cid = card_id or ""
    if cid in LEOKK_CARD_IDS:
        return True
    if cid.startswith("CORE_") and cid[5:] in LEOKK_CARD_IDS:
        return True
    return False


def _living_active_leokk_count(fighters: List[dict]) -> int:
    """fighters 中存活的雷欧克数量；若无本体则回退 _board_leokk_count 标记。"""
    n = 0
    for f in fighters:
        if f.get("kind") != "minion":
            continue
        if int(f.get("health", 0) or 0) <= 0:
            continue
        if f.get("silenced"):
            continue
        if _is_leokk_card_id(str(f.get("card_id") or "")):
            n += 1
    if n > 0:
        return n
    marked = 0
    for f in fighters:
        marked = max(marked, int(f.get("_board_leokk_count", 0) or 0))
    return marked


# 「本局剩余时间内，你的随从拥有 +N 攻击力」：日志里是挂在玩家实体（Player）上的附魔，
# 之后每个上场的随从都会自动得到加攻附魔（如 VAC_426e2）。
# 场上随从读到的 ATK 已含此加成；只需给模拟里新上场的随从（DK 技能食尸鬼、手牌冲锋、召唤等）补上。
PERSISTENT_MINION_ATK_ENCHANTS: Dict[str, int] = {
    "VAC_426e": 1,  # 伊丽扎·刺刃 亡语：活力变换
}


def count_persistent_minion_atk_aura(gs: "GameState", player_id: int) -> int:
    """玩家身上「你的随从 +N 攻」常驻附魔的总加成（多份叠加）。"""
    if gs is None or player_id is None:
        return 0
    player_ids = getattr(gs, "player_ids", {}) or {}
    total = 0
    for ent in list(gs.entities.values()):
        bonus = PERSISTENT_MINION_ATK_ENCHANTS.get(ent.card_id or "")
        if not bonus:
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
            total += bonus
    return total


def stamp_persistent_minion_atk_aura(fighters: List[dict], bonus: int) -> None:
    """场面读入的随从 ATK 已含常驻加攻：只打标记（已生效），并记下加成供新随从使用。"""
    if bonus <= 0:
        return
    for f in fighters:
        f["_persistent_minion_atk"] = bonus
        if f.get("kind") == "minion":
            f["_persistent_atk_applied"] = True


def _persistent_minion_atk_bonus(fighters: List[dict]) -> int:
    return max(
        (int(f.get("_persistent_minion_atk", 0) or 0) for f in fighters),
        default=0,
    )


def apply_persistent_minion_atk_on_added(fighters: List[dict], new_unit: dict) -> None:
    """新加入的友方随从：补上玩家身上常驻的「你的随从 +N 攻」（每个随从只加一次）。"""
    if new_unit.get("kind") != "minion" or new_unit.get("_persistent_atk_applied"):
        return
    bonus = _persistent_minion_atk_bonus(fighters)
    if bonus <= 0:
        return
    new_unit["atk"] = int(new_unit.get("atk", 0) or 0) + bonus
    new_unit["_persistent_atk_applied"] = True
    new_unit["_persistent_minion_atk"] = bonus


def count_board_leokk(gs: "GameState", player_id: int) -> int:
    """场上存活且未沉默的雷欧克数量（含本回合无法攻击的）。"""
    from .board_damage import is_silenced

    n = 0
    for entity in gs.get_board(player_id):
        if not getattr(entity, "is_minion", False):
            continue
        if int(getattr(entity, "current_health", 0) or 0) <= 0:
            continue
        if is_silenced(entity):
            continue
        if _is_leokk_card_id(entity.card_id or ""):
            n += 1
    return n


def stamp_board_leokk_aura(fighters: List[dict], leokk_count: int) -> None:
    """场攻读入时 ATK 已含光环：只打标记，避免模拟再叠一次。"""
    if leokk_count <= 0:
        return
    for f in fighters:
        if f.get("kind") != "minion":
            continue
        f["_board_leokk_count"] = leokk_count
        if _is_leokk_card_id(str(f.get("card_id") or "")):
            f["leokk_aura_stacks"] = max(leokk_count - 1, 0)
        else:
            f["leokk_aura_stacks"] = leokk_count


def apply_leokk_aura_on_minion_added(fighters: List[dict], new_unit: dict) -> None:
    """
    友方随从加入场面时结算雷欧克光环：
    - 新进雷欧克：其他存活随从各 +1
    - 其他新进随从：按当前雷欧克数补足 +N
    """
    if new_unit.get("kind") != "minion":
        return
    if int(new_unit.get("health", 0) or 0) <= 0:
        return
    apply_persistent_minion_atk_on_added(fighters, new_unit)

    if _is_leokk_card_id(str(new_unit.get("card_id") or "")) and not new_unit.get("silenced"):
        for u in fighters:
            if u is new_unit or u.get("kind") != "minion":
                continue
            if int(u.get("health", 0) or 0) <= 0:
                continue
            u["atk"] = int(u.get("atk", 0) or 0) + 1
            u["leokk_aura_stacks"] = int(u.get("leokk_aura_stacks", 0) or 0) + 1
        for u in fighters:
            u["_board_leokk_count"] = int(u.get("_board_leokk_count", 0) or 0) + 1
        return

    want = _living_active_leokk_count(fighters)
    # 新单位本身若在 count 里且是雷欧克已在上面处理；此处 other 随从
    have = int(new_unit.get("leokk_aura_stacks", 0) or 0)
    # 若 count 来自 stamp，且新单位刚加入时列表里尚无雷欧克本体，want 已含 stamp
    delta = want - have
    if delta > 0:
        new_unit["atk"] = int(new_unit.get("atk", 0) or 0) + delta
        new_unit["leokk_aura_stacks"] = have + delta
    if want > 0:
        new_unit["_board_leokk_count"] = max(
            int(new_unit.get("_board_leokk_count", 0) or 0), want,
        )


def friendly_board_has_room(fighters: List[dict]) -> bool:
    """我方场面是否还有空格：存活随从（不含占位）+ 场上地标 < 7。"""
    minions = sum(1 for f in _friendly_minions(fighters) if not f.get("_placeholder"))
    locations = max((int(f.get("_board_locations", 0) or 0) for f in fighters), default=0)
    return minions + locations < MAX_BOARD_MINIONS


def _summon_friendly_fighter(
    fighters: List[dict],
    atk: int,
    health: int,
    *,
    charge: bool = False,
    rush: bool = False,
    poisonous: bool = False,
    taunt: bool = False,
    divine_shield: bool = False,
    lifesteal: bool = False,
    windfury: bool = False,
    undead: bool = False,
    card_id: str = "",
    from_hero_power: bool = False,
    aura: bool = False,
) -> None:
    """
    法术当回合召唤随从。
    冲锋：可打脸；突袭：仅可解场；否则召唤失调（本回合不能攻击）。
    场面已满（7 格：存活随从 + 场上地标）时不召唤。
    """
    if not friendly_board_has_room(fighters):
        return
    if charge:
        attacks_left, can_face = (2 if windfury else 1), True
    elif rush:
        attacks_left, can_face = (2 if windfury else 1), False
    else:
        attacks_left, can_face = 0, False
    unit = {
        "kind": "minion",
        "entity_id": _next_summon_entity_id(fighters),
        "card_id": card_id,
        "atk": max(atk, 0),
        "health": max(health, 0),
        "shield": divine_shield,
        "poisonous": poisonous,
        "taunt": taunt,
        "lifesteal": lifesteal,
        "attacks_left": attacks_left,
        "can_face": can_face,
        "rush": rush and not charge,
        "charge": charge,
        "windfury": windfury,
        "from_hero_power": from_hero_power,
        "aura": aura,
        "undead": undead or card_id_is_undead(card_id),
    }
    if card_id_is_paladin(card_id):
        unit["paladin"] = True
        unit["card_class"] = "PALADIN"
    fighters.append(unit)
    apply_leokk_aura_on_minion_added(fighters, unit)


def _add_temp_hero_attack(
    fighters: List[dict],
    attack: int,
    *,
    from_hero_power: bool = False,
    can_face: bool = True,
) -> None:
    """法术/技能当回合给英雄临时攻击力（可打脸、可参与解嘲）。

    与恶魔之爪一致：若已有英雄/武器挥击，并入其攻击（同一次挥击），
    不另造第二次攻击（否则圣盾等会被拆成多段误判）。
    """
    atk = max(0, int(attack))
    if atk <= 0:
        return
    for fighter in fighters:
        if (
            fighter.get("kind") in ("hero", "weapon")
            and fighter.get("attacks_left", 0) > 0
            and fighter.get("health", 0) > 0
            and fighter.get("can_face", True)
        ):
            fighter["atk"] = int(fighter.get("atk", 0) or 0) + atk
            if from_hero_power:
                fighter["from_hero_power"] = True
            return
    for fighter in fighters:
        if (
            fighter.get("kind") in ("hero", "weapon")
            and fighter.get("attacks_left", 0) > 0
            and fighter.get("health", 0) > 0
        ):
            fighter["atk"] = int(fighter.get("atk", 0) or 0) + atk
            if can_face:
                fighter["can_face"] = True
            if from_hero_power:
                fighter["from_hero_power"] = True
            return
    fighters.append({
        "kind": "hero",
        "atk": atk,
        "health": 10**9,
        "attacks_left": 1,
        "can_face": can_face,
        "from_hero_power": from_hero_power,
    })


# DH 艾萨拉兆示士兵（装甲放血纳迦 / 邪能灌魔 / 巨型触手）
_AZSHARA_HERALD_SOLDIER_IDS = frozenset({"CATA_525t", "CATA_151t", "CATA_151t1"})


def azshara_herald_hero_bonus(
    gs: Optional["GameState"],
    player_id: Optional[int],
) -> int:
    """下一枚艾萨拉士兵给英雄的当回合攻击加成（1→2→4…）。

    优先读 SETASIDE 预览实体的 TAG_SCRIPT_DATA_NUM_1；否则用 Player 的
    HERALD_COLOSSAL_AMOUNT（每 2 次兆示升一级，1<<amt//2）。
    """
    if gs is not None and player_id is not None:
        best = 0
        for ent in gs.entities.values():
            cid = getattr(ent, "card_id", None) or ""
            if cid not in _AZSHARA_HERALD_SOLDIER_IDS:
                continue
            ctrl = getattr(ent, "controller", None)
            if ctrl is None:
                ctrl = (getattr(ent, "tags", None) or {}).get("CONTROLLER")
            try:
                if int(ctrl) != int(player_id):
                    continue
            except (TypeError, ValueError):
                continue
            zone = getattr(ent, "zone", None) or (getattr(ent, "tags", None) or {}).get("ZONE")
            if str(zone) != "SETASIDE":
                continue
            v = int((getattr(ent, "tags", None) or {}).get("TAG_SCRIPT_DATA_NUM_1", 0) or 0)
            if v > best:
                best = v
        if best > 0:
            return best
        player_ids = getattr(gs, "player_ids", None) or {}
        for peid, pid in player_ids.items():
            if int(pid) != int(player_id):
                continue
            pe = gs.entities.get(peid)
            if pe is None:
                continue
            amt = int((pe.tags or {}).get("HERALD_COLOSSAL_AMOUNT", 0) or 0)
            return max(1, 1 << (amt // 2))
    return 1


def herald_summon_azshara_soldier(
    fighters: List[dict],
    *,
    mult: int = 1,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> int:
    """兆示召唤艾萨拉士兵（失调）并给英雄当回合加攻；返回加攻量。"""
    bonus = azshara_herald_hero_bonus(gs, player_id) * max(int(mult), 1)
    if bonus <= 0:
        return 0
    # 基础 2/1；升级后数值与英雄加攻同倍率（+2→4/2，+4→8/4）
    _summon_friendly_fighter(
        fighters,
        2 * bonus,
        1 * bonus,
        rush=False,
        card_id="CATA_525t",
    )
    _add_temp_hero_attack(fighters, bonus)
    return bonus


def _friendly_minion_count(
    fighters: List[dict],
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> int:
    """
    友方存活随从总数（用于森林赠礼等按随从数计量的 buff）。
    fighters 仅含本回合可攻击者；须合并 gs 场面上的疲劳/刚召唤随从。
    """
    seen: set = set()
    count = 0
    for f in fighters:
        if f.get("kind") != "minion" or f.get("health", 0) <= 0:
            continue
        eid = f.get("entity_id")
        if eid is not None:
            seen.add(eid)
        count += 1
    if gs is not None and player_id is not None:
        for m in gs.get_board(player_id):
            if m.entity_id in seen or m.current_health <= 0:
                continue
            count += 1
    return count


def _friendly_spell_target_minions(
    fighters: List[dict],
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> List[Tuple[str, object, dict]]:
    """
    可被我方法术指定的友方随从。
    返回 (来源, 键, 单位状态)：
      - ("fighter", 下标, unit) 已在 fighters 中
      - ("board", entity_id, unit) 场面有但本回合暂未进 fighters（如刚召唤）
    跳过 spell_immune / 魔免。
    """
    from .board_damage import entity_spell_immune, effective_attack_from_tags

    out: List[Tuple[str, object, dict]] = []
    seen: set = set()
    for i, f in enumerate(fighters):
        if f.get("kind") != "minion" or f.get("health", 0) <= 0:
            continue
        eid = f.get("entity_id")
        if f.get("spell_immune"):
            if eid is not None:
                seen.add(eid)
            continue
        if gs is not None and eid is not None:
            ent = gs.entities.get(eid)
            if ent is not None and entity_spell_immune(ent, gs):
                seen.add(eid)
                continue
        if eid is not None:
            seen.add(eid)
        out.append(("fighter", i, f))
    if gs is not None and player_id is not None:
        for m in gs.get_board(player_id):
            eid = m.entity_id
            if eid in seen or m.current_health <= 0:
                continue
            if entity_spell_immune(m, gs):
                continue
            atk = effective_attack_from_tags(m.tags)
            if atk <= 0 and m.atk > 0:
                atk = m.atk
            immune = entity_spell_immune(m, gs)
            # 本回合未进 fighters：可被法术指定，但不能因此获得攻击权
            # （召唤失调 / 刚苏醒 / 已疲劳等）。否则问心无愧等会把玛瑟误算打脸。
            out.append(("board", eid, {
                "kind": "minion",
                "entity_id": eid,
                "card_id": m.card_id or "",
                "atk": atk,
                "health": m.current_health,
                "shield": m.tags.get("DIVINE_SHIELD", 0) == 1,
                "spell_immune": immune,
                "attacks_left": 0,
                "can_face": False,
            }))
    return out


def _pick_best_spell_target_fighter(
    fighters: List[dict],
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> Optional[Tuple[str, object, dict]]:
    """可被我方法术指定的友方随从中，选场面价值最高者（跳过魔法免疫）。"""
    candidates = _friendly_spell_target_minions(fighters, gs, player_id)
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: (
            # 斩杀优先 buff 本回合能出手的；失调随从只作次选
            1 if int(item[2].get("attacks_left", 0) or 0) > 0 else 0,
            int(item[2].get("atk", 0) or 0)
            * max(int(item[2].get("attacks_left", 0) or 0), 1),
            int(item[2].get("atk", 0) or 0),
        ),
    )


def _grant_rush_on_fighter(unit: dict) -> None:
    """法术/战吼赋予突袭：可获得 1 次攻击；新建突袭不能打脸，原本可打脸则保留。"""
    had_face = bool(unit.get("can_face"))
    had_attacks = int(unit.get("attacks_left", 0) or 0) > 0
    unit["rush"] = True
    if not unit.get("charge") and int(unit.get("attacks_left", 0) or 0) <= 0:
        unit["attacks_left"] = 1
    if had_face and had_attacks:
        unit["can_face"] = True
    else:
        unit["can_face"] = bool(unit.get("charge"))


def _apply_buff_to_spell_target(
    fighters: List[dict],
    picked: Tuple[str, object, dict],
    *,
    bonus_atk: int,
    bonus_health: int,
    grant_rush: bool = False,
    grant_taunt: bool = False,
) -> None:
    """对单个可指定友方随从施加攻/血增益（可选赋予突袭/嘲讽）。"""
    src, key, unit = picked
    if isinstance(unit, dict) and unit.get("untouchable"):
        return
    if src == "fighter":
        i = int(key)
        fighters[i] = dict(fighters[i])
        fighters[i]["atk"] = fighters[i].get("atk", 0) + bonus_atk
        fighters[i]["health"] = fighters[i].get("health", 0) + bonus_health
        if grant_rush:
            _grant_rush_on_fighter(fighters[i])
        if grant_taunt:
            fighters[i]["taunt"] = True
        return
    eid = key
    for i, f in enumerate(fighters):
        if f.get("entity_id") == eid:
            fighters[i] = dict(f)
            fighters[i]["atk"] = fighters[i].get("atk", 0) + bonus_atk
            fighters[i]["health"] = fighters[i].get("health", 0) + bonus_health
            if grant_rush:
                _grant_rush_on_fighter(fighters[i])
            if grant_taunt:
                fighters[i]["taunt"] = True
            return
    # 未在 fighters 中：仅记录 buff 后的身材；突袭可解场但不能打脸
    buffed = dict(unit)
    buffed["atk"] = buffed.get("atk", 0) + bonus_atk
    buffed["health"] = buffed.get("health", 0) + bonus_health
    if grant_rush:
        buffed["attacks_left"] = 1
        buffed["can_face"] = False
        buffed["rush"] = True
    else:
        buffed["attacks_left"] = 0
        buffed["can_face"] = False
    if grant_taunt:
        buffed["taunt"] = True
    fighters.append(buffed)


def _minion_max_health(unit: dict) -> int:
    return max(0, int(unit.get("health", 0)) + int(unit.get("damage", 0) or 0))


def _summon_minion_copy(fighters: List[dict], source: dict) -> None:
    """通窍等：召唤被击杀随从的复制（满血、保留攻/剧毒/冲锋/突袭）。"""
    _summon_friendly_fighter(
        fighters,
        int(source.get("atk", 0)),
        _minion_max_health(source),
        charge=bool(source.get("charge")),
        rush=bool(source.get("rush")),
        poisonous=bool(source.get("poisonous")),
    )


def _apply_targeted_minion(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    enemy_shield: bool,
    heal_enemy_on_kill: int = 0,
    summon_on_kill: Optional[Tuple[int, int, bool]] = None,
    summon_copy_on_kill: bool = False,
    **kw,
) -> SpellApplyResult:
    """对最优敌方随从（优先嘲讽）造成伤害，可选击杀后对手回血。跳过魔法免疫。"""
    return _apply_best_minion_damage(
        taunts, fighters, damage,
        enemy_shield=enemy_shield,
        heal_enemy_on_kill=heal_enemy_on_kill,
        summon_on_kill=summon_on_kill,
        summon_copy_on_kill=summon_copy_on_kill,
        **kw,
    )


def _apply_best_minion_damage(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    enemy_shield: bool,
    heal_enemy_on_kill: int = 0,
    filter_fn: Optional[Callable[[dict], bool]] = None,
    summon_on_kill: Optional[Tuple[int, int, bool]] = None,
    summon_copy_on_kill: bool = False,
    self_lifesteal: bool = False,
    allow_no_taunt_minion_targets: bool = False,
    **kw,
) -> SpellApplyResult:
    """对随从 N 伤：有嘲讽时只点嘲讽；清场指向性无嘲讽时可遍历随从择优。"""
    card = kw.get("card")
    allow_no_taunt = _resolve_allow_no_taunt_minion_targets(
        allow_no_taunt_minion_targets=allow_no_taunt_minion_targets,
        card=card,
    )
    amount = max(damage, 0)
    if amount <= 0:
        return SpellApplyResult()
    own_idx = forced_friendly_fighter_index(card, fighters)
    if own_idx is not None:
        _apply_damage_to_unit(
            fighters[own_idx], amount, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
        )
        return SpellApplyResult()

    def _maybe_on_kill(fs: List[dict], target: dict, was_alive: bool) -> None:
        if not was_alive or target.get("health", 0) > 0:
            return
        if summon_on_kill:
            atk, hp, rush = summon_on_kill
            _summon_friendly_fighter(fs, atk, hp, rush=rush)
        elif summon_copy_on_kill:
            _summon_minion_copy(fs, target)

    best_score = -1
    best_idx: Optional[int] = None

    for i in _iter_spell_minion_target_indices(
        taunts, allow_all_without_taunt=allow_no_taunt, card=card,
    ):
        t = taunts[i]
        if filter_fn and not filter_fn(t):
            continue
        ts = deepcopy(taunts)
        fs = deepcopy(fighters)
        target = next(
            (x for x in ts if x.get("entity_id") == t.get("entity_id")),
            ts[i],
        )
        was_alive = target.get("health", 0) > 0
        _apply_damage_to_unit(
            target, amount, taunts=ts, fighters=fs, enemy_shield=enemy_shield,
        )
        _maybe_on_kill(fs, target, was_alive)
        _remove_dead_taunts(ts)
        score = project_board_face_after_spell(ts, fs, enemy_shield)
        if score > best_score:
            best_score = score
            best_idx = i

    if best_idx is None:
        return SpellApplyResult()

    res = SpellApplyResult()
    target = taunts[best_idx]
    was_alive = target.get("health", 0) > 0
    heal, _, dealt = _apply_damage_to_unit(
        target, amount, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
    )
    res.opponent_lifesteal_heal = heal
    if self_lifesteal:
        res.self_hero_heal = dealt
    if heal_enemy_on_kill and was_alive and target.get("health", 0) <= 0:
        res.opponent_lifesteal_heal += heal_enemy_on_kill
    _maybe_on_kill(fighters, target, was_alive)
    _remove_dead_taunts(taunts)
    return res


def _apply_enemy_minions_aoe(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    enemy_shield: bool,
    **_kw,
) -> SpellApplyResult:
    """对所有敌方随从造成固定伤害（不含英雄；跳过休眠）。"""
    from .combat_sim import unit_is_dormant

    res = SpellApplyResult()
    for t in list(taunts):
        if unit_is_dormant(t):
            continue
        res.opponent_lifesteal_heal += _apply_damage(
            t, damage, taunts=taunts, fighters=fighters,
        )
    _remove_dead_taunts(taunts)
    return res


def player_corpses(gs: "GameState", player_id: int) -> int:
    """读取己方残骸数（CORPSES tag，log 写在英雄或玩家名上）。"""
    hero = gs.get_hero(player_id)
    if hero:
        v = hero.tags.get("CORPSES")
        if v is not None:
            return max(0, int(v))
    name = gs.player_names.get(player_id)
    if name:
        ent = gs.entities.get(name) if hasattr(gs, "entities") else None
        if ent is None and hasattr(gs, "get_entity"):
            ent = gs.get_entity(name) if isinstance(name, int) else None
        if ent and ent.tags.get("CORPSES") is not None:
            return max(0, int(ent.tags["CORPSES"]))
    return 0


def _apply_hellfire(
    taunts: List[dict],
    fighters: List[dict],
    *,
    mult: int,
    enemy_shield: bool,
    **_kw,
) -> SpellApplyResult:
    from .combat_sim import unit_is_dormant

    dmg = 3 * mult
    res = SpellApplyResult()
    for t in list(taunts):
        if unit_is_dormant(t):
            continue
        res.opponent_lifesteal_heal += _apply_damage(t, dmg, taunts=taunts, fighters=fighters)
    _remove_dead_taunts(taunts)
    for f in fighters:
        if f.get("kind") == "minion" and not unit_is_dormant(f):
            _apply_damage(f, dmg, taunts=taunts, fighters=fighters)
    res.direct_face_damage = apply_divine_shield_to_hits([dmg], enemy_shield)
    res.self_hero_damage = dmg
    if enemy_shield and dmg > 0:
        res.broke_enemy_hero_shield = True
    return res


def _apply_all_enemies_damage(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
    *,
    enemy_shield: bool,
) -> SpellApplyResult:
    """对所有敌人造成伤害（随从 + 英雄直伤）。"""
    res = _apply_enemy_minions_aoe(
        taunts, fighters, damage, enemy_shield=enemy_shield,
    )
    face = apply_divine_shield_to_hits([damage], enemy_shield)
    res.direct_face_damage += face
    if enemy_shield and damage > 0:
        res.broke_enemy_hero_shield = True
    return res


def _apply_all_minions_aoe_spell(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
) -> SpellApplyResult:
    heal = _apply_aoe_all_minions(taunts, fighters, damage)
    return SpellApplyResult(opponent_lifesteal_heal=heal)


def _minion_died_in_wave(
    units: List[dict],
    before: dict,
) -> bool:
    for u in units:
        key = _target_key(u)
        if before.get(key, 0) > 0 and u.get("health", 0) <= 0:
            return True
    return False


def _snapshot_health(units: List[dict]) -> dict:
    return {_target_key(u): u.get("health", 0) for u in units if u.get("health", 0) > 0}


def _any_death_since(before: dict, taunts: List[dict], fighters: List[dict]) -> bool:
    """对比波次前后：生命值归零或已从场面移除均视为死亡。"""
    still_present: set = set()
    for t in taunts:
        key = _target_key(t)
        still_present.add(key)
        if before.get(key, 0) > 0 and t.get("health", 0) <= 0:
            return True
    for f in fighters:
        if f.get("kind") != "minion":
            continue
        key = _target_key(f)
        still_present.add(key)
        if before.get(key, 0) > 0 and f.get("health", 0) <= 0:
            return True
    for key, hp in before.items():
        if hp > 0 and key not in still_present:
            return True
    return False


# 只有「不压轴就没用」的压轴牌才用垫费：没触发时这条线本身就没意义，剩余法力按已花光处理不会漏斩
FINALE_GAP_FILL_IDS = frozenset({"DEEP_029"})


def card_has_finale(card) -> bool:
    """手牌带压轴（FINALE）关键字。"""
    if card is None:
        return False
    try:
        return int(card.tags.get("FINALE", 0) or 0) == 1
    except Exception:
        return False


def _finale_filler_hero_power(gs, player_id, next_turn: bool):
    """可用来垫费的英雄技能：(实体, 法力费)。不看技能效果（只当花法力），残骸技能不算。"""
    try:
        from .hero_power_board import get_active_hero_power, hero_power_cost, hero_power_is_ready
        hp = get_active_hero_power(gs, player_id)
        if hp is None or not hero_power_is_ready(hp, next_turn=next_turn):
            return None
        if int(hp.tags.get("CORPSE_SPENDER", 0) or 0) == 1:
            return None
        cost = hero_power_cost(hp, gs, player_id)
        if cost <= 0 or cost >= 999:
            return None
        return hp, cost
    except Exception:
        return None


def finale_gap_plan(
    gs, player_id, gap, seq, fighters, spent_hand_ids, card,
    *, hero_power_free: bool = True, next_turn: bool = False,
):
    """压轴牌之前怎样恰好花掉 gap 点法力。返回垫费列表 [(\"minion\", 实体) / (\"hero_power\", 实体)]，不行返回 None。

    - 手里「不带战吼、不在本序列里」的随从：不影响场面伤害，也不会误伤我方（法术、随机战吼不用）
    - 英雄技能（本回合还没用、这条线也没用它）：只当花法力，效果不计；保守占一个场位（可能召唤）
    - 垫费随从占场位：与压轴随从一起不能超过 7 个随从
    优先只用随从，凑不满再加英雄技能。
    """
    if gap <= 0:
        return [] if gap == 0 else None
    if gs is None or player_id is None or not hasattr(gs, "get_hand"):
        return None
    used = {getattr(c, "entity_id", None) for _d, _c, c in seq}
    used |= set(spent_hand_ids or ())
    used.add(getattr(card, "entity_id", None))
    try:
        hand = list(gs.get_hand(player_id))
    except Exception:
        return None
    minions = []
    for e in hand:
        if e.entity_id in used or not getattr(e, "is_minion", False):
            continue
        tags = e.tags
        if int(tags.get("BATTLECRY", 0) or 0) or int(tags.get("FINALE", 0) or 0):
            continue
        c = int(getattr(e, "cost", 0) or 0)
        if 0 < c <= gap:
            minions.append((c, e))
    slots = 7 - len(_friendly_minions(fighters)) - (1 if getattr(card, "is_minion", False) else 0)

    def subset(target, max_n):
        # 子集和：最多 max_n 个随从恰好凑出 target，返回所用随从
        if target == 0:
            return []
        if max_n <= 0:
            return None
        reach = {0: []}
        for c, e in minions:
            for spent, picked in list(reach.items()):
                tot = spent + c
                if tot <= target and len(picked) + 1 <= max_n:
                    cand = picked + [e]
                    if tot not in reach or len(reach[tot]) > len(cand):
                        reach[tot] = cand
        return reach.get(target)

    picked = subset(gap, slots)
    if picked is not None:
        return [("minion", e) for e in picked]
    if hero_power_free:
        hp = _finale_filler_hero_power(gs, player_id, next_turn)
        if hp is not None and hp[1] <= gap and slots >= 1:
            rest = subset(gap - hp[1], slots - 1)
            if rest is not None:
                return [("minion", e) for e in rest] + [("hero_power", hp[0])]
    return None


def finale_gap_fillable(gs, player_id, gap, seq, fighters, spent_hand_ids, card, **kw) -> bool:
    return finale_gap_plan(gs, player_id, gap, seq, fighters, spent_hand_ids, card, **kw) is not None


def finale_filler_label(plan) -> str:
    """垫费说明：如「烈焰元素」「英雄技能」「烈焰元素+英雄技能」。"""
    from .board_damage import card_display_name_zh

    names = []
    for kind, e in plan or ():
        if kind == "hero_power":
            names.append("英雄技能")
        else:
            names.append(card_display_name_zh(e.card_id or "", e.card_id or "随从"))
    return "+".join(names)


def _friendly_minions(fighters: List[dict]) -> List[dict]:
    return [
        f for f in fighters
        if f.get("kind") == "minion" and f.get("health", 0) > 0
    ]


def _apply_damage_wave_all_minions(
    taunts: List[dict],
    fighters: List[dict],
    damage: int,
) -> SpellApplyResult:
    """一轮：对所有随从造成固定伤害（跳过休眠）。"""
    from .combat_sim import unit_is_dormant

    res = SpellApplyResult()
    for t in list(taunts):
        if unit_is_dormant(t):
            continue
        res.opponent_lifesteal_heal += _apply_damage(
            t, damage, taunts=taunts, fighters=fighters,
        )
    _remove_dead_taunts(taunts)
    for f in fighters:
        if f.get("kind") == "minion" and f.get("health", 0) > 0 and not unit_is_dormant(f):
            _apply_damage(f, damage, taunts=taunts, fighters=fighters)
    return res


def _apply_defile(
    taunts: List[dict],
    fighters: List[dict],
    *,
    mult: int,
    enemy_shield: bool,
    **_kw,
) -> SpellApplyResult:
    """亵渎：全场 1 伤循环，有随从死亡则再施放。"""
    dmg = max(1, mult)
    total = SpellApplyResult()
    while True:
        units = _living_enemy_board_minions(taunts) + _friendly_minions(fighters)
        if not units:
            break
        before = _snapshot_health(units)
        wave = _apply_damage_wave_all_minions(taunts, fighters, dmg)
        _merge_spell_result(total, wave)
        if not _any_death_since(before, taunts, fighters):
            break
    return total


def _apply_bladestorm(
    taunts: List[dict],
    fighters: List[dict],
    *,
    mult: int,
    enemy_shield: bool,
    **_kw,
) -> SpellApplyResult:
    """剑刃风暴：全场 1 伤循环，直到某轮有随从死亡。"""
    dmg = max(1, mult)
    total = SpellApplyResult()
    while True:
        units = _living_enemy_board_minions(taunts) + _friendly_minions(fighters)
        if not units:
            break
        before = _snapshot_health(units)
        wave = _apply_damage_wave_all_minions(taunts, fighters, dmg)
        _merge_spell_result(total, wave)
        if _any_death_since(before, taunts, fighters):
            break
    return total


def _apply_random_split_damage(
    taunts: List[dict],
    fighters: List[dict],
    total_damage: int,
    *,
    enemy_shield: bool,
    rng: Optional[random.Random] = None,
    include_friendly_minions: bool = False,
    include_enemy_hero: bool = False,
    effect_lifesteal: bool = False,
) -> SpellApplyResult:
    """
    将 total_damage 逐点随机分配到目标。
    默认：仅敌方随从。
    include_friendly_minions：所有随从（苏打火山，不含英雄）。
    include_enemy_hero：额外含敌方英雄（夕阳漫射等「所有敌人」）。
    effect_lifesteal：效果自带吸血，伤害量回复我方英雄（德纳修斯大帝战吼）。
    休眠随从不可被选中（奥术飞弹等）。
    """
    from .combat_sim import unit_is_dormant

    res = SpellApplyResult()
    roll = _rng_or_default(rng)
    for _ in range(max(total_damage, 0)):
        units: List[dict] = [
            t for t in taunts
            if t.get("health", 0) > 0 and not unit_is_dormant(t)
        ]
        if include_friendly_minions:
            units.extend(
                f for f in fighters
                if f.get("kind") == "minion"
                and f.get("health", 0) > 0
                and not unit_is_dormant(f)
            )
        if include_enemy_hero:
            units.append(_hero_unit(enemy_shield))
        if not units:
            break
        target = roll.choice(units)
        heal, face, dealt = _apply_damage_to_unit(
            target, 1, taunts=taunts, fighters=fighters, enemy_shield=enemy_shield,
        )
        res.opponent_lifesteal_heal += heal
        res.direct_face_damage += face
        if effect_lifesteal:
            res.self_hero_heal += dealt + face
        _remove_dead_taunts(taunts)
    return res

SpellPlayStep = Tuple[BoardSpellDef, int, Optional["Entity"]]


# 腐蚀法术：打出更高费牌后升级（base -> 已腐蚀 card_id）
CORRUPT_SPELL_NEXT: Dict[str, str] = {
    "DMF_701": "DMF_701t",
}
CORRUPTED_SPELL_IDS = frozenset({"DMF_701t"})


def _resolve_corrupt_spell_id(card_id: str) -> Optional[str]:
    if not card_id:
        return None
    if card_id in CORRUPT_SPELL_NEXT:
        return CORRUPT_SPELL_NEXT[card_id]
    if card_id.startswith("CORE_"):
        base = card_id[5:]
        nxt = CORRUPT_SPELL_NEXT.get(base)
        if nxt:
            return "CORE_" + nxt
    core = CORRUPT_SPELL_NEXT.get("CORE_" + card_id)
    return core


def corrupt_active(card: Optional["Entity"]) -> bool:
    """手牌已腐蚀（CORRUPTED_CARD / 已升级 card_id / 腐蚀亮边）。"""
    if card is None:
        return False
    cid = card.card_id or ""
    if cid in CORRUPTED_SPELL_IDS:
        return True
    if cid.startswith("CORE_") and cid[5:] in CORRUPTED_SPELL_IDS:
        return True
    if int(card.tags.get("CORRUPTED_CARD", 0) or 0) > 0:
        return True
    if card.tags.get("POWERED_UP") == 1 and _resolve_corrupt_spell_id(cid):
        return True
    return False


def _corruptible_spell_cost(card: Optional["Entity"], defn: Optional[BoardSpellDef]) -> int:
    if card is not None:
        from .board_damage import hand_minion_cost

        c = hand_minion_cost(card)
        if c > 0:
            return c
    if defn is not None:
        return int(defn.base_cost or 0)
    return 0


def _apply_corrupt_to_card(card: "Entity") -> None:
    cid = card.card_id or ""
    next_cid = _resolve_corrupt_spell_id(cid)
    if next_cid:
        card.card_id = next_cid
    card.tags["CORRUPTED_CARD"] = 1


def trigger_corrupt_on_sequence_play(
    played_cost: int,
    seq: List[SpellPlayStep],
    next_idx: int,
    pending: List[SpellPlayStep],
    *,
    skip_entity_id: Optional[int] = None,
) -> None:
    """模拟本回合先打高费牌：序列内尚未打出的腐蚀牌升级。"""
    if played_cost <= 0:
        return
    pool: List[SpellPlayStep] = list(pending)
    pool.extend(seq[next_idx:])
    for defn, _cost, card in pool:
        if card is None:
            continue
        eid = getattr(card, "entity_id", None)
        if skip_entity_id is not None and eid == skip_entity_id:
            continue
        if corrupt_active(card):
            continue
        if _resolve_corrupt_spell_id(card.card_id or "") is None:
            continue
        if played_cost > _corruptible_spell_cost(card, defn):
            _apply_corrupt_to_card(card)


BONEBLADE_FLURRY_IDS = frozenset({"JAIL_445"})


def friendly_minion_died_this_turn(
    gs: Optional["GameState"],
    player_id: Optional[int],
) -> bool:
    """本回合是否已有友方随从死亡（骨刃乱舞等亮边条件）。"""
    if gs is None or player_id is None:
        return False
    for eid, pid in gs.player_ids.items():
        if pid != player_id:
            continue
        player = gs.get_entity(eid)
        if player is None:
            continue
        if int(player.tags.get("NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_TURN", 0) or 0) > 0:
            return True
    return False


def hand_effect_active(
    card: Optional["Entity"],
    *,
    combo_active: bool = False,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    next_turn_preview: bool = False,
    hero_damaged_this_turn: bool = False,
    friendly_minion_died_this_turn: bool = False,
) -> bool:
    """手牌亮边（POWERED_UP）或连击已触发（本回合已出牌 / 模拟序列内先出牌）。"""
    if card is None:
        return combo_active
    if card.tags.get("POWERED_UP") == 1:
        return True
    cid = card.card_id or ""
    if friendly_minion_died_this_turn and cid in BONEBLADE_FLURRY_IDS:
        return True
    if hero_damaged_this_turn and cid in ("VAC_414", "CORE_VAC_414"):
        return True
    has_combo = bool(card.tags.get("COMBO"))
    if not has_combo:
        from .combo_board import get_combo_def

        has_combo = get_combo_def(card.card_id or "") is not None
    if not has_combo:
        return False
    if combo_active:
        return True
    if next_turn_preview:
        return False
    return player_combo_active(gs, player_id)


def player_combo_active(
    gs: Optional["GameState"],
    player_id: Optional[int],
    *,
    next_turn_preview: bool = False,
) -> bool:
    """本回合是否已打出过牌（盗贼连击等）。"""
    if next_turn_preview:
        return False
    if gs is None or player_id is None:
        return False
    for eid, pid in gs.player_ids.items():
        if pid != player_id:
            continue
        player = gs.get_entity(eid)
        if player is None:
            continue
        if int(player.tags.get("NUM_OPTIONS_PLAYED_THIS_TURN", 0) or 0) > 0:
            return True
        if int(player.tags.get("COMBO_ACTIVE", 0) or 0) > 0:
            return True
    return False


def quickdraw_active(card: Optional["Entity"]) -> bool:
    """快枪：本回合抽到可触发（与连击等同用 POWERED_UP 亮边）。"""
    return hand_effect_active(card)


def _face_estimate_script_damage(card: Optional["Entity"], default: int = 0) -> int:
    """直伤预估用脚本伤害；亮边时 TAG_SCRIPT_DATA_NUM_1 仍为基底值，须走 apply。"""
    if hand_effect_active(card):
        return 0
    return spell_script_damage(card, default=default)


@lru_cache(maxsize=1)
def _fire_spell_card_ids() -> frozenset[str]:
    path = resource_path("json", "cards.json")
    if not path.exists():
        return frozenset()
    data = json.loads(path.read_text(encoding="utf-8"))
    return frozenset(
        c["id"] for c in data
        if c.get("type") == "SPELL" and c.get("spellSchool") == "FIRE"
    )


@lru_cache(maxsize=1)
def _shadow_spell_card_ids() -> frozenset[str]:
    path = resource_path("json", "cards.json")
    if not path.exists():
        return frozenset()
    data = json.loads(path.read_text(encoding="utf-8"))
    return frozenset(
        c["id"] for c in data
        if c.get("type") == "SPELL" and c.get("spellSchool") == "SHADOW"
    )


def card_id_is_shadow_spell(card_id: str) -> bool:
    if not card_id:
        return False
    ids = _shadow_spell_card_ids()
    return card_id in ids or ("CORE_" + card_id) in ids or (
        card_id.startswith("CORE_") and card_id[5:] in ids
    )


# 古言术：笞（BE_223）留下的「抽笞精华」：你使用的下一张暗影法术会再随机对一个敌人造成 3 点伤害
LASHING_ESSENCE_ENCHANT_IDS = frozenset({"BE_223e"})
LASHING_WORD_IDS = frozenset({"BE_223"})


def lashing_essence_count(gs: Optional["GameState"], player_id: Optional[int]) -> int:
    """未触发的抽笞精华数量（附魔挂在玩家实体或英雄上）。"""
    if gs is None or player_id is None:
        return 0
    hero = gs.get_hero(player_id) if hasattr(gs, "get_hero") else None
    owners = {eid for eid, pid in (getattr(gs, "player_ids", {}) or {}).items() if pid == player_id}
    if hero is not None:
        owners.add(hero.entity_id)
    n = 0
    for e in list((getattr(gs, "entities", None) or {}).values()):
        if (e.card_id or "") not in LASHING_ESSENCE_ENCHANT_IDS:
            continue
        zone = e.tags.get("ZONE") or getattr(e, "zone", None)
        if zone not in (None, "PLAY"):
            continue
        if int(e.tags.get("ATTACHED", 0) or 0) in owners:
            n += 1
    return n


def _card_id_is_fire_spell(card_id: str) -> bool:
    if not card_id:
        return False
    ids = _fire_spell_card_ids()
    if card_id in ids:
        return True
    if card_id.startswith("CORE_"):
        return card_id[5:] in ids
    return ("CORE_" + card_id) in ids


def is_fire_spell(
    card: Optional["Entity"],
    defn: Optional[BoardSpellDef] = None,
) -> bool:
    """火系法术：实体 SPELL_SCHOOL=2 或 cards.json spellSchool=FIRE。"""
    if card is not None:
        tags = getattr(card, "tags", None) or {}
        if int(tags.get("SPELL_SCHOOL", 0) or 0) == 2:
            return True
        cid = getattr(card, "card_id", None) or ""
        if _card_id_is_fire_spell(cid):
            return True
    if defn is not None:
        for cid in defn.card_ids:
            if _card_id_is_fire_spell(cid):
                return True
    return False


def _step_counts_as_fire_spell_played(
    defn: BoardSpellDef,
    card: Optional["Entity"],
) -> bool:
    """本回合「打出火系法术」：仅手牌法术步，不含地标/战吼/随从。"""
    if get_board_spell_def(_step_card_id(defn, card)) is None:
        return False
    return is_fire_spell(card, defn)


# TAG_SCRIPT_DATA_NUM_1 对该 token 不是法术伤害（日志里常为其他脚本数据）
_SPELL_FIXED_SCRIPT_FACE: Dict[str, int] = {
    "TLC_630t": 2,  # 格里什毒刺虫
    # 诚信商家格里伏塔护符：日志 SCRIPT_DATA 常写伪劣/真货 dbfId，非伤害
    "VAC_959t07t": 6,  # 守卫护符（真货，可打脸）
}

# 裂变牌的 TAG_SCRIPT_DATA_NUM_1 是半张的 dbfId（教派分歧=122876），不是伤害
_SCRIPT_DATA_NOT_DAMAGE = frozenset({
    "CATA_306", "CATA_306t1", "CATA_306t2",
    "CATA_134", "CATA_134t", "CATA_134t2",
    "CATA_479", "CATA_479t", "CATA_479t2",
    "CATA_820", "CATA_820t", "CATA_820t2",
    # 守卫护符伪劣版：SCRIPT_DATA 为真货 dbfId；效果仅打随从，勿当打脸预估
    "VAC_959t07",
    # 吸取灵魂：$3 写在脚本伤害里，但只能打随从，不能当打脸
    "ICC_055", "CORE_ICC_055",
})


def _fixed_spell_script_face(card_id: str) -> Optional[int]:
    if not card_id:
        return None
    if card_id in _SPELL_FIXED_SCRIPT_FACE:
        return _SPELL_FIXED_SCRIPT_FACE[card_id]
    if card_id.startswith("CORE_"):
        return _SPELL_FIXED_SCRIPT_FACE.get(card_id[5:])
    return _SPELL_FIXED_SCRIPT_FACE.get("CORE_" + card_id)


def spell_script_damage(
    card: Optional["Entity"],
    default: int = 0,
    *,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> int:
    """读取手牌脚本伤害 + 卡牌自带法伤（如星体平衡 CURRENT_SPELLPOWER_BASE）。"""
    if card is None:
        return default
    cid = card.card_id or ""
    if cid in _SCRIPT_DATA_NOT_DAMAGE:
        return 0
    mt = manathirst_spell_face_damage(cid, gs, player_id, card=card)
    if mt is not None:
        bonus = int(card.tags.get("CURRENT_SPELLPOWER_BASE", 0) or 0)
        return mt + bonus
    fixed = _fixed_spell_script_face(cid)
    if fixed is not None:
        bonus = int(card.tags.get("CURRENT_SPELLPOWER_BASE", 0) or 0)
        return fixed + bonus
    stored = getattr(card, "stored_damage", None)
    if stored is not None and int(stored) > 0:
        return int(stored)
    tags = getattr(card, "tags", None) or {}
    for key in ("TAG_SCRIPT_DATA_NUM_1", "STORED_DAMAGE"):
        tag = tags.get(key)
        if tag is not None and int(tag) > 0:
            return int(tag)
    if default <= 0:
        # 无脚本伤害也无默认基底：法强加成本身不是伤害。
        # 旧实现返回 0+bonus，星体平衡的星火术（法强+1）被当成「脚本伤害 1」覆盖掉真实的 6。
        return 0
    bonus = int(tags.get("CURRENT_SPELLPOWER_BASE", 0) or 0)
    return default + bonus


def spell_estimate_trim_damage(
    card: Optional["Entity"],
    defn: BoardSpellDef,
    *,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> int:
    """
    手牌法术裁剪时的预估直伤（无场面上下文）。
    优先脚本伤害；否则模拟一次 apply 的 direct_face_damage。
    """
    spell_power = total_spell_power(gs, player_id)
    dmg = _face_estimate_script_damage(card, default=0)
    if dmg > 0:
        return scaled_spell_damage(dmg, spell_power=spell_power)
    if defn.uses_random:
        # 随机伤害的打脸上限：对空场面结算（无随从可分摊，随机伤害全落英雄）。
        # 旧实现固定按 4 估，亮边骨刃乱舞（6）等会被低估，导致上界剪枝误剪斩杀线。
        floor = scaled_spell_damage(4, spell_power=spell_power)
        try:
            res = defn.apply(
                [], [], mult=1, enemy_shield=False,
                card=card, gs=gs, player_id=player_id,
                spell_power=spell_power, rng=random.Random(0),
            )
            return max(floor, int(_coerce_spell_apply_result(res).direct_face_damage))
        except Exception:
            return floor
    try:
        taunts = _sim_enemy_board_for_apply(gs, player_id)
        res = defn.apply(
            taunts, [], mult=1, enemy_shield=False,
            card=card, gs=gs, player_id=player_id,
            spell_power=spell_power,
        )
        return max(0, int(res.direct_face_damage))
    except Exception:
        return 0


def sequence_uses_random(sequence: List[SpellPlayStep]) -> bool:
    return any(defn.uses_random for defn, _, _ in sequence)


class SpellSimTier(IntEnum):
    """法术 combo 模拟出牌优先级（数值越小越先打）。"""
    CLEAR_BOARD = 0       # 清场：主要伤害落在随从，不含英雄
    CLEAR_AND_FACE = 1    # 清场+打脸：AOE/随机「所有敌人」等可同时打到脸
    DIRECT_FACE = 2       # 直伤：灵活单点（有怪打怪、空场打脸）或纯打脸
    UTILITY = 3           # 功能：buff/过牌/沉默等，不以直伤为主


SPELL_SIM_TIER_LABELS: Dict[SpellSimTier, str] = {
    SpellSimTier.CLEAR_BOARD: "清场",
    SpellSimTier.CLEAR_AND_FACE: "清场+打脸",
    SpellSimTier.DIRECT_FACE: "直伤",
    SpellSimTier.UTILITY: "功能",
}

# 启发式分类的显式覆盖（card_id -> tier）
_SPELL_SIM_TIER_OVERRIDES: Dict[str, SpellSimTier] = {
    # 用户指定：AOE 含英雄伤害仍按清场优先（combo 中先于直伤）
    "VAC_464t24": SpellSimTier.CLEAR_BOARD,   # 亡者之书
    "ONY_005tc2": SpellSimTier.CLEAR_BOARD,   # 亡者之书（奥特兰克宝藏）
    "PVPDR_SCH_Active54": SpellSimTier.CLEAR_BOARD,  # 亡者之书（对决）
    "ONY_005ta4": SpellSimTier.DIRECT_FACE,   # 极寒之击（奥特兰克宝藏）
    "DREAM_02": SpellSimTier.CLEAR_BOARD,     # 伊瑟拉苏醒
    "RLK_063": SpellSimTier.CLEAR_BOARD,      # 冰霜巨龙之怒
    "RLK_709": SpellSimTier.CLEAR_BOARD,      # 冷酷严冬
    "RLK_060": SpellSimTier.CLEAR_AND_FACE,   # 亡者大军：残骸复活突袭食尸鬼
    "CORE_RLK_060": SpellSimTier.CLEAR_AND_FACE,
    "CORE_CS2_062": SpellSimTier.CLEAR_BOARD, # 地狱烈焰
    "LOOT_417": SpellSimTier.CLEAR_BOARD,     # 大灾变
    "CORE_CS2_093": SpellSimTier.CLEAR_BOARD, # 奉献
    # 生而平等须与奉献等同层，才能枚举「平等→AOE」；放 UTILITY 会被固定成先 AOE 后平等
    "CORE_EX1_619": SpellSimTier.CLEAR_BOARD,
    "EX1_619": SpellSimTier.CLEAR_BOARD,
    "TTN_853": SpellSimTier.CLEAR_BOARD,      # 审判恶徒
    "EDR_476": SpellSimTier.CLEAR_BOARD,      # 月亮井
    "CORE_EDR_476": SpellSimTier.CLEAR_BOARD,
    "VAC_414": SpellSimTier.CLEAR_BOARD,      # 炽热火炭
    "TIME_619t2": SpellSimTier.CLEAR_BOARD,   # 赞达拉惨象
    "GDB_305": SpellSimTier.CLEAR_BOARD,      # 阳炎耀斑
    "CATA_489": SpellSimTier.CLEAR_AND_FACE,  # 奥术涌流（合体）
    "CATA_489t": SpellSimTier.DIRECT_FACE,    # 奥术涌流·碎裂单点
    "CATA_489t2": SpellSimTier.CLEAR_AND_FACE,  # 奥术涌流·碎裂AOE
    "CATA_EVENT_402": SpellSimTier.CLEAR_BOARD,  # 致命贿赂：消灭随从，须先于 buff/直伤
    "EDR_461": SpellSimTier.UTILITY,            # 新月仪式
    "EDR_461t": SpellSimTier.UTILITY,           # 满月仪式
    "WW_027": SpellSimTier.UTILITY,             # 可靠陪伴 +2/+3
    "BE_152t": SpellSimTier.UTILITY,            # 太阳的祝福 +2/+3
    "TIME_026": SpellSimTier.UTILITY,           # 续连熵能：全体友方 +1/+1
    "CORE_EDR_002": SpellSimTier.UTILITY,       # 毒性吐息：友方亡灵剧毒
    "EDR_002": SpellSimTier.UTILITY,
    # 须先于麦芽岩浆等直伤：放 UTILITY 会固定成先 AOE 后上场，法强加不上
    "END_031": SpellSimTier.CLEAR_BOARD,
    "BT_292": SpellSimTier.UTILITY,             # 阿达尔之手 +2/+1
    "CORE_BT_292": SpellSimTier.UTILITY,
    "REV_842": SpellSimTier.UTILITY,            # 晋升：白银之手新兵 +3/+3
    "CORE_REV_842": SpellSimTier.UTILITY,
    "KAR_077": SpellSimTier.UTILITY,            # 银月城传送门 +2/+2
    "CORE_KAR_077": SpellSimTier.UTILITY,
    "WON_309": SpellSimTier.UTILITY,
    "CAP_801": SpellSimTier.UTILITY,            # 幽魂不散 +2/+3
    "CATA_306": SpellSimTier.UTILITY,           # 教派分歧 +2/+3 并复制
    "CATA_306t1": SpellSimTier.UTILITY,         # 已裂变：只 buff
    "CATA_306t2": SpellSimTier.UTILITY,         # 已裂变：只复制
    "CATA_479": SpellSimTier.UTILITY,           # 飞龙机动：召唤+全体加攻圣盾
    "CATA_479t": SpellSimTier.UTILITY,          # 已裂变：只召唤幼龙
    "CATA_479t2": SpellSimTier.UTILITY,         # 已裂变：只 +1 攻与圣盾
    "DINO_432": SpellSimTier.UTILITY,           # 奔行豹面具：友方设为 5/4

    "ETC_210": SpellSimTier.DIRECT_FACE,        # 通灵最强音（脚本伤害）
    "VAC_427": SpellSimTier.DIRECT_FACE,        # 甜筒殡淇淋 3 直伤
    "ETC_717": SpellSimTier.UTILITY,             # 悦耳嘻哈：直伤+武器加攻，须 combo 模拟
    "ETC_717t": SpellSimTier.UTILITY,            # 刺耳嘻哈：直伤+武器加攻，须 combo 模拟
    "TOY_642": SpellSimTier.CLEAR_BOARD,        # 球霸野猪人：最低血敌人，非纯打脸
    # 红牌须与球霸/弹幕等同层，才能枚举「先红牌休眠挡枪 → 再打最低血/随机」；
    # 若留在 UTILITY，分层会固定成先直伤/清场后红牌，漏掉镂骨恶犬同血斩杀线
    "TOY_644": SpellSimTier.CLEAR_BOARD,        # 红牌：解嘲或导向打脸
    # 折纸仙鹤须与神圣惩击等同层，才能枚举「先换血嘲讽 → 再点杀」；
    # 若留在 UTILITY（战吼默认），分层会固定成先惩击后仙鹤，漏掉复生嘲讽斩杀线
    "TOY_895": SpellSimTier.CLEAR_BOARD,
    "MIS_102": SpellSimTier.CLEAR_AND_FACE,     # 退货政策：触发本局友方亡语
    "SW_040": SpellSimTier.CLEAR_BOARD,         # 邪能弹幕：最低血敌人（可与红牌同层换序）
    "REV_290": SpellSimTier.UTILITY,            # 赎罪教堂 +2/+1
    "CORE_REV_290": SpellSimTier.UTILITY,
    "JAIL_445": SpellSimTier.DIRECT_FACE,       # 骨刃乱舞 3(+3) 随机敌人
    "REV_369": SpellSimTier.CLEAR_AND_FACE,     # 间接伤害：随机随从+溢出打脸
    "CORE_REV_369": SpellSimTier.CLEAR_AND_FACE,
    "EX1_277": SpellSimTier.DIRECT_FACE,        # 奥术飞弹 3 随机所有敌人
    "CORE_EX1_277": SpellSimTier.DIRECT_FACE,
    "VAN_EX1_277": SpellSimTier.DIRECT_FACE,
    "JAIL_881": SpellSimTier.DIRECT_FACE,       # 奥术绊索 5 随机所有敌人
    "JAIL_881t": SpellSimTier.DIRECT_FACE,      # 奥术绊索·抽到触发
    "END_014": SpellSimTier.UTILITY,            # 协作火花 3 伤 + 击杀 buff +3/+3
    "ETC_201": SpellSimTier.UTILITY,            # 一串香蕉 +1/+1 ×3
    "ETC_201t": SpellSimTier.UTILITY,
    "ETC_201t2": SpellSimTier.UTILITY,
    "JAIL_326": SpellSimTier.UTILITY,           # 审判：复制友方属性到双方其他随从
    "ETC_082": SpellSimTier.UTILITY,            # 绝望哀歌：灵活解场+召唤，非纯打脸前缀
    "EDR_814": SpellSimTier.UTILITY,            # 感染吐息：2 伤+召唤饱胀水蛭（回合结束偷血）
    "JAIL_454": SpellSimTier.CLEAR_BOARD,        # 紧急手术：4×3/1 吸血亡灵攻击所选敌方随从
    "EDR_874": SpellSimTier.UTILITY,            # 星体平衡：生成月火+星火链，须完整 combo
    "MIS_707": SpellSimTier.UTILITY,            # 批量生产：自伤+抽牌，非打脸
    "JAIL_312": SpellSimTier.UTILITY,           # 私藏魔杖：生成奥术飞弹，须 combo 模拟
    "JAIL_941": SpellSimTier.UTILITY,           # 神圣之拥：治疗+生成黑暗之拥，须 combo
    "JAIL_941t": SpellSimTier.DIRECT_FACE,      # 黑暗之拥：4 直伤（可打脸）
    "MEND_500": SpellSimTier.CLEAR_AND_FACE,    # 迸发魔网：随机随从溢出打脸
    "CATA_530": SpellSimTier.UTILITY,           # 邪能灌魔：兆示士兵英雄加攻+吸血
    "EDR_263": SpellSimTier.CLEAR_AND_FACE,     # 巨狼的恩赐：4 脸或两突袭狼
    # 净场须与「拦住他们！」等 buff 同层，才能枚举「先 buff 抬攻再净场」；
    # 若留在 CLEAR_BOARD，分层会固定成先净场（连 6 攻仙鹤一起清掉）后 buff
    "REV_252": SpellSimTier.UTILITY,
    "REV_252t": SpellSimTier.UTILITY,
}


def _infer_spell_sim_tier(defn: BoardSpellDef) -> SpellSimTier:
    """用 5×2/2 与空场各模拟一次，推断法术模拟分层。"""
    taunts = [
        {
            "health": 2, "shield": False, "lifesteal": False, "atk": 2,
            "poisonous": False, "spell_immune": False, "taunt": True, "zone_pos": i,
        }
        for i in range(1, 6)
    ]
    fighters: List[dict] = []
    board_t, board_f = deepcopy(taunts), deepcopy(fighters)
    tier_rng = random.Random(0)
    res_board = defn.apply(
        board_t, board_f, mult=1, enemy_shield=False, rng=tier_rng,
    )
    alive = sum(1 for t in board_t if t.get("health", 0) > 0)
    # 未击杀也可能造成随从伤害（如麦芽岩浆 1 伤打 2 血嘲讽）
    minion_hit = alive < len(taunts) or any(
        int(t.get("health", 0) or 0) < 2 for t in board_t
    )
    face_board = int(res_board.direct_face_damage or 0)
    res_empty = defn.apply([], [], mult=1, enemy_shield=False, rng=tier_rng)
    face_empty = int(res_empty.direct_face_damage or 0)

    if not minion_hit and face_board == 0 and face_empty == 0:
        return SpellSimTier.UTILITY
    if face_board > 0 and minion_hit:
        return SpellSimTier.CLEAR_AND_FACE
    if minion_hit and face_board == 0 and face_empty > 0:
        return SpellSimTier.DIRECT_FACE
    if minion_hit and face_board == 0 and face_empty == 0:
        return SpellSimTier.CLEAR_BOARD
    if not minion_hit and (face_board > 0 or face_empty > 0):
        return SpellSimTier.DIRECT_FACE
    return SpellSimTier.DIRECT_FACE


@lru_cache(maxsize=512)
def spell_sim_tier_for_card(card_id: str) -> SpellSimTier:
    for cid, override in _SPELL_SIM_TIER_OVERRIDES.items():
        if cid == card_id:
            return override
    from .end_turn_hand_board import get_hand_end_turn_def

    if get_hand_end_turn_def(card_id) is not None:
        # 回合结束随从：打脸来自 end_turn 模拟，不走无嘲讽直伤前缀
        return SpellSimTier.UTILITY
    from .rush_board import get_rush_def

    rush_def = get_rush_def(card_id)
    if rush_def is not None:
        return _infer_spell_sim_tier(rush_def)
    from .location_board import get_location_def

    if get_location_def(card_id) is not None:
        return SpellSimTier.UTILITY
    from .weapon_board import get_weapon_def

    if get_weapon_def(card_id) is not None:
        # 武器打脸来自装备后的英雄攻击，不走无嘲讽直伤前缀
        return SpellSimTier.UTILITY
    from .combo_board import get_combo_def

    if get_combo_def(card_id) is not None:
        # 连击随从：常与 UTILITY 层法术（混乱打击等）同桶，以枚举先触发连击的顺序
        return SpellSimTier.UTILITY
    from .battlecry_board import get_battlecry_def

    if get_battlecry_def(card_id) is not None:
        # 战吼 buff/清场：走 combo，勿进无嘲讽直伤前缀（否则 CORE_ 骨魇等会被 0 伤丢掉）
        return SpellSimTier.UTILITY
    defn = BOARD_CLEAR_SPELLS.get(card_id)
    if defn is None:
        return SpellSimTier.DIRECT_FACE
    for cid in defn.card_ids:
        if cid in _SPELL_SIM_TIER_OVERRIDES:
            return _SPELL_SIM_TIER_OVERRIDES[cid]
    return _infer_spell_sim_tier(defn)


def spell_sim_tier(defn: BoardSpellDef) -> SpellSimTier:
    return spell_sim_tier_for_card(defn.card_ids[0])


def estimate_no_taunt_direct_face_damage(
    defn: BoardSpellDef,
    card: Optional["Entity"],
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> int:
    """无嘲讽时直伤法术按当前场面模拟的最大打脸（不参与 combo 枚举）。"""
    spell_power = total_spell_power(gs, player_id)
    dmg = _face_estimate_script_damage(card, default=0)
    if dmg > 0:
        return scaled_spell_damage(dmg, mult=spell_mult, spell_power=spell_power)
    try:
        taunts = _sim_enemy_board_for_apply(gs, player_id)
        res = defn.apply(
            taunts, [], mult=spell_mult, enemy_shield=enemy_shield,
            card=card, gs=gs, player_id=player_id,
            spell_power=spell_power,
        )
        face = max(0, int(res.direct_face_damage or 0))
        cid = (card.card_id if card and card.card_id else "") or (
            defn.card_ids[0] if defn.card_ids else ""
        )
        # 连喝：单次 apply 只有一杯；估伤按剩余杯数放大（法力由 pack/序列另计）
        if face > 0 and cid in DRINK_SPELL_IDS:
            cups = max(1, int(DRINKS_LEFT.get(cid, 1) or 1))
            return face * cups
        return face
    except Exception:
        return 0


def spell_mutates_fighters_aside_from_face(
    defn: BoardSpellDef,
    card: Optional["Entity"] = None,
) -> bool:
    """法术除直伤外是否改 fighters（英雄攻/召唤/解场等）。

    发挥优势等「1伤+英雄攻」若进无嘲讽直伤前缀，只会留下 1 点直伤，
    英雄攻被剥离，导致打出前漏斩、打出后才亮。
    """
    probe = [{
        "kind": "weapon",
        "atk": 1,
        "health": 30,
        "attacks_left": 1,
        "durability": 1,
        "can_face": True,
    }]
    before = deepcopy(probe)
    try:
        defn.apply(
            [], probe, mult=1, enemy_shield=False, card=card, spell_power=0,
        )
    except Exception:
        return False
    return probe != before


def partition_hand_spells_by_tier(
    hand_spells: List[Tuple["Entity", BoardSpellDef, int]],
) -> Tuple[List[Tuple["Entity", BoardSpellDef, int]], List[Tuple["Entity", BoardSpellDef, int]]]:
    """拆成 (combo 候选, 无嘲讽直伤固定打脸)。"""
    combo: List[Tuple["Entity", BoardSpellDef, int]] = []
    direct: List[Tuple["Entity", BoardSpellDef, int]] = []
    for item in hand_spells:
        card, defn, _cost = item
        if _is_battlecry_step(defn, card):
            combo.append(item)
            continue
        from .weapon_board import get_weapon_def

        if get_weapon_def(card.card_id or ""):
            combo.append(item)
            continue
        from .combo_board import get_combo_def

        if get_combo_def(card.card_id or ""):
            combo.append(item)
            continue
        cid = card.card_id or ""
        # 麦芽岩浆等连喝：单次 apply 只结算 1 杯；须走 combo 让序列展开整链
        if cid in DRINK_SPELL_IDS:
            combo.append(item)
            continue
        # 随机直伤（奥术飞弹等）不可进「固定打脸前缀」：单次 RNG 估值会被当成必中，
        # 且前缀会从 MC 中剥离，导致对面有随从时误报确定斩杀。
        if spell_sim_tier(defn) == SpellSimTier.DIRECT_FACE and not defn.uses_random:
            # 发挥优势等：直伤之外还有英雄攻/召唤，必须走 combo 全量 apply
            if spell_mutates_fighters_aside_from_face(defn, card):
                combo.append(item)
            else:
                direct.append(item)
        else:
            combo.append(item)
    return combo, direct


def pack_no_taunt_direct_face_spells(
    direct_spells: List[Tuple["Entity", BoardSpellDef, int]],
    available_mana: int,
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
) -> Tuple[List[SpellPlayStep], int, int, int]:
    """
    无嘲讽：在法力内纳入直伤法术，按打脸伤害/费用贪心选取。
    返回 (固定前缀步骤, 计入圣盾后的累计打脸, 已耗法力, 未计圣盾的原始打脸总和)。
    选牌用无盾伤害，避免「火球被圣盾估成 0」而整张丢弃；圣盾只在合计时扣一次。
    注能冰冻之触等「打出后回手再打」按同回合可付费次数计入伤害与法力。
    """
    from .spell_p0_direct import _frozen_touch_infused

    entries: List[Tuple[float, int, int, int, "Entity", BoardSpellDef]] = []
    for card, defn, cost in direct_spells:
        if cost > available_mana:
            continue
        if defn.uses_random:
            continue
        # 用无盾伤害判断是否值得纳入；圣盾由合计时统一处理
        dmg = estimate_no_taunt_direct_face_damage(
            defn, card, spell_mult=spell_mult, enemy_shield=False,
            gs=gs, player_id=player_id,
        )
        if dmg <= 0:
            continue
        total_dmg = dmg
        total_cost = cost
        # 注能冰冻之触：回手未注能之触，同回合再打一次
        if _frozen_touch_infused(card):
            bounce = get_board_spell_def("REV_601")
            bounce_cost = bounce.base_cost if bounce else 2
            if cost + bounce_cost <= available_mana:
                bounce_dmg = estimate_no_taunt_direct_face_damage(
                    bounce or defn, None, spell_mult=spell_mult, enemy_shield=False,
                    gs=gs, player_id=player_id,
                )
                if bounce_dmg <= 0:
                    bounce_dmg = dmg
                total_dmg += bounce_dmg
                total_cost += bounce_cost
        entries.append((
            total_dmg / max(total_cost, 1), total_dmg, total_cost, cost, card, defn,
        ))
    entries.sort(key=lambda x: (-x[0], -x[1], x[2], x[4].entity_id if x[4] else 0))

    steps: List[SpellPlayStep] = []
    raw_hits: List[int] = []
    mana_used = 0
    for _, total_dmg, total_cost, base_cost, card, defn in entries:
        if mana_used + total_cost > available_mana:
            # 法力不够整段（含回手）时，仍可只打首发
            if mana_used + base_cost > available_mana:
                continue
            dmg = estimate_no_taunt_direct_face_damage(
                defn, card, spell_mult=spell_mult, enemy_shield=False,
                gs=gs, player_id=player_id,
            )
            if dmg <= 0:
                continue
            steps.append((defn, base_cost, card))
            raw_hits.append(dmg)
            mana_used += base_cost
            continue
        steps.append((defn, base_cost, card))
        # 回手再打时拆成两次命中，圣盾只吸一次
        if total_cost > base_cost and total_dmg > 0:
            first = estimate_no_taunt_direct_face_damage(
                defn, card, spell_mult=spell_mult, enemy_shield=False,
                gs=gs, player_id=player_id,
            )
            second = max(0, total_dmg - first)
            if first > 0:
                raw_hits.append(first)
            if second > 0:
                raw_hits.append(second)
        else:
            raw_hits.append(total_dmg)
        mana_used += total_cost
    raw_face = sum(raw_hits)
    face = apply_divine_shield_to_hits(raw_hits, enemy_shield) if raw_hits else 0
    return steps, face, mana_used, raw_face


def split_sequence_by_sim_tier(
    sequence: List[SpellPlayStep],
) -> Tuple[List[SpellPlayStep], List[SpellPlayStep], List[SpellPlayStep], List[SpellPlayStep]]:
    """按模拟优先级分桶：清场 / 清场+打脸 / 直伤 / 功能。"""
    buckets: List[List[SpellPlayStep]] = [[], [], [], []]
    for step in sequence:
        tier = int(spell_sim_tier(step[0]))
        buckets[tier].append(step)
    return buckets[0], buckets[1], buckets[2], buckets[3]


def sequence_random_spells_all_last(sequence: List[SpellPlayStep]) -> bool:
    """随机法术是否全部排在确定性法术之后（旧 MC 分批前提）。"""
    seen_random = False
    for defn, _, _ in sequence:
        if defn.uses_random:
            seen_random = True
        elif seen_random:
            return False
    return True


def split_deterministic_random_sequence(
    sequence: List[SpellPlayStep],
) -> Tuple[List[SpellPlayStep], List[SpellPlayStep]]:
    """拆成「确定性前缀 + 随机后缀」（随机法术固定放最后）。"""
    det: List[SpellPlayStep] = []
    rand: List[SpellPlayStep] = []
    for step in sequence:
        if step[0].uses_random:
            rand.append(step)
        else:
            det.append(step)
    return det, rand


def merge_spell_apply_results(*parts: SpellApplyResult) -> SpellApplyResult:
    total = SpellApplyResult()
    for part in parts:
        total.opponent_lifesteal_heal += part.opponent_lifesteal_heal
        total.direct_face_damage += part.direct_face_damage
        total.battlecry_face_damage += part.battlecry_face_damage
        total.self_hero_damage += part.self_hero_damage
        total.self_hero_heal += part.self_hero_heal
        total.drinks_after += part.drinks_after
        if part.add_hand_spell_id:
            total.add_hand_spell_id = part.add_hand_spell_id
            total.add_hand_spell_damage = part.add_hand_spell_damage
        total.add_hand_pending.extend(part.add_hand_pending)
        if part.broke_enemy_hero_shield:
            total.broke_enemy_hero_shield = True
        total.refresh_hero_powers += int(part.refresh_hero_powers or 0)
    return total


def _permute_spell_steps(items: List[SpellPlayStep]) -> List[List[SpellPlayStep]]:
    if not items:
        return [[]]
    out: List[List[SpellPlayStep]] = []

    def permute(rest: List[SpellPlayStep], cur: List[SpellPlayStep]) -> None:
        if not rest:
            out.append(cur)
            return
        for i, item in enumerate(rest):
            permute(rest[:i] + rest[i + 1:], cur + [item])

    permute(items, [])
    return out


def _perm_entity_key(perm: List[SpellPlayStep]) -> tuple:
    return tuple(card.entity_id if card else 0 for _, _, card in perm)


def _unique_bucket_perms_by_outcome(
    bucket: List[SpellPlayStep],
    taunts: List[dict],
    fighters: List[dict],
    *,
    spell_mult: int,
    enemy_shield: bool,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    next_turn_preview: bool = False,
    mana_budget: Optional[int] = None,
) -> List[List[SpellPlayStep]]:
    """
    同一优先级层内：若多种排列打出后场面终态相同，只保留一条代表序列。
    例：苏打清场后，火球/熔岩涌流/灼烧之风等直伤顺序可合并为 1 条。
    """
    if len(bucket) <= 1:
        return [bucket] if bucket else [[]]

    reps: Dict[tuple, List[SpellPlayStep]] = {}
    for perm in _permute_spell_steps(bucket):
        t2 = deepcopy(taunts)
        f2 = deepcopy(fighters)
        res = apply_spell_sequence(
            t2, f2, perm, spell_mult=spell_mult, enemy_shield=enemy_shield,
            gs=gs, player_id=player_id,
            next_turn_preview=next_turn_preview,
            mana_budget=mana_budget,
        )
        fp = spell_sequence_transposition_key(
            t2, f2, res, hero_hp=None, mana_left=None,
        )
        prev = reps.get(fp)
        if prev is None or _perm_entity_key(perm) < _perm_entity_key(prev):
            reps[fp] = perm
    return list(reps.values())


def enumerate_pruned_tiered_spell_orders(
    items: List[SpellPlayStep],
    taunts: List[dict],
    fighters: List[dict],
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    next_turn_preview: bool = False,
    outcome_cache: Optional[Dict[tuple, dict]] = None,
    mana_budget: Optional[int] = None,
) -> List[List[SpellPlayStep]]:
    """
    分层枚举 + 场面置换剪枝：每层内合并终态等价的排列；
    层与层之间按 清场 -> 清场+打脸 -> 直伤 -> 功能 顺序连接。
    outcome_cache：可选，写入完整序列终态快照供主循环 spell_first 复用。
    mana_budget：须与主循环一致，否则星体平衡等衍生牌会按无限法力入缓存。
    """
    return _enumerate_pruned_tiered_dfs(
        items, taunts, fighters,
        spell_mult=spell_mult, enemy_shield=enemy_shield,
        gs=gs, player_id=player_id,
        next_turn_preview=next_turn_preview,
        outcome_cache=outcome_cache,
        mana_budget=mana_budget,
    )


def _enumerate_pruned_tiered_dfs(
    items: List[SpellPlayStep],
    taunts: List[dict],
    fighters: List[dict],
    *,
    spell_mult: int,
    enemy_shield: bool,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    next_turn_preview: bool = False,
    outcome_cache: Optional[Dict[tuple, dict]] = None,
    mana_budget: Optional[int] = None,
) -> List[List[SpellPlayStep]]:
    buckets = list(split_sequence_by_sim_tier(items))
    out: List[List[SpellPlayStep]] = []
    seen_seq: set = set()

    def dfs(
        prefix: List[SpellPlayStep],
        bucket_idx: int,
        t: List[dict],
        f: List[dict],
        acc: SpellApplyResult,
        mana_left: Optional[int],
    ) -> None:
        if bucket_idx >= len(buckets):
            key = tuple((d, c, card.entity_id if card else None) for d, c, card in prefix)
            if key not in seen_seq:
                seen_seq.add(key)
                out.append(prefix)
                if outcome_cache is not None and prefix:
                    outcome_cache[key] = {
                        "enemy": deepcopy(t),
                        "fighters": deepcopy(f),
                        "spell_res": deepcopy(acc),
                        "mana_left": mana_left,
                        "fp": spell_sequence_transposition_key(
                            t, f, acc, hero_hp=None, mana_left=mana_left,
                        ),
                    }
            return
        bucket = buckets[bucket_idx]
        if not bucket:
            dfs(prefix, bucket_idx + 1, t, f, acc, mana_left)
            return
        for perm in _unique_bucket_perms_by_outcome(
            bucket, t, f,
            spell_mult=spell_mult, enemy_shield=enemy_shield,
            gs=gs, player_id=player_id,
            next_turn_preview=next_turn_preview,
            mana_budget=mana_left,
        ):
            t2 = deepcopy(t)
            f2 = deepcopy(f)
            res, _hp, mana_after = apply_spell_sequence_with_meta(
                t2, f2, perm, spell_mult=spell_mult, enemy_shield=enemy_shield,
                gs=gs, player_id=player_id,
                next_turn_preview=next_turn_preview,
                mana_budget=mana_left,
            )
            dfs(
                prefix + perm, bucket_idx + 1, t2, f2,
                merge_spell_apply_results(acc, res), mana_after,
            )

    dfs([], 0, taunts, fighters, SpellApplyResult(), mana_budget)
    return out


def enumerate_tiered_spell_orders(
    items: List[SpellPlayStep],
) -> List[List[SpellPlayStep]]:
    """
    按模拟优先级分层全排列：清场 -> 清场+打脸 -> 直伤 -> 功能。
    无场面上下文时不做置换剪枝（层内全排列）。
    """
    clear_b, clear_face, direct, utility = split_sequence_by_sim_tier(items)
    orders: List[List[SpellPlayStep]] = [[]]
    for bucket in (clear_b, clear_face, direct, utility):
        if not bucket:
            continue
        next_orders: List[List[SpellPlayStep]] = []
        for base in orders:
            for perm in _permute_spell_steps(bucket):
                next_orders.append(base + perm)
        orders = next_orders
    return orders


def enumerate_random_last_spell_orders(
    items: List[SpellPlayStep],
) -> List[List[SpellPlayStep]]:
    """兼容旧名：已改为按清场/直伤分层枚举。"""
    return enumerate_tiered_spell_orders(items)


def _apply_aoe_all_minions(taunts: List[dict], fighters: List[dict], damage: int) -> int:
    """对所有随从造成固定伤害（含己方；跳过休眠），如麦迪文的胜利。"""
    from .combat_sim import unit_is_dormant

    heal = 0
    for t in list(taunts):
        if unit_is_dormant(t):
            continue
        heal += _apply_damage(t, damage, taunts=taunts, fighters=fighters)
    _remove_dead_taunts(taunts)
    for f in fighters:
        if f.get("kind") == "minion" and not unit_is_dormant(f):
            heal += _apply_damage(f, damage, taunts=taunts, fighters=fighters)
    return heal


def _apply_moonwell(
    taunts: List[dict],
    fighters: List[dict],
    *,
    mult: int,
    enemy_shield: bool,
    **_kw,
) -> SpellApplyResult:
    """
    月亮井：对全体敌人造成 4 点（含英雄），全体友方恢复 4 点。
    仅模拟 taunts + fighters；直伤走 direct_face_damage。
    """
    dmg = 4 * mult
    heal = 4 * mult
    opp_heal = 0
    for t in list(taunts):
        opp_heal += _apply_damage(t, dmg, taunts=taunts, fighters=fighters)
    _remove_dead_taunts(taunts)
    for f in fighters:
        _heal_unit(f, heal)
    face_hits = apply_divine_shield_to_hits([dmg], enemy_shield)
    return SpellApplyResult(
        opponent_lifesteal_heal=opp_heal,
        direct_face_damage=face_hits,
        broke_enemy_hero_shield=bool(enemy_shield and dmg > 0),
    )


def _apply_medivh_triumph(taunts: List[dict], fighters: List[dict], *, mult: int, **_kw) -> SpellApplyResult:
    heal = _apply_aoe_all_minions(taunts, fighters, 4 * mult)
    return SpellApplyResult(opponent_lifesteal_heal=heal)


def _cata_308_cost(gs: "GameState", player_id: int) -> int:
    for m in gs.get_board(player_id):
        rarity = m.tags.get("RARITY")
        if rarity in ("LEGENDARY", 5):
            return 1
    return 5


BOARD_CLEAR_SPELLS: Dict[str, BoardSpellDef] = {}


def _register(defn: BoardSpellDef) -> None:
    for cid in defn.card_ids:
        BOARD_CLEAR_SPELLS[cid] = defn


_register(BoardSpellDef(
    card_ids=("EDR_476", "CORE_EDR_476"),
    base_cost=6,
    name="月亮井",
    apply=_apply_moonwell,
))

_register(BoardSpellDef(
    card_ids=("CATA_308",),
    base_cost=5,
    name="麦迪文的胜利",
    apply=_apply_medivh_triumph,
    cost_fn=_cata_308_cost,
))

# P0 直伤法术（21 张）
from . import spell_p0_direct  # noqa: E402, F401
# P0 解场伤法术（33 张）
from . import spell_p0_minion  # noqa: E402, F401
# P0 移除法术（消灭等）
from . import spell_p0_remove  # noqa: E402, F401
# P0 复杂 AOE（33 张）
from . import spell_p0_aoe  # noqa: E402, F401
# 伊瑟拉梦境池法术（梦境 / 伊瑟拉苏醒 / 梦魇）
from . import spell_p0_dream  # noqa: E402, F401
# P0 加攻 / 武器（6 张）
from . import spell_p0_buff  # noqa: E402, F401
# P0 其他法术（14 张）
from . import spell_p0_other  # noqa: E402, F401
from . import spell_p0_concoction  # noqa: E402, F401
# P1 法术
from . import spell_p1_direct  # noqa: E402, F401
from . import spell_p1_minion  # noqa: E402, F401
from . import spell_p1_aoe  # noqa: E402, F401
from . import spell_p1_buff  # noqa: E402, F401
from . import spell_p1_other  # noqa: E402, F401
# P2 法术
from . import spell_p2_direct  # noqa: E402, F401
# 尤朵拉神奇战利品（场攻子集）
from . import eudora_loot  # noqa: E402, F401


def get_board_spell_def(card_id: str) -> Optional[BoardSpellDef]:
    if card_id in BOARD_CLEAR_SPELLS:
        return BOARD_CLEAR_SPELLS[card_id]
    if card_id.startswith("CORE_"):
        return BOARD_CLEAR_SPELLS.get(card_id[5:])
    return BOARD_CLEAR_SPELLS.get("CORE_" + card_id)


def resolve_playable_defn(card_id: str) -> Optional[BoardSpellDef]:
    """衍生手牌解析：法术表优先，其次突袭/战吼随从（微缩 TOY_312t 等）。"""
    defn = get_board_spell_def(card_id)
    if defn is not None:
        return defn
    from .rush_board import get_rush_def
    defn = get_rush_def(card_id)
    if defn is not None:
        return defn
    from .battlecry_board import get_battlecry_def
    return get_battlecry_def(card_id)


WICKED_STAB_IDS = frozenset({
    "BAR_319", "BAR_319t", "BAR_319t2", "BAR_920", "BAR_921",
})
CONDEMN_IDS = frozenset({"BAR_314", "BAR_915", "BAR_916"})

# 饮品法术（夜影花茶 / “健康”饮品等）：card_id -> 打出前剩余杯数
DRINKS_LEFT = {
    "VAC_404": 3,
    "VAC_404t1": 2,
    "VAC_404t2": 1,
    "VAC_951": 3,
    "VAC_951t": 2,
    "VAC_951t2": 1,
    "VAC_323": 3,
    "VAC_323t": 2,
    "VAC_323t1": 2,
    "VAC_323t2": 1,
    "ETC_201": 3,
    "ETC_201t": 2,
    "ETC_201t2": 1,
}
DRINK_NEXT = {
    "VAC_404": "VAC_404t1",
    "VAC_404t1": "VAC_404t2",
    "VAC_951": "VAC_951t",
    "VAC_951t": "VAC_951t2",
    "VAC_323": "VAC_323t",
    "VAC_323t": "VAC_323t2",
    "VAC_323t1": "VAC_323t2",
    "ETC_201": "ETC_201t",
    "ETC_201t": "ETC_201t2",
}
# 饮品各杯实际费用（首杯/回手衍生牌可能不同；未列出的沿用当步 cost）
DRINK_SPELL_COST: Dict[str, int] = {
    "VAC_323": 2,
    "VAC_323t": 2,
    "VAC_323t1": 2,
    "VAC_323t2": 2,
}
DRINK_SPELL_IDS = frozenset(DRINKS_LEFT)

# 兼容旧名
NIGHTSHADE_DRINKS = DRINKS_LEFT
NIGHTSHADE_NEXT = DRINK_NEXT


def drink_play_cost(card_id: str, fallback: int = 0) -> int:
    """饮品法术单杯费用（连喝时每杯独立计费）。"""
    if card_id in DRINK_SPELL_COST:
        return DRINK_SPELL_COST[card_id]
    defn = get_board_spell_def(card_id)
    if defn is not None:
        return int(defn.base_cost or fallback)
    return fallback


def _mana_for_drink_step(card_id: str, cost: int, mana_left: Optional[int]) -> Tuple[int, Optional[int]]:
    """单张法术步骤消耗（含饮品连喝），返回 (本步花费, 剩余法力)。"""
    play_cost = drink_play_cost(card_id, cost)
    if mana_left is not None and play_cost > mana_left:
        return 0, mana_left
    spent = play_cost
    if mana_left is not None:
        mana_left -= play_cost
    cid = card_id or ""
    while DRINKS_LEFT.get(cid, 0) > 0:
        if DRINKS_LEFT.get(cid, 0) - 1 <= 0:
            break
        next_cid = DRINK_NEXT.get(cid)
        if not next_cid:
            break
        next_cost = drink_play_cost(next_cid, cost)
        if mana_left is not None and next_cost > mana_left:
            break
        spent += next_cost
        if mana_left is not None:
            mana_left -= next_cost
        cid = next_cid
    return spent, mana_left


def spell_sequence_mana_left(
    sequence: List["SpellPlayStep"],
    mana_budget: Optional[int],
) -> Optional[int]:
    """估算法术序列实际消耗后的剩余法力。

    含：饮品连喝、冰冻之触回手、以及私藏魔杖/初始之火等 add_hand_* 衍生牌费用。
    （旧实现只扣序列里原牌费用，会把魔杖生成的奥术飞弹当成 0 费。）
    """
    if mana_budget is None:
        return None
    return _spell_sequence_mana_walk(sequence, mana_budget)[0]


def spell_sequence_has_unaffordable(
    sequence: List["SpellPlayStep"],
    mana_budget: Optional[int],
) -> bool:
    """序列里是否有原牌因法力不足被模拟跳过（「空过」）。

    这样的线实际等价于它的可负担子序列；其终态指纹不能登记进置换表，
    否则会挡掉真正合法的子序列线（2026-08 火羽凤凰 + 恶魔之爪漏斩）。
    无法力上限时视为全部可负担。
    """
    if mana_budget is None:
        return False
    return _spell_sequence_mana_walk(sequence, mana_budget)[1]


def _spell_sequence_mana_walk(
    sequence: List["SpellPlayStep"],
    mana_budget: int,
) -> Tuple[int, bool]:
    """返回 (剩余法力, 是否有原牌因法力不足被跳过)。"""
    skipped_original = False
    mana_left = mana_budget
    from .spell_p0_direct import _frozen_touch_infused

    pending: List[SpellPlayStep] = []
    idx = 0
    while idx < len(sequence) or pending:
        from_pending = bool(pending)
        if pending:
            defn, cost, card = pending.pop(0)
        else:
            defn, cost, card = sequence[idx]
            idx += 1

        if cost > mana_left:
            if not from_pending:
                skipped_original = True
            continue

        cid = _spell_card_id(card) or (defn.card_ids[0] if defn.card_ids else "")
        step_spent, mana_left = _mana_for_drink_step(cid, cost, mana_left)
        if step_spent <= 0 and cost > 0:
            if not from_pending:
                skipped_original = True
            continue
        if cid in CONSUME_ALL_MANA_IDS:
            mana_left = 0

        # 用空场面 apply 只取衍生手牌，避免与完整模拟重复计伤
        try:
            res = defn.apply(
                [], [], mult=1, enemy_shield=False, card=card, rng=random.Random(0),
            )
            res = _coerce_spell_apply_result(res)
        except Exception:
            res = SpellApplyResult()

        if res.add_hand_spell_id:
            next_defn = resolve_playable_defn(res.add_hand_spell_id)
            if next_defn:
                next_cost = next_defn.base_cost
                pending.append((
                    next_defn,
                    next_cost,
                    _SyntheticSpellCard(res.add_hand_spell_id, next_cost),
                ))
        for sid, scost, sdmg in res.add_hand_pending:
            next_defn = resolve_playable_defn(sid)
            if next_defn:
                next_cost = scost if scost >= 0 else next_defn.base_cost
                pending.append((
                    next_defn,
                    next_cost,
                    _SyntheticSpellCard(sid, next_cost, stored_damage=sdmg),
                ))

        # 注能冰冻之触：打出后回手未注能之触，同回合可再付费打一次
        if _frozen_touch_infused(card):
            bounce = get_board_spell_def("REV_601")
            bounce_cost = bounce.base_cost if bounce else 2
            if mana_left >= bounce_cost:
                mana_left -= bounce_cost
        # 垫费压轴牌（宝石投掷者）收尾：多余法力已被垫费随从花掉，后续冲锋 / 武器 / 技能不能再用
        if (
            not pending and idx == len(sequence) and mana_left > 0
            and _spell_card_id(card) in FINALE_GAP_FILL_IDS and card_has_finale(card)
        ):
            mana_left = 0
    return mana_left, skipped_original

# 初始之火 → 传承之火（HJSON：衍生牌 id 为 SW_108t，Core/原版均共用）
FLAME_CHAIN_NEXT = {
    "CORE_SW_108": "SW_108t",
    "SW_108": "SW_108t",
}
FLAME_CHAIN_IDS = frozenset(FLAME_CHAIN_NEXT) | frozenset(FLAME_CHAIN_NEXT.values())


class _SyntheticSpellCard:
    """模拟衍生/回手法术，仅用于读取 card_id / cost / 动态伤害。"""

    def __init__(self, card_id: str, cost: int = 1, stored_damage: int = 0):
        self.card_id = card_id
        self.cost = cost
        self.stored_damage = stored_damage
        self.tags: dict = {}


def _spell_card_id(card) -> str:
    if card is None:
        return ""
    return card.card_id or ""


def _step_card_id(defn: BoardSpellDef, card: Optional["Entity"]) -> str:
    cid = _spell_card_id(card)
    if cid:
        return cid
    return defn.card_ids[0] if defn.card_ids else ""


def sequence_damages_friendly_minions(sequence) -> bool:
    """序列中是否含全场 AOE（含己方随从）。"""
    for defn, _, card in sequence or []:
        if _step_card_id(defn, card) in SPELLS_DAMAGE_ALL_MINIONS:
            return True
    return False


def _is_battlecry_step(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    # 用 get_battlecry_def：CORE_ICC_705 等仅注册了非 CORE id 时也能识别
    from .battlecry_board import get_battlecry_def

    return get_battlecry_def(_step_card_id(defn, card)) is not None


def _is_hostile_invader_step(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    from .battlecry_board import HOSTILE_INVADER_IDS

    return _step_card_id(defn, card) in HOSTILE_INVADER_IDS


MANASABER_IDS = frozenset({"GDB_322"})
DEVOURER_IDS = frozenset({"GDB_855"})
TYRANDE_IDS = frozenset({"EDR_464"})


def _entity_spellburst_ready(entity: "Entity") -> bool:
    return (
        entity.is_minion
        and entity.current_health > 0
        and int(entity.tags.get("SPELLBURST", 0) or 0) == 1
    )


def _board_spellburst_pending_counts(
    gs: Optional["GameState"],
    player_id: Optional[int],
) -> tuple[int, int, int]:
    """场上未触发的法术迸发：入侵者 / 魔刃豹 / 吞星兽。"""
    if gs is None or player_id is None:
        return 0, 0, 0
    from .battlecry_board import HOSTILE_INVADER_IDS

    hostile = manasaber = devourer = 0
    for entity in gs.get_board(player_id):
        if not _entity_spellburst_ready(entity):
            continue
        cid = entity.card_id or ""
        if cid in HOSTILE_INVADER_IDS:
            hostile += 1
        elif cid in MANASABER_IDS:
            manasaber += 1
        elif cid in DEVOURER_IDS:
            devourer += 1
    return hostile, manasaber, devourer


CONSTELLAR_IDS = frozenset({"GDB_860"})  # 辰鳞星圣：法术迸发，攻击力翻倍


def _board_constellar_spellburst_ids(gs: Optional["GameState"], player_id: Optional[int]) -> List[int]:
    if gs is None or player_id is None:
        return []
    if not hasattr(gs, "get_board"):
        return []
    return [
        e.entity_id for e in gs.get_board(player_id)
        if (e.card_id or "") in CONSTELLAR_IDS and _entity_spellburst_ready(e)
    ]


def _apply_constellar_spellburst(fighters: List[dict], eids: List[int]) -> None:
    for f in fighters:
        if f.get("kind") == "minion" and f.get("entity_id") in eids and f.get("health", 0) > 0:
            f["atk"] = int(f.get("atk", 0) or 0) * 2


def _is_rush_minion_step(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    from .rush_board import BOARD_RUSH

    return _step_card_id(defn, card) in BOARD_RUSH


def _is_manasaber_rush_step(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    return _step_card_id(defn, card) in MANASABER_IDS


def _is_devourer_step(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    return _step_card_id(defn, card) in DEVOURER_IDS


def _is_tyrande_step(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    return _step_card_id(defn, card) in TYRANDE_IDS


def _is_tyrande_double_eligible_spell(defn: BoardSpellDef, card: Optional["Entity"]) -> bool:
    """泰兰德光环：仅手牌法术（非战吼/突袭/武器等）触发双倍施放。"""
    if _is_battlecry_step(defn, card):
        return False
    if _is_rush_minion_step(defn, card):
        return False
    return get_board_spell_def(_step_card_id(defn, card)) is not None


def _apply_devourer_spellburst(fighters: List[dict], *, mult: int = 1) -> SpellApplyResult:
    """吞星兽法术迸发：英雄 +8 攻（+8 甲 v1 不计）。"""
    _add_temp_hero_attack(fighters, 8 * mult)
    return SpellApplyResult()


def _apply_manasaber_spellburst(fighters: List[dict]) -> SpellApplyResult:
    """光注魔刃豹法术迸发：场上魔刃豹获得圣盾。"""
    for f in reversed(fighters):
        if f.get("card_id") == "GDB_322" and f.get("health", 0) > 0:
            f["shield"] = True
            break
    return SpellApplyResult()


def _apply_hostile_invader_spellburst(
    taunts: List[dict],
    fighters: List[dict],
    *,
    spell_mult: int,
) -> SpellApplyResult:
    """凶恶的入侵者法术迸发：再对所有其他随从造成 2 点伤害。"""
    return _apply_all_minions_aoe_spell(taunts, fighters, 2 * spell_mult)


def _merge_spell_result(total: SpellApplyResult, res: SpellApplyResult) -> None:
    res = _coerce_spell_apply_result(res)
    total.opponent_lifesteal_heal += res.opponent_lifesteal_heal
    total.direct_face_damage += res.direct_face_damage
    total.battlecry_face_damage += res.battlecry_face_damage
    total.self_hero_damage += res.self_hero_damage
    total.self_hero_heal += res.self_hero_heal
    if res.broke_enemy_hero_shield:
        total.broke_enemy_hero_shield = True
    total.refresh_hero_powers += int(res.refresh_hero_powers or 0)
    total.hero_power_face_damage += int(res.hero_power_face_damage or 0)
    # drinks_after / add_hand_spell_id 由 apply_spell_sequence 消费，不累计到 total


def _coerce_spell_apply_result(res: object) -> SpellApplyResult:
    """部分 destroy 辅助函数返回被消灭随从 dict；统一转为 SpellApplyResult。"""
    if isinstance(res, SpellApplyResult):
        return res
    if res is None:
        return SpellApplyResult()
    return SpellApplyResult()


def _merge_step_result(
    total: SpellApplyResult,
    res: SpellApplyResult,
    defn: BoardSpellDef,
    card: Optional["Entity"],
) -> None:
    """合并单步打出结果；战吼打脸计入 battlecry_face_damage，其余计入 direct_face_damage。"""
    res = _coerce_spell_apply_result(res)
    total.opponent_lifesteal_heal += res.opponent_lifesteal_heal
    total.self_hero_damage += res.self_hero_damage
    total.self_hero_heal += res.self_hero_heal
    face = res.direct_face_damage
    if _is_battlecry_step(defn, card):
        total.battlecry_face_damage += face
    else:
        total.direct_face_damage += face
        if getattr(card, "cardtype", None) == "HERO_POWER":
            total.hero_power_face_damage += face
    if res.broke_enemy_hero_shield:
        total.broke_enemy_hero_shield = True
    total.refresh_hero_powers += int(res.refresh_hero_powers or 0)


def wicked_stab_card_id_for_max_mana(max_mana: int) -> str:
    """Ranked spell：5 水晶→4伤，10 水晶→6伤（均为 2 费）。"""
    if max_mana >= 10:
        return "BAR_921"
    if max_mana >= 5:
        return "BAR_920"
    return "BAR_319"


def condemn_card_id_for_max_mana(max_mana: int) -> str:
    """罪罚：5 水晶→2 伤，10 水晶→3 伤。"""
    if max_mana >= 10:
        return "BAR_916"
    if max_mana >= 5:
        return "BAR_915"
    return "BAR_314"


def _estimate_max_mana_from_turn(gs: "GameState", player_id: int) -> int:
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


def max_mana_crystals_for_spells(gs: "GameState", player_id: int) -> int:
    """
    邪恶挥刺等按「法力水晶上限」升级。对方回合时取下一回合水晶数（与 Overlay 一致）。
    """
    from .board_damage import is_players_turn

    hero = gs.get_hero(player_id)
    cur = 0
    if hero:
        cur = int(hero.tags.get("MAXRESOURCES", 0) or hero.tags.get("RESOURCES", 0))
    if cur <= 0:
        cur = _estimate_max_mana_from_turn(gs, player_id)
    cur = min(10, cur)
    if not is_players_turn(gs, player_id):
        return min(10, cur + 1)
    return cur


# 法力渴求直伤法术：(阈值水晶数, 基础伤, 升级伤)
MANATHIRST_SPELL_DAMAGE: Dict[str, Tuple[int, int, int]] = {
    "RLK_843": (8, 2, 3),  # 奥术箭
}


def manathirst_spell_upgraded(
    card_id: str,
    gs: Optional["GameState"],
    player_id: Optional[int],
    *,
    card: Optional["Entity"] = None,
) -> bool:
    """法力渴求是否已满足（优先读手牌亮边，否则按当前/下回合水晶上限）。"""
    spec = MANATHIRST_SPELL_DAMAGE.get(card_id or "")
    if spec is None:
        return False
    threshold, _, _ = spec
    if card is not None and card.tags.get("POWERED_UP") == 1:
        if not card.tags.get("COMBO"):
            from .combo_board import get_combo_def
            if get_combo_def(card.card_id or "") is None:
                return True
    if gs is None or player_id is None:
        return False
    return max_mana_crystals_for_spells(gs, player_id) >= threshold


def manathirst_spell_face_damage(
    card_id: str,
    gs: Optional["GameState"],
    player_id: Optional[int],
    *,
    card: Optional["Entity"] = None,
) -> Optional[int]:
    """法力渴求法术的脚本打脸伤害；非登记卡返回 None。"""
    spec = MANATHIRST_SPELL_DAMAGE.get(card_id or "")
    if spec is None:
        return None
    _, base, upgraded = spec
    return upgraded if manathirst_spell_upgraded(
        card_id, gs, player_id, card=card,
    ) else base


def resolve_board_spell_def(
    card: "Entity", gs: "GameState", player_id: int,
) -> Optional[BoardSpellDef]:
    cid = card.card_id or ""
    if cid in DRINK_SPELL_IDS or cid in FLAME_CHAIN_IDS:
        defn = get_board_spell_def(cid)
        if defn:
            return defn
    if cid in CONDEMN_IDS:
        if cid in ("BAR_915", "BAR_916"):
            return get_board_spell_def(cid)
        max_m = max_mana_crystals_for_spells(gs, player_id)
        return get_board_spell_def(condemn_card_id_for_max_mana(max_m))
    if cid not in WICKED_STAB_IDS:
        return get_board_spell_def(cid)
    if cid in ("BAR_920", "BAR_921", "BAR_319t", "BAR_319t2"):
        return get_board_spell_def(cid)
    max_m = max_mana_crystals_for_spells(gs, player_id)
    return get_board_spell_def(wicked_stab_card_id_for_max_mana(max_m))


VENDETTA_IDS = frozenset({"DAL_716"})


def _board_spell_base_cost(defn: BoardSpellDef, gs: "GameState", player_id: int) -> int:
    if defn.cost_fn:
        return defn.cost_fn(gs, player_id)
    return defn.base_cost


def _prepared_hand_cost(card: "Entity", base_cost: int) -> Optional[int]:
    """预备（Prepare）：PREPARED 为已投入的预备法力，实际打出费 = base - PREPARED。"""
    raw = card.tags.get("PREPARED")
    if raw is None:
        return None
    try:
        prepared = int(raw)
    except (TypeError, ValueError):
        return None
    if prepared <= 0:
        return None
    return max(0, base_cost - prepared)


def spell_effective_cost(card: "Entity", gs: "GameState", player_id: int) -> int:
    defn = resolve_board_spell_def(card, gs, player_id)
    if not defn:
        return 999
    base_cost = _board_spell_base_cost(defn, gs, player_id)
    # 手牌减费以 tags[COST] 为准（预备后日志会写 COST=0/1/3 等；偶发未同步时用 PREPARED 回退）
    tag_cost: Optional[int] = None
    raw_tag = card.tags.get("COST")
    if raw_tag is not None:
        try:
            tc = int(raw_tag)
            if tc >= 0:
                tag_cost = tc
        except (TypeError, ValueError):
            pass
    prep_cost = _prepared_hand_cost(card, base_cost)
    if prep_cost is not None:
        if tag_cost is None:
            return prep_cost
        if tag_cost >= base_cost and prep_cost < base_cost:
            return prep_cost
        return tag_cost
    if tag_cost is not None:
        return tag_cost
    cid = card.card_id or ""
    if cid in VENDETTA_IDS and hand_effect_active(card):
        return 0
    if card.cost is not None and card.cost > 0:
        return int(card.cost)
    return base_cost


# 只在满足条件时才列入斩杀搜索的法术（如纯护甲法术：只有奥丁生效时才影响斩杀）
SPELL_PLAYABLE_IF: Dict[str, Callable[["GameState", int], bool]] = {}


def hand_board_spells(
    gs: "GameState", player_id: int, available_mana: int
) -> List[Tuple["Entity", BoardSpellDef, int]]:
    from .arcane_flow import (
        ArcaneFlowVirtualCombined,
        arcane_flow_hand_playable,
        find_shattered_arcane_flow_pair,
    )

    result: List[Tuple[Entity, BoardSpellDef, int]] = []
    pair = find_shattered_arcane_flow_pair(gs, player_id)
    paired_eids: Set[int] = set()
    if pair is not None:
        paired_eids = {pair[0].entity_id, pair[1].entity_id}

    for card in gs.get_hand(player_id):
        eid = getattr(card, "entity_id", None)
        if eid is not None and eid in paired_eids:
            continue
        if not arcane_flow_hand_playable(card):
            continue
        # 已裂变半张须带 SHATTERED=1；SETASIDE 预览 token 不能当手牌打出
        if (card.card_id or "") in (
            "CATA_306t1", "CATA_306t2", "CATA_479t", "CATA_479t2",
        ):
            if int((card.tags or {}).get("SHATTERED", 0) or 0) != 1:
                continue
        defn = resolve_board_spell_def(card, gs, player_id)
        if not defn:
            continue
        pred = next((SPELL_PLAYABLE_IF[c] for c in defn.card_ids if c in SPELL_PLAYABLE_IF), None)
        if pred is not None and not pred(gs, player_id):
            continue
        cost = spell_effective_cost(card, gs, player_id)
        if cost <= available_mana:
            if any(c in SPELL_REQUIRES_ENEMY_MINION for c in defn.card_ids):
                if not enemy_board_has_targetable_minion(gs, player_id):
                    continue
            if any(c in SPELL_REQUIRES_FRIENDLY_MINION for c in defn.card_ids):
                if not friendly_board_has_spell_target_minion(gs, player_id):
                    continue
            if any(c in SPELL_REQUIRES_SILVER_HAND_RECRUIT for c in defn.card_ids):
                if not friendly_board_has_silver_hand_recruit(gs, player_id):
                    continue
            result.append((card, defn, cost))

    if pair is not None:
        defn = get_board_spell_def("CATA_489")
        if defn and defn.base_cost <= available_mana:
            virtual = ArcaneFlowVirtualCombined(pair[0], pair[1])
            result.append((virtual, defn, defn.base_cost))

    return result


def _living_minion_key(m: dict) -> Optional[tuple]:
    if m.get("health", 0) <= 0:
        return None
    return (
        m.get("entity_id"),
        m.get("health", 0),
        m.get("atk", 0),
        m.get("shield", False),
        m.get("taunt", False),
        m.get("poisonous", False),
        m.get("spell_immune", False),
        m.get("zone_pos", 0),
    )


def _living_fighter_key(f: dict) -> Optional[tuple]:
    if f.get("health", 0) <= 0:
        return None
    return (
        f.get("kind"),
        f.get("entity_id"),
        f.get("atk", 0),
        f.get("health", 0),
        f.get("shield", False),
        f.get("attacks_left", 0),
        f.get("durability", 0),
        f.get("can_face", True),
        f.get("poisonous", False),
    )


def spell_sequence_transposition_key(
    enemy: List[dict],
    fighters: List[dict],
    spell_acc: SpellApplyResult,
    *,
    hero_hp: Optional[int],
    mana_left: Optional[int],
) -> tuple:
    """法术阶段终态指纹：场面 + 累计直伤/战吼打脸/吸血/自伤 + 剩余法力。

    必须计入 battlecry_face_damage：否则「爪后 0 费战吼打脸」会与
    「爪后买不起的红牌空过」等同终态被置换剪枝丢掉（2026-08-05 火羽凤凰漏斩）。
    """
    em = tuple(sorted(
        (k for m in enemy if (k := _living_minion_key(m)) is not None),
        key=lambda x: (x[0] or 0, x[7]),
    ))
    ff = tuple(sorted(
        (k for f in fighters if (k := _living_fighter_key(f)) is not None),
        key=lambda x: (x[0], x[1] or 0),
    ))
    return (
        em,
        ff,
        spell_acc.direct_face_damage,
        spell_acc.battlecry_face_damage,
        spell_acc.opponent_lifesteal_heal,
        spell_acc.self_hero_heal,
        spell_acc.self_hero_damage,
        hero_hp,
        mana_left,
    )


def enumerate_spell_sequences(
    spells: List[Tuple["Entity", BoardSpellDef, int]],
    *,
    max_combo_len: Optional[int] = MAX_SPELL_COMBO_LEN,
    mana_budget: Optional[int] = None,
    max_sequences: Optional[int] = MAX_SPELL_SEQUENCES,
    enemy_minions: Optional[List[dict]] = None,
    fighters: Optional[List[dict]] = None,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    next_turn_preview: bool = False,
    outcome_cache: Optional[Dict[tuple, dict]] = None,
) -> List[List[SpellPlayStep]]:
    """
    枚举手牌解场法术的可行打出顺序（含子集：可只打其中几张，如两张月亮井）。
    每张手牌实体最多使用一次；保留 Entity 以读取 POWERED_UP 亮边。
    max_combo_len：单条 combo 最多几张（默认 MAX_SPELL_COMBO_LEN=6；None=不限制）。
    mana_budget 剪枝总费用；max_sequences 为 None 时不提前截断。
    提供 enemy_minions/fighters 时：按分层 + 场面终态置换剪枝（同终态只留一条序列）。
    outcome_cache：可选，分层剪枝时写入终态快照。
    """
    if not spells:
        return [[]]

    n = len(spells)
    sequences: List[List[SpellPlayStep]] = [[]]
    seen: set = set()
    limit = None if max_sequences is None else max(1, max_sequences)
    use_board_prune = enemy_minions is not None and fighters is not None

    def add_seq(seq: List[SpellPlayStep]) -> bool:
        key = tuple((d, c, card.entity_id if card else None) for d, c, card in seq)
        if key in seen:
            return limit is None or len(sequences) < limit
        seen.add(key)
        sequences.append(seq)
        return limit is None or len(sequences) < limit

    for mask in range(1, 1 << n):
        if max_combo_len is not None and bin(mask).count("1") > max_combo_len:
            continue
        items = [
            (spells[i][1], spells[i][2], spells[i][0])
            for i in range(n) if mask & (1 << i)
        ]
        if not items:
            continue
        if mana_budget is not None and sum(c for _, c, _ in items) > mana_budget:
            continue

        if use_board_prune:
            order_list = enumerate_pruned_tiered_spell_orders(
                items, deepcopy(enemy_minions), deepcopy(fighters),
                spell_mult=spell_mult, enemy_shield=enemy_shield,
                gs=gs, player_id=player_id,
                next_turn_preview=next_turn_preview,
                outcome_cache=outcome_cache,
                mana_budget=mana_budget,
            )
        else:
            order_list = enumerate_tiered_spell_orders(items)

        for order in order_list:
            if mana_budget is not None and sum(c for _, c, _ in order) > mana_budget:
                continue
            if not add_seq(order):
                break

    return sequences


def apply_spell_sequence(
    taunts: List[dict],
    fighters: List[dict],
    sequence: List[SpellPlayStep],
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    rng: Optional[random.Random] = None,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    hero_hp: Optional[int] = None,
    opponent_hero_hp: Optional[int] = None,
    mana_budget: Optional[int] = None,
    next_turn_preview: bool = False,
    assume_friendly_minion_died: bool = False,
) -> SpellApplyResult:
    """
    按顺序施放法术序列；支持夜影花茶回手连喝、初始之火链式衍生。
    hero_hp：我方有效生命（血+甲）；吸血先回血再扣自伤，自伤后须 >0 才能继续。
    opponent_hero_hp：模拟中对手英雄已压低后的有效生命（先攻后法等）。
    mana_budget：本回合可用法力；None 时不限制。
    """
    total, _, _ = _apply_spell_sequence_impl(
        taunts, fighters, sequence,
        spell_mult=spell_mult, enemy_shield=enemy_shield, rng=rng,
        gs=gs, player_id=player_id, hero_hp=hero_hp,
        opponent_hero_hp=opponent_hero_hp,
        mana_budget=mana_budget,
        next_turn_preview=next_turn_preview,
        assume_friendly_minion_died=assume_friendly_minion_died,
    )
    return total


def apply_spell_sequence_with_meta(
    taunts: List[dict],
    fighters: List[dict],
    sequence: List[SpellPlayStep],
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    rng: Optional[random.Random] = None,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    hero_hp: Optional[int] = None,
    opponent_hero_hp: Optional[int] = None,
    mana_budget: Optional[int] = None,
    next_turn_preview: bool = False,
    inline_hero_power_used: bool = False,
    assume_friendly_minion_died: bool = False,
    single_play: bool = False,
) -> Tuple[SpellApplyResult, Optional[int], Optional[int]]:
    """apply_spell_sequence 并返回 (结果, 我方剩余有效生命, 剩余法力)。"""
    return _apply_spell_sequence_impl(
        taunts, fighters, sequence,
        spell_mult=spell_mult, enemy_shield=enemy_shield, rng=rng,
        gs=gs, player_id=player_id, hero_hp=hero_hp,
        opponent_hero_hp=opponent_hero_hp,
        mana_budget=mana_budget,
        next_turn_preview=next_turn_preview,
        inline_hero_power_used=inline_hero_power_used,
        assume_friendly_minion_died=assume_friendly_minion_died,
        single_play=single_play,
    )


def _apply_spell_sequence_impl(
    taunts: List[dict],
    fighters: List[dict],
    sequence: List[SpellPlayStep],
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    rng: Optional[random.Random] = None,
    gs: Optional["GameState"] = None,
    player_id: Optional[int] = None,
    hero_hp: Optional[int] = None,
    opponent_hero_hp: Optional[int] = None,
    mana_budget: Optional[int] = None,
    next_turn_preview: bool = False,
    inline_hero_power_used: bool = False,
    assume_friendly_minion_died: bool = False,
    single_play: bool = False,
) -> Tuple[SpellApplyResult, Optional[int], Optional[int]]:
    total = SpellApplyResult()
    roll = rng if rng is not None else random.Random(0)
    hp = hero_hp
    mana_left = mana_budget
    pending: List[SpellPlayStep] = []
    idx = 0
    seq = list(sequence)
    (
        hostile_spellburst_pending,
        manasaber_spellburst_pending,
        devourer_spellburst_pending,
    ) = _board_spellburst_pending_counts(gs, player_id)
    constellar_spellburst_eids = _board_constellar_spellburst_ids(gs, player_id)
    lashing_echo_pending = lashing_essence_count(gs, player_id)
    from .battlecry_board import tyrande_double_spells_remaining
    from .arcane_flow import (
        trigger_arcane_flow_recombine_on_play,
        trigger_arcane_flow_shatter_on_play,
    )
    tyrande_double_remaining = tyrande_double_spells_remaining(gs, player_id)
    shattered_arcane_flow_entities: set = set()
    spent_hand_ids: set = set()
    fire_spell_played_this_turn = False
    dragon_played = False
    from .damaged_spell_power import sim_spell_power, try_inline_mage_fireblast_setup
    spell_power = sim_spell_power(gs, player_id, fighters)
    hp_used_inline = inline_hero_power_used
    combo_active = (
        False if next_turn_preview
        else player_combo_active(gs, player_id)
    )
    hero_damaged_this_turn = False
    friendly_minion_died = bool(assume_friendly_minion_died) or friendly_minion_died_this_turn(
        gs, player_id,
    )
    if gs is not None and player_id is not None:
        for hc in gs.get_hand(player_id):
            if (hc.card_id or "") in ("VAC_414", "CORE_VAC_414") and hc.tags.get("POWERED_UP") == 1:
                hero_damaged_this_turn = True
                break

    # single_play：只结算序列里的这一张（对账用），不连喝饮品、不接着打衍生手牌
    while idx < len(seq) or (pending and not single_play):
        if pending and not single_play:
            defn, cost, card = pending.pop(0)
        else:
            defn, cost, card = seq[idx]
            idx += 1

        played_eid = getattr(card, "entity_id", None) if card else None
        if played_eid is not None and played_eid in shattered_arcane_flow_entities:
            continue

        if mana_left is not None and cost > mana_left:
            continue

        is_last_in_sequence = not pending and idx == len(seq)
        finale_active = (
            mana_left is not None
            and cost == mana_left
            and is_last_in_sequence
        )
        finale_filler_gap = 0
        if (
            not finale_active
            and is_last_in_sequence
            and mana_left is not None
            and cost < mana_left
            and card_has_finale(card)
            and _step_card_id(defn, card) in FINALE_GAP_FILL_IDS
        ):
            plan = finale_gap_plan(
                gs, player_id, mana_left - cost, seq, fighters, spent_hand_ids, card,
                hero_power_free=not hp_used_inline, next_turn=next_turn_preview,
            )
            if plan is not None:
                # 先用无战吼小随从 / 英雄技能把多余法力垫掉，再打压轴牌（实战 2026-12-27 宝石投掷者）
                finale_active = True
                finale_filler_gap = mana_left - cost
                if any(kind == "hero_power" for kind, _e in plan):
                    hp_used_inline = True

        tyrande_eligible = (
            tyrande_double_remaining > 0
            and _is_tyrande_double_eligible_spell(defn, card)
        )
        spell_cast_copies = 2 if tyrande_eligible else 1
        if tyrande_eligible:
            tyrande_double_remaining -= 1

        mana_paid = False
        friendly_before = _snapshot_health(_friendly_minions(fighters))
        for _tyrande_copy in range(spell_cast_copies):
            current_card = card
            while True:
                spell_power = sim_spell_power(gs, player_id, fighters)
                if hostile_spellburst_pending > 0 and not _is_battlecry_step(defn, card):
                    for _ in range(hostile_spellburst_pending):
                        sb = _apply_hostile_invader_spellburst(
                            taunts, fighters, spell_mult=spell_mult,
                        )
                        _merge_spell_result(total, sb)
                    hostile_spellburst_pending = 0

                if (
                    manasaber_spellburst_pending > 0
                    and not _is_battlecry_step(defn, card)
                    and not _is_rush_minion_step(defn, card)
                ):
                    for _ in range(manasaber_spellburst_pending):
                        sb = _apply_manasaber_spellburst(fighters)
                        _merge_spell_result(total, sb)
                    manasaber_spellburst_pending = 0

                if devourer_spellburst_pending > 0 and get_board_spell_def(
                    _step_card_id(defn, card)
                ):
                    for _ in range(devourer_spellburst_pending):
                        sb = _apply_devourer_spellburst(fighters, mult=spell_mult)
                        _merge_spell_result(total, sb)
                    devourer_spellburst_pending = 0

                if constellar_spellburst_eids and get_board_spell_def(_step_card_id(defn, card)):
                    _apply_constellar_spellburst(fighters, constellar_spellburst_eids)
                    constellar_spellburst_eids = []

                step_cid = _step_card_id(defn, current_card)
                if lashing_echo_pending > 0 and card_id_is_shadow_spell(step_cid):
                    lash = get_board_spell_def("BE_223")
                    if lash is not None:
                        for _ in range(lashing_echo_pending):
                            try:
                                echo = lash.apply(
                                    taunts, fighters, mult=spell_mult, enemy_shield=enemy_shield,
                                    rng=roll, gs=gs, player_id=player_id, spell_power=spell_power,
                                )
                            except Exception:
                                echo = SpellApplyResult()
                            _merge_spell_result(total, echo)
                    lashing_echo_pending = 0
                if step_cid in LASHING_WORD_IDS:
                    lashing_echo_pending += 1

                step_token = _CURRENT_STEP_CARD.set(current_card)
                rest_token = _REMAINING_STEPS.set((
                    list(pending) + list(seq[idx:]) if not single_play else [],
                    None if mana_left is None else mana_left - cost,
                ))
                try:
                    res = defn.apply(
                        taunts, fighters, mult=spell_mult, enemy_shield=enemy_shield, rng=roll,
                        gs=gs, player_id=player_id, card=current_card,
                        opponent_hero_hp=opponent_hero_hp,
                        fire_spell_played_this_turn=fire_spell_played_this_turn,
                        dragon_played=dragon_played,
                        spell_power=spell_power,
                        combo_active=combo_active,
                        next_turn_preview=next_turn_preview,
                        finale_active=finale_active,
                        hero_damaged_this_turn=hero_damaged_this_turn,
                        friendly_minion_died_this_turn=friendly_minion_died,
                        spent_hand_ids=spent_hand_ids,
                    )
                finally:
                    _REMAINING_STEPS.reset(rest_token)
                    _CURRENT_STEP_CARD.reset(step_token)
                res = _coerce_spell_apply_result(res)
                _merge_step_result(total, res, defn, current_card)
                if current_card is not None and _is_rush_minion_step(defn, current_card):
                    from .rush_p0 import summon_living_nightmare_copy

                    summon_living_nightmare_copy(fighters, current_card, gs)
                # 仙人掌割水工：施放它抽到的那张法术 → 本随从 +1/+2 并嘲讽
                apply_drawn_spell_cast_bonus(fighters, current_card, gs)
                # 奥丁：这一步获得的护甲（法术 / 战吼 / 技能 / 地标 / 场上施法触发）转成英雄攻击
                from .odyn_p0 import odyn_after_step

                odyn_after_step(
                    fighters, current_card, step_cid, gs=gs, player_id=player_id,
                    next_turn_preview=next_turn_preview,
                )
                if res.broke_enemy_hero_shield:
                    enemy_shield = False
                if played_eid is not None:
                    spent_hand_ids.add(played_eid)
                if not friendly_minion_died and _minion_died_in_wave(
                    _friendly_minions(fighters), friendly_before,
                ):
                    friendly_minion_died = True

                if _step_counts_as_fire_spell_played(defn, card):
                    fire_spell_played_this_turn = True
                if entity_is_dragon(card):
                    dragon_played = True
                combo_active = True

                consumed = getattr(card, "arcane_flow_consumed_entity_ids", None)
                if consumed:
                    for eid in consumed:
                        shattered_arcane_flow_entities.add(eid)
                for eid in res.consume_hand_entity_ids:
                    shattered_arcane_flow_entities.add(eid)

                if mana_left is not None and not mana_paid:
                    mana_left -= cost + finale_filler_gap
                    if step_cid in CONSUME_ALL_MANA_IDS:
                        mana_left = 0
                if mana_left is not None and res.mana_crystal_gain > 0:
                    mana_left += res.mana_crystal_gain
                if not mana_paid:
                    mana_paid = True
                    trigger_corrupt_on_sequence_play(
                        cost, seq, idx, pending, skip_entity_id=played_eid,
                    )

                trigger_arcane_flow_shatter_on_play(
                    current_card, gs, player_id, pending, shattered_arcane_flow_entities,
                )
                trigger_arcane_flow_recombine_on_play(
                    current_card, gs, player_id, pending, shattered_arcane_flow_entities,
                )

                if _is_hostile_invader_step(defn, current_card):
                    hostile_spellburst_pending += 1

                if _is_manasaber_rush_step(defn, current_card):
                    manasaber_spellburst_pending += 1

                if _is_devourer_step(defn, current_card):
                    devourer_spellburst_pending += 1

                if _is_tyrande_step(defn, current_card):
                    tyrande_double_remaining = 3

                played_cid = _step_card_id(defn, current_card)
                from .damaged_spell_power import is_damaged_spellpower_step
                if not hp_used_inline and is_damaged_spellpower_step(defn, current_card):
                    new_mana = try_inline_mage_fireblast_setup(
                        fighters, gs, player_id, mana_left, already_used=False,
                    )
                    if new_mana is not None and mana_left is not None and new_mana < mana_left:
                        mana_left = new_mana
                        hp_used_inline = True

                if res.self_hero_damage > 0:
                    hero_damaged_this_turn = True
                if hp is not None:
                    if res.self_hero_heal > 0:
                        hp += res.self_hero_heal
                    if res.self_hero_damage > 0:
                        hp -= res.self_hero_damage
                        if hp <= 0:
                            return total, hp, mana_left

                if res.add_hand_spell_id:
                    next_defn = resolve_playable_defn(res.add_hand_spell_id)
                    if next_defn:
                        next_cost = next_defn.base_cost
                        pending.append((
                            next_defn,
                            next_cost,
                            _SyntheticSpellCard(
                                res.add_hand_spell_id,
                                next_cost,
                                stored_damage=res.add_hand_spell_damage,
                            ),
                        ))
                for sid, scost, sdmg in res.add_hand_pending:
                    next_defn = resolve_playable_defn(sid)
                    if next_defn:
                        pending.append((
                            next_defn,
                            scost if scost >= 0 else next_defn.base_cost,
                            _SyntheticSpellCard(
                                sid,
                                scost if scost >= 0 else next_defn.base_cost,
                                stored_damage=sdmg,
                            ),
                        ))

                if res.drinks_after > 0 and not single_play and (hp is None or hp > 0):
                    if hp is not None and res.self_hero_damage > 0 and hp <= res.self_hero_damage:
                        break
                    cid = _spell_card_id(current_card) or (defn.card_ids[0] if defn.card_ids else "")
                    next_cid = DRINK_NEXT.get(cid)
                    if next_cid:
                        next_cost = drink_play_cost(next_cid, cost)
                        if mana_left is not None:
                            if next_cost > mana_left:
                                break
                            mana_left -= next_cost
                        current_card = _SyntheticSpellCard(next_cid, next_cost)
                        cost = next_cost
                        continue
                break

    return total, hp, mana_left


def monte_carlo_spell_face(
    taunts: List[dict],
    fighters: List[dict],
    sequence: List[SpellPlayStep],
    *,
    spell_mult: int = 1,
    enemy_shield: bool = False,
    trials: int = MC_TRIALS,
) -> Tuple[int, float]:
    """
    对仅法术序列做蒙特卡洛（不含场面攻击）。
    返回 (样本最高直伤, 样本均值)。
    """
    if not sequence:
        return 0, 0.0
    if not sequence_uses_random(sequence):
        res = apply_spell_sequence(
            deepcopy(taunts), deepcopy(fighters), sequence,
            spell_mult=spell_mult, enemy_shield=enemy_shield,
        )
        v = res.direct_face_damage
        return v, float(v)

    peak = 0
    total = 0
    for i in range(trials):
        ts = deepcopy(taunts)
        fs = deepcopy(fighters)
        res = apply_spell_sequence(
            ts, fs, sequence, spell_mult=spell_mult, enemy_shield=enemy_shield,
            rng=random.Random(i + 1),
        )
        peak = max(peak, res.direct_face_damage)
        total += res.direct_face_damage
    return peak, total / trials

# 「抽一张法术牌，如果你在本回合中施放抽到的牌，则本随从获得 +A/+H」：
# 日志里是挂在玩家身上的单回合附魔，TAG_SCRIPT_DATA_NUM_1 = 抽到的牌，CREATOR = 随从本体
DRAWN_SPELL_CAST_BONUS = {
    "WW_327e": (1, 2, True),   # 仙人掌割水工：+1/+2 和嘲讽
}


def apply_drawn_spell_cast_bonus(fighters, card, gs) -> None:
    if card is None or gs is None or (getattr(card, "cardtype", "") or "") != "SPELL":
        return
    ents = getattr(gs, "entities", None) or {}
    for e in list(ents.values()):
        bonus = DRAWN_SPELL_CAST_BONUS.get(e.card_id or "")
        if bonus is None or (e.zone or e.tags.get("ZONE")) != "PLAY":
            continue
        if int(e.tags.get("TAG_SCRIPT_DATA_NUM_1", 0) or 0) != card.entity_id:
            continue
        creator = int(e.tags.get("CREATOR", 0) or 0)
        for f in fighters:
            if f.get("kind") == "minion" and f.get("entity_id") == creator \
                    and int(f.get("health", 0) or 0) > 0:
                ba, bh, taunt = bonus
                f["atk"] = int(f.get("atk", 0) or 0) + ba
                f["health"] = int(f.get("health", 0) or 0) + bh
                if taunt:
                    f["taunt"] = True
                break
