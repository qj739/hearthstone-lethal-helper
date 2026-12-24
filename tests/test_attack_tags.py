#!/usr/bin/env python3
"""测试攻击力读取：以 ATK 为准，不读含义不明的 tag 479；无 ATK 时 4472 兜底。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.board_damage import (
    effective_attack_from_tags,
    hand_minion_attack,
    _std_attack,
)
from hdt_python.power_parser import Entity


def test_atk_over_stale_479():
    """发现等场景：479 滞后时仍以 ATK 为准。"""
    tags = {"ATK": 6, "4472": 6, "479": 1}
    assert effective_attack_from_tags(tags) == 6


def test_hand_prefers_atk_over_stale_high_479():
    """橱窗看客等：手牌 ATK=6 已变身材，479=8 残留牌面时读 6。"""
    e = Entity(entity_id=1, cardtype="MINION")
    e.zone = "HAND"
    e.tags = {"ZONE": "HAND", "ATK": 6, "479": 8, "4472": 6, "HEALTH": 5}
    e.atk = 8  # 属性可能仍残留
    assert hand_minion_attack(e) == 6


def test_spawn_before_479_set():
    """479 尚未写入时，回退 ATK。"""
    tags = {"ATK": 5, "4472": 0}
    assert effective_attack_from_tags(tags) == 5


def test_zero_attack_deathrattle_stale_4472():
    """0 攻随从（亡语召唤 5/5）：ATK=0 时不应被 4472=5 覆盖。"""
    tags = {"ATK": 0, "4472": 5, "479": 0, "TAG_SCRIPT_DATA_NUM_1": 5}
    assert effective_attack_from_tags(tags) == 0


def test_479_ignored_when_atk_present():
    """0 攻武器（魔法智慧之球）：479 被写成耐久 3 时仍按 ATK=0。"""
    tags = {"ATK": 0, "479": 3}
    assert effective_attack_from_tags(tags) == 0


def test_479_alone_not_read_as_attack():
    """只有 479、没有 ATK/4472：不把 479 当攻击力。"""
    tags = {"479": 8}
    assert effective_attack_from_tags(tags) == 0


def test_atk_wins_over_higher_479():
    """ATK=4、479=6：以 ATK 为准（479 不在公开 GameTag 枚举里，常为残留值）。"""
    tags = {"ATK": 4, "479": 6, "4472": 4}
    assert effective_attack_from_tags(tags) == 4


def test_entity_sync_after_tag_change():
    e = Entity(entity_id=1, cardtype="MINION")
    e.tags = {"ATK": 6, "4472": 6, "479": 6}
    e.sync_attack_from_tags()
    assert e.atk == 6
    e.tags["479"] = 1
    e.sync_attack_from_tags()
    assert e.atk == 6
    assert _std_attack(e) == 6


if __name__ == "__main__":
    test_atk_over_stale_479()
    test_hand_prefers_atk_over_stale_high_479()
    test_spawn_before_479_set()
    test_zero_attack_deathrattle_stale_4472()
    test_479_ignored_when_atk_present()
    test_479_alone_not_read_as_attack()
    test_atk_wins_over_higher_479()
    test_entity_sync_after_tag_change()
    print("all passed")
