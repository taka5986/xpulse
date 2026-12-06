"""Turn X API v2 post and user objects into records.

The parser accepts the field names used by the current API (`note_tweet`,
`referenced_tweets`, `retweet_count`) and the renamed aliases that show up in
newer schemas (`note_post`, `referenced_posts`, `repost_count`).
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlparse

from xpulse.errors import XPulseError
from xpulse.models import Account, Metric, Post
from xpulse.timeutil import parse_datetime

_INTERNAL_HOSTS = {
    "x.com",
    "twitter.com",
    "mobile.x.com",
    "mobile.twitter.com",
    "pic.x.com",
    "pic.twitter.com",
    "t.co",
    "fxtwitter.com",
    "vxtwitter.com",
}


def is_external_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host or parsed.scheme not in {"http", "https"}:
        return False
    if host in _INTERNAL_HOSTS or host.endswith(".x.com") or host.endswith(".twitter.com"):
        return False
    return True


def _pick(*values):
    for value in values:
        if value is None or value == "":
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _entity_bags(tweet: dict) -> list[dict]:
    bags = []
    if isinstance(tweet.get("entities"), dict):
        bags.append(tweet["entities"])
    note = tweet.get("note_tweet") or tweet.get("note_post") or {}
    if isinstance(note, dict) and isinstance(note.get("entities"), dict):
        bags.append(note["entities"])
    return bags


def _hashtags(tweet: dict, text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for bag in _entity_bags(tweet):
        for item in bag.get("hashtags") or []:
            tag = item.get("tag") if isinstance(item, dict) else None
            if tag:
                _add_tag(found, seen, str(tag))
    for tag in _regex_hashtags(text):
        _add_tag(found, seen, tag)
    return found


def _add_tag(found: list[str], seen: set[str], tag: str) -> None:
    norm = tag.lower() if tag.isascii() else tag
    if norm and norm not in seen:
        seen.add(norm)
        found.append(norm)


def _regex_hashtags(text: str) -> list[str]:
    import re

    return re.findall(r"#([\w\u4e00-\u9fff]+)", text, flags=re.UNICODE)


def _urls(tweet: dict) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for bag in _entity_bags(tweet):
        for item in bag.get("urls") or []:
            if not isinstance(item, dict):
                continue
            expanded = item.get("unwound_url") or item.get("expanded_url") or ""
            if expanded and is_external_url(expanded) and expanded not in seen:
                seen.add(expanded)
                found.append(expanded)
    return found


def _mentions(tweet: dict) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for bag in _entity_bags(tweet):
        for item in bag.get("mentions") or []:
            if isinstance(item, dict) and item.get("username"):
                name = str(item["username"])
                if name not in seen:
                    seen.add(name)
                    found.append(name)
    return found


def _refs(tweet: dict) -> list[dict]:
    raw = tweet.get("referenced_tweets") or tweet.get("referenced_posts") or []
    refs = []
    for item in raw:
        if isinstance(item, dict) and item.get("type") and item.get("id") is not None:
            refs.append({"type": str(item["type"]), "id": str(item["id"])})
    return refs


def _media(tweet: dict, includes: dict | None) -> list[dict]:
    index = {}
    for item in (includes or {}).get("media") or []:
        if isinstance(item, dict) and item.get("media_key"):
            index[item["media_key"]] = item
    keys = ((tweet.get("attachments") or {}).get("media_keys")) or []
    media = []
    for key in keys:
        item = index.get(key) or {}
        media.append({"media_key": str(key), "type": str(item.get("type") or "unknown")})
    return media


def _snowflake_time(post_id: str) -> datetime | None:
    try:
        number = int(post_id)
    except (TypeError, ValueError):
        return None
    if number < 1:
        return None
    millis = (number >> 22) + 1288834974657
    try:
        return datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_tweet(
    tweet: dict,
    includes: dict | None = None,
    *,
    user_id: str | None = None,
    source: str = "api",
    captured_at: datetime | None = None,
    permalink: str | None = None,
) -> Post:
    if not isinstance(tweet, dict) or tweet.get("id") is None:
        raise XPulseError("API post object is missing an id.")
    post_id = str(tweet["id"])
    author = str(tweet["author_id"]) if tweet.get("author_id") else user_id
    if not author:
        raise XPulseError(f"Post {post_id} is missing author_id.")
    note = tweet.get("note_tweet") or tweet.get("note_post") or {}
    note_text = note.get("text") if isinstance(note, dict) else None
    text = str(tweet.get("text") or "")
    display = note_text or text
    if tweet.get("created_at"):
        created = parse_datetime(str(tweet["created_at"]))
    else:
        created = _snowflake_time(post_id)
        if created is None:
            raise XPulseError(f"Post {post_id} is missing created_at.")
    refs = _refs(tweet)
    public = tweet.get("public_metrics") or {}
    private = tweet.get("non_public_metrics") or {}
    organic = tweet.get("organic_metrics") or {}
    if not isinstance(public, dict):
        public = {}
    if not isinstance(private, dict):
        private = {}
    if not isinstance(organic, dict):
        organic = {}
    metric = None
    if captured_at is not None or any(
        isinstance(bag, dict) and bag for bag in (public, private, organic)
    ):
        moment = captured_at or datetime.now(timezone.utc)
        metric = Metric(
            captured_at=moment,
            impressions=_pick(public.get("impression_count"), private.get("impression_count")),
            organic_impressions=_pick(organic.get("impression_count")),
            likes=_pick(public.get("like_count"), organic.get("like_count")),
            reposts=_pick(
                public.get("repost_count"),
                public.get("retweet_count"),
                organic.get("repost_count"),
                organic.get("retweet_count"),
            ),
            replies=_pick(public.get("reply_count"), organic.get("reply_count")),
            quotes=_pick(public.get("quote_count"), organic.get("quote_count")),
            bookmarks=_pick(public.get("bookmark_count"), organic.get("bookmark_count")),
            url_link_clicks=_pick(private.get("url_link_clicks"), organic.get("url_link_clicks")),
            user_profile_clicks=_pick(
                private.get("user_profile_clicks"), organic.get("user_profile_clicks")
            ),
            engagements_reported=_pick(private.get("engagements"), organic.get("engagements")),
            source=source,
        )
    own_permalink = permalink
    if own_permalink is None and source == "api":
        own_permalink = f"https://x.com/i/web/status/{post_id}"
    return Post(
        id=post_id,
        user_id=author,
        text=text,
        note_text=str(note_text) if note_text else None,
        created_at=created,
        conversation_id=str(tweet["conversation_id"]) if tweet.get("conversation_id") else post_id,
        in_reply_to_user_id=str(tweet["in_reply_to_user_id"])
        if tweet.get("in_reply_to_user_id")
        else None,
        lang=str(tweet["lang"]) if tweet.get("lang") else None,
        refs=refs,
        hashtags=_hashtags(tweet, display or ""),
        urls=_urls(tweet),
        mentions=_mentions(tweet),
        media=_media(tweet, includes),
        permalink=own_permalink,
        source=source,
        is_retweet=any(ref["type"] == "retweeted" for ref in refs),
        metrics=metric,
    )


def parse_user(payload: dict) -> tuple[Account, dict | None]:
    data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    if not isinstance(data, dict) or data.get("id") is None:
        raise XPulseError("API user object is missing an id.")
    created = parse_datetime(str(data["created_at"])) if data.get("created_at") else None
    account = Account(
        user_id=str(data["id"]),
        username=str(data["username"]) if data.get("username") else None,
        display_name=str(data["name"]) if data.get("name") else None,
        created_at=created,
    )
    metrics = data.get("public_metrics") if isinstance(data.get("public_metrics"), dict) else None
    return account, metrics
