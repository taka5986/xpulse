"""Optional topic labels and a 'what worked' note via any OpenAI-compatible API.

Nothing is sent unless the caller passes --llm. The API key is read from the
environment and is never written into the report.
"""

from __future__ import annotations

import json
import math
import os
import sys
from urllib.parse import urlparse

import httpx

from xpulse.redact import redact
from xpulse.timeutil import to_utc_iso

SYSTEM = (
    "You help a creator read their own analytics. Use only the numbers and post "
    "text in the user message. Do not invent metrics. If you cite a number, it must "
    "appear in the input. Do not recommend buying followers, engagement pods, "
    "follow-for-follow, automated likes, or anything that manipulates the platform. "
    "Return a single JSON object with keys topics, patterns, and experiments."
)
LABEL_SYSTEM = (
    "Label each post with a short topic of at most six words, using only that post's text. "
    'Return a single JSON object {"labels": [{"id": "...", "label": "..."}]}. '
    "Do not invent metrics. Do not recommend engagement manipulation."
)
LABEL_BATCH = 20


def llm_settings() -> dict | None:
    if os.environ.get("XPULSE_LLM_API_KEY"):
        key = os.environ["XPULSE_LLM_API_KEY"]
        source = "XPULSE_LLM_API_KEY"
    elif os.environ.get("OPENAI_API_KEY"):
        key = os.environ["OPENAI_API_KEY"]
        source = "OPENAI_API_KEY"
    else:
        return None
    base = (
        os.environ.get("XPULSE_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or "https://api.openai.com/v1"
    )
    model = os.environ.get("XPULSE_LLM_MODEL") or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
    return {"api_key": key, "base_url": base.rstrip("/"), "model": model, "key_source": source}


def enrich_report(
    report: dict,
    *,
    posts=None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 45,
) -> dict:
    """Return a JSON-serializable LLM block. Never raises for a model failure.

    ``posts`` are labeled one batch at a time. Nothing is sent unless this
    function is called, which only happens for ``--llm``.
    """
    settings = llm_settings()
    if settings is None:
        return {
            "error": "No LLM key found. Set XPULSE_LLM_API_KEY or OPENAI_API_KEY. Nothing was sent.",
            "patterns": [],
            "experiments": [],
            "topics": [],
            "post_labels": [],
        }
    label_posts = _posts_to_label(report, posts)
    batches = math.ceil(len(label_posts) / LABEL_BATCH) if label_posts else 0
    requests = 1 + batches
    host = urlparse(settings["base_url"]).netloc or settings["base_url"]
    print(
        f"Sending a summary and {len(label_posts)} post label(s) in {batches} batch(es) "
        f"({requests} request(s)) to {host} model {settings['model']} "
        f"(key from {settings['key_source']}). Post text is included.",
        file=sys.stderr,
    )
    parsed = _complete(settings, SYSTEM, _payload(report), transport=transport, timeout=timeout)
    if isinstance(parsed, str):
        return _failed(settings["model"], parsed)
    topics = _topics(parsed.get("topics"))[:8]
    _apply_topic_labels(report, topics)
    post_labels, label_error = _label_batches(
        settings, label_posts, transport=transport, timeout=timeout
    )
    _apply_post_labels(report, post_labels)
    return {
        "model": settings["model"],
        "error": None,
        "patterns": _strings(parsed.get("patterns"))[:6],
        "experiments": _strings(parsed.get("experiments"))[:4],
        "topics": topics,
        "post_labels": post_labels,
        "labeled_posts": len(post_labels),
        "requests": requests,
        "label_error": label_error,
    }


def _posts_to_label(report: dict, posts) -> list[dict]:
    if not posts:
        return []
    start = (report.get("period") or {}).get("start")
    end = (report.get("period") or {}).get("end")
    chosen = []
    seen: set[str] = set()
    for post in posts:
        if start and end:
            stamp = to_utc_iso(post.created_at)
            if not (start <= stamp < end):
                continue
        text = (getattr(post, "display_text", None) or getattr(post, "text", "") or "").strip()
        post_id = str(getattr(post, "id", "") or "")
        if not text or not post_id or post_id in seen:
            continue
        seen.add(post_id)
        chosen.append({"id": post_id, "text": text[:400]})
    return chosen


def _label_batches(settings: dict, posts: list[dict], *, transport, timeout: float):
    labeled: list[dict] = []
    error = None
    for offset in range(0, len(posts), LABEL_BATCH):
        batch = posts[offset : offset + LABEL_BATCH]
        payload = json.dumps({"posts": batch}, ensure_ascii=False)
        parsed = _complete(settings, LABEL_SYSTEM, payload, transport=transport, timeout=timeout)
        if isinstance(parsed, str):
            error = parsed
            break
        labeled.extend(_post_label_rows(parsed.get("labels")))
    return labeled, error


def _apply_post_labels(report: dict, labels: list[dict]) -> None:
    by_id = {row["id"]: row["label"] for row in labels}
    for bucket in ("top_posts", "outliers"):
        for row in report.get(bucket) or []:
            label = by_id.get(str(row.get("id") or ""))
            if label:
                row["llm_label"] = label


def _complete(settings: dict, system: str, user: str, *, transport, timeout: float):
    url = settings["base_url"] + "/chat/completions"
    body = {
        "model": settings["model"],
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {"Authorization": f"Bearer {settings['api_key']}", "Content-Type": "application/json"}
    try:
        with httpx.Client(transport=transport, timeout=timeout, follow_redirects=False) as client:
            response = client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        return f"The language model request failed ({type(exc).__name__})."
    if response.status_code >= 400:
        return f"The language model returned HTTP {response.status_code}."
    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return "The language model response was not usable JSON."
    parsed = _parse_content(content)
    if parsed is None:
        return "The language model did not return the expected JSON object."
    return parsed


def _post_label_rows(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        post_id = redact(str(item.get("id") or "")).strip()
        label = redact(str(item.get("label") or "")).strip()
        if post_id and label:
            rows.append({"id": post_id, "label": label})
    return rows


def _apply_topic_labels(report: dict, labels: list[dict]) -> None:
    """Stamp model labels onto topic rows and top posts that share a keyword."""
    for label in labels:
        names = {word.casefold() for word in label.get("keywords") or [] if word}
        names.add(str(label.get("label") or "").casefold())
        names.discard("")
        for row in report.get("topics") or []:
            if str(row.get("name") or "").casefold() in names:
                row["label"] = label["label"]
        for row in report.get("top_posts") or []:
            haystack = " ".join(
                [str(row.get("text") or "")]
                + [str(item) for item in row.get("keywords") or []]
                + [str(item) for item in row.get("labels") or []]
            ).casefold()
            if any(name and name in haystack for name in names):
                row["llm_label"] = label["label"]


def _payload(report: dict) -> str:
    brief = {
        "demo": report.get("demo"),
        "timezone": report.get("timezone"),
        "period": report.get("period"),
        "score": report.get("score_basis_label"),
        "summary": report.get("summary"),
        "recommendations": report.get("recommendations"),
        "best_times": report.get("best_times"),
        "formats": [
            {
                "format": row.get("format"),
                "posts": row.get("posts"),
                "lift": row.get("lift"),
            }
            for row in report.get("formats") or []
            if isinstance(row, dict) and row.get("posts")
        ],
        "topics": [
            {
                "kind": row.get("kind"),
                "name": row.get("name"),
                "posts": row.get("posts"),
                "lift": row.get("lift"),
            }
            for row in (report.get("topics") or [])[:12]
            if isinstance(row, dict)
        ],
        "top_posts": [
            {
                "time": row.get("local_time"),
                "text": row.get("text"),
                "labels": row.get("labels") or [],
                "impressions": row.get("impressions"),
                "engagement_rate": row.get("engagement_rate"),
                "imp_per_1k": row.get("imp_per_1k"),
            }
            for row in (report.get("top_posts") or [])[:8]
            if isinstance(row, dict)
        ],
        "shared_traits": (report.get("shared_traits") or {}).get("text")
        if isinstance(report.get("shared_traits"), dict)
        else None,
    }
    return (
        "Summarize what worked for this creator. topics: 4 to 8 labels with keywords and a one-sentence summary. "
        "patterns: up to 6 short observations. experiments: up to 4 next posts to try, grounded in the numbers. "
        "JSON only.\n\n" + json.dumps(brief, ensure_ascii=False)
    )


def _parse_content(content: str) -> dict | None:
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[: text.rfind("```")]
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _strings(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [redact(str(item)).strip() for item in value if str(item).strip()]


def _topics(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        keywords = item.get("keywords") if isinstance(item.get("keywords"), list) else []
        rows.append(
            {
                "label": redact(str(item.get("label") or "")).strip(),
                "keywords": [redact(str(word)).strip() for word in keywords if str(word).strip()],
                "summary": redact(str(item.get("summary") or "")).strip(),
            }
        )
    return [row for row in rows if row["label"]]


def _failed(model: str, message: str) -> dict:
    return {
        "model": model,
        "error": message,
        "patterns": [],
        "experiments": [],
        "topics": [],
        "post_labels": [],
        "labeled_posts": 0,
        "requests": 0,
        "label_error": None,
    }
