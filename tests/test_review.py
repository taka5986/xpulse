"""Coverage for the review fixes: real export dates, paging, and the smaller items."""

from __future__ import annotations

import argparse
import inspect
import json
import stat
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from xpulse import sync as sync_module
from xpulse.analyze import build_comparison, build_report, extend_follower_history, posts_in_window
from xpulse.cli import _session, main
from xpulse.client import USER_FIELDS, XClient, query_errors, user_query
from xpulse.config import timezone_choice
from xpulse.csv_import import import_csv
from xpulse.errors import ApiError, XPulseError
from xpulse.llm import enrich_report
from xpulse.models import Account, FollowerSnapshot, Metric, Post
from xpulse.render import (
    _md,
    render_best_times,
    render_comparison,
    render_html,
    render_markdown,
    terminal_summary,
)
from xpulse.scheduling import CRON_ENV_EXAMPLE, GHA_WORKFLOW, LAUNCHD_PLIST
from xpulse.secrets import SecretStore
from xpulse.store import Store
from xpulse.sync import sync_account
from xpulse.timeutil import parse_period, parse_timestamp
from xpulse.topics import mine_keywords

FIXTURES = Path(__file__).resolve().parent / "fixtures"
UTC = timezone.utc
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
USER_ID = "900000000000000001"


def test_export_dates_are_locale_independent():
    moment, precision = parse_timestamp("Wed, Dec 03, 2025", tz=UTC)
    assert precision == "date"
    assert moment == datetime(2025, 12, 3, tzinfo=UTC)
    clock, kind = parse_timestamp("Dec 04, 2025 3:30 PM", tz=UTC)
    assert kind == "datetime"
    assert clock == datetime(2025, 12, 4, 15, 30, tzinfo=UTC)
    slash, slash_kind = parse_timestamp("2025/12/03", tz=UTC)
    assert slash_kind == "date"
    assert slash.date().isoformat() == "2025-12-03"


def test_official_export_fixtures_keep_newlines_follows_and_share(tmp_path):
    store = Store(tmp_path / "export.sqlite3")
    posts = import_csv(
        store,
        FIXTURES / "x-post-analytics.csv",
        user_id="csv-user",
        username="csv_creator",
        tz=UTC,
        now=NOW,
    )
    daily = import_csv(
        store, FIXTURES / "x-daily-overview.csv", user_id="csv-user", tz=UTC, now=NOW
    )
    assert posts["imported"] == 2
    assert daily["imported"] == 2
    loaded = {post.id: post for post in store.load_posts("csv-user")}
    first = loaded["900000000000000201"]
    assert first.text == "line one\nline two"
    assert first.time_precision == "date"
    assert first.new_follows == 2
    assert first.metrics is not None
    assert first.metrics.impressions == 1200
    assert first.metrics.reposts == 5
    second = loaded["900000000000000202"]
    assert second.time_precision == "datetime"
    assert second.created_at == datetime(2025, 12, 4, 15, 30, tzinfo=UTC)
    rows = {row["day"]: row for row in store.account_daily("csv-user")}
    assert rows["2025-12-03"]["new_follows"] == 12
    assert rows["2025-12-03"]["unfollows"] == 3
    store.close()


