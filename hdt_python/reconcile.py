# reconcile.py — 过程中对账：我方每个动作结算后，对比「模拟器预测」与「日志实际结果」
#
# 思路：日志里记录了每张牌实际造成了什么。在动作开始（最外层 BLOCK_START）时用模拟器
# 预测结果，在动作结束（对应的 BLOCK_END）时读取实际场面，两者不一致就说明这张牌的
# 模拟（或场面解析）有误——不必等到漏斩才发现。
#
# 对账范围（只比较模拟器能确定预测的部分）：
#   - 敌方英雄：掉血量（含护甲）
#   - 动作前已在场的敌方随从：逐个比较血量 / 是否死亡
#   - 动作前已在场的我方随从：攻击力总和、血量总和（加攻目标可能与玩家所选不同，只比总量）
#   - 新召唤、本回合能攻击的我方随从（冲锋/突袭，如 DK 技能的食尸鬼）：数量、攻击力总和
#     （不含打出的随从本体；地标/亡语/嘲讽等本回合不能攻击的召唤不影响斩杀，不对账）
#   - 攻击动作：攻击方随从剩余血量
# 比较时机：动作块结束后若紧跟死亡结算（DEATHS 块），等它结束再读实际场面——剧毒/消灭标记
# （TO_BE_DESTROYED）、复生、亡语都在 DEATHS 里结算，模拟器则在动作内立即结算死亡。
# 归因：同一动作里对手的牌触发了效果（加护甲、亡语等）时，单独归为「对手牌触发」，
# 不算到我方这张牌的错误次数里。
#
# 跳过（只计数、不报错）：未建模的牌、随机效果、触发了对手奥秘、模拟器没按日志目标结算等。
from __future__ import annotations

import json
import os
import re
from collections import Counter
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .spell_board import (
    SPELL_TARGET_FACE,
    SpellTargetPlan,
    apply_spell_sequence_with_meta,
    spell_effect_multiplier,
    spell_target_plan,
)

_GS_PREFIX = "GameState.DebugPrintPower() -"
_BLOCK_TYPE_RE = re.compile(r"BLOCK_START BlockType=(\w+)")
# 实体括号里可能嵌一层括号：未揭示的奥秘是 "UNKNOWN ENTITY [cardType=INVALID] id=24 zone=SECRET ..."
_ENT_INNER = r"(?:[^\[\]]|\[[^\]]*\])*?"
_BLOCK_ENTITY_RE = re.compile(
    r"BlockType=\w+ Entity=\[" + _ENT_INNER + r"\bid=(\d+)" + _ENT_INNER + r"\bzone=(\w+)"
    + _ENT_INNER + r"\bcardId=(\S*)" + _ENT_INNER + r"\bplayer=(\d+)\]"
)
_TARGET_ID_RE = re.compile(r"Target=\[" + _ENT_INNER + r"\bid=(\d+)")
_TAG_ENTITY_ID_RE = re.compile(r"TAG_CHANGE Entity=\[" + _ENT_INNER + r"\bid=(\d+)")

# 本模块写出的报告：lethal_misses/recon/
_RECON_DIR = "recon"


def _new_game_stamp() -> str:
    """对局时间戳精确到毫秒：离线批量回放时同一秒内会处理多局，日志/报告文件名不能撞。"""
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]


def reconcile_enabled() -> bool:
    """环境变量 HS_RECON=0 可关闭过程中对账。"""
    return os.environ.get("HS_RECON", "1").strip() not in ("0", "false", "off")


