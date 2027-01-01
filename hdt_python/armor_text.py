# armor_text.py — 从卡牌说明文字识别「获得护甲值」的各种渠道（供奥丁「护甲转攻击」使用）
#
# 只认确定会发生的护甲；带条件（如果 / 你每有 / 随机 / 抉择）或数值随局面变化（等同于……）的
# 一律不算，宁可少算也不误报斩杀。

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Optional


@dataclass(frozen=True)
class ArmorProfile:
    on_play: int = 0            # 打出 / 使用时（法术、战吼、英雄技能、地标、武器战吼）
    deathrattle: int = 0        # 亡语获得的护甲
    deathrattle_atk: bool = False   # 亡语：获得等同于本随从攻击力的护甲值
    on_damage_dealt: bool = False   # 每当本随从造成伤害时，获得等量的护甲值
    on_hero_attack: int = 0     # 每当你的英雄攻击时，获得 N 点护甲（武器 / 场上随从），算进这一刀
    on_damaged_self: int = 0    # 每当本随从受到伤害，获得 N 点护甲
    on_friendly_damaged: int = 0  # 每当一个友方随从受到伤害，获得 N 点护甲
    on_spell_cast_cost: bool = False  # 每当你施放一个法术，获得等同于其法力值消耗的护甲
    on_location_use: int = 0    # 在你使用一个地标效果后，获得 N 点护甲
    after_armor_extra: int = 0  # 在你获得护甲值后，再获得 N 点


_NUM = r"[\$#]?d?(\d+)"
_GAIN_RE = re.compile(r"(?:获得|\+)\s*\+?" + _NUM + r"\s*点?护甲值")
_KEYWORD_PREFIX = re.compile(
    r"^(?:(?:嘲讽|突袭|冲锋|扰魔|潜行|圣盾|吸血|风怒|剧毒|复生|英雄技能|已锻造|星舰组件|法术伤害\+\d+)[，。、\s]*)+"
)
# 出现这些词的句子不算「确定获得」
_UNSURE = ("如果", "你每", "每有", "每个敌方", "每控制", "随机", "等同", "等量", "抉择", "失去", "消耗",
           "或者", "对手的护甲", "摧毁", "下个回合", "回合开始", "回合结束", "抽到", "荣誉消灭",
           "超杀", "暴怒", "法术迸发", "延系", "锻造：", "流放", "连击", "在本局对战中", "转化", "转换",
           "每消灭", "消灭一个友方", "以获得")
_TRIGGER_START = ("每当", "在你", "在本随从", "当你", "被动", "休眠")


def _clean(text: str) -> str:
    t = re.sub(r"<[^>]+>", "", text or "")
    t = t.replace("\n", "").replace("[x]", "").replace("&", "")
    # 括号里的升级说明、引号里衍生物的文字都不是本牌打出的效果
    t = re.sub(r"（[^）]*）", "", t)
    t = re.sub(r"“[^”]*”", "", t)
    return t.strip()


def _sure_gain(sentence: str) -> int:
    """句中确定获得的护甲：条件词只看获得护甲那一小句及其之前（「获得 3 点护甲，然后造成等同于护甲的伤害」算 3）。"""
    total = 0
    prefix = ""
    for clause in re.split(r"[，,]", sentence):
        prefix += clause
        if any(k in prefix for k in _UNSURE):
            break
        total += sum(int(m.group(1)) for m in _GAIN_RE.finditer(clause))
    return total


def parse_armor_profile(text: str, card_type: str) -> Optional[ArmorProfile]:
    t = _clean(text)
    if "护甲" not in t:
        return None
    kw: Dict[str, object] = {}
    if re.search(r"每当本随从造成伤害时，(?:便)?获得等量的护甲值", t):
        kw["on_damage_dealt"] = True
    m = re.search(r"每当你的英雄攻击时，(?:便)?获得" + _NUM + r"点护甲值", t)
    if m:
        kw["on_hero_attack"] = int(m.group(1))
    m = re.search(r"(?:每当本随从受到伤害|在本随从受到伤害后)，(?:便)?获得" + _NUM + r"点护甲值", t)
    if m:
        kw["on_damaged_self"] = int(m.group(1))
    m = re.search(r"每当一个友方随从受到伤害，(?:便)?获得" + _NUM + r"点护甲值", t)
    if m:
        kw["on_friendly_damaged"] = int(m.group(1))
    if re.search(r"每当你施放一个法术，(?:便)?获得等同于其法力值消耗的护甲值", t):
        kw["on_spell_cast_cost"] = True
    m = re.search(r"在你使用一个地标效果后，(?:便)?获得" + _NUM + r"点护甲值", t)
    if m:
        kw["on_location_use"] = int(m.group(1))
    m = re.search(r"在你获得护甲值后，再获得" + _NUM + r"点", t)
    if m:
        kw["after_armor_extra"] = int(m.group(1))
    if re.search(r"亡语：获得等同于本随从攻击力的护甲值", t):
        kw["deathrattle_atk"] = True

    on_play = 0
    dr = 0
    # 按句切分，跟踪当前所属段落（打出 / 亡语 / 其他触发）
    section = "play" if card_type in ("SPELL", "HERO_POWER", "LOCATION", "HERO") else "none"
    for raw in re.split(r"[。；]", t):
        s = _KEYWORD_PREFIX.sub("", raw.strip())
        if not s:
            continue
        m = re.match(r"^((?:战吼|亡语)(?:，(?:战吼|亡语))*)：", s)
        if m:
            tags = m.group(1)
            section = ("bc_dr" if "战吼" in tags and "亡语" in tags
                       else ("bc" if "战吼" in tags else "dr"))
            s = s[m.end():]
        elif s.startswith(_TRIGGER_START) or re.match(r"^[^，：]{1,8}：", s):
            section = "other"
            continue
        if section == "other" or section == "none":
            continue
        gain = _sure_gain(s)
        if not gain:
            continue
        if section in ("play", "bc", "bc_dr"):
            on_play += gain
        if section in ("dr", "bc_dr"):
            dr += gain
    # 武器 / 随从：打出即获得的只有战吼段；法术类整段都是打出效果
    kw["on_play"] = on_play
    kw["deathrattle"] = dr
    prof = ArmorProfile(**kw)
    if prof == ArmorProfile():
        return None
    return prof


@lru_cache(maxsize=1)
def _card_table() -> Dict[str, ArmorProfile]:
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "json", "cards_zhCN.json",
    )
    try:
        with open(path, encoding="utf-8") as fh:
            cards = json.load(fh)
    except Exception:
        return {}
    out: Dict[str, ArmorProfile] = {}
    for c in cards:
        prof = parse_armor_profile(c.get("text") or "", c.get("type") or "")
        if prof is not None:
            out[c["id"]] = prof
    return out


def armor_profile(card_id: str) -> Optional[ArmorProfile]:
    if not card_id:
        return None
    table = _card_table()
    prof = table.get(card_id)
    if prof is None and card_id.startswith("CORE_"):
        prof = table.get(card_id[5:])
    return prof


def card_type_of(card_id: str) -> str:
    return _card_types().get(card_id, "")


@lru_cache(maxsize=1)
def _card_types() -> Dict[str, str]:
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "json", "cards_zhCN.json",
    )
    try:
        with open(path, encoding="utf-8") as fh:
            return {c["id"]: c.get("type") or "" for c in json.load(fh)}
    except Exception:
        return {}
