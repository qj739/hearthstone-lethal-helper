# deathrattle.py - 随从死亡时亡语（用于交换/法术解场模拟）

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional


class DrKind(str, Enum):
    """亡语效果类型（从防守方随从视角描述，模拟时映射到 attackers/fighters）。"""
    AOE_ALL_MINIONS = "aoe_all_minions"
    AOE_OTHER_MINIONS = "aoe_other_minions"
    AOE_ATTACKER_MINIONS = "aoe_attacker_minions"
    AOE_ATTACKER_MINIONS_ATK = "aoe_attacker_minions_atk"
    LOWEST_ATTACKER = "lowest_attacker"
    RANDOM_SPLIT_ATTACKERS = "random_split_attackers"
    ALL_ATTACKERS = "all_attackers"
    RANDOM_ATTACKER = "random_attacker"
    RANDOM_ATTACKER_SCRIPT = "random_attacker_script"
    SUMMON_ENEMY = "summon_enemy"
    SUMMON_ATTACK_ATTACKERS = "summon_attack_attackers"
    ENEMY_ARMOR = "enemy_armor"
    ENEMY_HERO_HEAL = "enemy_hero_heal"
    # 所有其他随从（双方）陷入沉睡：本回合不能攻击（日志：CANT_ATTACK=1）。英雄 / 武器不受影响
    SLEEP_OTHER_MINIONS = "sleep_other_minions"
    # 随机消灭一个敌方（从死者视角）随从：黑曜石雕像
    DESTROY_RANDOM_ATTACKER = "destroy_random_attacker"
    # 死者一方其他随从 +amount 攻（萨恩诺斯巨兽拼装部分：使你的随从获得 +3 攻击力）
    BUFF_OWN_SIDE_ATK = "buff_own_side_atk"
    # 死者一方其他同名随从 +amount/+amount（瓦格里勇士：使你的其他瓦格里勇士获得 +1/+1）
    BUFF_SAME_CARD_SIDE = "buff_same_card_side"


@dataclass(frozen=True)
class DeathrattleDef:
    kind: DrKind
    amount: int = 0
    default_script: int = 0
    summon_atk: int = 0
    summon_health: int = 0
    summon_taunt: bool = False
    summon_charge: bool = False
    summon_card_id: str = ""
    summon_count: int = 1


@dataclass
class DeathrattleResult:
    face_damage: int = 0
    opponent_lifesteal_heal: int = 0
    armor_gain: int = 0
    uses_random: bool = False


