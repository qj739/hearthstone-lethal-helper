#!/usr/bin/env python3
"""斩杀计算与日志解析并发：计算途中局面被改时不得拼出「旧局面 + 新血量」的误报。

2026-12-29 实战：死亡缠绕后（7 费、两张地狱烈焰、对手 10 血）开始算，算到一半打出地狱烈焰，
解析线程把对手改成 7 血；模拟里那张地狱烈焰又算了 3 点打脸 → 「8 打 7、100%」误报变红。
"""
import contextlib
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hdt_python.power_parser import GameState, PowerLogParser  # noqa: E402
from hdt_python.lethal_checker import LethalChecker  # noqa: E402
from test_arena_gap_2026_12 import _gs, _ready  # noqa: E402

_GS = "D 22:11:00.0000000 GameState.DebugPrintPower() - "
_PTL = "D 22:11:00.0000000 PowerTaskList.DebugPrintPower() - "


def _feed(parser, line):
    with contextlib.redirect_stdout(io.StringIO()):
        parser.process_line(line)


# ---------------------------------------------------------------- 解析器：版本号 / 动作结算中
def test_parser_version_and_block_depth():
    gs = GameState()
    p = PowerLogParser("", gs)
    v0 = gs.state_version
    _feed(p, _GS + "BLOCK_START BlockType=PLAY Entity=[entityName=地狱烈焰 id=27 zone=HAND zonePos=2 cardId=CORE_CS2_062 player=1] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ")
    assert gs.state_version == v0 + 1
    assert gs.gs_block_depth == 1 and not gs.power_settled()
    _feed(p, _GS + "    BLOCK_START BlockType=POWER Entity=[entityName=地狱烈焰 id=27 zone=HAND zonePos=2 cardId=CORE_CS2_062 player=1] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1")
    assert gs.gs_block_depth == 2
    _feed(p, _GS + "    BLOCK_END")
    assert gs.gs_block_depth == 1 and not gs.power_settled()
    _feed(p, _GS + "BLOCK_END")
    assert gs.gs_block_depth == 0 and gs.power_settled()


def test_parser_power_tasklist_does_not_bump_version():
    """动画侧滞后重放（PowerTaskList）不算局面变化，否则动画期间会一直作废结果。"""
    gs = GameState()
    p = PowerLogParser("", gs)
    v0 = gs.state_version
    _feed(p, _PTL + "BLOCK_START BlockType=PLAY Entity=[entityName=x id=27 zone=HAND zonePos=2 cardId=CORE_CS2_062 player=1] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ")
    _feed(p, _PTL + "BLOCK_END")
    assert gs.state_version == v0 and gs.gs_block_depth == 0


def test_unclosed_block_settles_after_quiet_period():
    """日志缺 BLOCK_END 时，安静一段时间后也视为稳定，不能永远不算。"""
    gs = GameState()
    gs.gs_block_depth = 1
    gs.last_gs_line_ts = time.monotonic() - 5.0
    assert gs.power_settled(quiet_sec=1.0)


# ---------------------------------------------------------------- 斩杀计算器：血线与场攻同一时刻
def test_red_threshold_uses_hp_from_calc_start():
    gs = _gs(10, mana=0)
    _ready(gs, 10, 8, 8)
    lc = LethalChecker(gs)
    lc.overlay_board_face_damage()
    assert not lc.overlay_red_prompt_ok()  # 8 打 10
    # 解析线程在算完之后结算了下一个动作（对手掉到 7），但场攻还没重算
    gs.get_entity(2).damage = 23
    assert not lc.overlay_red_prompt_ok(), "不能拿旧场攻去比新血量"
    lc.overlay_board_face_damage()  # 重算后按新局面：8 打 7
    assert lc.overlay_red_prompt_ok()


# ---------------------------------------------------------------- tracker：作废中途被改的结果
class _FakeOverlay:
    is_user_closed = False

    def set_text(self, *_a, **_k):
        pass


def _tracker(gs):
    import hdt_tracker

    t = object.__new__(hdt_tracker.HearthstoneTracker)
    t.overlay = _FakeOverlay()
    t.combo_overlay = None
    t._replay_ready = True
    t._was_local_turn = True
    t._overlay_dirty = False
    t.game_state = gs
    t.lethal_checker = LethalChecker(gs)
    t.miss_auditor = type("A", (), {
        "on_local_turn_start": lambda *a, **k: None,
        "on_local_turn_end": lambda *a, **k: None,
        "wants_prompt_scene": lambda *a, **k: False,
        "note_overlay": lambda *a, **k: None,
    })()
    t._is_match_active = lambda: True
    t._ensure_player_detected = lambda: True
    t.updates = []
    t._update_overlay = lambda *a, **k: t.updates.append((a, k))
    t.last_lethal_check = False
    return t


def test_tracker_discards_result_when_state_changes_mid_calc():
    gs = _gs(7, mana=0)
    _ready(gs, 10, 8, 8)
    t = _tracker(gs)
    real = t.lethal_checker.calculate_lethal_potential

    def racing(*a, **k):
        out = real(*a, **k)
        gs.state_version += 1  # 模拟：计算途中解析线程处理了新日志
        return out

    t.lethal_checker.calculate_lethal_potential = racing
    t._refresh_overlay()
    assert t.updates == [] and t._overlay_dirty, "途中局面变了：不得用这次结果刷新浮层"
    t.lethal_checker.calculate_lethal_potential = real
    t._overlay_dirty = False
    t._refresh_overlay()
    assert len(t.updates) == 1, "局面稳定后正常刷新"


def test_tracker_waits_while_action_resolving():
    gs = _gs(7, mana=0)
    _ready(gs, 10, 8, 8)
    t = _tracker(gs)
    gs.gs_block_depth = 1
    gs.last_gs_line_ts = time.monotonic()
    t._refresh_overlay()
    assert t.updates == [] and t._overlay_dirty
