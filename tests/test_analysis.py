"""CSV import, classification, and the numbers the report is built from."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from xpulse.analyze import build_report, engagement_count
from xpulse.classify import classify_posts
from xpulse.csv_import import import_csv
from xpulse.models import Account, FollowerSnapshot, Metric, Post
from xpulse.store import Store
from xpulse.topics import mine_keywords

UTC = timezone.utc
LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 1, 20, 18, 0, tzinfo=UTC)


def test_csv_post_and_daily_imports(tmp_path):
    posts = tmp_path / "posts.csv"
    posts.write_text(
        "\n".join(
            [
                "Tweet id,Tweet permalink,Tweet text,time,impressions,engagements,engagement rate,retweets,replies,likes,user profile clicks,url clicks,bookmarks",
                '9001,https://example.com/status/9001,"城市散步，记录写作节奏",2026-01-02 15:00:00,1000,50,5.0%,10,5,30,3,4,2',
                "9002,https://example.com/status/9002,Weekly notes stay short,2026-01-03 16:00:00,800,20,2.5%,2,1,12,0,1,0",
            ]
        ),
        encoding="utf-8",
    )
    daily = tmp_path / "daily.csv"
    daily.write_text(
        "Date,Tweets published,impressions,engagements,retweets,replies,likes\n2026-01-02,3,5000,200,20,10,140\n",
        encoding="utf-8",
    )
    store = Store(tmp_path / "csv.sqlite3")
    post_result = import_csv(
        store, posts, user_id="csv-user", username="csv_creator", tz=UTC, now=NOW
    )
    daily_result = import_csv(store, daily, user_id="csv-user", tz=UTC, now=NOW)
    assert post_result["imported"] == 2
    assert daily_result["kind"] == "daily"
    assert daily_result["imported"] == 1
    loaded = {post.id: post for post in store.load_posts("csv-user")}
    chinese = loaded["9001"]
    assert chinese.lang == "zh"
    assert "写作节奏" in chinese.text
    assert chinese.metrics is not None
    assert chinese.metrics.impressions == 1000
    # Component counts win over the broader export engagements column: 10+5+30+2.
    assert engagement_count(chinese.metrics) == 47
    assert chinese.metrics.engagements_reported == 50
    again = import_csv(store, posts, user_id="csv-user", tz=UTC, now=NOW + timedelta(hours=1))
    assert again["unchanged"] == 2
    assert store.account_daily("csv-user")[0]["impressions"] == 5000
    store.close()


def test_timezone_heatmap_per_follower_attribution_and_decay(tmp_path):
    store = Store(tmp_path / "math.sqlite3")
    user = "acct-1"
    store.upsert_account(Account(user_id=user, username="acct"), updated_at=NOW)
    start = datetime(2026, 1, 6, 0, 0, tzinfo=UTC)
    store.add_follower_snapshot(
        FollowerSnapshot(user, datetime(2025, 12, 20, tzinfo=UTC), 1000, source="api")
    )
    store.add_follower_snapshot(FollowerSnapshot(user, start, 1000, source="api"))
    store.add_follower_snapshot(
        FollowerSnapshot(user, start + timedelta(days=2), 1110, source="api")
    )
    # 2026-01-06 07:30 UTC is Monday 23:30 in America/Los_Angeles (PST, UTC-8).
    evening = _post(
        "p-evening",
        user,
        datetime(2026, 1, 6, 7, 30, tzinfo=UTC),
        "evening post about weekly notes",
        impressions=100,
    )
    morning = _post(
        "p-morning",
        user,
        datetime(2026, 1, 6, 16, 0, tzinfo=UTC),
        "morning post about weekly notes " + ("more " * 30),
        impressions=900,
        labels_via_media=True,
    )
    reply = _post(
        "p-reply",
        user,
        datetime(2026, 1, 7, 18, 0, tzinfo=UTC),
        "a reply",
        impressions=40,
        in_reply_to="someone-else",
        refs=[{"type": "replied_to", "id": "outside-post"}],
    )
    morning.history = [
        Metric(
            captured_at=morning.created_at + timedelta(hours=1),
            impressions=200,
            likes=10,
            source="api",
        ),
        Metric(
            captured_at=morning.created_at + timedelta(hours=6),
            impressions=500,
            likes=20,
            source="api",
        ),
    ]
    for post in (evening, morning, reply):
        store.upsert_post(post)
    posts = store.load_posts(user)
    report = build_report(
        account=store.get_account(user),
        posts=posts,
        snapshots=store.follower_snapshots(user),
        now=datetime(2026, 1, 10, 0, 0, tzinfo=UTC),
        tz=LA,
        days=20,
        evidence_days=20,
        min_posts=1,
    )
    cells = {(cell["dow"], cell["hour"]): cell for cell in report["heatmap"]}
    assert cells[(0, 23)]["posts"] == 1  # Monday 23:00
    assert cells[(1, 8)]["posts"] == 1  # Tuesday 08:00
    assert report["score_basis"] == "impressions_per_1k_followers"
    assert report["summary"]["follower_change"] == 110
    credits = {
        row["id"]: row["attributed_followers"]
        for row in report["follower_attribution"]["top_posts"]
    }
    assert credits["p-morning"] > credits["p-evening"]
    assert abs(sum(credits.values()) - 110) < 1
    fractions = [row["median_fraction"] for row in report["decay"]]
    assert fractions == sorted(fractions)
    assert any(row["lang"] == "en" for row in report["languages"])
    classify_posts(posts)
    by_id = {post.id: post for post in posts}
    assert "image" in by_id["p-morning"].labels or "text" in by_id["p-morning"].labels
    assert "reply" in by_id["p-reply"].labels
    store.close()


def test_thread_and_long_post_labels():
    root = _post("root", "user", NOW, "root of the thread", impressions=10)
    root.conversation_id = "root"
    child = _post(
        "child",
        "user",
        NOW + timedelta(minutes=1),
        "continuation",
        impressions=4,
        in_reply_to="user",
        refs=[{"type": "replied_to", "id": "root"}],
    )
    child.conversation_id = "root"
    long_post = _post("long", "user", NOW, "x" * 40, impressions=10)
    long_post.note_text = "长" * 300
    quote = _post(
        "quote",
        "user",
        NOW,
        "adding context",
        impressions=10,
        refs=[{"type": "quoted", "id": "other"}],
    )
    posts = [root, child, long_post, quote]
    classify_posts(posts)
    assert root.labels == ["thread"] or "thread" in root.labels
    assert "thread" in child.labels and "reply" not in child.labels
    assert "long" in long_post.labels
    assert "quote" in quote.labels


def test_chinese_and_english_keywords():
    docs = [
        ("a", "写作节奏决定这周能不能把周记写完。写作节奏比灵感重要。"),
        ("b", "这周的写作节奏来自同一条散步路，周记只留三句。"),
        ("c", "Weekly notes about the writing desk and the weekly notes again."),
        ("d", "The writing desk is where the weekly notes get finished."),
    ]
    keywords = mine_keywords(docs)
    assert any("写作节奏" in value or "周记" in value for value in keywords.values())
    assert any(
        "weekly" in value or "writing" in value or "notes" in value for value in keywords.values()
    )


def test_html_escapes_post_text(tmp_path):
    from xpulse.render import render_html

    store = Store(tmp_path / "escape.sqlite3")
    user = "acct-2"
    store.upsert_account(Account(user_id=user, username="acct"), updated_at=NOW)
    nasty = _post(
        "nasty", user, NOW - timedelta(days=1), '<script>alert("x")</script>', impressions=10
    )
    store.upsert_post(nasty)
    report = build_report(
        account=store.get_account(user),
        posts=store.load_posts(user),
        snapshots=[],
        now=NOW,
        tz=UTC,
        days=7,
        evidence_days=7,
        min_posts=1,
    )
    page = render_html(report)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "http://" not in page.split("<style>", 1)[0] or "viewport" in page
    store.close()


def _post(
    post_id: str,
    user_id: str,
    created: datetime,
    text: str,
    *,
    impressions: int,
    in_reply_to: str | None = None,
    refs: list | None = None,
    labels_via_media: bool = False,
) -> Post:
    return Post(
        id=post_id,
        user_id=user_id,
        text=text,
        created_at=created,
        conversation_id=post_id,
        in_reply_to_user_id=in_reply_to,
        lang="en",
        refs=refs or [],
        media=[{"media_key": "m", "type": "photo"}] if labels_via_media else [],
        source="api",
        metrics=Metric(
            captured_at=created + timedelta(hours=48),
            impressions=impressions,
            likes=max(1, impressions // 20),
            reposts=1,
            replies=1,
            quotes=0,
            bookmarks=1,
            source="api",
        ),
    )
