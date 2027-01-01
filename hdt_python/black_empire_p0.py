# black_empire_p0.py — 黑帝国王朝（BE_）竞技场斩杀接入
#
# Patch 37.0 扩展 Reign of the Black Empire（套装 BE，135 可收藏）。
# 批量：法术/战吼/突袭/武器/地标；关键直伤与召唤线给精确覆盖。

from __future__ import annotations

import re
from copy import deepcopy
from typing import Dict, List

from .arena_season_bulk import (
    _SpellSpec,
    _summon_bc_body,
    _load_cards,
    _card_text,
    _register_spells,
    _register_battlecries,
    _register_rush_cards,
    _register_weapons,
    _register_combos,
    _register_deathrattles,
    _register_end_turn,
    _BC_OVERRIDES,
    _SPELL_OVERRIDES,
    _log,
)
from .location_board import _register_location
from .spell_board import (
    BoardSpellDef,
    SpellApplyResult,
    _apply_all_enemies_damage,
    _apply_best_minion_damage,
    _apply_buff_to_spell_target,
    _apply_optimal_single_target_damage,
    _apply_random_enemy_hits,
    _apply_random_split_damage,
    _merge_spell_result,
    _register,
    _summon_friendly_fighter,
    hand_effect_active,
    scaled_spell_damage as _sd,
)
from .spell_p0_remove import _apply_optimal_destroy_enemy

_REGISTERED = False

# ── 精确覆盖（自动分类不准时）────────────────────────────────

_BE_SPELL_OVERRIDES: Dict[str, _SpellSpec] = {
    # 暗影之舞：对所有未受伤敌人 1 伤（v1 按全敌人）
    "BE_071": _SpellSpec("all_enemies", 1, note="未受伤敌人v1全敌"),
    # 星界坠雨：随机敌方随从 2 伤×5
    "BE_258": _SpellSpec("random_enemy_minion_hits", 2, amount2=5, uses_random=True),
    # 烈焰震击：两个不同敌人各 2
    "BE_302": _SpellSpec(
        "random_distinct_enemy_hits", 2, amount2=2, uses_random=True, note="两敌人各2",
    ),
    # 古言术：笞 — 随机敌人 3（下一暗影重复 v1 单次）
    "BE_223": _SpellSpec("random_enemy_hits", 3, amount2=1, uses_random=True),
    # 阳炎清算：敌方随从 AOE 1
    "BE_153": _SpellSpec("enemy_aoe", 1),
    # 起源大厅：吸血 8 点分摊
    "BE_183": _SpellSpec("random_split_enemies", 8, uses_random=True),
    # 凶煞降临：消灭随从
    "BE_325": _SpellSpec("destroy_enemy"),
    # 力量展现：3 伤 / 有护甲则消灭 → v1 3 伤随从
    "BE_559": _SpellSpec("minion_direct", 3, note="护甲消灭v1仅3伤"),
    # 重塑之砧：英雄 +4 攻（耗护甲）
    "BE_042": _SpellSpec("hero_attack", 4, note="耗护甲v1仍+攻"),
    # 虚渺延火：3 直伤
    "BE_854": _SpellSpec("face_direct", 3),
    # 饥渴洞窟：吸血 2 直伤
    "BE_877": _SpellSpec("face_direct", 2),
    # 其余发现/过牌/拼装/延迟仪式
    "BE_005": _SpellSpec("noop", note="延迟仪式"),
    "BE_085": _SpellSpec("noop", note="延迟召唤"),
    "BE_087": _SpellSpec("noop", note="守卫+拼装"),
    "BE_094": _SpellSpec("noop", note="增益"),
    "BE_114": _SpellSpec("noop", note="拼装"),
    "BE_142": _SpellSpec("noop", note="数字=剩余法力"),
    "BE_146": _SpellSpec("noop", note="光环3回合"),
    "BE_154": _SpellSpec("noop", note="抽牌变形"),
    "BE_201": _SpellSpec("noop", note="冻结+召唤"),
    "BE_208": _SpellSpec("noop", note="抽牌增益"),
    "BE_220": _SpellSpec("noop", note="获取暗影"),
    "BE_221": _SpellSpec("noop", note="抽牌减费"),
    "BE_250": _SpellSpec("noop", note="牌库操控"),
    "BE_252": _SpellSpec("noop", note="召唤同费"),
    "BE_257": _SpellSpec("noop", note="拼装"),
    "BE_553": _SpellSpec("noop", note="拼装机械"),
    "BE_555": _SpellSpec("noop", note="发现减费"),
    "BE_571": _SpellSpec("noop", note="拼装亡语"),
    "BE_724": _SpellSpec("noop", note="幼虫"),
    "BE_726": _SpellSpec("noop", note="延迟克苏恩"),
    "BE_740": _SpellSpec("noop", note="拼装嘲讽"),
    "BE_801": _SpellSpec("noop", note="抽牌"),
    "BE_802": _SpellSpec("noop", note="植物亡语"),
    "BE_842": _SpellSpec("noop", note="冻结护甲抽牌"),
    "BE_873": _SpellSpec("noop", note="下回合召唤突袭"),
}

_BE_BC_OVERRIDES: Dict[str, _SpellSpec] = {
    # 鲜血邪魔：残骸 AOE → v1 其他随从 1
    # 石头穴居人：对随从 6 伤
    "BE_994": _SpellSpec("minion_direct", 6),
    # 祖拉玛特的仆从：沉默
    "BE_228": _SpellSpec("noop", note="沉默"),
}

# 自定义 apply（覆盖表 kind 表达不了的）
_CUSTOM_SPELL_IDS = frozenset({
    "BE_222",  # 古言术：现 — 召唤 5/5 吸血
    "BE_265",  # 合围 — 五只 3/1 突袭
    "BE_554",  # 轰炸 — 随机消灭 + 打脸 3；控制机械（发光）重复一次
    "BE_284",  # 冷暗虚空 — 主目标 4 + 相邻 2
    "BE_730",  # 发条群猪 — 两只 1/1 冲锋
    "BE_013t1",  # 克苏恩的愤怒
    "BE_013t2",  # 克苏恩的领域
    "BE_778",  # 凌空守望：两项克苏恩技能
    "BE_086",  # 污亵：全敌 2，手牌最高费再来一次
})
_CUSTOM_BC_IDS = frozenset({
    "BE_732",  # 穿刺者克洛恩 — 友方各对随机敌人造成自身攻击
    "BE_560",  # 指虎乱斗打手 — 冲锋（护甲+4/+4 v1 仅冲锋身材）
    "BE_303",  # 灼拳智者 — 亮边才全敌 4
    "BE_171",  # 威能恐魔 — 亮边才召唤复制
    "BE_151",  # 库区守卫 — 相邻随从 +2/+2
    "BE_287",  # 戈霍恩 — 逐点偷取生命值最低的敌人（不计护甲）
})


