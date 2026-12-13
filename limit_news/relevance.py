from __future__ import annotations

import json
import re


def contains(text: str, term: str) -> bool:
    if re.fullmatch(r"[\x00-\x7f]+", term):
        return re.search(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])", text.lower()) is not None
    return term.lower() in text.lower()


class RelevanceFilter:
    def __init__(self, path):
        self.rules = json.loads(path.read_text(encoding="utf-8"))

    def classify(self, title: str, content: str, category: str) -> dict:
        # 避免页脚/相关文章给无关文章带来大量关键词命中。
        text = title + "\n" + content[:12000]
        keywords = [term for term in self.rules["market_keywords"] if contains(text, term)]
        entities = [name for name, terms in self.rules["entities"].items() if any(contains(text, t) for t in terms)]
        sectors = [name for name, terms in self.rules["sectors"].items() if any(contains(text, t) for t in terms)]
        positive = [term for term in self.rules["positive_signals"] if contains(text, term)]
        negative = [term for term in self.rules["negative_signals"] if contains(text, term)]
        # 财经专栏宽进；社会/人物/国际专栏必须命中市场关键词或关注实体。
        accepted = category == "finance" or bool(keywords or entities)
        label = (
            "分歧线索" if positive and negative else "利好线索" if positive else "利空线索" if negative else "待研判"
        )
        return {
            "accepted": accepted,
            "relevance_score": min(100, (25 if category == "finance" else 0) + len(keywords) * 6 + len(entities) * 12),
            "matched_keywords": keywords,
            "market_tags": sectors,
            "entities": entities,
            "impact_label": label,
            "impact_evidence": {
                "method": "keyword_rules",
                "positive": positive,
                "negative": negative,
                "note": "仅为词语线索，未判断受益/受损对象、否定语境和股价反应；需人工核实",
            },
        }
