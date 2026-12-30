#!/usr/bin/env python3
"""对手牌库空时，下回合斩杀预览应把疲劳单独加进场攻总和并显示。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.lethal_checker import LethalChecker
from hdt_python.power_parser import GameState


def _hero(gs, eid, pid, *, dmg=0):
    h = gs.get_entity(eid)
    h.cardtype = "HERO"
    h.controller = pid
    h.health = 30
    h.damage = dmg
    h.tags["DAMAGE"] = dmg
    h.tags["ARMOR"] = 0
    gs.hero_entity_ids[pid] = eid
    return h


def _player(gs, eid, pid, *, fatigue=0):
    p = gs.get_entity(eid)
    p.cardtype = "PLAYER"
    p.controller = pid
    p.tags["FATIGUE"] = fatigue
    gs.player_ids[eid] = pid
    gs.player_names[pid] = f"Player{pid}"
    return p


def test_opponent_turn_fatigue_added_to_face():
    """对方回合：牌库空、已疲3 → 下次疲4；场攻12+疲4=16，对手15血应判下回合斩。"""
    gs = GameState()
    gs.local_player_id = 2
    gs.opponent_player_id = 1
    gs.active_player_id = 1
    _hero(gs, 10, 2)
    _hero(gs, 20, 1, dmg=15)
    _player(gs, 5, 1, fatigue=3)

    lc = LethalChecker(gs)
    assert lc._opponent_deck_count() == 0
    assert lc._opponent_fatigue_counter() == 3
    assert lc._opponent_upcoming_fatigue_damage() == 4
    assert lc._lethal_threshold_hp() == 15
    assert lc._lethal_search_threshold_hp() == 11

    lc._reset_overlay_board_breakdown(12, 12, 0, 12)
    assert lc.overlay_fatigue_face() == 4
    assert lc.cached_overlay_face() == 16
    assert lc.overlay_display_face() == 16
    assert lc.overlay_red_prompt_ok(opp_lethal_now=False) is True


def test_opponent_turn_fatigue_zero_means_next_is_one():
    """牌库空但尚未疲劳：下一次为 1。"""
    gs = GameState()
    gs.local_player_id = 2
    gs.opponent_player_id = 1
    gs.active_player_id = 1
    _hero(gs, 10, 2)
    _hero(gs, 20, 1, dmg=20)
    _player(gs, 5, 1, fatigue=0)

    lc = LethalChecker(gs)
    assert lc._opponent_upcoming_fatigue_damage() == 1
    lc._reset_overlay_board_breakdown(9, 9, 0, 9)
    assert lc.overlay_fatigue_face() == 1
    assert lc.cached_overlay_face() == 10


def test_local_turn_fatigue_counted_for_end_turn_lethal():
    """我方回合：结束回合后对方抽牌疲劳应计入（最强音+疲劳等）。"""
    gs = GameState()
    gs.local_player_id = 2
    gs.opponent_player_id = 1
    gs.active_player_id = 2
    _hero(gs, 10, 2)
    _hero(gs, 20, 1, dmg=21)  # 9 血
    _player(gs, 5, 1, fatigue=3)

    lc = LethalChecker(gs)
    assert lc._opponent_upcoming_fatigue_damage() == 4
    assert lc._lethal_threshold_hp() == 9
    assert lc._lethal_search_threshold_hp() == 5

    lc._reset_overlay_board_breakdown(6, 0, 6, 6)
    assert lc.overlay_fatigue_face() == 4
    assert lc.cached_overlay_face() == 10
    assert lc.overlay_red_prompt_ok(opp_lethal_now=False) is True


def test_opponent_turn_with_cards_in_deck_no_fatigue():
    """牌库未空时不计入疲劳。"""
    gs = GameState()
    gs.local_player_id = 2
    gs.opponent_player_id = 1
    gs.active_player_id = 1
    _hero(gs, 10, 2)
    _hero(gs, 20, 1, dmg=15)
    _player(gs, 5, 1, fatigue=3)
    card = gs.get_entity(30)
    card.controller = 1
    card.zone = "DECK"
    card.tags["ZONE"] = "DECK"
    card.tags["CONTROLLER"] = 1

    lc = LethalChecker(gs)
    assert lc._opponent_deck_count() == 1
    assert lc._opponent_upcoming_fatigue_damage() == 0
    assert lc._lethal_threshold_hp() == 15
    lc._reset_overlay_board_breakdown(12, 12, 0, 12)
    assert lc.overlay_fatigue_face() == 0
    assert lc.cached_overlay_face() == 12


def test_opponent_deck_count_stable_while_entities_grow():
    """牌库计数遍历前快照实体列表，模拟期间新增实体不影响本次计数。"""
    gs = GameState()
    gs.local_player_id = 2
    gs.opponent_player_id = 1
    gs.active_player_id = 1
    _hero(gs, 10, 2)
    _hero(gs, 20, 1, dmg=15)
    _player(gs, 5, 1, fatigue=3)
    card = gs.get_entity(30)
    card.controller = 1
    card.zone = "DECK"
    card.tags["ZONE"] = "DECK"
    card.tags["CONTROLLER"] = 1

    lc = LethalChecker(gs)
    assert lc._opponent_deck_count() == 1
    gs.get_entity(9000)
    gs.get_entity(9001)
    assert lc._opponent_deck_count() == 1


if __name__ == "__main__":
    test_opponent_turn_fatigue_added_to_face()
    test_opponent_turn_fatigue_zero_means_next_is_one()
    test_local_turn_fatigue_counted_for_end_turn_lethal()
    test_opponent_turn_with_cards_in_deck_no_fatigue()
    test_opponent_deck_count_stable_while_entities_grow()
    print("OK opponent fatigue lethal")