def _hand_play_cost(card, gs, player_id) -> int:
    """手牌当前法力值消耗（减费后的 COST）。"""
    from .spell_board import resolve_board_spell_def, spell_effective_cost

    if gs is not None and player_id is not None and resolve_board_spell_def(
        card, gs, player_id,
    ):
        return spell_effective_cost(card, gs, player_id)
    tags = getattr(card, "tags", None) or {}
    raw = tags.get("COST")
    if raw is not None:
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            pass
    return max(0, int(getattr(card, "cost", 0) or 0))


def _blasphemy_repeats(card, gs, player_id, spent) -> bool:
    """本牌是剩余手牌里法力值消耗最高的（并列也算）。"""
    if card is None:
        return False
    if gs is None or player_id is None or not hasattr(gs, "get_hand"):
        return hand_effect_active(card)
    mine = _hand_play_cost(card, gs, player_id)
    my_id = getattr(card, "entity_id", None)
    spent_ids = spent or set()
    for other in gs.get_hand(player_id):
        oid = getattr(other, "entity_id", None)
        if oid is not None and (oid == my_id or oid in spent_ids):
            continue
        if _hand_play_cost(other, gs, player_id) > mine:
            return False
    return True


def _apply_blasphemy(
    t, f, *, mult=1, enemy_shield=False, spell_power=0,
    card=None, gs=None, player_id=None, spent_hand_ids=None, **_kw,
) -> SpellApplyResult:
    """污亵：所有敌人 2 点；若为本牌是手牌中法力最高的，再来一次。"""
    dmg = _sd(2, mult=mult, spell_power=spell_power)
    res = _apply_all_enemies_damage(t, f, dmg, enemy_shield=enemy_shield)
    if not _blasphemy_repeats(card, gs, player_id, spent_hand_ids):
        return res
    shield = False if res.broke_enemy_hero_shield else enemy_shield
    _merge_spell_result(res, _apply_all_enemies_damage(
        t, f, dmg, enemy_shield=shield,
    ))
    return res


def _apply_elder_manifest(t, f, *, mult=1, **_kw) -> SpellApplyResult:
    for _ in range(max(int(mult), 1)):
        _summon_friendly_fighter(f, 5, 5, card_id="BE_222t", lifesteal=True)
    return SpellApplyResult()


def _apply_encircle(t, f, *, mult=1, **_kw) -> SpellApplyResult:
    n = 5 * max(int(mult), 1)
    for _ in range(n):
        _summon_friendly_fighter(f, 3, 1, card_id="BE_265t", rush=True)
    return SpellApplyResult()


def _apply_clockwork_boars(t, f, *, mult=1, **_kw) -> SpellApplyResult:
    for _ in range(2 * max(int(mult), 1)):
        _summon_friendly_fighter(f, 1, 1, card_id="BE_730t", charge=True)
    return SpellApplyResult()


def _apply_cthun_wrath(
    t, f, *, mult=1, enemy_shield=False, rng=None, **_kw,
) -> SpellApplyResult:
    """克苏恩的愤怒：6 点伤害随机分到所有敌人（含英雄）。

    卡牌数据写 7，但实战日志 12 次施放全部是 6 段各 1 点（2026-12-24 ~ 2027-01-01），以日志为准；
    三倍时按 18。
    """
    return _apply_random_split_damage(
        t, f, 6 * max(int(mult), 1),
        enemy_shield=enemy_shield, rng=rng, include_enemy_hero=True,
    )


def _apply_cthun_domain(
    t, f, *, mult=1, rng=None, exclude_ids=(), **_kw,
) -> SpellApplyResult:
    """克苏恩的领域：**随机**使两个其他友方随从 +2/+2（卡牌数据仍写 +2/+3，以实战日志为准）。

    「其他」= 不含技能来源（滑行者巨怪 / 子嗣的身材、场上的克苏恩），由 exclude_ids 传入。
    - 有 rng（MC 试验）：随机抽两个，与实战一致
    - 无 rng（确定性路径）：取最差的两个，宁可少算，不误报斩杀
    实战 2026-12-27：+2/+2 随机落在龙族美餐和迷你机上，没落到风怒的泰坦猛击者，
    旧逻辑「挑最好的两个」把约 50% 的斩杀显示成了 100%。
    """
    bonus_atk = 2 * max(int(mult), 1)
    bonus_hp = 2 * max(int(mult), 1)  # 实战 2026-12-27：6/6→8/8、2/3→4/5
    excluded = {e for e in exclude_ids if e is not None}
    cands = [
        i for i, u in enumerate(f)
        if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0
        and u.get("entity_id") not in excluded and id(u) not in excluded
    ]
    if rng is not None:
        picked = rng.sample(cands, min(2, len(cands)))
    else:
        def value(i):
            u = f[i]
            left = int(u.get("attacks_left", 0) or 0)
            return (left if u.get("can_face", True) else 0, left, int(u.get("atk", 0) or 0))
        picked = sorted(cands, key=value)[:2]
    for i in picked:
        _apply_buff_to_spell_target(
            f, ("fighter", i, f[i]),
            bonus_atk=bonus_atk, bonus_health=bonus_hp,
        )
    return SpellApplyResult()


def _apply_cthun_glare(
    t, f, *, mult=1, enemy_shield=False, card=None, **_kw,
) -> SpellApplyResult:
    """克苏恩的凝视：吸血，对一个敌方随从造成 5 点伤害（斩杀取解嘲后场面打脸最高的目标）。"""
    return _apply_best_minion_damage(
        t, f, 5 * max(int(mult), 1),
        enemy_shield=enemy_shield, self_lifesteal=True, card=card,
    )


# 「选择一个克苏恩技能」可选的技能。克苏恩的仆从（召两个 2/3 嘲讽）本回合不能攻击、
# 不影响斩杀，按约定不实现（见 docs/TODO.md）。
_CTHUN_CHOICES = (
    ("愤怒", "_apply_cthun_wrath"),
    ("领域", "_apply_cthun_domain"),
    ("凝视", "_apply_cthun_glare"),
)


