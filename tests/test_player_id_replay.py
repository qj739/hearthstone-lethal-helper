#!/usr/bin/env python3
"""回归：新局不沿用上一局 PlayerID 映射；回放含 CREATE_GAME 前 DebugPrintGame 前缀。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, find_last_game_replay_start, PowerLogParser


def test_begin_new_game_clears_stale_player_names():
    gs = GameState()
    gs.player_names = {2: "鸡哥在线#5240"}
    gs.local_player_id = 2
    gs.begin_new_game()
    assert gs.player_names == {}
    assert gs.local_player_id is None


def test_stale_names_not_used_after_new_game():
    import os

    os.environ["HS_PLAYER_NAME"] = "鸡哥在线#5240"
    gs = GameState()
    gs.player_names = {2: "鸡哥在线#5240"}
    gs.begin_new_game()
    p = PowerLogParser("dummy", gs)
    p.reconcile_local_player()
    assert gs.local_player_id is None
    assert gs.player_names == {}


if __name__ == "__main__":
    test_begin_new_game_clears_stale_player_names()
    test_stale_names_not_used_after_new_game()