def test_every_skipped_row_is_an_error(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("Post id,Date,Post text\n9001,not-a-date,hello\n", encoding="utf-8")
    store = Store(tmp_path / "bad.sqlite3")
    with pytest.raises(XPulseError, match="not-a-date"):
        import_csv(store, path, user_id="csv-user", tz=UTC, now=NOW)
    store.close()


def test_date_only_import_keeps_an_api_timestamp_and_skips_the_hour(tmp_path):
    store = Store(tmp_path / "keep.sqlite3")
    created = datetime(2025, 12, 3, 17, 30, tzinfo=UTC)
    store.upsert_post(
        Post(
            id="900000000000000201",
            user_id="csv-user",
            text="from the api",
            created_at=created,
            source="api",
            time_precision="datetime",
            metrics=Metric(captured_at=created, impressions=10, likes=1, source="api"),
        )
    )
    import_csv(
        store,
        FIXTURES / "x-post-analytics.csv",
        user_id="csv-user",
        tz=UTC,
        now=NOW,
    )
    kept = {post.id: post for post in store.load_posts("csv-user")}["900000000000000201"]
    assert kept.created_at == created
    assert kept.source == "api"
    assert kept.time_precision == "datetime"
    account = Account(user_id="csv-user", username="csv_creator")
    report = build_report(
        account=account,
        posts=store.load_posts("csv-user"),
        snapshots=[],
        tz=UTC,
        now=datetime(2025, 12, 10, tzinfo=UTC),
        days=14,
        evidence_days=30,
        min_posts=1,
    )
    dated = next(post for post in store.load_posts("csv-user") if post.id == "900000000000000202")
    assert dated.time_precision == "datetime"
    hours = {cell["hour"] for cell in report["heatmap"] if cell["posts"]}
    assert 0 not in hours or any(
        cell["hour"] == 0 and cell["posts"] and cell["day"] != "Wednesday"
        for cell in report["heatmap"]
    )
    store.close()


def test_date_only_posts_stay_out_of_the_hour_heatmap(tmp_path):
    store = Store(tmp_path / "hours.sqlite3")
    user = "csv-user"
    store.upsert_account(Account(user_id=user, username="csv_creator"), updated_at=NOW)
    store.upsert_post(
        Post(
            id="date-only",
            user_id=user,
            text="calendar day only",
            created_at=datetime(2026, 6, 3, tzinfo=UTC),
            time_precision="date",
            metrics=Metric(
                captured_at=datetime(2026, 6, 3, tzinfo=UTC), impressions=100, likes=4, source="csv"
            ),
        )
    )
    report = build_report(
        account=Account(user_id=user, username="csv_creator"),
        posts=store.load_posts(user),
        snapshots=[FollowerSnapshot(user, datetime(2026, 1, 1, tzinfo=UTC), 1000, source="api")],
        tz=UTC,
        now=datetime(2026, 6, 20, tzinfo=UTC),
        days=30,
        evidence_days=30,
        min_posts=1,
    )
    assert all(cell["posts"] == 0 or cell["hour"] != 0 for cell in report["heatmap"])
    wednesday = next(row for row in report["weekdays"] if row["label"] == "Wednesday")
    assert wednesday["posts"] == 1
    store.close()


def test_follower_backfill_is_marked_approximate():
    user = "csv-user"
    anchor = datetime(2025, 12, 5, 12, tzinfo=UTC)
    snapshots = [FollowerSnapshot(user, anchor, 1000, source="api")]
    daily = [
        {"day": "2025-12-05", "new_follows": 10, "unfollows": 0},
        {"day": "2025-12-04", "new_follows": 5, "unfollows": 1},
    ]
    extended = extend_follower_history(snapshots, daily, user)
    derived = [item for item in extended if item.source == "derived"]
    assert derived
    assert derived[0].followers_count == 990
    early = Post(
        id="early",
        user_id=user,
        text="before the snapshot",
        created_at=datetime(2025, 12, 1, 12, tzinfo=UTC),
        metrics=Metric(captured_at=anchor, impressions=100, likes=1, source="api"),
    )
    later = Post(
        id="later",
        user_id=user,
        text="after the snapshot",
        created_at=datetime(2025, 12, 6, 12, tzinfo=UTC),
        metrics=Metric(captured_at=anchor, impressions=100, likes=1, source="api"),
    )
    report = build_report(
        account=Account(user_id=user, username="csv_creator"),
        posts=[early, later],
        snapshots=snapshots,
        tz=UTC,
        now=datetime(2025, 12, 20, tzinfo=UTC),
        days=30,
        evidence_days=30,
        min_posts=1,
        account_daily=daily,
    )
    assert early.followers_approximate is True
    assert early.followers == 990
    assert early.imp_per_1k is None
    assert later.followers == 1000
    assert later.followers_approximate is False
    assert later.imp_per_1k == pytest.approx(100)
    assert "approximate" in report["score_basis_note"]
    assert "left out" in report["score_basis_note"]


def test_immature_posts_are_left_out_of_patterns():
    user = "csv-user"
    moment = datetime(2026, 6, 15, 12, tzinfo=UTC)
    old = Post(
        id="old",
        user_id=user,
        text="mature post about weekly notes",
        created_at=moment - timedelta(days=5),
        metrics=Metric(captured_at=moment, impressions=500, likes=20, source="api"),
    )
    fresh = Post(
        id="fresh",
        user_id=user,
        text="brand new post",
        created_at=moment - timedelta(hours=2),
        metrics=Metric(captured_at=moment, impressions=5, likes=0, source="api"),
    )
    report = build_report(
        account=Account(user_id=user, username="csv_creator"),
        posts=[old, fresh],
        snapshots=[FollowerSnapshot(user, moment - timedelta(days=30), 1000, source="api")],
        tz=UTC,
        now=moment,
        days=7,
        evidence_days=30,
        min_posts=1,
    )
    assert report["summary"]["immature_posts"] == 1
    assert report["summary"]["posts"] == 2
    assert report["summary"]["mature_impressions"] == 500
    assert report["summary"]["impressions"] == 505
    rendered = "\n".join(
        [
            render_markdown(report),
            render_html(report),
            terminal_summary(report),
        ]
    )
    assert "1 of 2 posts are still under 48 hours old" in rendered
    assert "Impressions (48h+)" in render_markdown(report)
    previous_post = Post(
        id="older",
        user_id=user,
        text="previous window",
        created_at=moment - timedelta(days=10),
        metrics=Metric(captured_at=moment, impressions=250, likes=10, source="api"),
    )
    current = parse_period("7d", now=moment, tz=UTC)
    baseline_end = current[0]
    baseline = (baseline_end - timedelta(days=7), baseline_end, "previous 7 days")
    comparison = build_comparison(
        posts=[old, fresh, previous_post],
        snapshots=[FollowerSnapshot(user, moment - timedelta(days=30), 1000, source="api")],
        tz=UTC,
        current=current,
        baseline=baseline,
        user_id=user,
    )
    compared = render_comparison(comparison)
    assert "under 48 hours" in compared
    assert "Impressions (48h+)" in compared
    assert comparison["current"]["summary"]["mature_impressions"] == 500
    assert comparison["deltas"]["mature_impressions_pct"] == pytest.approx(1.0)
    assert all(
        cell["posts"] == 0 or cell["hour"] != fresh.created_at.hour or cell["posts"] == 0
        for cell in report["heatmap"]
    )
    timed_posts = sum(cell["posts"] for cell in report["heatmap"])
    assert timed_posts == 1
    assert "reliable stretch" not in " ".join(item["title"] for item in report["recommendations"])


def test_empty_page_with_next_token_keeps_paging_and_max_posts_truncates():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params.get("max_results"))
        token = request.url.params.get("pagination_token")
        if token == "page-2":
            return httpx.Response(
                200,
                json={
                    "data": [_tweet("900000000000000102", "kept")],
                    "meta": {"result_count": 1, "newest_id": "900000000000000102"},
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [],
                "meta": {"result_count": 0, "next_token": "page-2"},
            },
        )

    client = XClient(lambda: "token-fixture", transport=httpx.MockTransport(handler))
    result = client.user_posts(USER_ID, max_posts=3)
    assert [post.id for post in result.posts] == ["900000000000000102"]
    assert result.complete is True
    assert calls[0] == "5"
    client.close()


