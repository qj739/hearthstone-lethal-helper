# lethal_miss_audit.py — 斩杀后对照「回合初是否该提示」；晚亮/漏算写报告
from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .power_parser import GameState, PowerLogParser

# (verdict, diagnosis, report_path, game_log_path) -> None
MissNotifyFn = Callable[[str, str, str, str], None]

_REPO_ROOT = Path(__file__).resolve().parent.parent
_MISS_DIR_NAME = "lethal_misses"


def is_local_action_tag(gs: "GameState", entity, tag: str, value) -> bool:
    """这次标签变化是否表示「我方动手了」：打出牌、攻击、点英雄技能、激活地标。

    漏斩审计据此区分「回合初就变红」与「动手后才变红」。只看打牌/攻击时，
    法师先点火冲、DK 先召食尸鬼后才变红，会被误当成回合初就识别了。
    """
    local = getattr(gs, "local_player_id", None)
    if local is None or entity is None:
        return False
    if not gs.is_entity_controlled_by(entity, local):
        return False
    try:
        acted = int(value) >= 1
    except (TypeError, ValueError):
        acted = bool(value)
    if not acted:
        return False
    if tag in ("JUST_PLAYED", "NUM_ATTACKS_THIS_TURN"):
        return True
    from .board_damage import entity_cardtype

    ctype = entity_cardtype(entity)
    if tag == "EXHAUSTED" and ctype in ("HERO_POWER", "LOCATION"):
        return True
    if tag == "LOCATION_ACTION_COOLDOWN" and ctype == "LOCATION":
        return True
    return False


def miss_reports_dir() -> Path:
    try:
        from .app_paths import is_frozen, user_data_dir

        if is_frozen():
            root = Path(user_data_dir()) / _MISS_DIR_NAME
        else:
            root = _REPO_ROOT / _MISS_DIR_NAME
    except Exception:
        root = _REPO_ROOT / _MISS_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class OverlaySample:
    ts: float
    prompt: bool
    show: bool
    has_lethal: bool
    face: int
    opp_hp: int
    note: str = ""
    turn: Optional[int] = None
    before_action: bool = True


@dataclass
class MissReport:
    status: str  # pending | diagnosed | fixed | skipped
    created_at: str
    log_path: str
    runtime_prompted: bool
    prompted_before_action: bool
    local_won: bool
    end_type: str
    verdict: str
    note: str = ""
    pre_kill: Dict[str, Any] = field(default_factory=dict)
    kill_turn_start: Dict[str, Any] = field(default_factory=dict)
    last_sample: Dict[str, Any] = field(default_factory=dict)
    diagnosis: str = ""
    report_path: str = ""
    game_log: str = ""
    scene: str = ""  # 手动上报：解析后的现场 JSON 路径