DEATHRATTLE_BY_CARD: Dict[str, DeathrattleDef] = {
    # 已有
    "UNG_022": DeathrattleDef(DrKind.AOE_ALL_MINIONS, amount=1),
    # 困倦的岛民：嘲讽；亡语：所有其他随从陷入沉睡（实战 2026-12-24：打掉它后我方场攻全部失效，曾误报斩杀）
    "VAC_406": DeathrattleDef(DrKind.SLEEP_OTHER_MINIONS),
    "CORE_UNG_022": DeathrattleDef(DrKind.AOE_ALL_MINIONS, amount=1),
    # 1. 亡语直伤
    "TOY_642": DeathrattleDef(DrKind.LOWEST_ATTACKER, amount=3),
    "TLC_249": DeathrattleDef(DrKind.RANDOM_SPLIT_ATTACKERS, amount=2),
    "EDR_421": DeathrattleDef(DrKind.ALL_ATTACKERS, amount=1, default_script=1),
    "CATA_586": DeathrattleDef(DrKind.RANDOM_ATTACKER, amount=2),
    # 2. 亡语 AOE
    "GDB_226": DeathrattleDef(DrKind.AOE_OTHER_MINIONS, amount=2),
    "EDR_459": DeathrattleDef(DrKind.AOE_ATTACKER_MINIONS, amount=3),
    "AV_325": DeathrattleDef(DrKind.AOE_ATTACKER_MINIONS_ATK),
    "CORE_WC_701": DeathrattleDef(DrKind.AOE_ATTACKER_MINIONS, amount=1),
    # 3. 兆示亡语 token
    "CATA_580t": DeathrattleDef(DrKind.RANDOM_ATTACKER_SCRIPT, default_script=2),
    "CATA_150t": DeathrattleDef(DrKind.RANDOM_ATTACKER_SCRIPT, default_script=2),
    "CATA_150t1": DeathrattleDef(DrKind.RANDOM_ATTACKER_SCRIPT, default_script=2),
    # 4. 亡语召唤嘲讽
    "ETC_526": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=9, summon_health=9,
        summon_taunt=True, summon_charge=True, summon_card_id="ETC_526t",
    ),
    "FP1_012": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=1, summon_health=2,
        summon_taunt=True, summon_card_id="FP1_012t",
    ),
    "RLK_554": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=4, summon_health=4,
        summon_taunt=True, summon_card_id="RLK_554t",
    ),
    # 亡语召唤嘲讽（扩展）
    "AV_337": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=2, summon_health=4,
        summon_taunt=True, summon_count=2, summon_card_id="AV_337t",
    ),
    "CORE_AV_337": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=2, summon_health=4,
        summon_taunt=True, summon_count=2, summon_card_id="AV_337t",
    ),
    "TOY_914": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=4, summon_health=6,
        summon_taunt=True, summon_count=2, summon_card_id="TOY_914t",
    ),
    "BT_761": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=5, summon_health=9,
        summon_taunt=True, summon_card_id="BT_761t",
    ),
    # 邦桑迪（墓地尊主塔兰吉召出）：亡语随机召唤一个 4 费随从。按 4/5 无嘲讽的身体模拟：
    # 它会吃掉随机伤害（宝石投掷者压轴等）。2026-12-29 实战：地狱烈焰+艾泽里特蛇+宝石投掷者
    # 旧版没算这个召唤，随机 8 点按场上只剩 4 血随从算成 100% 斩杀，实际约 78%
    "TIME_619t": DeathrattleDef(
        DrKind.SUMMON_ENEMY, summon_atk=4, summon_health=5, summon_card_id="TIME_619t_summon",
    ),
    # 亡语护甲
    "SW_068": DeathrattleDef(DrKind.ENEMY_ARMOR, amount=8),
    "CORE_SW_068": DeathrattleDef(DrKind.ENEMY_ARMOR, amount=8),
    # 冰雕（冷酷严冬一次清 4 个：对手 +16 护甲，2026-12 实战）
    "VAC_305t": DeathrattleDef(DrKind.ENEMY_ARMOR, amount=4),
    # 萨恩诺斯巨兽：亡语随机召唤两个 1 费随从（本回合不能攻击，不计）& 你的随从 +3 攻。
    # 实战 2026-12-28：死后我方每个随从 +3 攻（含刚召唤的）。用户要求：可用甜筒殡淇淋等点死它给队友加攻
    "BE_749": DeathrattleDef(DrKind.BUFF_OWN_SIDE_ATK, amount=3),
    # 瓦格里勇士（火焰试炼）：亡语使其他瓦格里勇士 +1/+1。实战 2026-12-28：冷暗虚空打死两个，剩下的 +2/+2
    "TTN_470t": DeathrattleDef(DrKind.BUFF_SAME_CARD_SIDE, amount=1),
    # 硬壳甲虫
    "LOOT_413": DeathrattleDef(DrKind.ENEMY_ARMOR, amount=3),
    "CORE_LOOT_413": DeathrattleDef(DrKind.ENEMY_ARMOR, amount=3),
    # 亡语回血（抬高斩杀有效血）
    # 预言师：亡语为己方英雄恢复生命（对局日志为 6，与 6/6 基础攻一致）
    "JAIL_912": DeathrattleDef(DrKind.ENEMY_HERO_HEAL, amount=6),
    # 光沐元素：亡语为所有友方角色恢复 8（斩杀只计英雄回血）
    "BAR_310": DeathrattleDef(DrKind.ENEMY_HERO_HEAL, amount=8),
    "CORE_BAR_310": DeathrattleDef(DrKind.ENEMY_HERO_HEAL, amount=8),
    # 癫狂的医生
    "GIL_118": DeathrattleDef(DrKind.ENEMY_HERO_HEAL, amount=8),
    # 晶石魔像：亡语为己方英雄恢复 3 点（复生后再死再回 3）。卡面「&」后是拼装部分：
    # 拼装过的魔像（ASSEMBLED_MINION，身材也变了）亡语被换掉、实战不回血 → 见 ASSEMBLED_REPLACES_DR_IDS。
    # 2026-12-29 实战：对手 7 血，模拟没算两次回血，提示斩杀 7 打 7，实际对手剩 6
    "BE_861": DeathrattleDef(DrKind.ENEMY_HERO_HEAL, amount=3),
    # 黑曜石雕像：亡语随机消灭一个敌方随从（即我方随从）
    "ICC_214": DeathrattleDef(DrKind.DESTROY_RANDOM_ATTACKER),
    "CORE_ICC_214": DeathrattleDef(DrKind.DESTROY_RANDOM_ATTACKER),
    # 甲龙：2 只 3/3 野兽各随机攻击一次（简化，不留场）
    "DINO_422": DeathrattleDef(
        DrKind.SUMMON_ATTACK_ATTACKERS,
        summon_atk=3, summon_health=3, summon_count=2,
    ),
}


