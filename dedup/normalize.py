# -*- coding: utf-8 -*-
"""名称归一：去括号内地名 -> 去企业后缀 -> 全半角与空格统一。

单子原文：「去掉括号内地名，去掉『有限公司』『有限责任公司』『股份』『集团』等后缀，
统一全半角与空格，归一名相同记 normalized_name 命中」。

两条容易做错的点，写在这里当约束：
1. 后缀必须从长到短删且循环到稳定：「示例科技集团有限公司」先删「有限公司」会剩
   「示例科技集团」，再删「集团」才得到「示例科技」。一次删一个、不循环就漏。
2. 括号要支持中英文两种且可能嵌套：「示例科技(华东)有限公司」「示例科技（华东）有限公司」
   必须归一成同一个结果。
"""
from __future__ import annotations

import re
import unicodedata

SUFFIXES = ("股份有限公司", "有限责任公司", "有限公司", "股份公司", "集团", "公司", "厂", "店")
BRACKET = re.compile(r"[（(][^（）()]*[）)]")


def strip_brackets(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        s = BRACKET.sub("", s)
    return s


def strip_suffixes(s: str) -> str:
    changed = True
    while changed:
        changed = False
        for suf in SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[:-len(suf)]
                changed = True
                break
    return s


def normalize_name(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "")
    s = re.sub(r"\s+", "", s)
    s = strip_brackets(s)
    s = strip_suffixes(s)
    return s.lower()


def trigrams(s: str) -> set:
    s = "  " + (s or "") + " "
    return {s[i:i + 3] for i in range(len(s) - 2)}


def similarity(a: str, b: str) -> float:
    """trigram Jaccard = |A&B| / |A|B|，与 pg_trgm 的 similarity() 同口径。"""
    ga, gb = trigrams(a), trigrams(b)
    if not ga or not gb:
        return 0.0
    return round(len(ga & gb) / len(ga | gb), 6)


def main_domain(url: str) -> str:
    if not url:
        return ""
    s = url.strip().lower()
    s = re.sub(r"^[a-z]+://", "", s)
    s = s.split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    return s[4:] if s.startswith("www.") else s
