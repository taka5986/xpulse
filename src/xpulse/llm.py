"""Optional topic labels and a 'what worked' note via any OpenAI-compatible API.

Nothing is sent unless the caller passes --llm. The API key is read from the
environment and is never written into the report.
"""

from __future__ import annotations

import json
import os
import sys
from urllib.parse import urlparse

import httpx

from xpulse.redact import redact

SYSTEM = (
    "You help a creator read their own analytics. Use only the numbers and post "
    "text in the user message. Do not invent metrics. If you cite a number, it must "
    "appear in the input. Do not recommend buying followers, engagement pods, "
    "follow-for-follow, automated likes, or anything that manipulates the platform. "
    "Return a single JSON object with keys topics, patterns, and experiments."
)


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
    report: dict, *, transport: httpx.BaseTransport | None = None, timeout: float = 45
) -> dict:
    """Return a JSON-serializable LLM block. Never raises for a model failure."""
    settings = llm_settings()
    if settings is None:
        return {
            "error": "No LLM key found. Set XPULSE_LLM_API_KEY or OPENAI_API_KEY. Nothing was sent.",
            "patterns": [],
            "experiments": [],
            "topics": [],
        }
    payload = _payload(report)
    url = settings["base_url"] + "/chat/completions"
    host = urlparse(settings["base_url"]).netloc or settings["base_url"]
    print(
        f"Sending a summary to {host} model {settings['model']} "
        f"(key from {settings['key_source']}). Post text is included.",
        file=sys.stderr,
    )
    body = {
        "model": settings["model"],
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": payload},
        ],
    }
    headers = {"Authorization": f"Bearer {settings['api_key']}", "Content-Type": "application/json"}
    try:
        with httpx.Client(transport=transport, timeout=timeout, follow_redirects=False) as client:
            response = client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        return _failed(
            settings["model"], f"The language model request failed ({type(exc).__name__})."
        )
    if response.status_code >= 400:
        return _failed(
            settings["model"], f"The language model returned HTTP {response.status_code}."
        )
    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return _failed(settings["model"], "The language model response was not usable JSON.")
    parsed = _parse_content(content)
    if parsed is None:
        return _failed(
            settings["model"], "The language model did not return the expected JSON object."
        )
    topics = _topics(parsed.get("topics"))[:8]
    _apply_labels(report, topics)
    return {
        "model": settings["model"],
        "error": None,
        "patterns": _strings(parsed.get("patterns"))[:6],
        "experiments": _strings(parsed.get("experiments"))[:4],
        "topics": topics,
    }


def _apply_labels(report: dict, labels: list[dict]) -> None:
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
            {"format": row["format"], "posts": row["posts"], "lift": row["lift"]}
            for row in report.get("formats") or []
            if row.get("posts")
        ],
        "topics": [
            {"kind": row["kind"], "name": row["name"], "posts": row["posts"], "lift": row["lift"]}
            for row in (report.get("topics") or [])[:12]
        ],
        "top_posts": [
            {
                "time": row["local_time"],
                "text": row["text"],
                "labels": row["labels"],
                "impressions": row["impressions"],
                "engagement_rate": row["engagement_rate"],
                "imp_per_1k": row["imp_per_1k"],
            }
            for row in (report.get("top_posts") or [])[:8]
        ],
        "shared_traits": (report.get("shared_traits") or {}).get("text"),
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
    return {"model": model, "error": message, "patterns": [], "experiments": [], "topics": []}
