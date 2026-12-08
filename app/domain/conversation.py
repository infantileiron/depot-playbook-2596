import re
import unicodedata
from collections import Counter, defaultdict

TOKENS = re.compile(r"[a-z0-9]+|[㐀-鿿]+")
EMAIL = re.compile(r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}(?!\d)")
INTERNAL = re.compile(r"(?i)\binternal:[a-z0-9_-]+")
ROLE_LEVEL = {"viewer": 0, "editor": 1, "publisher": 2}
ACCESS = {"public": 0, "staff": 1, "publisher": 2}
TOPIC_TOKENS = {
    "pickup": {"pickup", "booking", "取件"},
    "return": {"return", "归还", "交还", "超时"},
    "inspection": {"inspection", "intake", "验收", "清点", "暂存", "破损"},
}
# 复合情形的固定处置先后：归还安排先于验收点交。
TOPIC_GUIDANCE_ORDER = ("return", "inspection", "pickup")
# 触发“超时归还 + 破损验收”复合指引的查询侧信号：
# 一侧问超时/归还安排，另一侧必须出现破损语义词；两者都在问句中实际出现才构成复合情形。
COMPOUND_RETURN_SIGNALS = frozenset(("归还", "交还", "超时", "return"))
COMPOUND_DAMAGE_SIGNALS = frozenset(("破损", "damage"))


def terms(text):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 180:
        raise ValueError("问句须为 1 至 180 字")
    return set(TOKENS.findall(unicodedata.normalize("NFKC", text).casefold()))


def lexical_matches(tokens, vocabulary):
    contained = {key for key in vocabulary if any(ord(ch) > 127 for ch in key)
                 and any(key in word for word in tokens)}
    return (tokens & vocabulary) | contained


def topics_for(tokens):
    """按固定顺序返回当前问句显式命中的全部话题，供多条款复合判断。"""
    return [topic for topic in ("pickup", "return", "inspection")
            if lexical_matches(tokens, TOPIC_TOKENS[topic])]


def topic_for(tokens):
    matches = topics_for(tokens)
    return matches[0] if len(matches) == 1 else None


def parse(query):
    if set(query) - {"text", "history", "limit"}:
        raise ValueError("问句只接受 text、history、limit")
    history = query.get("history", [])
    if not isinstance(history, list) or len(history) > 4:
        raise ValueError("history 最多接受四轮用户问句")
    previous = [terms(value) for value in history]
    current = terms(query.get("text", ""))
    explicit = topic_for(current)
    latest = next((value for tokens in reversed(previous) if (value := topic_for(tokens))), None)
    limit = query.get("limit", 3)
    if type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError("limit 须为 1 至 5 的整数")
    return current, explicit or latest, limit


def visible(records, context):
    level = ROLE_LEVEL.get(context.get("role"), 0)
    return [row for row in records if not row.get("withdrawn") and level >= ACCESS[row["access"]]]


def _contains(term, tokens):
    """与逐行 lexical_matches 等价的命中判定：精确相等，或 CJK 词作为子串出现在问句词中。"""
    if term in tokens:
        return True
    return any(ord(ch) > 127 for ch in term) and any(term in word for word in tokens)


def build_index(records):
    """预建发布级只读索引：按访问级别的文档频率、行词集、全局词表和话题分组。

    一个发布的段落不可变，索引可随 generation 缓存复用，避免每次查询重扫全量段落。
    频率按可见级别分别统计，使每个角色看到的 3 分/2 分判定与逐行重算完全一致。
    """
    rows = []
    by_topic = defaultdict(list)
    frequencies_by_level = {0: Counter(), 1: Counter(), 2: Counter()}
    for row in records:
        term_set = frozenset(row["terms"])
        entry = {"row": row, "terms": term_set, "term_list": tuple(sorted(term_set))}
        rows.append(entry)
        by_topic[row["topic"]].append(entry)
        level = ACCESS[row["access"]]
        for visible_level, counter in frequencies_by_level.items():
            if visible_level >= level:
                counter.update(term_set)
    global_terms = frozenset(frequencies_by_level[2])
    return {"rows": rows, "by_topic": dict(by_topic),
            "frequencies_by_level": frequencies_by_level, "global_terms": global_terms}


def score_index(index, tokens, topics, threshold=2, access_level=0):
    """在预建索引上评分。topics 为空表示不限话题；否则只扫这些话题分组。"""
    if topics:
        entries = [entry for topic in topics for entry in index["by_topic"].get(topic, ())]
    else:
        entries = index["rows"]
    result = []
    frequencies = index["frequencies_by_level"][access_level]
    for entry in entries:
        row = entry["row"]
        if access_level < ACCESS[row["access"]] or row.get("withdrawn"):
            continue
        hits = {term for term in entry["term_list"] if _contains(term, tokens)}
        if not hits:
            continue
        score = (sum(3 if frequencies[hit] == 1 else 2 for hit in hits)
                 + (2 if row["topic"] in topics else 0))
        if score >= threshold:
            result.append((score, row, sorted(hits)))
    return sorted(result, key=lambda item: (-item[0], -item[1]["version"], item[1]["id"]))


def redact(text, redact_contacts):
    count = 0
    if redact_contacts:
        text, emails = EMAIL.subn("[联系信息已隐藏]", text)
        text, phones = PHONE.subn("[联系信息已隐藏]", text)
        count = emails + phones
    text, internal = INTERNAL.subn("[内部编号已隐藏]", text)
    return text, count + internal