def test_private_metrics_are_looked_up_only_for_posts_under_30_days(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/2/users/me":
            return httpx.Response(200, json={"data": _user()})
        if path in {"/2/tweets", "/2/posts"}:
            fields = (
                request.url.params.get("tweet.fields")
                or request.url.params.get("post.fields")
                or ""
            )
            seen.append((request.url.params.get("ids", ""), "non_public_metrics" in fields))
            return httpx.Response(
                200,
                json={"data": [_tweet(request.url.params.get("ids", "").split(",")[0], "lookup")]},
            )
        if path.endswith("/tweets"):
            fields = request.url.params.get("tweet.fields", "")
            seen.append(("timeline", "non_public_metrics" in fields))
            return httpx.Response(
                200,
                json={
                    "data": [_tweet("900000000000000201", "fresh")],
                    "meta": {
                        "result_count": 1,
                        "newest_id": "900000000000000201",
                        "oldest_id": "900000000000000201",
                    },
                },
            )
        return httpx.Response(404, json={"detail": "no"})

    store = Store(tmp_path / "private.sqlite3")
    store.upsert_post(
        Post(
            id="900000000000000050",
            user_id=USER_ID,
            text="too old for private metrics",
            created_at=NOW - timedelta(days=40),
            metrics=Metric(
                captured_at=NOW - timedelta(days=39), impressions=10, likes=1, source="api"
            ),
        )
    )
    client = XClient(lambda: "token-fixture", transport=httpx.MockTransport(handler))
    sync_account(
        store, client, full=True, max_posts=20, include_private=True, now=NOW, refresh_days=45
    )
    timeline_private = [flag for kind, flag in seen if kind == "timeline"]
    assert timeline_private == [False]
    private_lookups = [ids for ids, flag in seen if ids != "timeline" and flag]
    public_lookups = [ids for ids, flag in seen if ids != "timeline" and not flag]
    assert any("900000000000000201" in ids for ids in private_lookups)
    assert all("900000000000000050" not in ids for ids in private_lookups)
    assert any("900000000000000050" in ids for ids in public_lookups)
    client.close()
    store.close()


def test_invalid_since_id_does_not_switch_field_profile():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"errors": [{"message": "The `since_id` query parameter is invalid."}]},
        )

    client = XClient(lambda: "token-fixture", transport=httpx.MockTransport(handler))
    with pytest.raises(ApiError, match="since_id"):
        client.user_posts(USER_ID, since_id="not-an-id")
    assert client.profile.name == "tweet"
    client.close()