class LethalMissAuditor:
    """
    漏斩判定（贴合常见体验）：
    - 以「斩杀回合开始」能否识别为主，不是「斩完前一刻」。
    - 「打一半才亮」：回合初回放已能斩 / 场攻已够，但操作前从未提示。
    """

    def __init__(self, on_miss: Optional[MissNotifyFn] = None) -> None:
        self._lock = threading.Lock()
        self._had_prompt = False
        self._prompted_before_action = False
        # 按「我方回合」记录（斩杀回合）：整局标记会让前几回合红过一次就掩盖之后所有漏斩
        self._turn_had_prompt = False
        self._turn_prompted_before_action = False
        self._local_acted_this_turn = False
        self._samples: List[OverlaySample] = []
        self._max_samples = 60
        # 疑似误报：本个我方回合第一次提示斩杀时的现场（回合结束仍未获胜则写报告）
        self._turn_prompt_scene: Optional[Dict[str, Any]] = None
        self._turn_prompt_info: Dict[str, Any] = {}
        self._turn_false_reported = False
        self._busy = False
        self._on_miss = on_miss

    def set_on_miss(self, on_miss: Optional[MissNotifyFn]) -> None:
        self._on_miss = on_miss

    def reset_game(self) -> None:
        with self._lock:
            self._had_prompt = False
            self._prompted_before_action = False
            self._turn_had_prompt = False
            self._turn_prompted_before_action = False
            self._local_acted_this_turn = False
            self._samples.clear()
            self._turn_prompt_scene = None
            self._turn_prompt_info = {}
            self._turn_false_reported = False

    def on_local_turn_start(self) -> None:
        """我方回合开始：清空「本回合是否已动手」与本回合提示标记。"""
        with self._lock:
            self._local_acted_this_turn = False
            self._turn_had_prompt = False
            self._turn_prompted_before_action = False
            self._turn_prompt_scene = None
            self._turn_prompt_info = {}
            self._turn_false_reported = False

    # ------------------------------------------------------------ 疑似误报
    def wants_prompt_scene(self) -> bool:
        """本个我方回合还没记录提示现场（只记第一次提示，避免每秒都做快照）。"""
        with self._lock:
            return self._turn_prompt_scene is None and not self._turn_false_reported

    def note_local_prompt(self, scene: Dict[str, Any], info: Dict[str, Any]) -> None:
        """我方回合内浮层提示斩杀：记下这一刻的现场与预测（场攻 / 血线 / 概率 / 路线）。"""
        with self._lock:
            if self._turn_prompt_scene is None:
                self._turn_prompt_scene = scene
                self._turn_prompt_info = dict(info)

    def on_local_turn_end(self, gs: "GameState", power_parser: "PowerLogParser", checker=None) -> Optional[Path]:
        """我方回合结束：本回合提示过斩杀但对手仍存活、对局未结束 → 记为疑似误报并保存日志。"""
        with self._lock:
            scene = self._turn_prompt_scene
            info = dict(self._turn_prompt_info)
            if scene is None or self._turn_false_reported:
                return None
            self._turn_false_reported = True
        if getattr(power_parser, "_live_mode", True) is False:
            return None
        if _local_won_or_opponent_dead(gs):
            return None
        try:
            return write_false_lethal_report(gs, power_parser, checker, prompt_scene=scene, prompt_info=info)
        except Exception as e:  # noqa: BLE001
            print(f"[误报审计] 写报告失败: {e}")
            return None

    def on_local_action(self) -> None:
        """我方打出牌 / 攻击等：之后的提示算「打一半才发现」。"""
        with self._lock:
            self._local_acted_this_turn = True

    def note_overlay(
        self,
        *,
        prompt_lethal: bool,
        show_lethal: bool,
        has_lethal: bool,
        face: int,
        opp_hp: int,
        note: str = "",
        turn: Optional[int] = None,
    ) -> None:
        with self._lock:
            before = not self._local_acted_this_turn
            if prompt_lethal or show_lethal:
                self._had_prompt = True
                self._turn_had_prompt = True
                if before:
                    self._prompted_before_action = True
                    self._turn_prompted_before_action = True
            sample = OverlaySample(
                ts=time.time(),
                prompt=bool(prompt_lethal),
                show=bool(show_lethal),
                has_lethal=bool(has_lethal),
                face=int(face or 0),
                opp_hp=int(opp_hp or 0),
                note=note or "",
                turn=turn,
                before_action=before,
            )
            self._samples.append(sample)
            if len(self._samples) > self._max_samples:
                self._samples = self._samples[-self._max_samples :]

    def on_match_ending(
        self,
        gs: "GameState",
        power_parser: "PowerLogParser",
    ) -> None:
        """对局清空前：本地胜则异步回放，按回合初标准判漏/晚亮。"""
        if getattr(power_parser, "_live_mode", True) is False:
            return

        local = gs.local_player_id
        opp = gs.opponent_player_id
        if local is None or opp is None:
            return

        local_won = _entity_playstate_in(gs.get_hero(local), ("WON", 4))
        if not local_won:
            local_won = _any_player_entity_playstate(gs, local, ("WON", 4))
        if not local_won:
            return

        opp_conceded = _entity_playstate_in(gs.get_hero(opp), ("CONCEDED", 8))
        if not opp_conceded:
            opp_conceded = _any_player_entity_playstate(gs, opp, ("CONCEDED", 8))

        with self._lock:
            # 本地在自己回合击杀获胜：最后一个我方回合就是斩杀回合
            prompted = self._turn_had_prompt
            early = self._turn_prompted_before_action
            samples = list(self._samples)

        log_path = getattr(power_parser, "log_file", None) or ""
        if not log_path or not Path(log_path).is_file():
            return

        last = asdict(samples[-1]) if samples else {}
        with self._lock:
            if self._busy:
                return
            self._busy = True

        def _job() -> None:
            try:
                self._diagnose_and_write(
                    log_path=str(log_path),
                    opp_conceded=opp_conceded,
                    last_sample=last,
                    runtime_prompted=prompted,
                    prompted_before_action=early,
                )
            finally:
                with self._lock:
                    self._busy = False

        threading.Thread(target=_job, name="LethalMissAudit", daemon=True).start()

    def _diagnose_and_write(
        self,
        *,
        log_path: str,
        opp_conceded: bool,
        last_sample: Dict[str, Any],
        runtime_prompted: bool,
        prompted_before_action: bool,
    ) -> None:
        path = Path(log_path)
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines(
                keepends=True,
            )
        except OSError as e:
            print(f"[漏斩审计] 跳过: 读日志失败: {e}")
            return

        create_idxs = [
            i for i, ln in enumerate(lines)
            if "GameState.DebugPrintPower() - CREATE_GAME" in ln
        ]
        if not create_idxs:
            print("[漏斩审计] 跳过: 日志无 CREATE_GAME")
            return

        start = create_idxs[-1]
        out_dir = miss_reports_dir()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        game_log = out_dir / f"game_{stamp}.log"
        game_log.write_text("".join(lines[start:]), encoding="utf-8")

        analyze_split_file = _load_analyze_split_file()
        if analyze_split_file is None:
            print("[漏斩审计] 跳过: 无法加载 analyze_user_logs_lethal")
            return
        rep = analyze_split_file(game_log)

        if opp_conceded or rep.end_type == "对手投降":
            self._write_report(
                stamp=stamp,
                log_path=log_path,
                game_log=game_log,
                rep=rep,
                last_sample=last_sample,
                runtime_prompted=runtime_prompted,
                prompted_before_action=prompted_before_action,
                status="skipped",
                verdict="对手投降，跳过漏斩审计",
                diagnosis="对手投降",
            )
            return
        if not rep.local_won or rep.end_type != "英雄击杀":
            return

        verdict, diagnosis = _judge_miss(
            rep,
            runtime_prompted=runtime_prompted,
            prompted_before_action=prompted_before_action,
        )
        if verdict is None:
            return

        report_path = self._write_report(
            stamp=stamp,
            log_path=log_path,
            game_log=game_log,
            rep=rep,
            last_sample=last_sample,
            runtime_prompted=runtime_prompted,
            prompted_before_action=prompted_before_action,
            status="pending",
            verdict=verdict,
            diagnosis=diagnosis,
        )
        _announce_miss(report_path, verdict, diagnosis)
        _write_pending_queue(out_dir, report_path, verdict, diagnosis)
        if self._on_miss is not None:
            try:
                self._on_miss(
                    verdict,
                    diagnosis,
                    str(report_path),
                    str(game_log),
                )
            except Exception as e:
                print(f"[漏斩审计] 提示回调失败: {e}")

    def _write_report(
        self,
        *,
        stamp: str,
        log_path: str,
        game_log: Optional[Path],
        rep,
        last_sample: Dict[str, Any],
        runtime_prompted: bool,
        prompted_before_action: bool,
        status: str,
        verdict: str,
        diagnosis: str,
    ) -> Path:
        out_dir = miss_reports_dir()
        path = out_dir / f"miss_{stamp}.json"

        def _snap(s) -> Dict[str, Any]:
            if s is None:
                return {}
            return {
                "overlay": s.overlay,
                "lethal": s.lethal,
                "opp_hp": s.opp_hp,
                "prob": s.prob,
                "note": s.note,
            }

        payload = MissReport(
            status=status,
            created_at=datetime.now().isoformat(timespec="seconds"),
            log_path=log_path,
            runtime_prompted=runtime_prompted,
            prompted_before_action=prompted_before_action,
            local_won=bool(rep.local_won),
            end_type=rep.end_type or "",
            verdict=verdict,
            note=rep.note or "",
            pre_kill=_snap(rep.pre_kill),
            kill_turn_start=_snap(rep.kill_turn_start),
            last_sample=last_sample,
            diagnosis=diagnosis,
            report_path=str(path),
            game_log=str(game_log) if game_log else "",
        )
        path.write_text(
            json.dumps(asdict(payload), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return path


def _judge_miss(
    rep,
    *,
    runtime_prompted: bool,
    prompted_before_action: bool,
) -> tuple[Optional[str], str]:
    """
    返回 (verdict, diagnosis)；无需报告时 verdict=None。
    优先看斩杀回合初，避免「打一半才亮」被 pre_kill 判成正确。
    """
    ts = rep.kill_turn_start
    pk = rep.pre_kill
    base = _build_diagnosis(rep)
    runtime = (
        f"运行时提示={runtime_prompted} 动手前提示={prompted_before_action}"
    )

    if ts is not None:
        # 回合初已能判斩，但动手前没提示 → 典型「打一半才发现」
        if ts.lethal and not prompted_before_action:
            return (
                "❌ 回合初漏提示（打一半才亮）",
                f"{base} | {runtime}",
            )
        # 场攻已够血却 has_lethal=False（嘲讽抑制等）
        if (
            not ts.lethal
            and ts.opp_hp > 0
            and ts.overlay >= ts.opp_hp
            and not prompted_before_action
        ):
            return (
                "❌ 回合初场攻够但未判斩",
                f"{base} | {runtime}",
            )
        if ts.lethal and prompted_before_action:
            return None, ""
        # 回合初没算出、斩杀前一刻才算出：回放用的是同一个算法，不能拿它当标准答案。
        # 只有用到了回合中才进手的牌（抽到/发现/生成）才算「中途才成立」；
        # 打出的牌回合初都在手上 → 回合初就存在这条线 → 算法漏算。
        if not ts.lethal and pk and pk.lethal:
            new_cards = getattr(rep, "new_cards_played", None)
            if new_cards == []:
                return (
                    "❌ 回合初漏算（打出的牌回合初都在手上）",
                    f"{base} | {runtime}",
                )
            return None, ""
        if not ts.lethal and not (pk and pk.lethal):
            return (
                "❌ 漏算斩杀",
                f"{base} | {runtime}",
            )

    if pk is not None:
        if pk.lethal and not runtime_prompted:
            return (
                "⚠️ 回放能斩但运行时未提示",
                f"{base} | {runtime}",
            )
        if not pk.lethal:
            return (
                "❌ 漏算斩杀",
                f"{base} | {runtime}",
            )

    return None, ""


def _entity_playstate_in(entity, values) -> bool:
    if entity is None:
        return False
    ps = entity.tags.get("PLAYSTATE")
    if ps is None:
        return False
    strs = {v.upper() for v in values if isinstance(v, str)}
    ints = {v for v in values if isinstance(v, int)}
    if isinstance(ps, str) and ps.upper() in strs:
        return True
    try:
        return int(ps) in ints
    except (TypeError, ValueError):
        return False


def _any_player_entity_playstate(gs: "GameState", pid: int, values) -> bool:
    for eid in getattr(gs, "player_ids", []) or []:
        ent = gs.get_entity(eid)
        if ent is None:
            continue
        ctrl = getattr(ent, "controller", None)
        if ctrl is not None and ctrl != pid:
            continue
        if _entity_playstate_in(ent, values):
            return True
    return False


def _build_diagnosis(rep) -> str:
    snap = rep.kill_turn_start or rep.pre_kill
    parts = []
    if snap:
        parts.append(
            f"回合初/斩前 场攻={snap.overlay} 对手血={snap.opp_hp} "
            f"lethal={snap.lethal} P={snap.prob:.0%}"
        )
        if snap.note:
            parts.append(f"note={snap.note!r}")
    if rep.kill_turn_start and rep.pre_kill:
        parts.append(
            f"斩前lethal={rep.pre_kill.lethal} 场攻={rep.pre_kill.overlay}"
        )
    parts.append(f"结束={rep.end_type}")
    return " | ".join(parts)


def _announce_miss(report_path: Path, verdict: str, diagnosis: str) -> None:
    print("\n" + "!" * 56)
    print("⚠️  【漏斩】本局回合初未正确提示斩杀")
    print(f"   判定: {verdict}")
    if diagnosis:
        print(f"   线索: {diagnosis}")
    print(f"   报告: {report_path}")
    print("   >>> 请到 Cursor 对 Agent 说：「有漏斩，请回溯 lethal_misses」")
    print("!" * 56 + "\n")
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except Exception:
        pass


def _write_pending_queue(
    out_dir: Path, report_path: Path, verdict: str, diagnosis: str,
) -> None:
    queue = out_dir / "PENDING.md"
    queue.write_text(
        "# 待修复漏斩\n\n"
        f"- report: `{report_path.name}`\n"
        f"- verdict: {verdict}\n"
        f"- diagnosis: {diagnosis}\n"
        "\n"
        "用户提示语：有漏斩，请回溯 lethal_misses\n\n"
        "Agent: 以「斩杀回合开始」状态为准回放（不要只看斩杀前一刻），"
        "修代码 + 补测试，再把 json status 改为 fixed。\n",
        encoding="utf-8",
    )


def _load_analyze_split_file():
    root = str(_REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from tools.analyze_user_logs_lethal import analyze_split_file
        return analyze_split_file
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 手动上报（浮层「报漏」按钮）：玩家自己看出斩杀、浮层没变红时，保存
#   1) 只含当前这一局的 Power.log（战网 ID 换成占位符），可回放；
#   2) 解析后的现场 JSON（双方英雄/场面/手牌/法力 + 算法当时的输出）。
# 都只写在本地 lethal_misses/ 下。
# ---------------------------------------------------------------------------

_CREATE_GAME_MARK = "GameState.DebugPrintPower() - CREATE_GAME"
LOCAL_PLACEHOLDER = "LocalPlayer#0001"
OPPONENT_PLACEHOLDER = "Opponent#0002"


def trim_current_game_lines(log_path: str) -> List[str]:
    """Power.log 中最后一局（最后一个 CREATE_GAME 起）的所有行；找不到时返回空列表。"""
    path = Path(log_path)
    if not log_path or not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    start = None
    for i in range(len(lines) - 1, -1, -1):
        if _CREATE_GAME_MARK in lines[i]:
            start = i
            break
    return lines[start:] if start is not None else []


def anonymize_lines(lines: List[str], gs: "GameState") -> List[str]:
    """把双方战网 ID 换成固定占位符（本地/对手各一个，替换一致，回放仍能区分玩家）。"""
    repl: List[tuple] = []
    for pid, name in (getattr(gs, "player_names", {}) or {}).items():
        if not name or "UNKNOWN" in str(name).upper():
            continue
        placeholder = (
            LOCAL_PLACEHOLDER if pid == gs.local_player_id else OPPONENT_PLACEHOLDER
        )
        repl.append((str(name), placeholder))
        short = str(name).split("#")[0]
        if len(short) >= 3 and short != name:
            repl.append((short, placeholder.split("#")[0]))
    # 先换完整 BattleTag，再换不带 # 的昵称
    repl.sort(key=lambda kv: -len(kv[0]))
    if not repl:
        return list(lines)
    out = []
    for ln in lines:
        for old, new in repl:
            if old in ln:
                ln = ln.replace(old, new)
        out.append(ln)
    return out


def _entity_view(entity, *, name_fn=None) -> Dict[str, Any]:
    if entity is None:
        return {}
    cid = getattr(entity, "card_id", None) or ""
    view: Dict[str, Any] = {
        "entity_id": getattr(entity, "entity_id", None),
        "card_id": cid,
        "name": name_fn(cid, cid) if (name_fn and cid) else cid,
        "cardtype": getattr(entity, "cardtype", None),
        "zone": getattr(entity, "zone", None),
        "cost": getattr(entity, "cost", None),
        "atk": getattr(entity, "atk", None),
        "health": getattr(entity, "health", None),
        "damage": getattr(entity, "damage", None),
        "tags": dict(getattr(entity, "tags", {}) or {}),
    }
    try:
        view["current_health"] = entity.current_health
    except Exception:
        pass
    return view


def _safe(fn, default=None):
    try:
        return fn()
    except Exception as e:  # 上报不能因为某一项取值失败而整体失败
        return default if default is not None else f"<error: {e}>"


def build_scene_snapshot(gs: "GameState", checker=None) -> Dict[str, Any]:
    """解析后的现场：双方英雄、场面、手牌、奥秘/牌库数，以及浮层当时显示的计算结果。"""
    from .board_damage import card_display_name_zh

    name_fn = card_display_name_zh
    local = gs.local_player_id
    opp = gs.opponent_player_id
    turn = None
    if gs.game_entity_id and gs.game_entity_id in gs.entities:
        turn = gs.entities[gs.game_entity_id].tags.get("TURN")

    def side(pid: Optional[int], *, show_hand: bool) -> Dict[str, Any]:
        if pid is None:
            return {}
        hero_powers = [
            _entity_view(e, name_fn=name_fn) for e in list(gs.entities.values())
            if getattr(e, "cardtype", None) == "HERO_POWER"
            and gs.is_entity_controlled_by(e, pid)
            and (getattr(e, "zone", None) or e.tags.get("ZONE")) == "PLAY"
        ]
        hand = gs.get_hand(pid)
        data: Dict[str, Any] = {
            "player_id": pid,
            "hero": _entity_view(gs.get_hero(pid), name_fn=name_fn),
            "weapon": _entity_view(gs.get_weapon(pid), name_fn=name_fn),
            "hero_powers": hero_powers,
            "board": [_entity_view(e, name_fn=name_fn) for e in gs.get_board(pid)],
            "hand_count": len(hand),
            "deck_count": len(gs.get_player_entities(pid, "DECK")),
            "secret_count": len(gs.get_player_entities(pid, "SECRET")),
        }
        if show_hand:
            data["hand"] = [_entity_view(e, name_fn=name_fn) for e in hand]
        return data

    scene: Dict[str, Any] = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "turn": turn,
        "active_player_id": gs.active_player_id,
        "local": side(local, show_hand=True),
        "opponent": side(opp, show_hand=False),
    }

    # 手牌里可能没建模的牌（法术/武器/地标/有战吼或连击、但不在可打出列表里的）
    if local is not None:
        def _unmodeled() -> List[Dict[str, Any]]:
            from .battlecry_board import hand_all_board_plays

            modeled = {
                getattr(e, "entity_id", None)
                for e, _defn, _cost in hand_all_board_plays(gs, local, 99)
            }
            out = []
            for c in gs.get_hand(local):
                if c.entity_id in modeled:
                    continue
                t = c.tags
                relevant = (
                    c.is_spell or c.is_weapon or getattr(c, "cardtype", None) == "LOCATION"
                    or t.get("BATTLECRY") or t.get("COMBO")
                )
                if relevant and not (t.get("CHARGE") or t.get("RUSH")):
                    out.append({"entity_id": c.entity_id, "card_id": c.card_id,
                                "name": name_fn(c.card_id or "", c.card_id or "")})
            return out
        scene["possibly_unmodeled_hand"] = _safe(_unmodeled, [])

    if checker is not None:
        scene["checker"] = {
            "available_mana": _safe(lambda: checker._available_mana(local)),
            "opponent_effective_hp": _safe(checker.get_opponent_effective_hp),
            "overlay_face": _safe(checker.cached_overlay_face),
            "breakdown(pure,minion,weapon,spell,hero_power)": _safe(
                lambda: list(checker.overlay_board_breakdown())
            ),
            "note": _safe(checker.overlay_spell_note),
            "face_stats(max,prob,random,top)": _safe(
                lambda: list(checker.overlay_face_stats())
            ),
            "red_prompt": _safe(checker.overlay_red_prompt_ok),
            "calc_ms": _safe(checker.overlay_calc_elapsed_ms),
            "timed_out": _safe(lambda: bool(getattr(checker, "_lethal_timed_out", False))),
            "combo_lines": _safe(checker.overlay_combo_display_lines),
        }
    return scene


def _anonymize_json_text(text: str, gs: "GameState") -> str:
    for pid, name in (getattr(gs, "player_names", {}) or {}).items():
        if name and "UNKNOWN" not in str(name).upper():
            placeholder = LOCAL_PLACEHOLDER if pid == gs.local_player_id else OPPONENT_PLACEHOLDER
            text = text.replace(str(name), placeholder)
    return text


def _write_game_log_and_scene(gs, power_parser, checker, stamp: str, *, scene=None):
    """写 game_<stamp>.log（仅本局、已匿名）与 scene_<stamp>.json；返回 (game_log, scene_path, scene)。"""
    out_dir = miss_reports_dir()
    log_path = getattr(power_parser, "log_file", None) or ""
    lines = anonymize_lines(trim_current_game_lines(str(log_path)), gs)
    game_log: Optional[Path] = None
    if lines:
        game_log = out_dir / f"game_{stamp}.log"
        game_log.write_text("".join(lines), encoding="utf-8")
    if scene is None:
        scene = build_scene_snapshot(gs, checker)
    scene_path = out_dir / f"scene_{stamp}.json"
    text = _anonymize_json_text(json.dumps(scene, ensure_ascii=False, indent=2, default=str), gs)
    scene_path.write_text(text, encoding="utf-8")
    return game_log, scene_path, scene


def _local_won_or_opponent_dead(gs: "GameState") -> bool:
    local, opp = gs.local_player_id, gs.opponent_player_id
    if local is None or opp is None:
        return True  # 无法判断时不报
    if _entity_playstate_in(gs.get_hero(local), ("WON", 4)) or _any_player_entity_playstate(gs, local, ("WON", 4)):
        return True
    for values in (("CONCEDED", 8), ("LOST", 5)):
        if _entity_playstate_in(gs.get_hero(opp), values) or _any_player_entity_playstate(gs, opp, values):
            return True
    hero = gs.get_hero(opp)
    return hero is not None and int(getattr(hero, "current_health", 1) or 0) <= 0


def write_false_lethal_report(
    gs: "GameState",
    power_parser: "PowerLogParser",
    checker=None,
    *,
    prompt_scene: Dict[str, Any],
    prompt_info: Dict[str, Any],
) -> Path:
    """疑似误报：本回合浮层提示斩杀，但回合结束时对手仍存活。

    写 game_*.log（本局、已匿名）+ scene_*.json（提示那一刻的现场）+ scene_*_end.json（回合结束时）
    + miss_*.json(pending)，和「报漏」一样放进 lethal_misses。
    """
    out_dir = miss_reports_dir()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    game_log, scene_path, _ = _write_game_log_and_scene(gs, power_parser, checker, stamp, scene=prompt_scene)
    end_scene = build_scene_snapshot(gs, checker)
    end_path = out_dir / f"scene_{stamp}_end.json"
    end_path.write_text(
        _anonymize_json_text(json.dumps(end_scene, ensure_ascii=False, indent=2, default=str), gs),
        encoding="utf-8",
    )
    opp = gs.get_hero(gs.opponent_player_id) if gs.opponent_player_id is not None else None
    opp_left = None
    if opp is not None:
        opp_left = int(getattr(opp, "current_health", 0) or 0) + int(opp.tags.get("ARMOR", 0) or 0)
    verdict = "⚠️ 疑似误报：提示斩杀，但本回合未获胜"
    prob = prompt_info.get("prob")
    diagnosis = (
        f"回合 {prompt_info.get('turn')} | 提示时场攻 {prompt_info.get('face')} vs 对手有效血 "
        f"{prompt_info.get('opp_hp')}"
        + (f" | 斩杀概率 {float(prob):.0%}" if prob is not None else "")
        + f" | 路线: {prompt_info.get('note') or '-'} | 回合结束时对手剩 {opp_left}"
    )
    path = out_dir / f"miss_{stamp}.json"
    payload = MissReport(
        status="pending",
        created_at=datetime.now().isoformat(timespec="seconds"),
        log_path="",  # 不记录本机原始日志路径
        runtime_prompted=True,
        prompted_before_action=bool(prompt_info.get("before_action")),
        local_won=False,
        end_type="疑似误报",
        verdict=verdict,
        note="",
        last_sample=dict(prompt_info),
        diagnosis=diagnosis,
        report_path=str(path),
        game_log=str(game_log) if game_log else "",
        scene=str(scene_path),
    )
    path.write_text(json.dumps(asdict(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    _write_pending_queue(out_dir, path, verdict, diagnosis)
    print(f"[误报审计] {verdict} | {diagnosis} | 已保存 {path.name}")
    return path


def write_manual_report(
    gs: "GameState",
    power_parser: "PowerLogParser",
    checker=None,
    *,
    note: str = "",
) -> Path:
    """「报漏」按钮：写 game_*.log（仅本局、已匿名）+ scene_*.json + miss_*.json(pending)。"""
    out_dir = miss_reports_dir()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    game_log, scene_path, scene = _write_game_log_and_scene(gs, power_parser, checker, stamp)

    chk = scene.get("checker", {}) if isinstance(scene.get("checker"), dict) else {}
    verdict = "🙋 手动上报：玩家认为有斩杀，浮层未提示"
    diagnosis = (
        f"回合 {scene.get('turn')} | 浮层场攻 {chk.get('overlay_face')} vs 对手有效血 "
        f"{chk.get('opponent_effective_hp')} | {chk.get('note') or ''}"
        + (f" | 可能未建模: {[c['name'] for c in scene.get('possibly_unmodeled_hand') or []]}"
           if scene.get("possibly_unmodeled_hand") else "")
        + (f" | 备注: {note}" if note else "")
    )
    path = out_dir / f"miss_{stamp}.json"
    payload = MissReport(
        status="pending",
        created_at=datetime.now().isoformat(timespec="seconds"),
        log_path="",  # 不记录本机原始日志路径
        runtime_prompted=bool(chk.get("red_prompt")) if chk.get("red_prompt") is True else False,
        prompted_before_action=False,
        local_won=False,
        end_type="手动上报",
        verdict=verdict,
        note=note,
        diagnosis=diagnosis,
        report_path=str(path),
        game_log=str(game_log) if game_log else "",
        scene=str(scene_path),
    )
    path.write_text(json.dumps(asdict(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    _write_pending_queue(out_dir, path, verdict, diagnosis)
    return path

