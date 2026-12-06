"""Hashtags and keyword clusters for English and Chinese text.

Chinese text is segmented with character n-grams rather than a dictionary, so
the package does not need a segmentation dependency. N-grams that are only
pieces of a longer repeated phrase are dropped.
"""

from __future__ import annotations

import re
from collections import Counter

_SCRIPT = r"\u3400-\u4dbf\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af"
HASHTAG_RE = re.compile(rf"#([\w{_SCRIPT}]+)", re.UNICODE)
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9']{2,}")
CJK_RE = re.compile(rf"[{_SCRIPT}]+")
URL_RE = re.compile(r"https?://\S+")
MENTION_RE = re.compile(r"@[A-Za-z0-9_]{1,15}")

ENGLISH_STOP = {
    "the",
    "and",
    "for",
    "that",
    "this",
    "with",
    "you",
    "your",
    "yours",
    "are",
    "was",
    "were",
    "been",
    "have",
    "has",
    "had",
    "not",
    "but",
    "just",
    "about",
    "into",
    "from",
    "they",
    "them",
    "their",
    "what",
    "when",
    "how",
    "who",
    "which",
    "out",
    "all",
    "more",
    "some",
    "any",
    "can",
    "will",
    "would",
    "could",
    "should",
    "our",
    "ours",
    "she",
    "her",
    "his",
    "him",
    "its",
    "it's",
    "than",
    "then",
    "too",
    "very",
    "also",
    "because",
    "while",
    "there",
    "here",
    "over",
    "under",
    "after",
    "before",
    "again",
    "only",
    "own",
    "same",
    "other",
    "such",
    "did",
    "does",
    "doing",
    "don",
    "don't",
    "i'm",
    "i've",
    "we're",
    "that's",
    "there's",
    "http",
    "https",
    "www",
    "com",
    "count",
    "week",
    "stop",
}

# Particles that show up as tails of a character gram, not as a topic.
_EDGE = set("的了是在和与或及把被对从到让还很但而也就都这那")

CHINESE_STOP = {
    "的",
    "了",
    "和",
    "是",
    "在",
    "我",
    "你",
    "我们",
    "也",
    "就",
    "都",
    "一个",
    "没有",
    "这",
    "那",
    "与",
    "或",
    "及",
    "被",
    "把",
    "对",
    "从",
    "到",
    "让",
    "还",
    "很",
    "但",
    "而",
    "如果",
    "因为",
    "所以",
    "不是",
    "什么",
    "怎么",
    "这个",
    "那个",
    "自己",
    "可以",
    "已经",
    "然后",
    "以及",
    "还有",
    "一些",
    "这些",
    "那些",
    "他们",
    "它们",
    "就是",
    "还是",
    "或者",
    "而且",
    "不过",
    "只是",
    "时候",
    "今天",
    "明天",
    "昨天",
    "不会",
    "不能",
    "一下",
    "一点",
    "一种",
    "这样",
    "那样",
    "这里",
    "那里",
}


def extract_hashtags(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for tag in HASHTAG_RE.findall(text or ""):
        norm = tag.lower() if tag.isascii() else tag
        if norm not in seen:
            seen.add(norm)
            found.append(norm)
    return found


def _is_cjk(token: str) -> bool:
    return bool(token) and bool(CJK_RE.fullmatch(token))


def _trim_edges(token: str) -> str:
    start = 0
    end = len(token)
    while start < end and token[start] in _EDGE:
        start += 1
    while end > start and token[end - 1] in _EDGE:
        end -= 1
    return token[start:end]


def _candidates(text: str) -> set[str]:
    cleaned = URL_RE.sub(" ", text or "")
    cleaned = MENTION_RE.sub(" ", cleaned)
    cleaned = HASHTAG_RE.sub(" ", cleaned)
    found: set[str] = set()
    for word in WORD_RE.findall(cleaned):
        token = word.lower().strip("'")
        if len(token) >= 3 and token not in ENGLISH_STOP:
            found.add(token)
    for run in CJK_RE.findall(cleaned):
        if run in CHINESE_STOP:
            continue
        # Keep a repeated sentence (or its opening) as one phrase, plus short
        # grams so a word that also appears inside other sentences can surface.
        phrase = _trim_edges(run)
        if 2 <= len(phrase) <= 18:
            found.add(phrase)
        elif len(phrase) > 18:
            found.add(phrase[:12])
        for size in (2, 3, 4):
            if len(run) < size:
                continue
            for index in range(0, len(run) - size + 1):
                gram = _trim_edges(run[index : index + size])
                if len(gram) >= 2 and gram not in CHINESE_STOP:
                    found.add(gram)
    return found


def mine_keywords(documents: list[tuple[str, str]]) -> dict[str, list[str]]:
    """Return up to six keywords per document id.

    `documents` is a list of `(id, text)` pairs. Keywords must occur in at least
    two documents when the corpus has eight or more texts.
    """
    per_doc = {doc_id: _candidates(text) for doc_id, text in documents}
    counts: Counter[str] = Counter()
    for tokens in per_doc.values():
        counts.update(tokens)
    minimum = 2 if len(per_doc) >= 8 else 1
    kept = {token for token, count in counts.items() if count >= minimum}
    per_doc, counts, kept = _collapse_cjk(per_doc, counts, kept)
    assigned: dict[str, list[str]] = {}
    for doc_id, tokens in per_doc.items():
        chosen = [token for token in tokens if token in kept]
        chosen.sort(key=lambda token: (-len(token), -counts[token], token))
        assigned[doc_id] = chosen[:6]
    return assigned


def _collapse_cjk(per_doc: dict[str, set[str]], counts: Counter[str], kept: set[str]):
    """Prefer a repeated phrase over the sliding windows inside it."""
    drop: set[str] = set()
    phrases = sorted((token for token in kept if _is_cjk(token)), key=len, reverse=True)
    for token in phrases:
        for phrase in phrases:
            if len(phrase) <= len(token):
                break
            if token in phrase and counts[token] <= counts[phrase] * 1.25:
                drop.add(token)
                break
    windows = [token for token in phrases if token not in drop and len(token) >= 3]
    for left in windows:
        if left in drop:
            continue
        for right in windows:
            if right in drop or left == right:
                continue
            overlaps = left[1:] == right[:-1] or right[1:] == left[:-1]
            if not overlaps:
                continue
            if abs(counts[left] - counts[right]) > max(
                1, int(0.25 * max(counts[left], counts[right]))
            ):
                continue
            if counts[left] == counts[right]:
                drop.add(max(left, right))
            elif counts[left] > counts[right]:
                drop.add(right)
            else:
                drop.add(left)
    kept -= drop
    if not drop:
        return per_doc, counts, kept
    reduced = {
        doc_id: {token for token in tokens if token in kept} for doc_id, tokens in per_doc.items()
    }
    reduced_counts: Counter[str] = Counter()
    for tokens in reduced.values():
        reduced_counts.update(tokens)
    return reduced, reduced_counts, kept
