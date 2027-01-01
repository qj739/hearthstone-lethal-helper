# battlecry_board.py — 手牌战吼随从接入斩杀/场攻模拟（复用 BoardSpellDef）

from __future__ import annotations

from typing import Dict, List, Optional, Tuple, TYPE_CHECKING

from .board_damage import entity_cardtype, hand_minion_cost
from .spell_board import BoardSpellDef, hand_board_spells

if TYPE_CHECKING:
    from .power_parser import Entity, GameState

BOARD_BATTLECRY: Dict[str, BoardSpellDef] = {}

from .interleave_board import (
    ATTACK_INTERLEAVE_BATTLECRY_IDS,
    ATTACK_INTERLEAVE_SPELL_IDS,
    BUNKER_SERGEANT_IDS,
    FACELESS_CORRUPTOR_IDS,
    HOSTILE_INVADER_IDS,
    PRE_PLAY_ATTACK_INTERLEAVE_IDS,
    sequence_is_faceless_only,
    sequence_needs_attack_interleave,
    sequence_needs_faceless_interleave,
    step_card_id as _play_step_card_id,
)

TYRANDE_IDS = frozenset({"EDR_464"})
# 战吼后附着英雄：EDR_464e2「Pull of the Moon」
TYRANDE_AURA_ENCHANT_IDS = frozenset({"EDR_464e2"})


def player_controls_aura(
    game_state: Optional["GameState"],
    player_id: Optional[int],
    fighters: Optional[List[dict]] = None,
) -> bool:
    """
    是否控制着光环（卡牌关键字 AURA）。
    时间流具象等：「如果你控制着光环」条件。
    """
    if fighters:
        for unit in fighters:
            if unit.get("kind") != "minion" or int(unit.get("health", 0) or 0) <= 0:
                continue
            if unit.get("aura"):
                return True
    if game_state is None or player_id is None:
        return False
    from .board_damage import entity_zone

    for entity in list(game_state.entities.values()):
        if getattr(entity, "controller", None) != player_id:
            continue
        if entity_zone(entity) != "PLAY":
            continue
        if int(entity.tags.get("AURA", 0) or 0) == 1:
            return True
    return False


def timeways_aura_condition_met(
    card: Optional["Entity"],
    game_state: Optional["GameState"],
    player_id: Optional[int],
    fighters: Optional[List[dict]] = None,
) -> bool:
    """时间流具象战吼条件：手牌亮边 POWERED_UP，或场面/模拟线已有光环。"""
    if card is not None and int(card.tags.get("POWERED_UP", 0) or 0) == 1:
        return True
    return player_controls_aura(game_state, player_id, fighters)


def _tyrande_aura_attach_targets(
    game_state: "GameState",
    player_id: int,
) -> set:
    """泰兰德光环 ATTACHED 可能指向英雄实体或 Player 实体（日志常见 ATTACHED=Player EntityID）。"""
    targets: set = set()
    hero = game_state.get_hero(player_id)
    if hero is not None:
        targets.add(hero.entity_id)
    for eid, pid in game_state.player_ids.items():
        if pid == player_id:
            targets.add(eid)
    return targets


def tyrande_double_spells_remaining(
    game_state: Optional["GameState"],
    player_id: Optional[int],
) -> int:
    """英雄附着泰兰德光环 EDR_464e2 时，返回剩余可双倍施放的法术次数。"""
    if game_state is None or player_id is None:
        return 0
    attach_targets = _tyrande_aura_attach_targets(game_state, player_id)
    if not attach_targets:
        return 0
    for entity in list(game_state.entities.values()):
        if entity_cardtype(entity) != "ENCHANTMENT":
            continue
        cid = entity.card_id or ""
        if cid not in TYRANDE_AURA_ENCHANT_IDS:
            continue
        attached = int(entity.tags.get("ATTACHED", 0) or 0)
        if attached not in attach_targets:
            continue
        remaining = int(entity.tags.get("TAG_SCRIPT_DATA_NUM_1", 0) or 0)
        return remaining if remaining > 0 else 3
    return 0


def _register_bc(defn: BoardSpellDef) -> None:
    for cid in defn.card_ids:
        BOARD_BATTLECRY[cid] = defn


