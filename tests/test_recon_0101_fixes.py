#!/usr/bin/env python3
"""2027-01-01 手动上报漏斩：

1. 火羽凤凰 + 淤泥桶：对手 4 血 2 甲，敌方 6 血随从。「生命值最低的敌人」只比生命不含护甲，
   淤泥桶打英雄（旧版按 4+2=6 与随从并列，保守算成打随从 → 只算出 4 伤）。
2. 禁忌之果（品尝罪孽）：消耗所有法力，本回合英雄获得等量攻击力。
3. 戈霍恩 BE_287：逐点偷取生命值最低的敌人的生命值（不是伤害，护甲挡不住）。

对账（12/31 ~ 01/01 日志）：
4. 风怒突袭随从当回合可攻击两次（泰坦猛击者第二刀被判成不能攻击）。
5. 黑暗之赐「活体梦魇」：打出时召唤一个 2/2 复制（冥狱之犬的复制仍 +4 攻）。
6. 纯净龙巢等 UNTOUCHABLE 友方随从不吃群体增益（栽培）。
7. 末世之兆「摧毁敌方牌库顶的五张牌」不是消灭随从。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_arena_gap_2026_12 import _gs, _lethal, _ready  # noqa: E402
from test_spell_board import _hand_minion, _hand_spell, _minion  # noqa: E402

import hdt_python.black_empire_p0  # noqa: E402,F401


def _armor(gs, armor):
    gs.get_entity(2).tags["ARMOR"] = armor


# ---------------------------------------------------------------- 生命值最低（不含护甲）

def test_phoenix_plus_sludge_barrel_ignores_armor_for_lowest():
    """实战 T19：对手 4 血 2 甲，辛达苟萨 6/6；火羽凤凰 3 + 淤泥桶 4 = 7 ≥ 6。"""
    gs = _gs(4, mana=10)
    _armor(gs, 2)
    _minion(gs, 20, 2, 6, 6, card_id="M20")
    _hand_minion(gs, 30, 1, 3, 4, 4, card_id="CORE_UNG_084")
    _hand_spell(gs, 31, 1, "WW_044t", 3)
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)


def test_sludge_barrel_alone_hits_hero_with_lower_health_despite_armor():
    """4 血 5 甲 vs 6 血随从：淤泥桶仍打英雄（4 < 6），有效血 9 → 打掉 4。"""
    gs = _gs(4, mana=3)
    _armor(gs, 5)
    _minion(gs, 20, 2, 1, 6, card_id="M20")
    _hand_spell(gs, 31, 1, "WW_044t", 3)
    face, _ = _lethal(gs)
    assert face == 4, face


def test_sludge_barrel_hits_lower_minion():
    """随从 3 血 < 英雄 4 血：淤泥桶打随从，不打脸。"""
    gs = _gs(4, mana=3)
    _minion(gs, 20, 2, 1, 3, card_id="M20")
    _hand_spell(gs, 31, 1, "WW_044t", 3)
    face, _ = _lethal(gs)
    assert face == 0, face


# ---------------------------------------------------------------- 禁忌之果

def test_forbidden_fruit_hero_attack_equals_mana():
    gs = _gs(7, mana=7)
    _hand_spell(gs, 30, 1, "YOG_529", 0)
    face, prob = _lethal(gs)
    assert face == 7 and prob >= 0.95, (face, prob)


def test_forbidden_fruit_after_other_cards_uses_leftover_mana():
    """先打 3 费冲锋 3/1，再吃果子拿剩余 7 点攻击：3 + 7 = 10。"""
    gs = _gs(10, mana=10)
    _hand_minion(gs, 31, 1, 3, 1, 3, card_id="CHG31", charge=True)
    _hand_spell(gs, 30, 1, "YOG_529", 0)
    face, _ = _lethal(gs)
    assert face == 10, face


def test_forbidden_fruit_useless_without_mana():
    gs = _gs(5, mana=0)
    _hand_spell(gs, 30, 1, "YOG_529", 0)
    face, _ = _lethal(gs)
    assert face == 0, face


def test_forbidden_fruit_useless_when_hero_frozen():
    gs = _gs(5, mana=5)
    gs.get_entity(1).tags["FROZEN"] = 1
    _hand_spell(gs, 30, 1, "YOG_529", 0)
    face, _ = _lethal(gs)
    assert face == 0, face


# ---------------------------------------------------------------- 戈霍恩

def _ghuun(gs, eid, steal, cost=8):
    g = _hand_minion(gs, eid, 1, 9, 1, cost, card_id="BE_287")
    g.tags["TAG_SCRIPT_DATA_NUM_1"] = steal
    g.tags["BATTLECRY"] = 1
    return g


def test_ghuun_steals_through_minion_then_hero():
    """实战 T24：库区守卫 2 血先被偷死，再偷英雄 6 血 → 斩杀（偷取总量 19）。"""
    gs = _gs(6, mana=9)
    _minion(gs, 20, 2, 1, 2, card_id="BE_151")
    _ghuun(gs, 30, 19)
    face, prob = _lethal(gs)
    assert face >= 6 and prob >= 0.95, (face, prob)


def test_ghuun_ignores_armor():
    """3 血 10 甲：偷取 3 点生命即死亡，护甲不挡。"""
    gs = _gs(3, mana=8)
    _armor(gs, 10)
    _ghuun(gs, 30, 6)
    face, _ = _lethal(gs)
    assert face >= 13, face


def test_ghuun_not_enough_steal():
    """偷取 6：5 血随从吃 5 点后英雄只剩 1 点被偷（8 血英雄不死）。"""
    gs = _gs(8, mana=8)
    _minion(gs, 20, 2, 1, 5, card_id="M20")
    _ghuun(gs, 30, 6)
    face, _ = _lethal(gs)
    assert face < 8, face


def test_ghuun_counts_blood_runes_played_earlier_in_line():
    """线内先打吞噬（2 个鲜血符文）：手牌标签还没涨，模拟须自己 +2 → 偷 8 斩 8 血。"""
    gs = _gs(8, mana=10)
    _ghuun(gs, 30, 6, cost=4)
    s = _hand_spell(gs, 31, 1, "CORE_CATA_007", 4)
    s.tags["COST_BLOOD"] = 2
    face, _ = _lethal(gs)
    assert face >= 8, face


def test_ghuun_without_rune_cards_uses_tag_only():
    gs = _gs(8, mana=10)
    _ghuun(gs, 30, 6, cost=4)
    face, _ = _lethal(gs)
    assert face == 6, face


# ---------------------------------------------------------------- 对账修复

def test_windfury_rush_second_attack_on_play_turn():
    """泰坦猛击者刚下场突袭已攻击一次，还有第二刀：打死 1/1 嘲讽后 5/5 打脸 5。"""
    gs = _gs(5, mana=0)
    t = _ready(gs, 10, 6, 4, card_id="BE_733")
    t.tags.update({"NUM_TURNS_IN_PLAY": 0, "JUST_PLAYED": 1, "RUSH": 1, "WINDFURY": 1,
                   "NUM_ATTACKS_THIS_TURN": 1, "EXHAUSTED": 0})
    _ready(gs, 11, 5, 5)
    _minion(gs, 20, 2, 1, 1, taunt=True, card_id="M20")
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def _nightmare(gs, minion, gift_eid):
    enc = gs.get_entity(gift_eid)
    enc.cardtype = "ENCHANTMENT"
    enc.card_id = "EDR_100t5e"
    enc.controller = 1
    enc.tags.update({"ATTACHED": minion.entity_id, "CARDTYPE": "ENCHANTMENT", "ZONE": "PLAY"})
    minion.tags["HAS_DARK_GIFT"] = gift_eid


def test_living_nightmare_helhound_copy_clears_second_taunt():
    """冥狱之犬 6/5 突袭 + 活体梦魇复制 6/2 突袭，各解一个 1/6 嘲讽，5/5 打脸 5。"""
    gs = _gs(5, mana=4)
    _ready(gs, 11, 5, 5)
    _minion(gs, 20, 2, 1, 6, taunt=True, card_id="M20")
    _minion(gs, 21, 2, 1, 6, taunt=True, card_id="M21")
    h = _hand_minion(gs, 30, 1, 2, 5, 4, card_id="TTN_713", rush=True)
    _nightmare(gs, h, 31)
    face, prob = _lethal(gs)
    assert face >= 5 and prob >= 0.95, (face, prob)


def test_helhound_without_nightmare_cannot_clear_two_taunts():
    gs = _gs(5, mana=4)
    _ready(gs, 11, 5, 5)
    _minion(gs, 20, 2, 1, 6, taunt=True, card_id="M20")
    _minion(gs, 21, 2, 1, 6, taunt=True, card_id="M21")
    _hand_minion(gs, 30, 1, 2, 5, 4, card_id="TTN_713", rush=True)
    face, _ = _lethal(gs)
    assert face < 5, face


def test_cultivation_skips_untouchable_minion():
    from hdt_python.spell_board import get_board_spell_def

    defn = get_board_spell_def("TTN_954")
    assert defn is not None
    fighters = [
        {"kind": "minion", "entity_id": 1, "atk": 2, "health": 2, "attacks_left": 1},
        {"kind": "minion", "entity_id": 2, "atk": 0, "health": 1, "attacks_left": 0,
         "untouchable": True},
    ]
    defn.apply([], fighters, mult=1, enemy_shield=False)
    assert [(u["atk"], u["health"]) for u in fighters] == [(4, 4), (0, 1)]


def test_omen_of_the_end_is_not_minion_destroy():
    from hdt_python import arena_season_bulk as ab

    cards, _zh = ab._load_cards()
    assert ab._classify_battlecry(cards["END_035"]["text"]).kind == "noop"
    # 真正消灭随从的战吼不受影响
    assert ab._classify_battlecry(cards["TOY_829"]["text"]).kind != "noop"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
