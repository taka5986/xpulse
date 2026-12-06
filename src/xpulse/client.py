"""Read-only X API v2 client.

Calls used:
- GET /2/users/me
- GET /2/users/by/username/:username
- GET /2/users/:id/tweets  (falls back to /2/users/:id/posts if the path is gone)
- GET /2/tweets            (falls back to /2/posts)
- POST /2/oauth2/token     (only from the auth module, to trade or refresh a token)

No write, like, follow, repost, or bookmark endpoints are called.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

from xpulse.errors import ApiError, AuthError, RateLimitError, XPulseError
from xpulse.parse import parse_tweet, parse_user
from xpulse.redact import redact

API_BASE = "https://api.x.com"
USER_AGENT = "xpulse/0.1.0"
MAX_SLEEP_SECONDS = 15 * 60

TWEET_PUBLIC_FIELDS = ",".join(
    [
        "id",
        "text",
        "created_at",
        "author_id",
        "conversation_id",
        "in_reply_to_user_id",
        "referenced_tweets",
        "attachments",
        "entities",
        "lang",
        "public_metrics",
        "note_tweet",
        "possibly_sensitive",
    ]
)
POST_PUBLIC_FIELDS = ",".join(
    [
        "id",
        "text",
        "created_at",
        "conversation_id",
        "attachments",
        "entities",
        "lang",
        "public_metrics",
        "note_post",
        "possibly_sensitive",
    ]
)
PRIVATE_FIELDS = "non_public_metrics,organic_metrics"
TWEET_EXPANSIONS = "attachments.media_keys,referenced_tweets.id,author_id"
POST_EXPANSIONS = "attachments.media_keys,referenced_posts,author_id,in_reply_to_user_id"
MEDIA_FIELDS = "media_key,type,url,preview_image_url,duration_ms,alt_text,public_metrics"
USER_FIELDS = "id,name,username,created_at,public_metrics,description"

# Documented X API v2 query parameters. User lookups accept user.fields and,
# optionally, expansions=pinned_tweet_id. They do not accept tweet expansions.
USER_QUERY_KEYS = frozenset({"user.fields", "expansions"})
USER_FIELD_VALUES = frozenset(
    {
        "affiliation",
        "connection_status",
        "created_at",
        "description",
        "entities",
        "id",
        "location",
        "most_recent_tweet_id",
        "name",
        "pinned_tweet_id",
        "profile_banner_url",
        "profile_image_url",
        "protected",
        "public_metrics",
        "receives_your_dm",
        "subscription_type",
        "url",
        "username",
        "verified",
        "verified_type",
        "withheld",
    }
)
USER_EXPANSION_VALUES = frozenset({"pinned_tweet_id"})
TIMELINE_QUERY_KEYS = frozenset(
    {
        "end_time",
        "exclude",
        "expansions",
        "max_results",
        "media.fields",
        "pagination_token",
        "place.fields",
        "poll.fields",
        "since_id",
        "start_time",
        "tweet.fields",
        "until_id",
        "user.fields",
    }
)
LOOKUP_QUERY_KEYS = frozenset(
    {
        "ids",
        "expansions",
        "media.fields",
        "place.fields",
        "poll.fields",
        "tweet.fields",
        "user.fields",
    }
)
TWEET_FIELD_VALUES = frozenset(
    {
        "attachments",
        "author_id",
        "context_annotations",
        "conversation_id",
        "created_at",
        "display_text_range",
        "edit_controls",
        "edit_history_tweet_ids",
        "entities",
        "geo",
        "id",
        "in_reply_to_user_id",
        "lang",
        "non_public_metrics",
        "note_tweet",
        "organic_metrics",
        "possibly_sensitive",
        "promoted_metrics",
        "public_metrics",
        "referenced_tweets",
        "reply_settings",
        "source",
        "text",
        "withheld",
    }
)
TWEET_EXPANSION_VALUES = frozenset(
    {
        "attachments.media_keys",
        "attachments.poll_ids",
        "author_id",
        "edit_history_tweet_ids",
        "entities.mentions.username",
        "geo.place_id",
        "in_reply_to_user_id",
        "referenced_tweets.id",
        "referenced_tweets.id.author_id",
    }
)
MEDIA_FIELD_VALUES = frozenset(
    {
        "alt_text",
        "duration_ms",
        "height",
        "media_key",
        "preview_image_url",
        "public_metrics",
        "type",
        "url",
        "variants",
        "width",
    }
)
EXCLUDE_VALUES = frozenset({"replies", "retweets"})


@dataclass
class FieldProfile:
    name: str
    fields_param: str
    public_fields: str
    expansions: str


PROFILES = (
    FieldProfile("tweet", "tweet.fields", TWEET_PUBLIC_FIELDS, TWEET_EXPANSIONS),
    FieldProfile("post", "post.fields", POST_PUBLIC_FIELDS, POST_EXPANSIONS),
)


@dataclass
class TimelineResult:
    posts: list = field(default_factory=list)
    newest_id: str | None = None
    oldest_id: str | None = None
    complete: bool = True
    skipped: int = 0


class XClient:
    def __init__(
        self,
        token_getter,
        *,
        base_url: str = API_BASE,
        transport: httpx.BaseTransport | None = None,
        sleeper=time.sleep,
        clock=time.time,
        refresher=None,
        on_wait=None,
        can_refresh: bool = False,
    ) -> None:
        self.token_getter = token_getter
        self.refresher = refresher
        self.can_refresh = can_refresh
        self.sleeper = sleeper
        self.clock = clock
        self.on_wait = on_wait
        self.profile = PROFILES[0]
        self.allow_private = True
        self.timeline_paths = ("/2/users/{user_id}/tweets", "/2/users/{user_id}/posts")
        self.lookup_paths = ("/2/tweets", "/2/posts")
        self._not_before = 0.0
        self._http = httpx.Client(
            base_url=base_url,
            transport=transport,
            timeout=httpx.Timeout(30.0),
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> XClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def get_me(self) -> tuple:
        body = self._get_json(
            "/2/users/me", {"user.fields": USER_FIELDS}, private=False, kind="user"
        )
        return parse_user(body)

    def get_user_by_username(self, username: str) -> tuple:
        cleaned = username.strip().lstrip("@")
        if not cleaned or "/" in cleaned or " " in cleaned:
            raise ApiError("Username must be a single handle without spaces.")
        path = "/2/users/by/username/" + quote(cleaned, safe="")
        body = self._get_json(path, {"user.fields": USER_FIELDS}, private=False, kind="user")
        return parse_user(body)

    def user_posts(
        self,
        user_id: str,
        *,
        since_id: str | None = None,
        until_id: str | None = None,
        max_posts: int = 3200,
        include_private: bool = True,
    ) -> TimelineResult:
        """Page the timeline with public fields only.

        ``include_private`` is accepted and ignored. Non-public and organic
        metrics are limited to posts under 30 days old, and requesting them on
        a whole timeline can return an empty page plus a next token. Sync asks
        for those fields afterwards, by id, and only for recent posts.
        ``max_results`` cannot be below 5, so a smaller ``--max-posts`` still
        requests 5 and keeps only what was asked for.
        """
        del include_private
        if max_posts < 1:
            raise ApiError("--max-posts must be at least 1.")
        collected = []
        newest = None
        oldest = None
        skipped = 0
        complete = False
        next_token = None
        empty_pages = 0
        while True:
            if len(collected) >= max_posts:
                complete = False
                break
            remaining = max_posts - len(collected)
            params = {
                "max_results": min(100, max(5, remaining)),
                "exclude": "retweets",
                "media.fields": MEDIA_FIELDS,
            }
            if since_id:
                params["since_id"] = since_id
            if until_id:
                params["until_id"] = until_id
            if next_token:
                params["pagination_token"] = next_token
            body = self._get_first_path(
                [path.format(user_id=quote(str(user_id), safe="")) for path in self.timeline_paths],
                params,
                private=False,
            )
            data = body.get("data") or []
            includes = body.get("includes") or {}
            meta = body.get("meta") or {}
            if newest is None and meta.get("newest_id"):
                newest = str(meta["newest_id"])
            if meta.get("oldest_id"):
                oldest = str(meta["oldest_id"])
            before = len(collected)
            for raw in data:
                if len(collected) >= max_posts:
                    break
                try:
                    collected.append(
                        parse_tweet(
                            raw, includes, user_id=str(user_id), captured_at=_now_utc(self.clock)
                        )
                    )
                except (XPulseError, TypeError, ValueError, KeyError):
                    skipped += 1
            next_token = meta.get("next_token")
            if not data and next_token:
                empty_pages += 1
                if empty_pages >= 20:
                    complete = False
                    break
                continue
            empty_pages = 0
            truncated = len(collected) >= max_posts and (len(collected) - before) < len(data)
            if truncated or (len(collected) >= max_posts and next_token):
                complete = False
                break
            if not next_token:
                complete = True
                break
        if newest is None and collected:
            newest = max(collected, key=lambda post: int(post.id) if post.id.isdigit() else 0).id
        if oldest is None and collected:
            oldest = min(collected, key=lambda post: int(post.id) if post.id.isdigit() else 0).id
        return TimelineResult(collected, newest, oldest, complete, skipped)

    def lookup_posts(
        self,
        ids: list[str],
        *,
        user_id: str | None = None,
        include_private: bool = True,
    ) -> list:
        found = []
        for chunk in _chunks([str(item) for item in ids], 100):
            params = {"ids": ",".join(chunk), "media.fields": MEDIA_FIELDS}
            body = self._get_first_path(
                list(self.lookup_paths),
                params,
                private=include_private and self.allow_private,
            )
            includes = body.get("includes") or {}
            for raw in body.get("data") or []:
                try:
                    found.append(
                        parse_tweet(
                            raw,
                            includes,
                            user_id=user_id,
                            captured_at=_now_utc(self.clock),
                        )
                    )
                except (XPulseError, TypeError, ValueError, KeyError):
                    continue
        return found

    def _get_first_path(self, paths: list[str], params: dict, *, private: bool) -> dict:
        last_error: ApiError | None = None
        for index, path in enumerate(paths):
            try:
                return self._get_json(path, params, private=private)
            except ApiError as exc:
                last_error = exc
                if exc.status == 404 and index < len(paths) - 1:
                    continue
                raise
        raise last_error or ApiError("X API request failed.")

    def _get_json(self, path: str, params: dict, *, private: bool, kind: str = "tweet") -> dict:
        if kind == "user":
            response = self._send(path, user_query(params))
            if response.status_code >= 400:
                raise ApiError(redact(_error_message(response)), status=response.status_code)
            try:
                body = response.json()
            except ValueError as exc:
                raise ApiError(
                    "X API returned a response that was not JSON.", status=response.status_code
                ) from exc
            if not isinstance(body, dict):
                raise ApiError("X API returned an unexpected payload.", status=response.status_code)
            return body
        original = dict(params)
        private_now = private and self.allow_private
        switched_profile = False
        dropped_private = False
        response = self._send(path, self._with_fields(original, private=private_now))
        while response.status_code in {400, 403}:
            if (
                response.status_code == 400
                and not switched_profile
                and self.profile.name == "tweet"
                and _invalid_field_request(response)
            ):
                self.profile = PROFILES[1]
                switched_profile = True
                response = self._send(path, self._with_fields(original, private=private_now))
                continue
            if (
                response.status_code == 403
                and private_now
                and not dropped_private
                and _private_metrics_denied(response)
            ):
                self.allow_private = False
                private_now = False
                dropped_private = True
                response = self._send(path, self._with_fields(original, private=False))
                continue
            break
        if response.status_code >= 400:
            raise ApiError(redact(_error_message(response)), status=response.status_code)
        try:
            body = response.json()
        except ValueError as exc:
            raise ApiError(
                "X API returned a response that was not JSON.", status=response.status_code
            ) from exc
        if not isinstance(body, dict):
            raise ApiError("X API returned an unexpected payload.", status=response.status_code)
        return body

    def _with_fields(self, params: dict, *, private: bool) -> dict:
        merged = dict(params)
        fields = self.profile.public_fields
        if private:
            fields = fields + "," + PRIVATE_FIELDS
        merged[self.profile.fields_param] = fields
        merged["expansions"] = self.profile.expansions
        # Drop the other profile's parameter if a previous attempt left it behind.
        other = "post.fields" if self.profile.fields_param == "tweet.fields" else "tweet.fields"
        merged.pop(other, None)
        return merged

    def _send(self, path: str, params: dict) -> httpx.Response:
        refreshed = False
        for attempt in range(6):
            self._honor_reset()
            token = self.token_getter()
            if not token:
                raise AuthError(
                    "No X credentials found. Run `xpulse auth login` or set XPULSE_BEARER_TOKEN."
                )
            headers = {"Authorization": f"Bearer {token}"}
            try:
                response = self._http.get(path, params=params, headers=headers)
            except httpx.HTTPError as exc:
                raise ApiError(
                    f"Network error talking to the X API ({type(exc).__name__})."
                ) from exc
            self._note_rate_headers(response)
            if response.status_code == 429 or response.status_code >= 500:
                if attempt >= 5:
                    if response.status_code == 429:
                        raise RateLimitError(redact(_error_message(response)), status=429)
                    raise ApiError(redact(_error_message(response)), status=response.status_code)
                delay = _retry_delay(response, attempt, self.clock())
                scheduled = self._not_before - self.clock()
                if scheduled >= delay:
                    delay = 0
                if delay > MAX_SLEEP_SECONDS:
                    raise RateLimitError(
                        "Rate limit resets in "
                        f"{int(max(delay, scheduled))} seconds. "
                        "xpulse will not sleep longer than 15 minutes; re-run after the reset.",
                        status=429,
                    )
                if delay > 0:
                    if self.on_wait:
                        self.on_wait(delay, f"HTTP {response.status_code}")
                    self.sleeper(delay)
                continue
            if (
                response.status_code == 401
                and self.can_refresh
                and self.refresher
                and not refreshed
            ):
                self.refresher()
                refreshed = True
                continue
            return response
        raise ApiError("X API request failed after retries.")

    def _honor_reset(self) -> None:
        wait = self._not_before - self.clock()
        if wait > 0:
            if wait > MAX_SLEEP_SECONDS:
                raise RateLimitError(
                    f"Rate limit resets in {int(wait)} seconds. Re-run after the reset.",
                    status=429,
                )
            if self.on_wait:
                self.on_wait(wait, "rate limit")
            self.sleeper(wait)

    def _note_rate_headers(self, response: httpx.Response) -> None:
        remaining = response.headers.get("x-rate-limit-remaining")
        reset = response.headers.get("x-rate-limit-reset")
        if remaining is None or reset is None:
            return
        try:
            if int(remaining) <= 0:
                self._not_before = max(self._not_before, float(reset))
        except ValueError:
            return


def _now_utc(clock):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(clock(), tz=timezone.utc)


def _chunks(items: list[str], size: int):
    for index in range(0, len(items), size):
        yield items[index : index + size]


def _retry_delay(response: httpx.Response, attempt: int, now: float) -> float:
    retry_after = response.headers.get("retry-after")
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
    reset = response.headers.get("x-rate-limit-reset")
    if reset:
        try:
            return max(0.0, float(reset) - now + 0.5)
        except ValueError:
            pass
    return float(min(2**attempt, 60))


def user_query(params: dict) -> dict:
    """Parameters that /2/users/me and /2/users/by/username accept.

    Tweet expansions are not included. The only optional expansion is
    ``pinned_tweet_id``, and only when the caller asked for it.
    """
    query = {"user.fields": params.get("user.fields") or USER_FIELDS}
    if params.get("expansions") == "pinned_tweet_id":
        query["expansions"] = "pinned_tweet_id"
    return query


def endpoint_kind(path: str) -> str:
    if path == "/2/users/me" or path.startswith("/2/users/by/username/"):
        return "user"
    if path in {"/2/tweets", "/2/posts"}:
        return "lookup"
    return "timeline"


def query_errors(path: str, params: dict) -> list[str]:
    """Names of query values that the documented X API v2 endpoint does not allow."""
    kind = endpoint_kind(path)
    errors: list[str] = []
    keys = set(params)
    if kind == "user":
        extra = keys - USER_QUERY_KEYS
        if extra:
            errors.append("user endpoint params: " + ",".join(sorted(extra)))
        errors.extend(_csv_errors("user.fields", params.get("user.fields"), USER_FIELD_VALUES))
        expansion = params.get("expansions")
        if expansion:
            errors.extend(_csv_errors("expansions", expansion, USER_EXPANSION_VALUES))
        return errors
    allowed_keys = LOOKUP_QUERY_KEYS if kind == "lookup" else TIMELINE_QUERY_KEYS
    extra = keys - allowed_keys
    if extra:
        errors.append(f"{kind} params: " + ",".join(sorted(extra)))
    errors.extend(_csv_errors("tweet.fields", params.get("tweet.fields"), TWEET_FIELD_VALUES))
    errors.extend(_csv_errors("expansions", params.get("expansions"), TWEET_EXPANSION_VALUES))
    errors.extend(_csv_errors("media.fields", params.get("media.fields"), MEDIA_FIELD_VALUES))
    errors.extend(_csv_errors("user.fields", params.get("user.fields"), USER_FIELD_VALUES))
    errors.extend(_csv_errors("exclude", params.get("exclude"), EXCLUDE_VALUES))
    if "max_results" in params:
        try:
            count = int(params["max_results"])
        except (TypeError, ValueError):
            errors.append("max_results is not an integer")
        else:
            if count < 5 or count > 100:
                errors.append("max_results must be from 5 to 100")
    if kind == "lookup" and not params.get("ids"):
        errors.append("lookup requires ids")
    return errors


def _csv_errors(name: str, value: str | None, allowed: frozenset[str]) -> list[str]:
    if not value:
        return []
    bad = [item for item in value.split(",") if item and item not in allowed]
    if not bad:
        return []
    return [f"{name}: " + ",".join(bad)]


def _invalid_field_request(response: httpx.Response) -> bool:
    """True only when the tweet field list itself was rejected.

    A 400 for a bad since_id or pagination token also says "invalid". Switching
    profiles on that word hides the real error behind a second, unrelated one.
    """
    text = response.text.lower()
    return "tweet.fields" in text or "note_tweet" in text


def _private_metrics_denied(response: httpx.Response) -> bool:
    text = response.text.lower()
    markers = (
        "non_public_metrics",
        "organic_metrics",
        "promoted_metrics",
        "not authorized",
        "must authenticate",
    )
    return any(marker in text for marker in markers)


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    messages: list[str] = []
    if isinstance(body, dict):
        for key in ("detail", "title"):
            if body.get(key):
                messages.append(str(body[key]))
        for item in (body.get("errors") or [])[:3]:
            if isinstance(item, dict) and item.get("message"):
                messages.append(str(item["message"]))
            elif isinstance(item, str):
                messages.append(item)
    if messages:
        return f"HTTP {response.status_code}: " + "; ".join(messages)[:500]
    return f"HTTP {response.status_code}"