def get_battlecry_def(card_id: str) -> Optional[BoardSpellDef]:
    if card_id in BOARD_BATTLECRY:
        return BOARD_BATTLECRY[card_id]
    if card_id.startswith("CORE_"):
        return BOARD_BATTLECRY.get(card_id[5:])
    return BOARD_BATTLECRY.get("CORE_" + card_id)


def is_assembled_minion(card) -> bool:
    """组装（可制作）随从：战吼是组装出来的技能（CRAFTABLE_OUTPUT_POWER），不是卡面文字。

    例：组装出的「库区守卫」实际战吼是给手牌随从加属性，并不会使相邻随从 +2/+2。
    组装技能无法从卡牌数据得知，斩杀侧不按卡面模拟，避免误报。
    """
    # 只认 ASSEMBLED_MINION：CRAFTABLE_OUTPUT_POWER 也出现在正常牌上（滑行者巨怪「选择克苏恩技能」
    # 就带它），不能据此判断为组装随从
    tags = getattr(card, "tags", None) or {}
    return int(tags.get("ASSEMBLED_MINION", 0) or 0) == 1


# 只在满足条件时才列入斩杀搜索的战吼随从（如只加护甲的战吼：奥丁生效时才影响斩杀）
BATTLECRY_PLAYABLE_IF: Dict[str, object] = {}


def hand_battlecry_minions(
    gs: "GameState", player_id: int, available_mana: int,
) -> List[Tuple["Entity", BoardSpellDef, int]]:
    result: List[Tuple[Entity, BoardSpellDef, int]] = []
    for card in gs.get_hand(player_id):
        if not card.is_minion:
            continue
        if is_assembled_minion(card):
            continue
        defn = get_battlecry_def(card.card_id or "")
        if not defn:
            continue
        pred = BATTLECRY_PLAYABLE_IF.get(card.card_id or "")
        if pred is not None and not pred(gs, player_id):
            continue
        cost = hand_minion_cost(card, gs, player_id)
        if cost <= available_mana:
            result.append((card, defn, cost))
    return result


def hand_all_board_plays(
    gs: "GameState", player_id: int, available_mana: int,
) -> List[Tuple["Entity", BoardSpellDef, int]]:
    """手牌法术 + 武器 + 战吼随从 + 突袭随从 + 连击随从 + 场上/手牌地标（统一枚举顺序）。"""
    from .combo_board import hand_combo_minions
    from .damaged_spell_power import hand_damaged_spellpower_minions
    from .end_turn_hand_board import hand_end_turn_minions
    from .location_board import board_location_plays, hand_location_plays
    from .rush_board import hand_rush_minions
    from .weapon_board import hand_weapons

    return (
        hand_board_spells(gs, player_id, available_mana)
        + hand_weapons(gs, player_id, available_mana)
        + hand_battlecry_minions(gs, player_id, available_mana)
        + hand_rush_minions(gs, player_id, available_mana)
        + hand_combo_minions(gs, player_id, available_mana)
        + hand_damaged_spellpower_minions(gs, player_id, available_mana)
        + hand_end_turn_minions(gs, player_id, available_mana)
        + board_location_plays(gs, player_id, available_mana)
        + hand_location_plays(gs, player_id, available_mana)
        + _board_cthun_plays(gs, player_id, available_mana)
    )


def _board_cthun_plays(gs, player_id, available_mana):
    """场上的克苏恩，帝国之眼：每回合可激活一项未用过的技能（见 black_empire_p0）。"""
    from .black_empire_p0 import (
        board_cthun_activation_plays,
        board_yshaarj_activation_plays,
    )

    return (
        board_cthun_activation_plays(gs, player_id, available_mana)
        + board_yshaarj_activation_plays(gs, player_id, available_mana)
    )


# 注册全部 P0 战吼
from . import battlecry_p0  # noqa: E402, F401
# 艾泽拉斯头号通缉（CAP_）：此时 spell_board / battlecry 均已就绪
from . import most_wanted_p0  # noqa: E402, F401
# 黑帝国王朝（BE_）
from . import black_empire_p0  # noqa: E402, F401