# 拼装后亡语被替换（效果不固定）：拼装过的这些随从不按卡面亡语模拟
ASSEMBLED_REPLACES_DR_IDS = frozenset({"BE_861"})


def _rng(rng: Optional[random.Random]) -> random.Random:
    return rng if rng is not None else random.Random(0)


def _ensure_sim_meta(enemy_board: List[dict]) -> dict:
    if enemy_board and enemy_board[0].get("kind") == "sim_meta":
        return enemy_board[0]
    meta = {"kind": "sim_meta", "armor": 0}
    enemy_board.insert(0, meta)
    return meta


def sim_armor_gain(enemy_board: List[dict]) -> int:
    """模拟中敌方亡语获得的额外护甲（如莫尔葛熔魔）。"""
    if enemy_board and enemy_board[0].get("kind") == "sim_meta":
        return int(enemy_board[0].get("armor", 0) or 0)
    return 0


def sim_hero_heal(enemy_board: List[dict]) -> int:
    """模拟中敌方亡语为英雄回复的生命（如预言师 / 光沐元素）。"""
    if enemy_board and enemy_board[0].get("kind") == "sim_meta":
        return int(enemy_board[0].get("hero_heal", 0) or 0)
    return 0


def _script_damage(dead: dict, default: int) -> int:
    for key in ("script_data_num_1", "TAG_SCRIPT_DATA_NUM_1"):
        val = dead.get(key)
        if val is not None and int(val) > 0:
            return int(val)
    tags = dead.get("tags") or {}
    val = tags.get("TAG_SCRIPT_DATA_NUM_1")
    if val is not None and int(val) > 0:
        return int(val)
    return default


def _living_enemy_minions(enemy_board: List[dict]) -> List[dict]:
    from .combat_sim import unit_is_dormant

    return [
        m for m in enemy_board
        if m.get("health", 0) > 0
        and m.get("kind") not in ("hero", "sim_meta")
        and not unit_is_dormant(m)
    ]


def _living_attacker_minions(fighters: List[dict]) -> List[dict]:
    return [
        f for f in fighters
        if f.get("kind") == "minion" and f.get("health", 0) > 0
    ]


def _effective_health(unit: dict) -> int:
    return max(int(unit.get("health", 0) or 0), 0)


def _pick_lowest(
    units: List[dict],
    rng: Optional[random.Random] = None,
) -> Optional[dict]:
    alive = [u for u in units if _effective_health(u) > 0]
    if not alive:
        return None
    lowest = min(_effective_health(u) for u in alive)
    tied = [u for u in alive if _effective_health(u) == lowest]
    if len(tied) == 1:
        return tied[0]
    if rng is not None:
        return rng.choice(tied)
    # 并列时不偏英雄，避免亡语误报确定打脸
    return next((u for u in tied if u.get("kind") != "hero"), tied[0])


def _next_enemy_entity_id(enemy_board: List[dict], fighters: List[dict]) -> int:
    used = {
        m.get("entity_id")
        for m in enemy_board
        if m.get("entity_id") is not None
    }
    used.update(
        f.get("entity_id")
        for f in fighters
        if f.get("entity_id") is not None
    )
    eid = -1
    while eid in used:
        eid -= 1
    return eid


def _apply_damage(unit: dict, amount: int) -> int:
    """对单位造成伤害，返回实际血量伤害（用于吸血）。"""
    if amount <= 0 or unit.get("health", 0) <= 0:
        return 0
    if unit.get("shield"):
        unit["shield"] = False  # 圣盾挡掉整次伤害
        return 0
    from .combat_sim import apply_enrage_if_damaged, enrage_pending

    dealt = min(amount, max(unit["health"], 0))
    enrage = enrage_pending(unit)
    hp_before = int(unit.get("health", 0) or 0)
    unit["health"] -= amount
    apply_enrage_if_damaged(unit, hp_before, enrage)
    return dealt


