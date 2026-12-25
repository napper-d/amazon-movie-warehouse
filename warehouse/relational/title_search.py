"""Shared resolver for B05 / B14. Python 3.10+, standard library only."""
import csv
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')
LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def normalized_title(text):
    s = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    if HAN.search(s):
        s = re.sub(r'[\s·•‧・:《》()【】]+', '', s)
    return s


@lru_cache(maxsize=1)
def series_map():
    with (HERE / "series_keyword.csv").open(encoding="utf-8-sig", newline="") as f:
        return {r["normalized_keyword"]: r["canonical_keyword"] for r in csv.DictReader(f)}


def resolve_title(keyword):
    if not isinstance(keyword, str) or not keyword.strip():
        raise ValueError("请输入片名")
    raw = " ".join(unicodedata.normalize("NFKC", keyword).split())
    term = series_map().get(normalized_title(raw), raw)
    return {"title_term": term, "alias_key": normalized_title(term)}


def title_key(text):
    """The project's literal substring comparison folds ASCII A-Z only."""
    return text.translate(LOWER)