# 随机技能（愤怒：随机分配伤害；领域：随机两个随从）做选择时用这几个固定种子取平均分，近似期望值
_CTHUN_RANDOM_CHOICES = frozenset({"_apply_cthun_wrath", "_apply_cthun_domain"})
_CTHUN_DECISION_SEEDS = tuple(range(8))

# 技能选择缓存：MC 每次试验从同一局面出发，选择结果相同，不必每次重算（往后看很贵）
_CTHUN_DECISION_CACHE: dict = {}
_CTHUN_DECISION_CACHE_MAX = 4096


def _unit_fingerprint(units) -> tuple:
    out = []
    for u in units:
        if not isinstance(u, dict):
            out.append(repr(u))
            continue
        out.append(tuple(sorted(
            (k, v) for k, v in u.items() if isinstance(v, (int, bool, str, float, type(None)))
        )))
    return tuple(out)


def _cthun_decision_key(t, f, *, mult, enemy_shield, card, allowed, rest_steps, rest_mana, gs):
    try:
        hand = ()
        if gs is not None and hasattr(gs, "get_hand"):
            pid = getattr(gs, "local_player_id", None)
            if pid is not None:
                hand = tuple(sorted((e.entity_id, int(e.cost or 0)) for e in gs.get_hand(pid)))
        return (
            id(gs), hand, getattr(card, "entity_id", None), mult, bool(enemy_shield),
            None if allowed is None else tuple(sorted(allowed)),
            tuple((getattr(c, "entity_id", None), int(cost or 0)) for _d, cost, c in rest_steps),
            rest_mana, _unit_fingerprint(t), _unit_fingerprint(f),
        )
    except Exception:
        return None


def _apply_cthun_choose_one(
    t, f, *, mult=1, enemy_shield=False, rng=None, card=None, allowed=None, **kw,
) -> SpellApplyResult:
    """选择一个克苏恩技能：比较愤怒 / 领域 / 凝视的「直伤 + 之后场面打脸」，取最高者。

    先决定、再掷骰：玩家选技能时还看不到愤怒的随机结果。所以选择阶段愤怒按固定种子取
    平均分（不消耗本次试验的 rng），选定后再用本次试验的 rng 真正结算一次。
    """
    import random

    from .combat_sim import project_board_face_after_spell

    def run(name, ts, fs, r):
        fn = globals()[name]
        return fn(ts, fs, mult=mult, enemy_shield=enemy_shield, rng=r, card=card, **kw)

    from .spell_board import _apply_spell_sequence_impl, remaining_steps_after_current

    # 后面还要打的牌一起算（如巨怪选愤怒 + 宝石投掷者压轴，比选领域赌风怒更稳）
    rest = remaining_steps_after_current()
    rest_steps, rest_mana = rest if rest else ([], None)

    def score_once(name, r) -> int:
        ts, fs = deepcopy(t), deepcopy(f)
        res = run(name, ts, fs, r)
        face = int(res.direct_face_damage or 0) + int(res.battlecry_face_damage or 0)
        if rest_steps:
            try:
                more, _hp, _m = _apply_spell_sequence_impl(
                    ts, fs, list(rest_steps), enemy_shield=enemy_shield,
                    rng=r if r is not None else random.Random(0),
                    gs=kw.get("gs"), player_id=kw.get("player_id"), mana_budget=rest_mana,
                )
                face += int(more.direct_face_damage or 0) + int(more.battlecry_face_damage or 0)
            except Exception:
                pass
        return face + (project_board_face_after_spell(ts, fs, enemy_shield) or 0)

    key = _cthun_decision_key(
        t, f, mult=mult, enemy_shield=enemy_shield, card=card, allowed=allowed,
        rest_steps=rest_steps, rest_mana=rest_mana, gs=kw.get("gs"),
    )
    if key is not None and key in _CTHUN_DECISION_CACHE:
        cached = _CTHUN_DECISION_CACHE[key]
        if cached is None:
            return SpellApplyResult()
        return run(cached, t, f, rng)

    best_name, best_score = None, -1.0
    for _label, name in _CTHUN_CHOICES:
        if allowed is not None and name not in allowed:
            continue
        if name in _CTHUN_RANDOM_CHOICES:
            samples = [score_once(name, random.Random(s)) for s in _CTHUN_DECISION_SEEDS]
            score = sum(samples) / len(samples)
        else:
            score = float(score_once(name, None))
        if score > best_score:
            best_name, best_score = name, score
    if key is not None:
        if len(_CTHUN_DECISION_CACHE) >= _CTHUN_DECISION_CACHE_MAX:
            _CTHUN_DECISION_CACHE.clear()
        _CTHUN_DECISION_CACHE[key] = best_name
    if best_name is None:
        return SpellApplyResult()
    return run(best_name, t, f, rng)


def _make_cthun_battlecry(requires_cthun_in_deck: bool):
    """克苏恩的子嗣 / 滑行者巨怪：先上身材（本回合不能攻击），再选择一个克苏恩技能。

    子嗣需要「克苏恩在初始牌库中」：日志里满足时手牌带 POWERED_UP=1（发光），
    不发光就只上身材——看不到牌库，不能默认生效，否则会误报斩杀。
    """

    def _apply(t, f, *, mult=1, card=None, **kw):
        before = len(f)
        _summon_bc_body(f, card, mult=mult)
        if requires_cthun_in_deck and not hand_effect_active(card):
            return SpellApplyResult()
        # 领域是「其他」友方随从：排除刚上场的自己
        body = f[-1] if len(f) > before else None
        exclude = (body.get("entity_id"),) if body is not None else ()
        return _apply_cthun_choose_one(t, f, mult=mult, card=card, exclude_ids=exclude, **kw)

    return _apply


# ---------------------------------------------------------------- 克苏恩，帝国之眼：场上激活技能
# 日志（2026-12-24 实战）：场上的克苏恩以 zone=PLAY 被「打出」= 激活一项技能（SubOption 选技能）。
# - 每次激活占用克苏恩一次攻击（NUM_ATTACKS_THIS_TURN +1、EXHAUSTED=1），打出当回合即可激活
# - 每项技能本局只能用一次：克苏恩带 ACTIVATABLE_MINION_ABILITY_USED_n=1，技能实体带 LITERALLY_UNPLAYABLE=1
#   n：1 愤怒、2 领域、3 凝视、4 仆从（召嘲讽，不影响斩杀）
# - 三倍：技能实体（BE_013t1~t4，SETASIDE）带 USE_ALTERNATE_CARD_TEXT=1（卡面换成三倍文字）
# 保守处理：每回合最多激活一次，且只在克苏恩本回合还没攻击 / 激活过时。
CTHUN_EYE_IDS = frozenset({"BE_013"})
_CTHUN_ACTIVATIONS = {
    1: (("BE_013t1",), "_apply_cthun_wrath"),
    2: (("BE_013t2",), "_apply_cthun_domain"),
    3: (("BE_013t3", "BE_013t6"), "_apply_cthun_glare"),
}


