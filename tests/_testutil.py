"""测试共用工具。"""


def fill_deck(gs, pid, n: int = 5, *, base_eid: int = 90000) -> None:
    """给玩家放 n 张牌库占位牌。

    合成场面默认没有 DECK 实体，会被当成「牌库已空」，从而把对手下次抽牌的
    疲劳伤害算进斩杀（见 LethalChecker._opponent_upcoming_fatigue_damage）。
    不测疲劳的用例应调用本函数，避免伤害莫名 +1。
    """
    start = base_eid + int(pid) * 100
    for i in range(n):
        e = gs.get_entity(start + i)
        e.controller = pid
        e.zone = "DECK"
        e.card_id = f"DECK_{pid}_{i}"
        e.tags["ZONE"] = "DECK"
