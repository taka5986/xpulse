"""Hashtags and keyword clusters for English and Chinese text.

Chinese is segmented with a boundary score: a span is kept when the characters
inside it stick together more than they stick to the characters on either side,
and function characters split a run. Sliding windows that cross a boundary,
such as 特运营要, are dropped. If jieba is installed it is used instead; it is
an optional extra, not a dependency.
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
# Function characters that break a Chinese run. 要 is included so 特运营要
# cannot survive as a topic fragment.
_FUNCTION = _EDGE | set("要会能吗呢吧啊个为以并其所之等来去又才更最太非未没别给向往")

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


def _clean_text(text: str) -> str:
    cleaned = URL_RE.sub(" ", text or "")
    cleaned = MENTION_RE.sub(" ", cleaned)
    return HASHTAG_RE.sub(" ", cleaned)


def _english_tokens(text: str) -> set[str]:
    found: set[str] = set()
    for word in WORD_RE.findall(text):
        token = word.lower().strip("'")
        if len(token) >= 3 and token not in ENGLISH_STOP:
            found.add(token)
    return found


def _jieba_words(text: str) -> list[str] | None:
    try:
        import jieba
    except ImportError:
        return None
    words = []
    for word in jieba.cut(text, cut_all=False):
        token = _trim_edges(str(word).strip())
        if _is_cjk(token) and 2 <= len(token) <= 8 and token not in CHINESE_STOP:
            words.append(token)
    return words


def _assoc(left: str, right: str, unigrams: Counter[str], bigrams: Counter[str]) -> float:
    if unigrams[left] == 0:
        return 0.0
    return bigrams[left + right] / unigrams[left]


def _boundary_score(
    run: str, start: int, end: int, unigrams: Counter[str], bigrams: Counter[str]
) -> float:
    """Positive when the span is tighter inside than across its edges."""
    gram = run[start:end]
    if len(gram) < 2:
        return 0.0
    internal = [
        _assoc(gram[index], gram[index + 1], unigrams, bigrams) for index in range(len(gram) - 1)
    ]
    cohesion = sum(internal) / len(internal)
    left = _assoc(run[start - 1], gram[0], unigrams, bigrams) if start else 0.0
    right = _assoc(gram[-1], run[end], unigrams, bigrams) if end < len(run) else 0.0
    return cohesion - max(left, right)


def _cjk_counts(texts: list[str]) -> tuple[Counter[str], Counter[str]]:
    unigrams: Counter[str] = Counter()
    bigrams: Counter[str] = Counter()
    for text in texts:
        for run in CJK_RE.findall(_clean_text(text)):
            unigrams.update(run)
            for index in range(len(run) - 1):
                bigrams[run[index : index + 2]] += 1
    return unigrams, bigrams


def _segment_run(run: str, unigrams: Counter[str], bigrams: Counter[str]) -> list[str]:
    pieces: list[str] = []
    buffer: list[str] = []
    for char in run:
        if char in _FUNCTION:
            if buffer:
                pieces.append("".join(buffer))
                buffer = []
        else:
            buffer.append(char)
    if buffer:
        pieces.append("".join(buffer))
    words: list[str] = []
    for piece in pieces:
        if len(piece) < 2:
            continue
        if len(piece) <= 4:
            words.append(piece)
            continue
        cuts = [0]
        for index in range(1, len(piece)):
            link = _assoc(piece[index - 1], piece[index], unigrams, bigrams)
            previous = (
                _assoc(piece[index - 2], piece[index - 1], unigrams, bigrams)
                if index >= 2
                else link
            )
            following = (
                _assoc(piece[index], piece[index + 1], unigrams, bigrams)
                if index + 1 < len(piece)
                else link
            )
            if link + 0.15 < previous and link + 0.15 < following:
                cuts.append(index)
        cuts.append(len(piece))
        for left, right in zip(cuts, cuts[1:], strict=False):
            if right - left >= 2:
                words.append(piece[left:right])
        for size in (2, 3, 4):
            if len(piece) < size:
                continue
            for index in range(0, len(piece) - size + 1):
                if _boundary_score(piece, index, index + size, unigrams, bigrams) >= 0.2:
                    words.append(piece[index : index + size])
    return words


def _cjk_tokens(text: str, unigrams: Counter[str], bigrams: Counter[str]) -> set[str]:
    jieba_words = _jieba_words(text)
    if jieba_words is not None:
        return set(jieba_words)
    found: set[str] = set()
    for run in CJK_RE.findall(text):
        if run in CHINESE_STOP:
            continue
        for word in _segment_run(run, unigrams, bigrams):
            token = _trim_edges(word)
            if len(token) >= 2 and token not in CHINESE_STOP:
                found.add(token)
        phrase = _trim_edges(run)
        if (
            2 <= len(phrase) <= 8
            and phrase not in CHINESE_STOP
            and not any(char in _FUNCTION for char in phrase)
        ):
            found.add(phrase)
    return found


def _candidates(text: str, unigrams: Counter[str], bigrams: Counter[str]) -> set[str]:
    cleaned = _clean_text(text)
    return _english_tokens(cleaned) | _cjk_tokens(cleaned, unigrams, bigrams)


def mine_keywords(documents: list[tuple[str, str]]) -> dict[str, list[str]]:
    """Return up to six keywords per document id.

    `documents` is a list of `(id, text)` pairs. Keywords must occur in at least
    two documents when the corpus has eight or more texts.
    """
    unigrams, bigrams = _cjk_counts([text for _doc_id, text in documents])
    per_doc = {doc_id: _candidates(text, unigrams, bigrams) for doc_id, text in documents}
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