def _cthun_ability_entities(gs, player_id: int, token_ids) -> list:
    return [
        e for e in list(gs.entities.values())
        if (e.card_id or "") in token_ids and e.controller == player_id
    ]


def cthun_activation_options(gs, player_id: int, cthun) -> tuple:
    """返回 (可用技能函数名集合, 是否三倍)。"""
    allowed = set()
    tripled = False
    for n, (token_ids, fn_name) in _CTHUN_ACTIVATIONS.items():
        if int(cthun.tags.get(f"ACTIVATABLE_MINION_ABILITY_USED_{n}", 0) or 0) == 1:
            continue
        ents = _cthun_ability_entities(gs, player_id, token_ids)
        if any(int(e.tags.get("LITERALLY_UNPLAYABLE", 0) or 0) == 1 for e in ents):
            continue
        allowed.add(fn_name)
    all_tokens = ("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4")
    for e in _cthun_ability_entities(gs, player_id, all_tokens):
        if int(e.tags.get("USE_ALTERNATE_CARD_TEXT", 0) or 0) == 1:
            tripled = True
    return allowed, tripled


def _cthun_can_activate(cthun) -> bool:
    t = cthun.tags
    if (t.get("ZONE") or getattr(cthun, "zone", None)) != "PLAY":
        return False
    if int(getattr(cthun, "current_health", 1) or 0) <= 0:
        return False
    if int(t.get("SILENCED", 0) or 0) == 1 or int(t.get("FROZEN", 0) or 0) == 1:
        return False
    return int(t.get("NUM_ATTACKS_THIS_TURN", 0) or 0) == 0


def _apply_cthun_activation(t, f, *, mult=1, card=None, gs=None, player_id=None, **kw):
    if card is None or gs is None or player_id is None:
        return SpellApplyResult()
    allowed, tripled = cthun_activation_options(gs, player_id, card)
    if not allowed:
        return SpellApplyResult()
    # 激活占用克苏恩本回合的攻击
    for u in f:
        if u.get("kind") == "minion" and u.get("entity_id") == card.entity_id:
            u["attacks_left"] = max(0, int(u.get("attacks_left", 0) or 0) - 1)
    m = max(int(mult), 1) * (3 if tripled else 1)
    return _apply_cthun_choose_one(
        t, f, mult=m, card=card, allowed=allowed, gs=gs, player_id=player_id,
        exclude_ids=(card.entity_id,), **kw,
    )


CTHUN_ACTIVATION_DEF = BoardSpellDef(
    tuple(sorted(CTHUN_EYE_IDS)), 0, "克苏恩技能", _apply_cthun_activation, uses_random=True,
)


def board_cthun_activation_plays(gs, player_id: int, available_mana: int) -> list:
    """场上可激活的克苏恩，帝国之眼（0 费）。"""
    out = []
    for e in gs.get_board(player_id):
        if (e.card_id or "") not in CTHUN_EYE_IDS or not _cthun_can_activate(e):
            continue
        allowed, _tripled = cthun_activation_options(gs, player_id, e)
        if allowed:
            out.append((e, CTHUN_ACTIVATION_DEF, 0))
    return out


# ---------------------------------------------------------------- 亚煞极，泰坦杀神：场上激活技能
# 日志（2026-12-29 实战两局）：与克苏恩相同，场上的亚煞极以 zone=PLAY 被「打出」= 激活技能，
# SubOption 0~3 对应技能 1~4：凝视 / 子嗣 / 威力 / 领域（ACTIVATABLE_MINION_ABILITY_USED_n）。
# - 每次激活占一次行动（NUM_ATTACKS_THIS_TURN +1）；每回合第一次激活后 +1 次额外行动
#   （EXTRA_ATTACKS_THIS_TURN=1，TAG_SCRIPT_DATA_NUM_4=1 记本回合已给过），一回合最多激活两项
# - 4 项没用完前不能攻击（board_damage.is_titan_blocked）；本回合用完最后一项且还剩行动 → 可攻击
# - 高亮（本局为随从花过 30 费）打出时免疫一回合：凝视时被攻击不掉血、剧毒 / 吸血都无效
# 斩杀建模：凝视（迫使所有敌方随从攻击亚煞极清嘲讽，亡语照常触发）；只剩一项技能时
# 「用掉它再攻击」（威力加相邻随从身材；子嗣随机召唤、领域减费不计）。
YSHAARJ_IDS = frozenset({"BE_784"})
_YSHAARJ_ABILITY_TOKENS = {
    1: ("BE_784t1",),  # 凝视
    2: ("BE_784t2",),  # 子嗣
    3: ("BE_784t3",),  # 威力
    4: ("BE_784t4",),  # 领域
}
_YSHAARJ_GAZE = 1
_YSHAARJ_MIGHT = 3


def _yshaarj_actions_left(ent) -> int:
    t = ent.tags
    used = int(t.get("NUM_ATTACKS_THIS_TURN", 0) or 0)
    extra = int(t.get("EXTRA_ATTACKS_THIS_TURN", 0) or 0)
    return max(0, 1 + extra - used)


def _yshaarj_actions_after_one(ent) -> int:
    """激活一项技能后还剩几次行动（本回合第一次激活会补 1 次）。"""
    bonus = 0 if int(ent.tags.get("TAG_SCRIPT_DATA_NUM_4", 0) or 0) == 1 else 1
    return max(0, _yshaarj_actions_left(ent) - 1 + bonus)


def _yshaarj_remaining(gs, player_id: int, ent) -> set:
    out = set()
    for n, tokens in _YSHAARJ_ABILITY_TOKENS.items():
        if int(ent.tags.get(f"ACTIVATABLE_MINION_ABILITY_USED_{n}", 0) or 0) == 1:
            continue
        if any(
            int(e.tags.get("LITERALLY_UNPLAYABLE", 0) or 0) == 1
            for e in _cthun_ability_entities(gs, player_id, tokens)
        ):
            continue
        out.add(n)
    return out