def _summon_enemy_minion(
    enemy_board: List[dict],
    fighters: List[dict],
    *,
    atk: int,
    health: int,
    taunt: bool = False,
    charge: bool = False,
    card_id: str = "",
) -> None:
    enemy_board.append({
        "entity_id": _next_enemy_entity_id(enemy_board, fighters),
        "kind": "minion",
        "card_id": card_id,
        "atk": max(atk, 0),
        "health": max(health, 0),
        "shield": False,
        "poisonous": False,
        "lifesteal": False,
        "spell_immune": False,
        "taunt": taunt,
        "charge": charge,
        "rush": False,
    })


def _summon_friendly_minion_dr(
    fighters: List[dict],
    *,
    atk: int,
    health: int,
    taunt: bool = False,
    charge: bool = False,
    card_id: str = "",
) -> None:
    """疯狂药水等：亡语按我方触发时在己方可攻击列表召唤（当回合失调）。"""
    attacks_left, can_face = (1, True) if charge else (0, False)
    fighters.append({
        "kind": "minion",
        "entity_id": _next_enemy_entity_id([], fighters),
        "card_id": card_id,
        "atk": max(atk, 0),
        "health": max(health, 0),
        "shield": False,
        "poisonous": False,
        "lifesteal": False,
        "taunt": taunt,
        "charge": charge,
        "rush": False,
        "attacks_left": attacks_left,
        "can_face": can_face,
    })
    from .spell_board import apply_leokk_aura_on_minion_added

    apply_leokk_aura_on_minion_added(fighters, fighters[-1])


def _damage_and_maybe_dr(
    unit: dict,
    amount: int,
    *,
    dead: dict,
    enemy_board: List[dict],
    fighters: List[dict],
    enemy_shield: bool,
    rng: random.Random,
    result: DeathrattleResult,
) -> None:
    if unit is dead:
        return
    was_alive = unit.get("health", 0) > 0
    _apply_damage(unit, amount)
    # 亡语 AOE 打到吸血随从：不触发对方吸血（吸血仅在其造成伤害时）
    if was_alive and unit.get("health", 0) <= 0 and unit.get("kind") != "hero":
        sub = resolve_minion_death(
            unit, enemy_board, fighters,
            enemy_shield=enemy_shield, rng=rng,
        )
        result.face_damage += sub.face_damage
        result.opponent_lifesteal_heal += sub.opponent_lifesteal_heal
        result.armor_gain += sub.armor_gain
        result.uses_random = result.uses_random or sub.uses_random


def resolve_minion_death(
    dead: dict,
    enemy_board: List[dict],
    fighters: List[dict],
    *,
    enemy_shield: bool = False,
    rng: Optional[random.Random] = None,
) -> DeathrattleResult:
    """伤害致死：先尝试复生，再触发亡语。"""
    if dead.get("returned_to_hand"):
        return DeathrattleResult()  # 科隆加恩带走的随从：离场不算死亡
    from .reborn import try_reborn_revive
    from .board_damage import revoke_team_spirit_aura

    from .reborn import can_reborn_revive

    if can_reborn_revive(dead):
        # 复生随从死亡时亡语照样触发（晶石魔像：回血 → 复生 → 再死再回血），然后再复生
        res = on_minion_died(
            dead, enemy_board, fighters,
            enemy_shield=enemy_shield, rng=rng,
        )
        try_reborn_revive(dead)
        return res
    # 光环随从无亡语也会走这里；须在 early-return 的亡语表之前撤销
    revoke_team_spirit_aura(dead, fighters)
    return on_minion_died(
        dead, enemy_board, fighters,
        enemy_shield=enemy_shield, rng=rng,
    )