class ActionReconciler:
    """逐行接收 Power.log 原始行（解析器处理之后），对我方动作做预测 / 实际对账。"""

    def __init__(
        self,
        game_state,
        *,
        report_dir: Optional[Path] = None,
        log_path_fn: Optional[Callable[[], str]] = None,
        on_mismatch: Optional[Callable[[Dict[str, Any], Path], None]] = None,
        write_reports: bool = True,
    ) -> None:
        from .lethal_checker import LethalChecker

        self.gs = game_state
        # 独立的 checker：不与主线程斩杀计算共享缓存 / 预算
        self.checker = LethalChecker(game_state)
        self._report_dir = report_dir
        self._log_path_fn = log_path_fn
        self._on_mismatch = on_mismatch
        self._write_reports = write_reports
        self.depth = 0
        self.pending: Optional[Dict[str, Any]] = None
        self.stats: Counter = Counter()
        self.per_card: Dict[str, Counter] = {}
        self.mismatches: List[Dict[str, Any]] = []
        self._game_lines: List[str] = []
        self._game_stamp = _new_game_stamp()
        self._seq = 0
        # 本局是否写过对账报告：是则对局结束时再存一次完整日志（报告时只存到当时为止）
        self._game_reported = False
        self._actor_eid: Optional[int] = None
        # 动作块已结束、等待紧随其后的 DEATHS 块结算完再比较
        self._awaiting: Optional[Dict[str, Any]] = None
        self._in_deaths = False
        self._after_deaths = False
        self._in_hero_trigger = False

    # ------------------------------------------------------------------ 输入
    def reset_game(self) -> None:
        self.flush()
        self.save_full_game_log()
        self._game_reported = False
        self.depth = 0
        self.pending = None
        self._awaiting = None
        self._in_deaths = False
        self._game_lines = []
        self._game_stamp = _new_game_stamp()

    def on_line(self, raw: str) -> None:
        if not raw:
            return
        if _GS_PREFIX in raw and "CREATE_GAME" in raw.split(_GS_PREFIX, 1)[1][:40]:
            self.reset_game()
        self._game_lines.append(raw if raw.endswith("\n") else raw + "\n")
        if "GameState.DebugPrintEntityChoices()" in raw and "ChoiceType=TARGET" in raw:
            # 结算中途再选一个目标（如混乱吞噬先点友方、再选敌方）：开始时不知道第二个目标，结果不可比
            watching = self.pending if self.pending is not None else self._awaiting
            if watching is not None:
                watching["second_target"] = True
            return
        if _GS_PREFIX not in raw:
            return
        body = raw.split(_GS_PREFIX, 1)[1].strip()
        if body.startswith("BLOCK_START"):
            self.depth += 1
            if self.depth == 1:
                if self._awaiting is not None:
                    if "BlockType=DEATHS" in body:
                        self._in_deaths = True  # 等死亡结算完再比较
                        return
                    if self._after_deaths and self._is_enemy_deathrattle_block(body):
                        # 死亡结算后另起一个顶层亡语块（对手瓦格里勇士「其他瓦格里 +1/+1」），
                        # 也算本动作的结果：等它结算完再比较。我方亡语召唤按约定不对账，不并入。
                        self._awaiting.pop("actual_snapshot", None)
                        m = re.search(r"cardId=(\S+) player=", body)
                        if m and m.group(1) not in self._awaiting["opponent_triggers"]:
                            # 对手亡语的效果不算我方这张牌的错（不一致时归「对手牌触发」）
                            self._awaiting["opponent_triggers"].append(m.group(1))
                        self._in_deaths = True
                        return
                    if not self._after_deaths and self._is_hero_attack_followup(body):
                        # 英雄挥武器：武器掉耐久（玩家触发块）、武器「攻击后」触发排在死亡结算前面，
                        # 仍属本次攻击，继续等后面的死亡结算 / 对手亡语（实战 2026-12-31 阿尔萨斯打瓦格里）
                        self._in_hero_trigger = True
                        return
                    self.flush()  # 后面不是死亡结算：现在就比较
                self._safe(self._begin, body)
            else:
                watching = self.pending if self.pending is not None else self._awaiting
                if watching is not None:
                    self._note_nested_block(body, watching)
            return
        if body.startswith("TAG_CHANGE") and "tag=TO_BE_DESTROYED value=1" in body:
            watching = self.pending if self.pending is not None else self._awaiting
            if watching is not None:
                m = _TAG_ENTITY_ID_RE.search(body)
                if m:
                    watching["to_be_destroyed"].add(int(m.group(1)))
            return
        if body.startswith("BLOCK_END"):
            if self.depth > 0:
                self.depth -= 1
            if self.depth != 0:
                return
            if self.pending is not None:
                self._awaiting, self.pending = self.pending, None
                return
            if self._in_hero_trigger:
                self._in_hero_trigger = False
                return
            if self._in_deaths:
                # 死亡结算结束：先把实际场面记下来（之后的零散光环重算不算本动作），
                # 下一个顶层块若是对手亡语触发，作废快照、等它结算完再取
                self._in_deaths = False
                self._after_deaths = True
                if self._awaiting is not None:
                    try:
                        self._awaiting["actual_snapshot"] = self._observe_pending(self._awaiting)
                    except Exception:
                        self._awaiting.pop("actual_snapshot", None)

    def _is_hero_attack_followup(self, body: str) -> bool:
        """我方英雄攻击后紧跟的顶层触发：玩家实体的结算块（武器掉耐久），或我方武器的攻击后效果。"""
        pending = self._awaiting
        if pending is None or pending.get("kind") != "ATTACK" or "BlockType=TRIGGER" not in body:
            return False
        gs = self.gs
        local = getattr(gs, "local_player_id", None)
        hero = gs.get_hero(local) if local is not None else None
        if hero is None or pending.get("actor_eid") != hero.entity_id:
            return False
        m = re.search(r"BlockType=TRIGGER Entity=(\S+)", body)
        if not m:
            return False
        ent_txt = m.group(1)
        if not ent_txt.startswith("[") and ent_txt != "GameEntity":
            return "TriggerKeyword=TAG_NOT_SET" in body  # 玩家实体（如 LocalPlayer#0001）
        m2 = re.search(r"Entity=\[[^\]]*? id=(\d+) [^\]]*? player=(\d+)\]", body)
        if not m2 or int(m2.group(2)) != int(local):
            return False
        ent = gs.entities.get(int(m2.group(1)))
        return ent is not None and bool(getattr(ent, "is_weapon", False))

    def _is_enemy_deathrattle_block(self, body: str) -> bool:
        if "BlockType=TRIGGER" not in body or "TriggerKeyword=DEATHRATTLE" not in body:
            return False
        m = re.search(r"Entity=\[[^\]]*? player=(\d+)\]", body)
        local = getattr(self.gs, "local_player_id", None)
        return bool(m) and local is not None and int(m.group(1)) != int(local)

    def flush(self) -> None:
        """立即比较等待中的动作（死亡结算结束、后面不是死亡结算、对局结束时调用）。"""
        pending, self._awaiting, self._in_deaths = self._awaiting, None, False
        self._after_deaths = False
        self._in_hero_trigger = False
        if pending is not None:
            self._safe(self._finish, pending)

    def _safe(self, fn, arg) -> None:
        try:
            fn(arg)
        except Exception as e:  # 对账失败不能影响主程序
            self.stats["skip:error"] += 1
            self.pending = None
            if os.environ.get("HS_RECON_DEBUG"):
                raise
            print(f"[对账] 跳过（内部错误）: {e}")

    # ------------------------------------------------------------ 动作开始
    def _begin(self, body: str) -> None:
        gs = self.gs
        local, opp = gs.local_player_id, gs.opponent_player_id
        if local is None or opp is None:
            return
        tm = _BLOCK_TYPE_RE.search(body)
        btype = tm.group(1) if tm else ""
        if btype not in ("PLAY", "ATTACK"):
            return
        em = _BLOCK_ENTITY_RE.search(body)
        if not em:
            return
        actor_eid, _zone, card_id, player = int(em.group(1)), em.group(2), em.group(3), int(em.group(4))
        if player != local:
            return
        tgt = _TARGET_ID_RE.search(body)
        target_eid = int(tgt.group(1)) if tgt else None

        self.stats["actions"] += 1
        before = self._observe(set_ids=None)
        pending: Dict[str, Any] = {
            "kind": btype,
            "actor_eid": actor_eid,
            "card_id": card_id or (gs.get_entity(actor_eid).card_id or ""),
            "target_eid": target_eid,
            "turn": self._turn(),
            "line": body,
            "before": before,
            "secret_triggered": False,
            "other_triggers": [],
            "opponent_triggers": [],
            "to_be_destroyed": set(),
        }
        if btype == "PLAY":
            pred = self._predict_play(pending)
        else:
            pred = self._predict_attack(pending)
        if isinstance(pred, str):
            self._skip(pending, pred)
            return
        pending["pred"] = pred
        self.pending = pending

    def _note_nested_block(self, body: str, pending: Dict[str, Any]) -> None:
        if "TriggerKeyword=CRAFT" in body:
            # 拼装随从（如滑行者巨怪）死后触发拼装特效：效果不固定，不计入对账
            pending["crafted"] = True
        em = _BLOCK_ENTITY_RE.search(body)
        if not em:
            return
        eid, zone, cid, player = int(em.group(1)), em.group(2), em.group(3), int(em.group(4))
        local = self.gs.local_player_id
        if "BlockType=TRIGGER" in body and zone == "SECRET" and player != local:
            pending["secret_triggered"] = True
        elif eid == pending["actor_eid"] or not cid:
            return
        elif player != local:
            if cid not in pending["opponent_triggers"]:
                pending["opponent_triggers"].append(cid)
        elif cid not in pending["other_triggers"]:
            pending["other_triggers"].append(cid)

    # ------------------------------------------------------------ 预测
    def _sim_inputs(self):
        gs, ck = self.gs, self.checker
        local = gs.local_player_id
        fighters = ck._build_fighters(gs.get_overlay_board(local), local)
        enemy = ck._build_enemy_minion_states(local)
        opp_hero = gs.get_hero(gs.opponent_player_id)
        shield = bool(opp_hero and int(opp_hero.tags.get("DIVINE_SHIELD", 0) or 0) == 1)
        return fighters, enemy, shield

    def _predict_play(self, pending: Dict[str, Any]):
        from .battlecry_board import hand_all_board_plays
        from .hero_power_board import usable_hero_power

        gs = self.gs
        local, opp = gs.local_player_id, gs.opponent_player_id
        actor = gs.get_entity(pending["actor_eid"])
        defn = cost = None
        from .board_damage import entity_zone

        if (
            getattr(actor, "cardtype", None) == "LOCATION"
            and entity_zone(actor) == "HAND"
        ):
            # 从手牌放下地标：只是上场，本身没有效果（效果在之后「使用」地标时结算）
            return "location_placed"
        if getattr(actor, "cardtype", None) == "HERO_POWER":
            row = usable_hero_power(gs, local, 10**6)
            if row is not None and getattr(row[0], "entity_id", None) == actor.entity_id:
                _ent, defn, cost = row
        else:
            from .black_empire_p0 import YSHAARJ_IDS

            if (actor.card_id or "") in YSHAARJ_IDS and entity_zone(actor) == "PLAY":
                # 场上亚煞极激活技能：只建模凝视（SubOption=0），子嗣/威力/领域不对账
                m = re.search(r"SubOption=(-?\d+)", pending.get("line") or "")
                if not m or int(m.group(1)) != 0:
                    return "unmodeled"
            for ent, d, c in hand_all_board_plays(gs, local, 10**6):
                if getattr(ent, "entity_id", None) == actor.entity_id:
                    defn, cost = d, c
                    break
        if defn is None:
            t = getattr(actor, "tags", {}) or {}
            if getattr(actor, "is_minion", False) and not any(
                t.get(k) for k in ("BATTLECRY", "COMBO", "CHARGE", "RUSH")
            ):
                return "minion_no_effect"  # 白板/无出场效果随从：没有需要模拟的
            return "unmodeled"
        if getattr(defn, "uses_random", False):
            return "random"
        from .spell_board import card_id_is_shadow_spell, lashing_essence_count

        if lashing_essence_count(gs, local) > 0 and card_id_is_shadow_spell(actor.card_id or ""):
            return "random"  # 古言术：笞的回响会随机打一个敌人

        target = pending["target_eid"]
        plan: Optional[SpellTargetPlan] = None
        enemy_target = False
        if target:
            opp_hero = gs.get_hero(opp)
            tent = gs.get_entity(target)
            if opp_hero is not None and target == opp_hero.entity_id:
                plan, enemy_target = SpellTargetPlan({actor.entity_id: SPELL_TARGET_FACE}), True
            elif gs.is_entity_controlled_by(tent, opp):
                plan, enemy_target = SpellTargetPlan({actor.entity_id: target}), True
            elif tent is not None and gs.is_entity_controlled_by(tent, local):
                # 点了我方随从（增益 / 也可能是伤害法术打自己）：让支持的效果落在这个随从上
                plan = SpellTargetPlan({actor.entity_id: target})

        fighters, enemy, shield = self._sim_inputs()
        pending["pre_reborn_used"] = self._reborn_used_ids(fighters, enemy)
        from .spell_board import forced_choose_one

        m_sub = re.search(r"SubOption=(-?\d+)", pending.get("line") or "")
        sub = int(m_sub.group(1)) if m_sub else -1
        if not int((getattr(actor, "tags", {}) or {}).get("CHOOSE_ONE", 0) or 0):
            sub = -1
        with spell_target_plan(plan), forced_choose_one(actor.entity_id, sub):
            res, _hp, _mana = apply_spell_sequence_with_meta(
                enemy, fighters, [(defn, cost, actor)],
                spell_mult=spell_effect_multiplier(gs, local), enemy_shield=shield,
                gs=gs, player_id=local, hero_hp=None, mana_budget=None, single_play=True,
            )
        if enemy_target and plan is not None and actor.entity_id not in plan.used:
            return "target_not_forced"  # 这张牌的选目标逻辑还不支持指定目标，结果不可比
        face = int(res.direct_face_damage or 0) + int(res.battlecry_face_damage or 0)
        return self._prediction_from_sim(pending, fighters, enemy, face, body_card_id=actor.card_id)

    def _predict_attack(self, pending: Dict[str, Any]):
        gs, ck = self.gs, self.checker
        local, opp = gs.local_player_id, gs.opponent_player_id
        my_hero = gs.get_hero(local)
        opp_hero = gs.get_hero(opp)
        fighters, enemy, shield = self._sim_inputs()
        pending["pre_reborn_used"] = self._reborn_used_ids(fighters, enemy)
        aid = pending["actor_eid"]
        if my_hero is not None and aid == my_hero.entity_id:
            attacker = next((f for f in fighters if f.get("kind") in ("hero", "weapon")), None)
        else:
            attacker = next(
                (f for f in fighters if f.get("kind") == "minion" and f.get("entity_id") == aid),
                None,
            )
        if attacker is None:
            return "attacker_not_modeled"
        if attacker.get("ogre_misdirect"):
            return "random"
        target = pending["target_eid"]
        face = 0
        if opp_hero is not None and target == opp_hero.entity_id:
            one = deepcopy(attacker)
            one["attacks_left"] = 1
            from .odyn_p0 import odyn_context

            with odyn_context(gs, local):  # 雷霆之锤等需要局面判断「最低生命敌人」
                face = ck._fighters_face_damage([one], shield)
            attacker["attacks_left"] = max(0, int(attacker.get("attacks_left", 1) or 1) - 1)
        else:
            tgt = next((t for t in enemy if t.get("entity_id") == target), None)
            if tgt is None:
                return "target_not_modeled"
            heal = ck._apply_single_attack(attacker, tgt, enemy_board=enemy, fighters=fighters)
            # 攻击对方吸血随从：它的反击给对手英雄回血（不超过已损失生命）
            face = -ck._cap_opponent_heal(heal)
            from .deathrattle import remove_dead_taunts
            remove_dead_taunts(enemy)
        pred = self._prediction_from_sim(pending, fighters, enemy, face, body_card_id=None)
        if attacker.get("kind") == "minion":
            pred["attacker_health"] = max(0, int(attacker.get("health", 0) or 0))
        return pred

    @staticmethod
    def _reborn_used_ids(fighters, enemy) -> set:
        return {
            u.get("entity_id") for u in list(fighters) + list(enemy)
            if u.get("entity_id") is not None and u.get("reborn_used")
        }

    def _prediction_from_sim(
        self, pending, fighters, enemy, face: int, *, body_card_id: Optional[str],
    ) -> Dict[str, Any]:
        before = pending["before"]
        pre_reborn = pending.get("pre_reborn_used") or set()

        def reborn_here(u) -> bool:
            # 模拟器的复生是「原地复活」；游戏里原实体进坟场、复生体是新实体
            return bool(u.get("reborn_used")) and u.get("entity_id") not in pre_reborn

        # 溢出伤害：对手剩余血量就这么多，已斩杀时多出的伤害不算错
        face = min(int(face), max(0, int(before["opp_hero_eff_hp"])))
        # 对手亡语 / 受伤触发的护甲与回血（莫尔葛熔魔、冰雕、晶石魔像、合金顾问等）
        from .deathrattle import sim_armor_gain, sim_hero_heal

        face -= sim_armor_gain(enemy) + self.checker._cap_opponent_heal(sim_hero_heal(enemy))
        enemy_hp = {}
        alive = {t.get("entity_id"): t for t in enemy if t.get("entity_id") is not None}
        for eid in before["enemy"]:
            t = alive.get(int(eid))
            if t is None or reborn_here(t):
                enemy_hp[eid] = 0
            else:
                enemy_hp[eid] = max(0, int(t.get("health", 0) or 0))
        before_ids = {int(k) for k in before["friendly"]}
        atk_sum = hp_sum = 0
        new_cnt = new_atk = 0
        body_skipped = False
        for f in fighters:
            if f.get("kind") != "minion" or int(f.get("health", 0) or 0) <= 0:
                continue
            eid = f.get("entity_id")
            if reborn_here(f):
                continue  # 原实体已死；复生体本回合不能攻击，不计入
            if eid is not None and int(eid) in before_ids:
                atk_sum += int(f.get("atk", 0) or 0) - int(f.get("redirect_atk_delta", 0) or 0)
                hp_sum += int(f.get("health", 0) or 0)
            elif body_card_id and not body_skipped and f.get("card_id") == body_card_id:
                # 只排除打出的本体一次；活体梦魇的 2/2 复制同 card_id，仍要对账
                body_skipped = True
            else:
                # 只比本回合能攻击的新召唤（冲锋 / 突袭，如 DK 技能的食尸鬼）；
                # 地标、亡语、嘲讽召唤等本回合不能攻击，不影响斩杀，不对账
                if int(f.get("attacks_left", 0) or 0) <= 0:
                    continue
                new_cnt += 1
                new_atk += int(f.get("atk", 0) or 0)
        return {
            "enemy_hero_damage": int(face),
            "enemy_minion_health": enemy_hp,
            "friendly_atk_sum": atk_sum,
            "friendly_health_sum": hp_sum,
            "new_friendly_count": new_cnt,
            "new_friendly_atk_sum": new_atk,
        }

    # ------------------------------------------------------------ 实际
    def _observe(self, set_ids: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """读当前场面。set_ids=None 时记录「动作前」；否则按动作前的实体集合读「动作后」。"""
        from .board_damage import _std_attack

        gs = self.gs
        local, opp = gs.local_player_id, gs.opponent_player_id
        opp_hero = gs.get_hero(opp)
        opp_eff = 0
        if opp_hero is not None:
            opp_eff = int(opp_hero.current_health) + int(opp_hero.tags.get("ARMOR", 0) or 0)
        if set_ids is None:
            fighters_ids = {
                f.get("entity_id") for f in
                self.checker._build_fighters(gs.get_overlay_board(local), local)
                if f.get("kind") == "minion" and f.get("entity_id") is not None
            }
            return {
                "opp_hero_eff_hp": opp_eff,
                "enemy": {
                    str(e.entity_id): {"card_id": e.card_id, "atk": _std_attack(e, gs),
                                       "health": int(e.current_health)}
                    for e in gs.get_board(opp)
                },
                "friendly": {
                    str(e.entity_id): {"card_id": e.card_id, "atk": _std_attack(e, gs),
                                       "health": int(e.current_health)}
                    for e in gs.get_board(local) if e.entity_id in fighters_ids
                },
                "board_ids": [e.entity_id for e in gs.get_board(local)],
            }

        doomed = set_ids.get("_to_be_destroyed") or set()

        def hp(eid: str) -> int:
            ent = gs.entities.get(int(eid))
            if ent is None or (ent.zone or ent.tags.get("ZONE")) != "PLAY":
                return 0
            if int(eid) in doomed or int(ent.tags.get("TO_BE_DESTROYED", 0) or 0) == 1:
                return 0  # 剧毒 / 消灭：已标记待消灭（没有跟死亡结算时也按死亡算）
            return max(0, int(ent.current_health))

        atk_sum = hp_sum = 0
        for eid in set_ids["friendly"]:
            ent = gs.entities.get(int(eid))
            if ent is None or hp(eid) <= 0:
                continue
            atk_sum += _std_attack(ent, gs)
            hp_sum += hp(eid)
        before_board = set(set_ids["board_ids"])
        new = [
            e for e in gs.get_board(local)
            if e.entity_id not in before_board and e.entity_id != self._actor_eid
            and int(e.current_health) > 0
            # 只比本回合能攻击的新召唤（冲锋 / 突袭）；其余召唤不影响斩杀
            and (int(e.tags.get("CHARGE", 0) or 0) or int(e.tags.get("RUSH", 0) or 0))
        ]
        return {
            "enemy_hero_damage": set_ids["opp_hero_eff_hp"] - opp_eff,
            "enemy_minion_health": {eid: hp(eid) for eid in set_ids["enemy"]},
            "friendly_atk_sum": atk_sum,
            "friendly_health_sum": hp_sum,
            "new_friendly_count": len(new),
            "new_friendly_atk_sum": sum(_std_attack(e, gs) for e in new),
        }

    # ------------------------------------------------------------ 动作结束
    def _finish(self, pending: Dict[str, Any]) -> None:
        if pending["secret_triggered"]:
            self._skip(pending, "secret")
            return
        if pending.get("second_target"):
            self._skip(pending, "target_not_forced")
            return
        if pending.get("crafted") or self._crafted_minion_died(pending):
            self._skip(pending, "crafted")
            return
        actual = pending.pop("actual_snapshot", None)
        if actual is None:
            actual = self._observe_pending(pending)
        diffs = self._diff(pending, pending["pred"], actual)
        counter = self._card_counter(pending["card_id"])
        counter["checked"] += 1
        self.stats["checked"] += 1
        if not diffs:
            self.stats["matched"] += 1
            return
        if pending["opponent_triggers"]:
            # 对手的牌在这个动作里触发了效果：不算我方这张牌的错，单独归类
            counter["mismatched_opponent_trigger"] += 1
            self.stats["mismatched_opponent_trigger"] += 1
            for cid in pending["opponent_triggers"]:
                self._card_counter(cid)["suspect_opponent_trigger"] += 1
        else:
            counter["mismatched"] += 1
            self.stats["mismatched"] += 1
        self._report(pending, actual, diffs)

    def _observe_pending(self, pending: Dict[str, Any]) -> Dict[str, Any]:
        """读取动作结算后的实际场面（含攻击方剩余血量）。"""
        self._actor_eid = pending["actor_eid"]
        before = dict(pending["before"])
        before["_to_be_destroyed"] = pending["to_be_destroyed"]
        actual = self._observe(before)
        if pending["kind"] == "ATTACK" and "attacker_health" in pending["pred"]:
            ent = self.gs.entities.get(pending["actor_eid"])
            alive = (
                ent is not None and (ent.zone or ent.tags.get("ZONE")) == "PLAY"
                and pending["actor_eid"] not in pending["to_be_destroyed"]
                and int(ent.tags.get("TO_BE_DESTROYED", 0) or 0) != 1
            )
            actual["attacker_health"] = max(0, int(ent.current_health)) if alive else 0
        return actual

    def _crafted_minion_died(self, pending: Dict[str, Any]) -> bool:
        """死掉的随从是拼装产物（CRAFTABLE_OUTPUT_POWER）：亡语被拼装改过、效果不固定，不对账。"""
        before = pending["before"]
        for eid in list(before["enemy"]) + list(before["friendly"]):
            ent = self.gs.entities.get(int(eid))
            if ent is None or int(ent.tags.get("CRAFTABLE_OUTPUT_POWER", 0) or 0) != 1:
                continue
            dead = (ent.zone or ent.tags.get("ZONE")) != "PLAY" or int(eid) in pending["to_be_destroyed"]
            if dead:
                return True
        return False

    def _diff(self, pending, pred, actual) -> List[Dict[str, Any]]:
        from .board_damage import card_display_name_zh

        out: List[Dict[str, Any]] = []
        labels = {
            "enemy_hero_damage": "敌方英雄掉血",
            "friendly_atk_sum": "我方原有随从攻击力总和",
            "friendly_health_sum": "我方原有随从血量总和",
            "new_friendly_count": "新召唤、本回合可攻击的我方随从数量",
            "new_friendly_atk_sum": "新召唤、本回合可攻击的我方随从攻击力总和",
            "attacker_health": "攻击方剩余血量",
        }
        for key, label in labels.items():
            if key in pred and key in actual and pred[key] != actual[key]:
                out.append({"field": key, "label": label,
                            "predicted": pred[key], "actual": actual[key]})
        before_enemy = pending["before"]["enemy"]
        for eid, p_hp in pred["enemy_minion_health"].items():
            a_hp = actual["enemy_minion_health"].get(eid)
            if a_hp is not None and p_hp != a_hp:
                info = before_enemy.get(eid, {})
                cid = info.get("card_id") or ""
                out.append({
                    "field": "enemy_minion_health", "entity_id": int(eid), "card_id": cid,
                    "label": f"敌方 {card_display_name_zh(cid, cid)}"
                             f"({info.get('atk')}/{info.get('health')}) 血量",
                    "predicted": p_hp, "actual": a_hp,
                })
        return out

    # ------------------------------------------------------------ 报告
    def _skip(self, pending: Dict[str, Any], reason: str) -> None:
        self.stats[f"skip:{reason}"] += 1
        self._card_counter(pending.get("card_id") or "")[f"skip:{reason}"] += 1

    def _card_counter(self, card_id: str) -> Counter:
        return self.per_card.setdefault(card_id or "?", Counter())

    def _turn(self):
        gs = self.gs
        if gs.game_entity_id and gs.game_entity_id in gs.entities:
            return gs.entities[gs.game_entity_id].tags.get("TURN")
        return None

    def report_dir(self) -> Path:
        if self._report_dir is not None:
            d = Path(self._report_dir)
        else:
            from .lethal_miss_audit import miss_reports_dir
            d = miss_reports_dir() / _RECON_DIR
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _save_game_log(self, out_dir: Path) -> Optional[Path]:
        """保存本局（已匿名）日志，供回放复现；同一局多次不一致只覆盖同一个文件。"""
        from .lethal_miss_audit import anonymize_lines, trim_current_game_lines

        lines = self._game_lines
        if not lines or "CREATE_GAME" not in lines[0]:
            path = self._log_path_fn() if self._log_path_fn else ""
            lines = trim_current_game_lines(str(path)) if path else []
        if not lines:
            return None
        p = out_dir / f"recon_game_{self._game_stamp}.log"
        p.write_text("".join(anonymize_lines(lines, self.gs)), encoding="utf-8")
        return p

    def _report(self, pending, actual, diffs) -> None:
        from .board_damage import card_display_name_zh

        cid = pending["card_id"]
        name = card_display_name_zh(cid, cid)
        record = {
            "status": "pending",
            "source": "对账",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "turn": pending["turn"],
            "kind": pending["kind"],
            "card_id": cid,
            "card_name": name,
            "actor_entity_id": pending["actor_eid"],
            "target_entity_id": pending["target_eid"],
            "diffs": diffs,
            "other_triggers": pending["other_triggers"],
            "opponent_triggers": pending["opponent_triggers"],
            "attribution": "对手牌触发" if pending["opponent_triggers"] else "我方动作",
            "predicted": pending["pred"],
            "actual": actual,
            "before": pending["before"],
            "block_line": pending["line"],
            "signature": self._signature(pending, diffs),
        }
        self.mismatches.append(record)
        summary = "；".join(
            f"{d['label']} 模拟 {d['predicted']} ≠ 实际 {d['actual']}" for d in diffs[:3]
        )
        hint = f"（同块还触发了: {', '.join(pending['other_triggers'][:3])}）" if pending["other_triggers"] else ""
        if pending["opponent_triggers"]:
            hint += f"（对手牌触发: {', '.join(pending['opponent_triggers'][:3])}，不计入我方）"
        print(f"[对账] ❗ 第{pending['turn']}回合 {name}: {summary}{hint}")
        if not self._write_reports:
            return
        out_dir = self.report_dir()
        self._seq += 1
        game_log = self._save_game_log(out_dir)
        self._game_reported = True
        record["game_log"] = str(game_log) if game_log else ""
        path = out_dir / f"recon_{self._game_stamp}_{self._seq:03d}.json"
        while path.exists():  # 双保险：重名就往后编号，绝不覆盖已有报告
            self._seq += 1
            path = out_dir / f"recon_{self._game_stamp}_{self._seq:03d}.json"
        text = json.dumps(record, ensure_ascii=False, indent=2, default=str)
        path.write_text(self._anonymize_text(text), encoding="utf-8")
        self._update_index(out_dir, record, path)
        if self._on_mismatch is not None:
            try:
                self._on_mismatch(record, path)
            except Exception:
                pass

    def _anonymize_text(self, text: str) -> str:
        from .lethal_miss_audit import LOCAL_PLACEHOLDER, OPPONENT_PLACEHOLDER

        for pid, name in (getattr(self.gs, "player_names", {}) or {}).items():
            if name and "UNKNOWN" not in str(name).upper():
                text = text.replace(
                    str(name),
                    LOCAL_PLACEHOLDER if pid == self.gs.local_player_id else OPPONENT_PLACEHOLDER,
                )
        return text

    @staticmethod
    def _signature(pending, diffs) -> str:
        fields = sorted({d["field"] for d in diffs})
        sig = f"{pending['kind']}|{pending['card_id']}|{','.join(fields)}"
        if pending["opponent_triggers"]:
            sig += "|对手:" + ",".join(sorted(pending["opponent_triggers"]))
        return sig

    def _update_index(self, out_dir: Path, record: Dict[str, Any], path: Path) -> None:
        """按「动作类型 | 卡牌 | 不一致字段」去重计数，便于按出现次数排优先级。"""
        idx_path = out_dir / "recon_index.json"
        try:
            index = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.is_file() else {}
        except (OSError, ValueError):
            index = {}
        sig = record["signature"]
        row = index.get(sig) or {
            "card_id": record["card_id"], "card_name": record["card_name"],
            "kind": record["kind"], "fields": sorted({d["field"] for d in record["diffs"]}),
            "count": 0, "first_report": path.name, "status": "pending",
        }
        row["count"] += 1
        row["last_report"] = path.name
        row["last_seen"] = record["created_at"]
        index[sig] = row
        idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    def save_full_game_log(self) -> Optional[Path]:
        """对局结束：本局写过对账报告的话，用完整日志覆盖 recon_game_*.log。

        报告触发时只存到「最后一个不一致动作」为止，之后发生了什么（打没打死、还剩几血）都没有，
        回溯误报 / 漏斩时无法核实（2026-12-28 排查 12/27 时空之爪一局时发现）。
        """
        if not self._write_reports or not self._game_reported:
            return None
        try:
            return self._save_game_log(self.report_dir())
        except OSError:
            return None

    def flush_stats(self) -> Optional[Path]:
        """把本次累计的逐卡统计并入 recon_stats.json（checked / mismatched / skip:*）。"""
        if not self._write_reports or not self.per_card:
            return None
        out_dir = self.report_dir()
        path = out_dir / "recon_stats.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            data = {}
        for cid, counter in self.per_card.items():
            row = Counter(data.get(cid, {}))
            row.update(counter)
            data[cid] = dict(row)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        self.per_card = {}
        return path

    def summary(self) -> str:
        s = self.stats
        skips = {k[5:]: v for k, v in s.items() if k.startswith("skip:")}
        return (
            f"我方动作 {s['actions']}，已对账 {s['checked']}（一致 {s['matched']}，"
            f"不一致 {s['mismatched']}，对手牌触发 {s['mismatched_opponent_trigger']}），"
            f"跳过 {dict(skips)}"
        )