def _yshaarj_can_activate(ent) -> bool:
    t = ent.tags
    if (t.get("ZONE") or getattr(ent, "zone", None)) != "PLAY":
        return False
    if int(getattr(ent, "current_health", 1) or 0) <= 0:
        return False
    if int(t.get("SILENCED", 0) or 0) == 1 or int(t.get("FROZEN", 0) or 0) == 1:
        return False
    return _yshaarj_actions_left(ent) > 0


def _yshaarj_fighter(f, card):
    eid = getattr(card, "entity_id", None)
    return next(
        (u for u in f if u.get("kind") == "minion" and u.get("entity_id") == eid), None,
    )


def _yshaarj_unlock_attack(f, card, gs, player_id, *, used_now: int) -> None:
    """这次激活用掉的是最后一项技能、且还剩行动 → 亚煞极本回合可以攻击。"""
    if gs is None or player_id is None:
        return
    if _yshaarj_remaining(gs, player_id, card) - {used_now}:
        return
    left = _yshaarj_actions_after_one(card)
    u = _yshaarj_fighter(f, card)
    if left <= 0 or u is None or int(u.get("health", 0) or 0) <= 0:
        return
    u["attacks_left"] = min(left, 1)
    u["can_face"] = True


def _apply_yshaarj_gaze(t, f, *, card=None, gs=None, player_id=None, **_kw) -> SpellApplyResult:
    """亚煞极的凝视：所有敌方随从（从左到右）依次攻击亚煞极。"""
    from .combat_sim import unit_is_dormant
    from .spell_board import _apply_damage, _remove_dead_taunts

    if card is None:
        return SpellApplyResult()
    tags = card.tags
    me = _yshaarj_fighter(f, card)
    y_atk = int(getattr(card, "atk", 0) or tags.get("ATK", 0) or 0)
    y_hp = int(getattr(card, "current_health", 0) or 0)
    if y_hp <= 0:
        y_hp = int(tags.get("HEALTH", 0) or 0) - int(tags.get("DAMAGE", 0) or 0)
    if me is not None:
        y_atk = int(me.get("atk", y_atk) or 0)
        y_hp = int(me.get("health", y_hp) or 0)
    # 免疫：被攻击不掉血，剧毒 / 吸血也不生效
    y_immune = int(tags.get("IMMUNE", 0) or 0) == 1
    y_shield = bool(me.get("shield")) if me is not None else int(tags.get("DIVINE_SHIELD", 0) or 0) == 1
    heal = 0
    order = sorted(
        (
            u for u in t
            if u.get("kind") != "hero" and "health" in u
            and int(u.get("health", 0) or 0) > 0 and not unit_is_dormant(u)
        ),
        key=lambda u: int(u.get("zone_pos", 0) or 0),
    )
    for u in order:
        if y_hp <= 0:
            break
        if int(u.get("health", 0) or 0) <= 0:
            continue
        hit = int(u.get("atk", 0) or 0)
        if hit > 0 and not y_immune:
            if y_shield:
                y_shield = False
            else:
                y_hp = 0 if u.get("poisonous") else y_hp - hit
                if u.get("lifesteal"):
                    heal += hit
        _apply_damage(u, y_atk, taunts=t, fighters=f)
    _remove_dead_taunts(t)
    if me is not None:
        me["health"] = max(0, y_hp)
        me["shield"] = y_shield
    if y_hp > 0:
        _yshaarj_unlock_attack(f, card, gs, player_id, used_now=_YSHAARJ_GAZE)
    return SpellApplyResult(opponent_lifesteal_heal=heal)


def _apply_yshaarj_last_ability(t, f, *, card=None, gs=None, player_id=None, **_kw) -> SpellApplyResult:
    """只剩一项（非凝视）技能：用掉它，亚煞极本回合就能攻击。威力：获得相邻友方随从的身材。"""
    if card is None or gs is None or player_id is None:
        return SpellApplyResult()
    rem = _yshaarj_remaining(gs, player_id, card)
    if len(rem) != 1:
        return SpellApplyResult()
    n = next(iter(rem))
    me = _yshaarj_fighter(f, card)
    if n == _YSHAARJ_MIGHT and me is not None:
        from .board_damage import entity_zone

        row = sorted(
            (e for e in gs.get_board(player_id) if e.is_minion and entity_zone(e) == "PLAY"),
            key=lambda e: int(e.tags.get("ZONE_POSITION", 0) or 0),
        )
        idx = next((k for k, e in enumerate(row) if e.entity_id == card.entity_id), None)
        if idx is not None:
            for k in (idx - 1, idx + 1):
                if 0 <= k < len(row):
                    adj = row[k]
                    me["atk"] = int(me.get("atk", 0) or 0) + int(getattr(adj, "atk", 0) or 0)
                    gain = int(getattr(adj, "current_health", 0) or 0)
                    me["health"] = int(me.get("health", 0) or 0) + gain
                    me["max_health"] = int(me.get("max_health", 0) or 0) + gain
    _yshaarj_unlock_attack(f, card, gs, player_id, used_now=n)
    return SpellApplyResult()


YSHAARJ_GAZE_DEF = BoardSpellDef(
    tuple(sorted(YSHAARJ_IDS)), 0, "亚煞极的凝视", _apply_yshaarj_gaze,
)
YSHAARJ_LAST_DEF = BoardSpellDef(
    tuple(sorted(YSHAARJ_IDS)), 0, "亚煞极最后一项技能", _apply_yshaarj_last_ability,
)


def board_yshaarj_activation_plays(gs, player_id: int, available_mana: int) -> list:
    """场上亚煞极可激活的技能（0 费）：凝视；只剩一项其他技能时「用掉再攻击」。"""
    out = []
    for e in gs.get_board(player_id):
        if (e.card_id or "") not in YSHAARJ_IDS or not _yshaarj_can_activate(e):
            continue
        rem = _yshaarj_remaining(gs, player_id, e)
        if _YSHAARJ_GAZE in rem:
            out.append((e, YSHAARJ_GAZE_DEF, 0))
        elif len(rem) == 1 and _yshaarj_actions_after_one(e) > 0:
            out.append((e, YSHAARJ_LAST_DEF, 0))
    return out


def _apply_watch_over(
    t, f, *, mult=1, enemy_shield=False, rng=None, **_kw,
) -> SpellApplyResult:
    """凌空守望：斩杀线取愤怒（随机 6）+ 领域（随机两随从 +2/+2）。"""
    total = SpellApplyResult()
    _merge_spell_result(total, _apply_cthun_wrath(
        t, f, mult=mult, enemy_shield=enemy_shield, rng=rng,
    ))
    _merge_spell_result(total, _apply_cthun_domain(t, f, mult=mult, rng=rng))
    return total


