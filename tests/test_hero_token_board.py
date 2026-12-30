#!/usr/bin/env python3
"""HERO_11bpt 等英雄技能衍生物不应被当成英雄/武器场攻。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import Entity, PowerLogParser, GameState


def test_hero_power_token_not_hero():
    ghoul = Entity(entity_id=115, card_id="HERO_11bpt")
    ghoul.cardtype = "MINION"
    ghoul.atk = 1
    ghoul.health = 1
    ghoul.tags = {"ZONE": "PLAY", "CONTROLLER": 1}
    assert not ghoul.is_hero

    power = Entity(entity_id=65, card_id="HERO_11bp")
    power.cardtype = "HERO_POWER"
    assert not power.is_hero

    hero = Entity(entity_id=64, card_id="HERO_11")
    hero.cardtype = "HERO"
    assert hero.is_hero

    alt = Entity(entity_id=66, card_id="HERO_03a")
    alt.cardtype = "HERO"
    assert alt.is_hero


if __name__ == "__main__":
    test_hero_power_token_not_hero()
    print("test_hero_token_board: OK")
