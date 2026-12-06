"""Mocked X API v2 reads: pagination, backoff, private metrics, and sync cursors."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from xpulse.client import XClient
from xpulse.models import Metric, Post
from xpulse.parse import parse_tweet
from xpulse.store import Store
from xpulse.sync import sync_account

USER_ID = "900000000000000001"
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


def test_parse_note_media_and_both_metric_names():
    tweet = {
        "id": "900000000000000111",
        "text": "short",
        "author_id": USER_ID,
        "created_at": "2026-06-01T15:04:05.000Z",
        "conversation_id": "900000000000000111",
        "lang": "zh",
        "note_tweet": {
            "text": "写作节奏：" + ("完整内容" * 40),
            "entities": {"hashtags": [{"tag": "周记"}]},
        },
        "public_metrics": {
            "repost_count": 3,
            "like_count": 9,
            "reply_count": 1,
            "quote_count": 0,
            "bookmark_count": 2,
            "impression_count": 500,
        },
        "non_public_metrics": {
            "impression_count": 480,
            "url_link_clicks": 7,
            "user_profile_clicks": 4,
            "engagements": 40,
        },
        "organic_metrics": {"impression_count": 450, "like_count": 8, "retweet_count": 1},
        "attachments": {"media_keys": ["3_1"]},
        "referenced_tweets": [{"type": "quoted", "id": "900000000000000002"}],
        "entities": {
            "urls": [{"expanded_url": "https://example.com/notes"}],
            "hashtags": [{"tag": "BuildInPublic"}],
        },
    }
    includes = {"media": [{"media_key": "3_1", "type": "video"}]}
    post = parse_tweet(tweet, includes, captured_at=NOW)
    assert post.note_text.startswith("写作节奏")
    assert post.lang == "zh"
    assert "周记" in post.hashtags
    assert "buildinpublic" in post.hashtags
    assert post.urls == ["https://example.com/notes"]
    assert post.media[0]["type"] == "video"
    assert post.metrics is not None
    assert post.metrics.impressions == 500
    assert post.metrics.organic_impressions == 450
    assert post.metrics.reposts == 3
    assert post.metrics.url_link_clicks == 7
    assert any(ref["type"] == "quoted" for ref in post.refs)
    legacy = parse_tweet(
        {
            "id": "12",
            "text": "legacy",
            "author_id": USER_ID,
            "created_at": "2026-06-01T00:00:00Z",
            "public_metrics": {"retweet_count": 4, "like_count": 1},
            "referenced_posts": [{"type": "replied_to", "id": "11"}],
            "note_post": {"text": "note post alias"},
        },
        captured_at=NOW,
    )
    assert legacy.metrics is not None and legacy.metrics.reposts == 4
    assert legacy.note_text == "note post alias"
    assert legacy.refs[0]["type"] == "replied_to"


def test_pagination_rate_limit_private_fallback_and_field_names():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == "/2/users/me":
            return _json({"data": _user()})
        if path == "/2/users/by/username/demo_creator":
            return _json({"data": _user()})
        if path.endswith("/tweets") and "since" not in request.url.params.get("tweet.fields", ""):
            fields = request.url.params.get("tweet.fields", "") + request.url.params.get(
                "post.fields", ""
            )
            if "non_public_metrics" in fields and not any(
                item.url.path.endswith("/posts") for item in calls[:-1]
            ):
                return httpx.Response(
                    403, json={"detail": "non_public_metrics are not authorized for this request"}
                )
            if (
                "tweet.fields" in str(request.url)
                and request.url.params.get("tweet.fields")
                and not getattr(handler, "fields_ok", False)
            ):
                # First field-profile attempt is rejected once, then the post.fields profile is used.
                if not getattr(handler, "rejected_fields", False):
                    handler.rejected_fields = True
                    return httpx.Response(
                        400,
                        json={
                            "errors": [
                                {
                                    "message": "The `tweet.fields` query parameter value was not valid."
                                }
                            ]
                        },
                    )
            token = request.url.params.get("pagination_token")
            if token == "page-2":
                return _json(
                    {
                        "data": [_tweet("900000000000000102", "second page")],
                        "meta": {
                            "result_count": 1,
                            "newest_id": "900000000000000102",
                            "oldest_id": "900000000000000102",
                        },
                    }
                )
            return _json(
                {
                    "data": [_tweet("900000000000000201", "first page 写作节奏")],
                    "includes": {"media": [{"media_key": "m1", "type": "photo"}]},
                    "meta": {
                        "result_count": 1,
                        "newest_id": "900000000000000201",
                        "oldest_id": "900000000000000201",
                        "next_token": "page-2",
                    },
                }
            )
        return httpx.Response(404, json={"title": "Not Found", "detail": "missing"})

    sleeps = []
    clock = _Clock()

    def sleeper(seconds):
        sleeps.append(seconds)
        clock.advance(seconds)

    # Rate limit, then the successful timeline flow.
    def limited(request: httpx.Request) -> httpx.Response:
        if not getattr(limited, "hit", False):
            limited.hit = True
            return httpx.Response(
                429,
                headers={"retry-after": "2"},
                json={"title": "Too Many Requests", "detail": "slow down"},
            )
        return handler(request)

    client = XClient(
        lambda: "token-fixture",
        transport=httpx.MockTransport(limited),
        sleeper=sleeper,
        clock=clock,
    )
    result = client.user_posts(USER_ID, max_posts=20, include_private=True)
    assert sleeps == [2]
    assert [post.id for post in result.posts] == ["900000000000000201", "900000000000000102"]
    assert result.complete is True
    assert result.newest_id == "900000000000000201"
    assert client.allow_private is False
    assert client.profile.name == "post"
    sent_fields = [
        call.url.params.get("post.fields", "") for call in calls if "post.fields" in call.url.params
    ]
    assert sent_fields
    assert all("non_public_metrics" not in fields for fields in sent_fields)
    client.close()


def test_lookup_path_falls_back_and_sync_cursor_only_advances_when_complete(tmp_path):
    state = {"phase": "timeline"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/2/users/me":
            return _json({"data": _user()})
        if path == "/2/users/" + USER_ID + "/tweets":
            if request.url.params.get("since_id"):
                return _json({"data": [], "meta": {"result_count": 0}})
            return _json(
                {
                    "data": [
                        _tweet(f"90000000000000030{index}", f"page item {index}")
                        for index in range(5)
                    ],
                    "meta": {
                        "result_count": 5,
                        "newest_id": "900000000000000304",
                        "oldest_id": "900000000000000300",
                        "next_token": "more",
                    },
                }
            )
        if path == "/2/tweets":
            return httpx.Response(404, json={"title": "Not Found"})
        if path == "/2/posts":
            assert "900000000000000050" in request.url.params.get("ids", "")
            return _json(
                {
                    "data": [
                        _tweet(
                            "900000000000000050",
                            "refreshed",
                            metrics={"impression_count": 80, "like_count": 4},
                        )
                    ]
                }
            )
        return httpx.Response(404, json={"detail": "no"})

    store = Store(tmp_path / "sync.sqlite3")
    older = Post(
        id="900000000000000050",
        user_id=USER_ID,
        text="already stored",
        created_at=NOW - timedelta(days=3),
        metrics=Metric(captured_at=NOW - timedelta(days=2), impressions=10, likes=1, source="api"),
    )
    store.upsert_post(older)
    client = XClient(lambda: "token-fixture", transport=httpx.MockTransport(handler))
    partial = sync_account(store, client, full=True, max_posts=5, include_private=False, now=NOW)
    assert partial.fetched == 5
    assert partial.cursor_advanced is False
    assert store.get_sync_state(USER_ID).since_id is None
    assert partial.refreshed == 1
    reloaded = {post.id: post for post in store.load_posts(USER_ID)}
    assert reloaded["900000000000000050"].metrics is not None
    assert reloaded["900000000000000050"].metrics.impressions == 80

    # A finished timeline advances the cursor. Patch the handler by using a new client whose first page has no next token.
    def finished(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/2/users/me":
            return _json({"data": _user()})
        if request.url.path.endswith("/tweets"):
            return _json(
                {
                    "data": [_tweet("900000000000000302", "caught up")],
                    "meta": {
                        "result_count": 1,
                        "newest_id": "900000000000000302",
                        "oldest_id": "900000000000000302",
                    },
                }
            )
        return httpx.Response(404, json={"detail": "no"})

    client.close()
    client = XClient(lambda: "token-fixture", transport=httpx.MockTransport(finished))
    done = sync_account(store, client, full=True, max_posts=20, include_private=False, now=NOW)
    assert done.cursor_advanced is True
    assert store.get_sync_state(USER_ID).since_id == "900000000000000302"
    assert store.follower_snapshots(USER_ID)[-1].followers_count == 1500
    client.close()
    store.close()
    assert state["phase"] == "timeline"


def test_refresh_on_401_uses_the_new_token():
    tokens = {"value": "expired-fixture"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["authorization"] == "Bearer expired-fixture":
            return httpx.Response(401, json={"title": "Unauthorized", "detail": "token expired"})
        assert request.headers["authorization"] == "Bearer refreshed-fixture"
        return _json({"data": _user()})

    def refresh():
        tokens["value"] = "refreshed-fixture"

    client = XClient(
        lambda: tokens["value"],
        refresher=refresh,
        can_refresh=True,
        transport=httpx.MockTransport(handler),
    )
    account, _metrics = client.get_me()
    assert account.username == "demo_creator"
    assert tokens["value"] == "refreshed-fixture"
    client.close()


class _Clock:
    def __init__(self, start: float = 1_800_000_000) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _user() -> dict:
    return {
        "id": USER_ID,
        "name": "Demo Creator",
        "username": "demo_creator",
        "created_at": "2020-01-01T00:00:00.000Z",
        "public_metrics": {
            "followers_count": 1500,
            "following_count": 20,
            "tweet_count": 40,
            "listed_count": 1,
        },
    }


def _tweet(post_id: str, text: str, metrics: dict | None = None) -> dict:
    return {
        "id": post_id,
        "text": text,
        "author_id": USER_ID,
        "created_at": "2026-06-14T16:00:00.000Z",
        "conversation_id": post_id,
        "lang": "zh" if "写作" in text else "en",
        "public_metrics": metrics
        or {
            "impression_count": 100,
            "like_count": 5,
            "retweet_count": 1,
            "reply_count": 0,
            "quote_count": 0,
            "bookmark_count": 0,
        },
        "attachments": {"media_keys": ["m1"]} if "first page" in text else {},
        "entities": {"hashtags": [{"tag": "周记"}]} if "写作" in text else {},
    }


def _json(payload: dict) -> httpx.Response:
    return httpx.Response(200, json=payload)