def _apply_cold_void(
    t, f, *, mult=1, enemy_shield=False, spell_power=0, card=None, **_kw,
) -> SpellApplyResult:
    """冷暗虚空：对一个随从造成 4 点伤害，并对其相邻的随从造成 2 点伤害。

    相邻按敌方场上位置（zone_pos）。目标可以是非嘲讽随从（夹在两个嘲讽中间时一次打三个）。
    实战 2026-12-28 对账：旧版只算主目标 4 伤，相邻随从 2 伤没算（库区守卫 5→3、两个 1 血随从被打死）。
    """
    from .combat_sim import project_board_face_after_spell, unit_is_dormant
    from .spell_board import (
        _apply_damage_to_unit,
        _iter_spell_minion_target_indices,
        _remove_dead_taunts,
        _untargetable,
        forced_spell_target,
    )

    main = _sd(4, mult=mult, spell_power=spell_power)
    side = _sd(2, mult=mult, spell_power=spell_power)

    def living(ts):
        return [
            u for u in ts
            if u.get("kind") != "hero" and int(u.get("health", 0) or 0) > 0
            and "health" in u and not unit_is_dormant(u)
        ]

    def cast(ts, fs, idx):
        tgt = ts[idx]
        row = sorted(living(ts), key=lambda u: int(u.get("zone_pos", 0) or 0))
        pos = next((k for k, u in enumerate(row) if u is tgt), None)
        neighbors = []
        if pos is not None:
            if pos > 0:
                neighbors.append(row[pos - 1])
            if pos + 1 < len(row):
                neighbors.append(row[pos + 1])
        heal = face = 0
        h, fc, _ = _apply_damage_to_unit(tgt, main, taunts=ts, fighters=fs, enemy_shield=enemy_shield)
        heal += h
        face += fc
        for u in neighbors:
            h, fc, _ = _apply_damage_to_unit(u, side, taunts=ts, fighters=fs, enemy_shield=enemy_shield)
            heal += h
            face += fc
        _remove_dead_taunts(ts)
        return SpellApplyResult(opponent_lifesteal_heal=heal, direct_face_damage=face)

    if forced_spell_target(card) is not None:
        cands = _iter_spell_minion_target_indices(t, card=card)
    else:
        cands = [
            i for i, u in enumerate(t)
            if u.get("kind") != "hero" and int(u.get("health", 0) or 0) > 0 and "health" in u
            and not unit_is_dormant(u) and not _untargetable(u, card)
        ]
    best, best_score = None, -1
    for i in cands:
        ts, fs = deepcopy(t), deepcopy(f)
        r = cast(ts, fs, i)
        score = int(r.direct_face_damage or 0) + (project_board_face_after_spell(ts, fs, enemy_shield) or 0)
        if score > best_score:
            best, best_score = i, score
    if best is None:
        return SpellApplyResult()
    return cast(t, f, best)


def _apply_bombardment(
    t, f, *, mult=1, enemy_shield=False, spell_power=0, rng=None, card=None, **_kw,
) -> SpellApplyResult:
    """轰炸：随机消灭一个敌方随从并对敌方英雄造成 3 点伤害；控制机械时重复一次。

    「控制机械」以手牌发光（POWERED_UP）为准。3 点固定打英雄（不是可选目标）。
    实战 2026-12-28：发光时消灭两个随从、打脸 3+3；旧版只算一次、且 3 点会挑目标。
    """
    from .spell_board import _apply_random_destroy_enemy_minions, apply_divine_shield_to_hits

    times = 2 if hand_effect_active(card) else 1
    dmg = _sd(3, mult=mult, spell_power=spell_power)
    hits = []
    for _ in range(times):
        _apply_random_destroy_enemy_minions(t, f, count=max(int(mult), 1), rng=rng)
        hits.append(dmg)
    face = apply_divine_shield_to_hits(hits, enemy_shield)
    return SpellApplyResult(
        direct_face_damage=face,
        broke_enemy_hero_shield=bool(enemy_shield and dmg > 0),
    )


def _ordered_friendly_minions(fighters: list) -> list:
    mins = [
        u for u in fighters
        if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0
    ]
    if any(int(u.get("zone_pos") or 0) for u in mins):
        mins.sort(key=lambda u: int(u.get("zone_pos") or 0))
    return mins


def _neighbor_face_gain(unit, bonus_atk: int) -> int:
    if unit is None:
        return 0
    swings = int(unit.get("attacks_left", 0) or 0)
    if swings <= 0 or not unit.get("can_face", True):
        return 0
    return bonus_atk * swings


def _apply_vaultkeeper(t, f, *, mult=1, card=None, **_kw) -> SpellApplyResult:
    """库区守卫：战吼给落点两侧相邻随从 +2/+2。落点取本回合打脸收益最高的缝。"""
    bonus_atk = 2 * max(int(mult), 1)
    bonus_hp = 2 * max(int(mult), 1)
    mins = _ordered_friendly_minions(f)
    best_slot = 0
    best_key = (-1, -1)
    for slot in range(len(mins) + 1):
        left = mins[slot - 1] if slot > 0 else None
        right = mins[slot] if slot < len(mins) else None
        face = _neighbor_face_gain(left, bonus_atk) + _neighbor_face_gain(right, bonus_atk)
        neigh = int(left is not None) + int(right is not None)
        key = (face, neigh)
        if key > best_key:
            best_key = key
            best_slot = slot
    left = mins[best_slot - 1] if best_slot > 0 else None
    right = mins[best_slot] if best_slot < len(mins) else None
    for unit in (left, right):
        if unit is None:
            continue
        unit["atk"] = int(unit.get("atk", 0) or 0) + bonus_atk
        unit["health"] = int(unit.get("health", 0) or 0) + bonus_hp
    if mins and best_slot < len(mins):
        z = int(mins[best_slot].get("zone_pos") or 0)
        if z <= 0:
            z = best_slot + 1
        for unit in mins:
            zp = int(unit.get("zone_pos") or 0)
            if zp >= z:
                unit["zone_pos"] = zp + 1
    elif mins:
        z = int(mins[-1].get("zone_pos") or len(mins)) + 1
    else:
        z = 1
    before = len(f)
    _summon_bc_body(f, card, mult=mult)
    if len(f) > before:
        f[-1]["zone_pos"] = z
    return SpellApplyResult()


GHUUN_IDS = frozenset({"BE_287"})
GHUUN_BASE_STEAL = 6