def on_minion_died(
    dead: dict,
    enemy_board: List[dict],
    fighters: List[dict],
    *,
    enemy_shield: bool = False,
    enemy_hero_hp: int = 0,
    rng: Optional[random.Random] = None,
) -> DeathrattleResult:
    """
    随从死亡时触发亡语（交换或法术击杀均调用）。

    enemy_board: 敌方全场随从列表（含非嘲讽；召唤类亡语写入此列表）。
    fighters: 己方可攻击单位（随从/武器/英雄临时攻）。
    stolen_turn（疯狂药水）亡语按我方触发。
    """
    cid = dead.get("card_id") or ""
    if any(f is dead for f in fighters) and not dead.get("silenced"):
        # 奥丁：友方亡语获得的护甲转成英雄攻击（厚皮科多兽、废铁魔像等）
        from .odyn_p0 import odyn_on_friendly_death

        odyn_on_friendly_death(dead, fighters)
    effect = DEATHRATTLE_BY_CARD.get(cid)
    if not effect:
        return DeathrattleResult()
    if dead.get("assembled") and cid in ASSEMBLED_REPLACES_DR_IDS:
        return DeathrattleResult()

    r = _rng(rng)
    result = DeathrattleResult()
    kind = effect.kind
    # friendly：死者是我方随从（被偷来的 / 本来就在 fighters 里），亡语效果朝对手结算
    friendly = bool(dead.get("stolen_turn")) or any(f is dead for f in fighters)

    if kind == DrKind.BUFF_SAME_CARD_SIDE:
        side = fighters if friendly else enemy_board
        for u in side:
            if u is dead or (u.get("card_id") or "") != cid:
                continue
            if int(u.get("health", 0) or 0) <= 0:
                continue
            u["atk"] = int(u.get("atk", 0) or 0) + effect.amount
            u["health"] = int(u.get("health", 0) or 0) + effect.amount
        return result

    if kind == DrKind.BUFF_OWN_SIDE_ATK:
        side = fighters if friendly else enemy_board
        for u in side:
            if u is dead or u.get("kind") == "hero" or u.get("kind") == "weapon":
                continue
            if u.get("kind") not in (None, "minion") or int(u.get("health", 0) or 0) <= 0:
                continue
            u["atk"] = int(u.get("atk", 0) or 0) + effect.amount
        return result

    if kind == DrKind.SLEEP_OTHER_MINIONS:
        for f in fighters:
            if f is dead or f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
                continue
            f["attacks_left"] = 0
            f["can_face"] = False
            f["asleep"] = True
        return result

    if kind == DrKind.AOE_ALL_MINIONS:
        d = effect.amount
        if friendly:
            for m in _living_enemy_minions(enemy_board):
                _damage_and_maybe_dr(
                    m, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                    enemy_shield=enemy_shield, rng=r, result=result,
                )
        else:
            for m in _living_enemy_minions(enemy_board):
                _damage_and_maybe_dr(
                    m, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                    enemy_shield=enemy_shield, rng=r, result=result,
                )
            for f in _living_attacker_minions(fighters):
                _damage_and_maybe_dr(
                    f, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                    enemy_shield=enemy_shield, rng=r, result=result,
                )

    elif kind == DrKind.AOE_OTHER_MINIONS:
        d = effect.amount
        if friendly:
            for m in _living_enemy_minions(enemy_board):
                if m is dead:
                    continue
                _damage_and_maybe_dr(
                    m, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                    enemy_shield=enemy_shield, rng=r, result=result,
                )
        else:
            for m in _living_enemy_minions(enemy_board):
                if m is dead:
                    continue
                _damage_and_maybe_dr(
                    m, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                    enemy_shield=enemy_shield, rng=r, result=result,
                )
            for f in _living_attacker_minions(fighters):
                _damage_and_maybe_dr(
                    f, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                    enemy_shield=enemy_shield, rng=r, result=result,
                )

    elif kind == DrKind.AOE_ATTACKER_MINIONS:
        d = effect.amount
        targets = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        for unit in targets:
            _damage_and_maybe_dr(
                unit, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.AOE_ATTACKER_MINIONS_ATK:
        d = max(int(dead.get("atk", 0)), 0)
        targets = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        for unit in targets:
            _damage_and_maybe_dr(
                unit, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.LOWEST_ATTACKER:
        pool = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        if friendly:
            if enemy_hero_hp > 0:
                pool = list(pool)
                pool.append({
                    "kind": "hero",
                    "health": enemy_hero_hp,
                    "shield": enemy_shield,
                })
        # 并列最低血时随机
        alive = [u for u in pool if _effective_health(u) > 0]
        if len(alive) >= 2:
            lo = min(_effective_health(u) for u in alive)
            if sum(1 for u in alive if _effective_health(u) == lo) > 1:
                result.uses_random = True
        target = _pick_lowest(pool, rng=r)
        if target is not None:
            if target.get("kind") == "hero":
                from .board_damage import apply_divine_shield_to_hits
                result.face_damage += apply_divine_shield_to_hits(
                    [effect.amount], enemy_shield,
                )
            else:
                _damage_and_maybe_dr(
                    target, effect.amount, dead=dead, enemy_board=enemy_board,
                    fighters=fighters, enemy_shield=enemy_shield, rng=r, result=result,
                )

    elif kind == DrKind.RANDOM_SPLIT_ATTACKERS:
        result.uses_random = True
        for _ in range(max(effect.amount, 0)):
            units = (
                _living_enemy_minions(enemy_board) if friendly
                else _living_attacker_minions(fighters)
            )
            if not units:
                break
            target = r.choice(units)
            _damage_and_maybe_dr(
                target, 1, dead=dead, enemy_board=enemy_board, fighters=fighters,
                enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.ALL_ATTACKERS:
        d = _script_damage(dead, effect.default_script or effect.amount)
        targets = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        for unit in targets:
            _damage_and_maybe_dr(
                unit, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.RANDOM_ATTACKER:
        result.uses_random = True
        units = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        if units:
            target = r.choice(units)
            _damage_and_maybe_dr(
                target, effect.amount, dead=dead, enemy_board=enemy_board,
                fighters=fighters, enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.RANDOM_ATTACKER_SCRIPT:
        result.uses_random = True
        d = _script_damage(dead, effect.default_script)
        units = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        if units:
            target = r.choice(units)
            _damage_and_maybe_dr(
                target, d, dead=dead, enemy_board=enemy_board, fighters=fighters,
                enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.SUMMON_ENEMY:
        for _ in range(max(effect.summon_count, 1)):
            if friendly:
                _summon_friendly_minion_dr(
                    fighters,
                    atk=effect.summon_atk,
                    health=effect.summon_health,
                    taunt=effect.summon_taunt,
                    charge=effect.summon_charge,
                    card_id=effect.summon_card_id,
                )
            else:
                _summon_enemy_minion(
                    enemy_board, fighters,
                    atk=effect.summon_atk,
                    health=effect.summon_health,
                    taunt=effect.summon_taunt,
                    charge=effect.summon_charge,
                    card_id=effect.summon_card_id,
                )

    elif kind == DrKind.SUMMON_ATTACK_ATTACKERS:
        result.uses_random = True
        atk = effect.summon_atk
        for _ in range(max(effect.summon_count, 1)):
            units = (
                _living_enemy_minions(enemy_board) if friendly
                else _living_attacker_minions(fighters)
            )
            if not units:
                break
            target = r.choice(units)
            _damage_and_maybe_dr(
                target, atk, dead=dead, enemy_board=enemy_board,
                fighters=fighters, enemy_shield=enemy_shield, rng=r, result=result,
            )

    elif kind == DrKind.DESTROY_RANDOM_ATTACKER:
        units = (
            _living_enemy_minions(enemy_board) if friendly
            else _living_attacker_minions(fighters)
        )
        if units:
            result.uses_random = True
            victim = r.choice(units)
            victim["health"] = 0
            victim["attacks_left"] = 0
            on_minion_died(victim, enemy_board, fighters, enemy_shield=enemy_shield, rng=r)

    elif kind == DrKind.ENEMY_ARMOR and not friendly:
        gain = max(effect.amount, 0)
        meta = _ensure_sim_meta(enemy_board)
        meta["armor"] = int(meta.get("armor", 0) or 0) + gain
        result.armor_gain += gain

    elif kind == DrKind.ENEMY_HERO_HEAL and not friendly:
        # 敌方英雄回血：写入 sim_meta，并计入 result（法术路径若消费 result）
        heal = max(effect.amount, 0)
        meta = _ensure_sim_meta(enemy_board)
        meta["hero_heal"] = int(meta.get("hero_heal", 0) or 0) + heal
        result.opponent_lifesteal_heal += heal

    return result


def remove_dead_taunts(taunts: List[dict]) -> None:
    taunts[:] = [
        t for t in taunts
        if t.get("kind") == "sim_meta" or t.get("health", 0) > 0
    ]


def remove_dead_fighters(fighters: List[dict]) -> None:
    fighters[:] = [
        f for f in fighters
        if f.get("health", 0) > 0 and (f.get("attacks_left", 0) > 0 or f.get("kind") == "weapon")
    ]


# 受到伤害就获得护甲的敌方随从（合金顾问：每当本随从受到伤害，获得 3 点护甲）
ARMOR_ON_DAMAGE: Dict[str, int] = {"WORK_023": 3}


def note_enemy_minion_damaged(unit: dict, enemy_board: Optional[List[dict]]) -> None:
    """敌方随从实际受到伤害后（圣盾挡掉不算）结算受伤触发：目前只有加护甲。"""
    gain = ARMOR_ON_DAMAGE.get(str(unit.get("card_id") or ""), 0)
    if gain <= 0 or enemy_board is None or unit.get("stolen_turn"):
        return
    meta = _ensure_sim_meta(enemy_board)
    meta["armor"] = int(meta.get("armor", 0) or 0) + gain
