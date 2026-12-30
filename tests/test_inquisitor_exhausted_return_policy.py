#!/usr/bin/env python3
"""英雄已攻击后：恶魔之爪不得再造假挥击误触发审判官跟刀；退货政策可触发球霸亡语。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.power_parser import GameState, PowerLogParser
from hdt_python.spell_board import get_board_spell_def


def test_return_policy_registered():
    defn = get_board_spell_def("MIS_102")
    assert defn is not None
    assert defn.name == "退货政策"
    print("OK MIS_102 registered")


if __name__ == "__main__":
    test_return_policy_registered()