def ghuun_steal_amount(card) -> int:
    """戈霍恩手牌上的偷取总量：TAG_SCRIPT_DATA_NUM_1（每用一个鲜血符文都会提高），缺省 6。"""
    if card is None:
        return GHUUN_BASE_STEAL
    raw = (getattr(card, "tags", {}) or {}).get("TAG_SCRIPT_DATA_NUM_1")
    try:
        n = int(raw or 0)
    except (TypeError, ValueError):
        n = 0
    return n if n > 0 else GHUUN_BASE_STEAL


def blood_runes_played_in_line(gs, spent_hand_ids, *, exclude=None) -> int:
    """本条斩杀线里已先打出的手牌的鲜血符文总数（COST_BLOOD，吞噬这类 2 个算 2）。

    戈霍恩手牌标签要等那张牌真正打出才更新，线内先打的符文牌须自己加上。
    """
    if gs is None or not spent_hand_ids:
        return 0
    total = 0
    for eid in spent_hand_ids:
        if exclude is not None and eid == exclude:
            continue
        ent = gs.entities.get(eid) if hasattr(gs, "entities") else None
        if ent is None:
            continue
        try:
            total += max(0, int(ent.tags.get("COST_BLOOD", 0) or 0))
        except (TypeError, ValueError):
            continue
    return total


def _apply_ghuun(
    t, f, *, mult=1, card=None, gs=None, player_id=None, opponent_hero_hp=None,
    spent_hand_ids=None, **_kw,
) -> SpellApplyResult:
    """戈霍恩 BE_287：战吼从生命值最低的敌人处偷取总计 N 点生命值。

    实战（2027-01-01）：逐点结算，每点都挑当时生命值最低的敌人（英雄只比生命，不含护甲），
    以 -1 生命值附魔扣上限——不是伤害，护甲 / 圣盾都挡不住，随从扣到 0 即死亡（触发亡语）。
    英雄生命被偷光即斩杀；未偷光时每点照常压低 1 点有效血。
    """
    from .combat_sim import unit_is_dormant
    from .deathrattle import resolve_minion_death
    from .spell_board import (
        _hero_health_for_lowest,
        _pick_lowest_unit,
        _remove_dead_taunts,
        _resolve_opponent_hero_hp,
    )

    bonus = blood_runes_played_in_line(
        gs, spent_hand_ids, exclude=getattr(card, "entity_id", None),
    )
    n = (ghuun_steal_amount(card) + bonus) * max(int(mult), 1)
    eff = opponent_hero_hp if opponent_hero_hp is not None else _resolve_opponent_hero_hp(gs, player_id)
    hero_health = _hero_health_for_lowest(gs, player_id, eff)
    hero = {"kind": "hero", "health": hero_health if hero_health is not None else 10**9}
    hero_pts = 0
    killed_hero = False
    for _ in range(n):
        units = [
            u for u in t
            if int(u.get("health", 0) or 0) > 0 and not unit_is_dormant(u)
        ]
        units.append(hero)
        target = _pick_lowest_unit(units)
        if target is None:
            break
        if target is hero:
            hero_pts += 1
            hero["health"] -= 1
            if hero["health"] <= 0:
                killed_hero = True
                break
            continue
        target["health"] = int(target.get("health", 0) or 0) - 1
        if target["health"] <= 0:
            target["health"] = 0
            resolve_minion_death(target, t, f)
    _remove_dead_taunts(t)
    _summon_bc_body(f, card, mult=1)
    if killed_hero and eff is not None:
        # 偷光生命即死亡：护甲不生效，按打掉全部有效血计
        return SpellApplyResult(direct_face_damage=max(int(eff), hero_pts))
    return SpellApplyResult(direct_face_damage=hero_pts)


def _summon_bc_body(f, card, *, mult: int = 1) -> None:
    from .board_damage import hand_minion_attack, hand_minion_health

    if card is None:
        return
    atk = hand_minion_attack(card) * mult
    hp = hand_minion_health(card) * mult
    cid = card.card_id or ""
    aura = int(card.tags.get("AURA", 0) or 0) == 1
    _summon_friendly_fighter(f, atk, hp, card_id=cid, aura=aura)


def _apply_kronn(t, f, *, mult=1, card=None, enemy_shield=False, rng=None, **_kw) -> SpellApplyResult:
    """克洛恩：友方各对随机敌人造成等同于自身攻击的伤害。"""
    _summon_bc_body(f, card, mult=mult)
    res = SpellApplyResult()
    mins = [u for u in f if u.get("kind") == "minion" and int(u.get("health", 0) or 0) > 0]
    for m in mins:
        atk = int(m.get("atk", 0) or 0) * max(int(mult), 1)
        if atk <= 0:
            continue
        hit = _apply_random_enemy_hits(
            t, f, hits=1, damage=atk, enemy_shield=enemy_shield, rng=rng,
        )
        res.face_damage += int(getattr(hit, "face_damage", 0) or 0)
    return res


def _apply_brassknuckle(t, f, *, mult=1, card=None, **_kw) -> SpellApplyResult:
    """指虎乱斗打手：冲锋；护甲≥10 时 +4/+4（v1 无护甲信息时仅冲锋身材）。"""
    from .board_damage import hand_minion_attack, hand_minion_health

    if card is None:
        atk, hp = 6, 6
    else:
        atk = hand_minion_attack(card)
        hp = hand_minion_health(card)
    _summon_friendly_fighter(
        f, atk * mult, hp * mult, card_id="BE_560", charge=True,
    )
    return SpellApplyResult()


def _apply_scorchfist_scholar(
    t, f, *, mult=1, card=None, enemy_shield=False, **_kw,
) -> SpellApplyResult:
    """灼拳智者：本体上场；手牌亮边（双派系法术）才对所有敌人造成 4 点伤害。"""
    _summon_bc_body(f, card, mult=mult)
    if not hand_effect_active(card):
        return SpellApplyResult()
    return _apply_all_enemies_damage(t, f, 4 * mult, enemy_shield=enemy_shield)


def _apply_primus_of_power(
    t, f, *, mult=1, card=None, **_kw,
) -> SpellApplyResult:
    """威能恐魔：嘲讽本体上场；亮边再召唤一个复制。"""
    from .board_damage import hand_minion_attack, hand_minion_health

    if card is None:
        atk, hp = 4, 5
    else:
        atk = hand_minion_attack(card)
        hp = hand_minion_health(card)
    _summon_friendly_fighter(
        f, atk * mult, hp * mult, taunt=True, card_id="BE_171",
    )
    if not hand_effect_active(card):
        return SpellApplyResult()
    _summon_friendly_fighter(
        f, atk * mult, hp * mult, taunt=True, card_id="BE_171",
    )
    return SpellApplyResult()