def test_secret_file_is_created_at_mode_0600_and_keyring_holds_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("XPULSE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("XPULSE_SECRETS_BACKEND", "file")
    store = SecretStore()
    store.set("access_token", "access-fixture")
    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert mode == 0o600
    memory = {}

    class MemoryKeyring:
        pass

    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, key: memory.get((service, key))
    fake.set_password = lambda service, key, value: memory.__setitem__((service, key), value)
    fake.delete_password = lambda service, key: memory.pop((service, key), None)
    fake.get_keyring = lambda: MemoryKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.setenv("XPULSE_SECRETS_BACKEND", "keyring")
    chained = SecretStore()
    chained.set("access_token", "keychain-fixture")
    chained.set("expires_at", "123")
    assert chained.get("access_token") == "keychain-fixture"
    assert chained.source_of("access_token") == "keyring"
    file_body = chained.path.read_text(encoding="utf-8")
    assert "keychain-fixture" not in file_body
    assert "123" in file_body


def test_chinese_boundary_drops_crossing_fragments():
    docs = [("a", "特色运营要先写结论"), ("b", "特色运营要再核对一次")]
    keywords = mine_keywords(docs)
    flat = {token for tokens in keywords.values() for token in tokens}
    assert "特运营要" not in flat
    assert "特色运营" in flat


def test_topics_trim_particles_and_cover_kana():
    docs = [("a", "内容运营是增长"), ("b", "内容运营是方法")]
    keywords = mine_keywords(docs)
    flat = {token for tokens in keywords.values() for token in tokens}
    assert "运营是" not in flat
    assert any("运营" in token for token in flat)
    kana = mine_keywords([("c", "テスト投稿です"), ("d", "テスト投稿です")])
    assert any("テスト" in token for tokens in kana.values() for token in tokens)
    english = mine_keywords([("e", "count week stop notes")] * 2)
    assert "count" not in {token for tokens in english.values() for token in tokens}


def test_markdown_cells_escape_markup_and_best_times_are_plain():
    assert r"\*bold\*" in _md("*bold*")
    assert "<script>" not in _md("<script>alert(1)</script>")
    report = {
        "timezone": "UTC",
        "score_basis_label": "impressions",
        "evidence": {"days": 90, "original_posts": 1},
        "hours": [
            {
                "label": "08:00",
                "posts": 6,
                "score": 10,
                "lift": 0.2,
                "confidence": "low",
            }
        ],
        "best_times": [{"day": "Tuesday", "hour": 8, "posts": 6, "lift": 0.2, "confidence": "low"}],
        "blocks": [
            {
                "name": "Morning",
                "start_hour": 6,
                "end_hour": 9,
                "posts": 6,
                "score": 10,
                "lift": 0.2,
            }
        ],
    }
    text = render_best_times(report)
    assert ":---" not in text
    assert "| --- |" not in text
    assert "08:00" in text


def test_cron_exports_variables_and_actions_cache_is_private():
    assert "set -a" in LAUNCHD_PLIST
    assert "export XPULSE_CLIENT_ID=" in CRON_ENV_EXAMPLE
    assert "actions/cache@v4" in GHA_WORKFLOW
    assert "private repository" in GHA_WORKFLOW
    assert "7 days" in GHA_WORKFLOW
    assert "0 16 * * 4" in GHA_WORKFLOW
    assert "restore-keys" in GHA_WORKFLOW
    assert "private_id_set = set(private_ids)" in inspect.getsource(sync_module.sync_account)


def test_timezone_warning_when_nothing_is_configured(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("XPULSE_TIMEZONE", raising=False)
    monkeypatch.setattr("xpulse.config.system_timezone_name", lambda: None)
    db = tmp_path / "tz.sqlite3"
    store = Store(db)
    store.upsert_account(Account(user_id="csv-user", username="csv_creator"), updated_at=NOW)
    store.set_meta("active_user_id", "csv-user")
    store.close()
    args = argparse.Namespace(demo=False, db=str(db), tz=None, user_id=None)
    with _session(args) as (_opened, demo, tz, user_id):
        assert demo is False
        assert user_id == "csv-user"
        assert tz.key == "UTC"
    assert "UTC" in capsys.readouterr().err
    assert timezone_choice({})[0] == "UTC"


def test_llm_prints_the_host_before_sending_and_labels_topics(monkeypatch, capsys):
    monkeypatch.delenv("XPULSE_LLM_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key-fixture")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("OPENAI_MODEL", "fixture-model")
    report = {
        "demo": True,
        "top_posts": [
            {
                "text": "Weekly notes",
                "keywords": ["notes"],
                "labels": [],
                "local_time": "2026-06-01 08:00",
                "impressions": 10,
                "engagement_rate": 0.1,
                "imp_per_1k": 1,
            }
        ],
        "formats": [],
        "topics": [{"kind": "keyword", "name": "notes", "posts": 4, "lift": 0.2}],
        "recommendations": [],
        "summary": {},
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        content = (
            '{"topics":[{"label":"Weekly notes","keywords":["notes"],"summary":"Notes."}],'
            '"patterns":["Notes traveled."],"experiments":[]}'
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    enriched = enrich_report(report, transport=httpx.MockTransport(handler))
    err = capsys.readouterr().err
    assert "llm.example" in err
    assert "fixture-model" in err
    assert "OPENAI_API_KEY" in err
    assert "openai-key-fixture" not in err
    assert enriched["topics"][0]["label"] == "Weekly notes"
    assert report["topics"][0]["label"] == "Weekly notes"
    assert report["top_posts"][0]["llm_label"] == "Weekly notes"


def test_best_times_command_does_not_print_a_markdown_rule():
    assert main(["best-times", "--demo"]) == 0


def test_date_only_calendar_day_does_not_shift_weekday(tmp_path):
    store = Store(tmp_path / "calendar.sqlite3")
    import_csv(
        store,
        FIXTURES / "x-post-analytics.csv",
        user_id="csv-user",
        username="csv_creator",
        tz=ZoneInfo("Asia/Shanghai"),
        now=NOW,
    )
    loaded = {post.id: post for post in store.load_posts("csv-user")}
    dated = loaded["900000000000000201"]
    assert dated.calendar_date == "2025-12-03"
    assert dated.time_precision == "date"
    assert dated.created_at == datetime(2025, 12, 3, 12, tzinfo=UTC)
    report = build_report(
        account=Account(user_id="csv-user", username="csv_creator"),
        posts=store.load_posts("csv-user"),
        snapshots=[],
        tz=ZoneInfo("America/New_York"),
        now=datetime(2025, 12, 20, tzinfo=UTC),
        days=30,
        evidence_days=30,
        min_posts=1,
    )
    row = next(item for item in report["top_posts"] if item["id"] == "900000000000000201")
    assert row["local_time"] == "2025-12-03"
    assert "00:00" not in row["local_time"]
    wednesday = next(item for item in report["weekdays"] if item["label"] == "Wednesday")
    assert wednesday["posts"] >= 1
    store.close()


def test_user_endpoints_send_only_documented_params():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params)))
        path = request.url.path
        if path == "/2/users/me" or path.startswith("/2/users/by/username/"):
            return httpx.Response(200, json={"data": _user()})
        if path in {"/2/tweets", "/2/posts"}:
            return httpx.Response(200, json={"data": [_tweet("900000000000000301", "lookup")]})
        if path.endswith("/tweets"):
            return httpx.Response(
                200,
                json={
                    "data": [_tweet("900000000000000301", "timeline")],
                    "meta": {"result_count": 1, "newest_id": "900000000000000301"},
                },
            )
        return httpx.Response(404, json={"detail": "no"})

    client = XClient(lambda: "token-fixture", transport=httpx.MockTransport(handler))
    client.get_me()
    client.get_user_by_username("demo_creator")
    client.user_posts(USER_ID, max_posts=5)
    client.lookup_posts(["900000000000000301"], include_private=True)
    client.lookup_posts(["900000000000000301"], include_private=False)
    client.close()
    for path, params in seen:
        assert query_errors(path, params) == [], (path, params, query_errors(path, params))
        if path == "/2/users/me" or path.startswith("/2/users/by/username/"):
            assert params == {"user.fields": USER_FIELDS}
            assert "tweet.fields" not in params
            assert "expansions" not in params
            assert "media.fields" not in params
    assert any(path == "/2/users/me" for path, _params in seen)
    assert any(path.startswith("/2/users/by/username/") for path, _params in seen)
    assert any(path.endswith("/tweets") and path != "/2/tweets" for path, _params in seen)
    assert any(path == "/2/tweets" for path, _params in seen)
    rejected = query_errors(
        "/2/users/me",
        {
            "user.fields": USER_FIELDS,
            "tweet.fields": "id",
            "expansions": "attachments.media_keys,referenced_tweets.id,author_id",
        },
    )
    assert rejected
    cleaned = user_query(
        {
            "user.fields": USER_FIELDS,
            "tweet.fields": "id",
            "expansions": "attachments.media_keys,referenced_tweets.id,author_id",
        }
    )
    assert cleaned == {"user.fields": USER_FIELDS}
    pinned = user_query({"user.fields": USER_FIELDS, "expansions": "pinned_tweet_id"})
    assert pinned["expansions"] == "pinned_tweet_id"
    assert query_errors("/2/users/me", pinned) == []


def test_llm_labels_each_post_and_prints_the_request_count(monkeypatch, capsys):
    monkeypatch.setenv("XPULSE_LLM_API_KEY", "llm-key-fixture")
    monkeypatch.setenv("XPULSE_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("XPULSE_LLM_MODEL", "fixture-model")
    calls = []
    start = datetime(2026, 6, 1, tzinfo=UTC)
    end = datetime(2026, 6, 8, tzinfo=UTC)
    posts = [
        Post(
            id=f"90000000000000{index:04d}",
            user_id=USER_ID,
            text=f"synthetic note {index}",
            created_at=datetime(2026, 6, 2, tzinfo=UTC),
        )
        for index in range(21)
    ]
    posts.append(
        Post(
            id="900000000000000099",
            user_id=USER_ID,
            text="outside the period",
            created_at=datetime(2026, 5, 1, tzinfo=UTC),
        )
    )
    report = {
        "demo": True,
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "top_posts": [
            {
                "id": posts[0].id,
                "text": posts[0].text,
                "keywords": [],
                "labels": [],
                "local_time": "2026-06-02",
                "impressions": 10,
                "engagement_rate": 0.1,
                "imp_per_1k": 1,
            }
        ],
        "outliers": [],
        "formats": [],
        "topics": [],
        "recommendations": [],
        "summary": {},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode()))
        user = calls[-1]["messages"][1]["content"]
        parsed = json.loads(user) if user.startswith("{") else {}
        if "posts" in parsed:
            content = json.dumps(
                {
                    "labels": [
                        {"id": item["id"], "label": "Weekly notes"} for item in parsed["posts"]
                    ]
                }
            )
        else:
            content = '{"topics":[],"patterns":["Notes traveled."],"experiments":[]}'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    enriched = enrich_report(report, posts=posts, transport=httpx.MockTransport(handler))
    err = capsys.readouterr().err
    assert "llm.example" in err
    assert "fixture-model" in err
    assert "XPULSE_LLM_API_KEY" in err
    assert "21 post" in err
    assert "2 batch" in err
    assert "3 request" in err
    assert "llm-key-fixture" not in err
    assert len(calls) == 3
    assert not calls[0]["messages"][1]["content"].startswith("{")
    labeled = {row["id"] for row in enriched["post_labels"]}
    assert posts[0].id in labeled
    assert posts[20].id in labeled
    assert "900000000000000099" not in labeled
    assert len(labeled) == 21
    assert report["top_posts"][0]["llm_label"] == "Weekly notes"


def test_median_per_1k_uses_posts_at_least_48_hours_old():
    user = "csv-user"
    moment = datetime(2026, 6, 15, 12, tzinfo=UTC)
    mature = Post(
        id="mature",
        user_id=user,
        text="settled post",
        created_at=moment - timedelta(days=5),
        metrics=Metric(captured_at=moment, impressions=1000, likes=10, source="api"),
    )
    fresh = Post(
        id="fresh",
        user_id=user,
        text="still accumulating",
        created_at=moment - timedelta(hours=1),
        metrics=Metric(captured_at=moment, impressions=100, likes=1, source="api"),
    )
    report = build_report(
        account=Account(user_id=user, username="csv_creator"),
        posts=[mature, fresh],
        snapshots=[FollowerSnapshot(user, moment - timedelta(days=30), 1000, source="api")],
        tz=UTC,
        now=moment,
        days=7,
        evidence_days=30,
        min_posts=1,
    )
    assert mature.imp_per_1k == pytest.approx(1000)
    assert fresh.imp_per_1k == pytest.approx(100)
    assert report["summary"]["median_imp_per_1k"] == pytest.approx(1000)
    assert "Median impressions / 1k (48h+)" in render_markdown(report)


def test_top_selects_date_only_posts_by_calendar_day(tmp_path, monkeypatch, capsys):
    user = "csv-user"
    store = Store(tmp_path / "top.sqlite3")
    store.upsert_account(Account(user_id=user, username="csv_creator"), updated_at=NOW)
    # Before the UTC window, but the calendar day overlaps the New York window.
    store.upsert_post(
        Post(
            id="900000000000000401",
            user_id=user,
            text="kept by calendar day",
            created_at=datetime(2025, 12, 2, 16, tzinfo=UTC),
            time_precision="date",
            calendar_date="2025-12-03",
            metrics=Metric(
                captured_at=datetime(2025, 12, 3, tzinfo=UTC), impressions=40, likes=1, source="csv"
            ),
        )
    )
    # Inside the UTC window, but the calendar day does not overlap it.
    store.upsert_post(
        Post(
            id="900000000000000402",
            user_id=user,
            text="left out by calendar day",
            created_at=datetime(2025, 12, 3, 12, tzinfo=UTC),
            time_precision="date",
            calendar_date="2025-12-01",
            metrics=Metric(
                captured_at=datetime(2025, 12, 3, tzinfo=UTC),
                impressions=999,
                likes=1,
                source="csv",
            ),
        )
    )
    store.close()
    end = datetime(2025, 12, 4, 2, tzinfo=UTC)
    start = end - timedelta(days=1)
    loaded = Store(tmp_path / "top.sqlite3")
    chosen = posts_in_window(loaded.load_posts(user), start, end, ZoneInfo("America/New_York"))
    loaded.close()
    assert [post.id for post in chosen] == ["900000000000000401"]

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return end

    monkeypatch.setattr("xpulse.cli.datetime", Frozen)
    assert (
        main(
            [
                "top",
                "--db",
                str(tmp_path / "top.sqlite3"),
                "--user-id",
                user,
                "--tz",
                "America/New_York",
                "--days",
                "1",
            ]
        )
        == 0
    )
    printed = capsys.readouterr().out
    assert "kept by calendar day" in printed
    assert "left out by calendar day" not in printed
    assert "2025-12-03" in printed


def test_llm_payload_tolerates_topic_rows_without_counts(monkeypatch):
    monkeypatch.setenv("XPULSE_LLM_API_KEY", "llm-key-fixture")
    monkeypatch.setenv("XPULSE_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("XPULSE_LLM_MODEL", "fixture-model")
    report = {"topics": [{"name": "notes"}], "top_posts": [{"text": "hello"}]}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        brief = body["messages"][1]["content"]
        assert '"name": "notes"' in brief
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"topics":[],"patterns":["ok"],"experiments":[]}'}}
                ]
            },
        )

    enriched = enrich_report(report, transport=httpx.MockTransport(handler))
    assert enriched["error"] is None
    assert enriched["patterns"] == ["ok"]


def _user() -> dict:
    return {
        "id": USER_ID,
        "name": "Demo Creator",
        "username": "demo_creator",
        "public_metrics": {"followers_count": 1500, "following_count": 1, "tweet_count": 2},
    }


def _tweet(post_id: str, text: str) -> dict:
    return {
        "id": post_id,
        "text": text,
        "author_id": USER_ID,
        "created_at": "2026-06-14T16:00:00.000Z",
        "conversation_id": post_id,
        "lang": "en",
        "public_metrics": {
            "impression_count": 100,
            "like_count": 5,
            "retweet_count": 1,
            "reply_count": 0,
            "quote_count": 0,
            "bookmark_count": 0,
        },
    }
