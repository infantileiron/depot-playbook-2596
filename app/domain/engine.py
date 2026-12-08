from .conversation import (COMPOUND_DAMAGE_SIGNALS, COMPOUND_RETURN_SIGNALS, ROLE_LEVEL,
                           TOPIC_GUIDANCE_ORDER, build_index, parse, redact,
                           score_index, visible)

# 复合情形（同一还件同时触发多个条款）的固定处置动作。
# 先后顺序在 TOPIC_GUIDANCE_ORDER 中固定：先归还安排，后验收点交。
TOPIC_ACTIONS = {
    "return": "先联系柜台安排超时归还，由柜台与下位借用人协调，借用人暂不自行点交。",
    "inspection": "柜台安排后，再按包装清单逐项点交并登记破损，由值守完成验收记录。",
    "pickup": "先按取件规程完成取件安排，再进入后续环节。",
}
CLARIFY_REPLY = "请补充取件、归还或验收及具体情形。"


def _level(context):
    return ROLE_LEVEL.get(context.get("role"), 0)


def _item(score, row, hits, redact_contacts):
    evidence, count = redact(row["passage"], redact_contacts)
    label, title_count = redact(row["title"], redact_contacts)
    return {
        "id": row["id"], "title": label, "passage": evidence, "score": score,
        "redaction_count": count + title_count, "matched_terms": hits,
        "citation": {"source": row["source"], "document_version": row["version"],
                     "section": row["section"]},
    }


def _single_topic(tokens, topic, threshold, index, level, redact_contacts, limit):
    ranked = score_index(index, tokens, (topic,) if topic else (), 2, level)
    ambiguous = topic is None and ranked and len({
        row["topic"] for score, row, _ in ranked if score == ranked[0][0]
    }) > 1
    candidates = [entry for entry in ranked if entry[0] >= threshold]
    if ambiguous or not candidates:
        return {"items": [], "metadata": {"status": "clarify" if ambiguous else "abstain",
                                           "recognized_topic": topic, "reply": CLARIFY_REPLY}}
    items = [_item(score, row, hits, redact_contacts) for score, row, hits in candidates[:limit]]
    return {"items": items, "metadata": {"status": "cited", "recognized_topic": topic}}


def _compound(tokens, threshold, index, level, redact_contacts, limit):
    """超时归还 + 破损验收复合问句：两个条款分别用各自信号定位，输出固定先后的步骤指引。

    任一条款在当前角色下无达阈依据则返回 None，由调用方决定安全弃权或回退普通检索。
    """
    return_signal = tokens & COMPOUND_RETURN_SIGNALS
    damage_signal = tokens & COMPOUND_DAMAGE_SIGNALS
    ranked_return = [entry for entry in score_index(index, return_signal, ("return",), 2, level)
                     if entry[0] >= threshold]
    ranked_inspection = [entry for entry in score_index(
        index, damage_signal, ("inspection",), 2, level) if entry[0] >= threshold]
    if not ranked_return or not ranked_inspection:
        return None
    ranked_by_topic = {"return": ranked_return, "inspection": ranked_inspection}
    ordered = [topic for topic in TOPIC_GUIDANCE_ORDER if topic in ranked_by_topic]
    items, steps = [], []
    for order, topic in enumerate(ordered, start=1):
        score, row, hits = ranked_by_topic[topic][0]
        item = _item(score, row, hits, redact_contacts)
        items.append(item)
        steps.append({
            "order": order, "topic": topic, "item_id": row["id"],
            "action": TOPIC_ACTIONS[topic], "citation": item["citation"], "quote": item["passage"],
        })
    for topic in ordered:
        for score, row, hits in ranked_by_topic[topic][1:]:
            if len(items) >= limit:
                break
            items.append(_item(score, row, hits, redact_contacts))
    reply = "下一步：" + "；".join(
        f"{step['order']}. {step['action']}（依据 {step['citation']['source']} "
        f"v{step['citation']['document_version']} §{step['citation']['section']}）"
        for step in steps) + "。"
    return {"items": items[:limit], "metadata": {
        "status": "guided", "recognized_topic": None, "recognized_topics": ordered,
        "guidance": steps, "reply": reply}}


def _compound_requested(tokens):
    """问句是否同时表达了归还安排侧与破损验收侧的意图（两侧信号都须实际出现）。"""
    return bool(tokens & COMPOUND_RETURN_SIGNALS) and bool(tokens & COMPOUND_DAMAGE_SIGNALS)


def run(query, records, policy, context, index=None, access_level=None):
    tokens, topic, limit = parse(query)
    if not isinstance(policy.get("redact_contacts"), bool):
        raise ValueError("redact_contacts 须为布尔值")
    threshold = policy.get("minimum_score")
    if type(threshold) is not int or not 2 <= threshold <= 24:
        raise ValueError("minimum_score 须为 2 至 24 的整数")
    # 调用方传入的 records 若已按角色过滤，则按全可见级别评分，过滤不再重复执行。
    level = _level(context) if access_level is None else access_level
    index = index or build_index(records)
    if _compound_requested(tokens):
        guided = _compound(tokens, threshold, index, level,
                           policy["redact_contacts"], limit)
        if guided is not None:
            return guided
        # 低权限角色（如 viewer）看不到 staff 验收段时，拿不到完整两步依据：
        # 回退到普通检索，使其仍可获得公开的单条款答复，而不是被强制弃权。
    return _single_topic(tokens, topic, threshold, index, level,
                         policy["redact_contacts"], limit)


def evaluate(query, records, policy, context):
    return run(query, visible(records, context), policy, context, access_level=2)