def _collect_be_ids(cards: dict) -> Dict[str, List[str]]:
    cats: Dict[str, List[str]] = {
        "spell": [],
        "battlecry": [],
        "rush": [],
        "weapon": [],
        "combo": [],
        "deathrattle": [],
        "end_turn": [],
        "location": [],
    }
    for cid, c in cards.items():
        if c.get("set") != "BE" or not c.get("collectible"):
            continue
        typ = c.get("type")
        mechs = set(c.get("mechanics") or [])
        text = _card_text(c)
        if typ == "SPELL":
            cats["spell"].append(cid)
        elif typ == "WEAPON":
            cats["weapon"].append(cid)
        elif typ == "LOCATION":
            cats["location"].append(cid)
        elif typ == "MINION":
            if "COMBO" in mechs or re.search(r"<b>Combo</b>|连击", text, re.I):
                cats["combo"].append(cid)
            if "RUSH" in mechs or "CHARGE" in mechs:
                cats["rush"].append(cid)
            if "BATTLECRY" in mechs:
                cats["battlecry"].append(cid)
            if "DEATHRATTLE" in mechs:
                cats["deathrattle"].append(cid)
            if re.search(r"At the end of your turn|在你的回合结束时", text, re.I):
                cats["end_turn"].append(cid)
    return cats


def _register_custom_spells(zh: dict, cards: dict) -> None:
    specs = [
        (("BE_222",), 5, "古言术：现", _apply_elder_manifest, False),
        (("BE_265",), 6, "合围", _apply_encircle, False),
        (("BE_554",), 5, "轰炸", _apply_bombardment, True),
        (("BE_284",), 3, "冷暗虚空", _apply_cold_void, False),
        (("BE_730",), 2, "发条群猪", _apply_clockwork_boars, False),
        (("BE_013t1",), 0, "克苏恩的愤怒", _apply_cthun_wrath, True),
        (("BE_013t2",), 2, "克苏恩的领域", _apply_cthun_domain, True),  # 随机两个随从
        (("BE_013t3", "BE_013t6"), 0, "克苏恩的凝视", _apply_cthun_glare, False),
        (("BE_778",), 6, "凌空守望", _apply_watch_over, True),
        (("BE_086",), 4, "污亵", _apply_blasphemy, False),
    ]
    for card_ids, cost, name, fn, uses_random in specs:
        cid = card_ids[0]
        cname = zh.get(cid) or cards.get(cid, {}).get("name") or name
        _register(BoardSpellDef(
            card_ids, cost, cname, fn, uses_random=uses_random,
        ))
        _log("法术", cid, cname, "custom")


def _register_custom_battlecries(zh: dict, cards: dict) -> None:
    from .battlecry_board import _register_bc

    specs = [
        ("BE_732", 10, "穿刺者克洛恩", _apply_kronn, True, "custom_kronn"),
        ("BE_560", 8, "指虎乱斗打手", _apply_brassknuckle, False, "charge_body"),
        ("BE_303", 5, "灼拳智者", _apply_scorchfist_scholar, False, "powered_all_enemies_4"),
        ("BE_171", 4, "威能恐魔", _apply_primus_of_power, False, "powered_summon_copy"),
        ("BE_151", 5, "库区守卫", _apply_vaultkeeper, False, "adjacent_+2/+2"),
        ("BE_287", 8, "戈霍恩", _apply_ghuun, False, "steal_lowest_health"),
        # 选择一个克苏恩技能（愤怒含随机，走 MC）；子嗣需克苏恩在初始牌库（手牌发光）
        ("BE_014", 4, "克苏恩的子嗣", _make_cthun_battlecry(True), True, "cthun_choose_one_if_powered"),
        ("BE_204", 6, "滑行者巨怪", _make_cthun_battlecry(False), True, "cthun_choose_one"),
    ]
    for cid, default_cost, default_name, fn, uses_random, impl in specs:
        cname = zh.get(cid) or cards.get(cid, {}).get("name") or default_name
        cost = int(cards.get(cid, {}).get("cost", default_cost) or default_cost)
        _register_bc(BoardSpellDef(
            (cid,), cost, cname, fn, uses_random=uses_random,
        ))
        _log("战吼", cid, cname, impl)


def _register_locations(ids: List[str], cards: dict, zh: dict) -> None:
    """地标：斩杀侧多为 noop；注册以便手牌地标可被枚举。"""

    def _noop(*_a, **_k):
        return SpellApplyResult()

    for cid in ids:
        card = cards.get(cid, {})
        cost = int(card.get("cost", 0) or 0)
        name = zh.get(cid) or card.get("name") or cid
        _register_location(BoardSpellDef((cid,), cost, name, _noop))
        _log("地标", cid, name, "noop")


def _inject_overrides() -> None:
    _SPELL_OVERRIDES.update(_BE_SPELL_OVERRIDES)
    _BC_OVERRIDES.update(_BE_BC_OVERRIDES)


def register_black_empire() -> None:
    """注册全部 BE 可收藏卡（幂等）。"""
    global _REGISTERED
    if _REGISTERED:
        return

    _inject_overrides()

    cards, zh = _load_cards()
    cats = _collect_be_ids(cards)

    # 自定义优先（避免被自动 noop/错类覆盖：_register_spells 跳过已注册）
    _register_custom_spells(zh, cards)
    _register_custom_battlecries(zh, cards)

    # 轰炸等自定义已注册；从自动列表去掉自定义 id，其余走 bulk
    spell_ids = [c for c in cats["spell"] if c not in _CUSTOM_SPELL_IDS]
    bc_ids = [c for c in cats["battlecry"] if c not in _CUSTOM_BC_IDS]

    _register_spells(spell_ids, cards, zh)
    _register_battlecries(bc_ids, cards, zh)
    _register_rush_cards(cats["rush"], cards, zh)
    _register_weapons(cats["weapon"], cards, zh)
    _register_combos(cats["combo"], cards, zh)
    _register_deathrattles(cats["deathrattle"], cards, zh)
    _register_end_turn(cats["end_turn"], cards, zh)
    _register_locations(cats["location"], cards, zh)

    _REGISTERED = True


# 模块导入即注册（须在 spell_board 初始化后）
register_black_empire()
