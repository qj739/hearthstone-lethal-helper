#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""废料清除者：牌库底毁桶（WW_042）不可靠，不计入回合结束斩杀。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.end_turn_board import END_TURN_BY_CARD


def test_waste_remover_end_turn_not_registered():
    """牌库底淤泥不可靠，WW_042 不计入回合结束斩杀。"""
    assert "WW_042" not in END_TURN_BY_CARD


if __name__ == "__main__":
    test_waste_remover_end_turn_not_registered()
    print("OK no WW_042 end turn")
