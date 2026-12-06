"""SQLite store for posts, metric snapshots, and follower counts."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from xpulse.models import Account, FollowerSnapshot, Metric, Post, SyncState
from xpulse.timeutil import parse_datetime, to_utc_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    user_id TEXT PRIMARY KEY,
    username TEXT,
    display_name TEXT,
    created_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS follower_snapshots (
    user_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    followers_count INTEGER NOT NULL,
    following_count INTEGER,
    tweet_count INTEGER,
    listed_count INTEGER,
    source TEXT NOT NULL,
    PRIMARY KEY (user_id, captured_at)
);
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL,
    note_text TEXT,
    created_at TEXT NOT NULL,
    conversation_id TEXT,
    in_reply_to_user_id TEXT,
    lang TEXT,
    refs_json TEXT NOT NULL DEFAULT '[]',
    hashtags_json TEXT NOT NULL DEFAULT '[]',
    urls_json TEXT NOT NULL DEFAULT '[]',
    mentions_json TEXT NOT NULL DEFAULT '[]',
    media_json TEXT NOT NULL DEFAULT '[]',
    permalink TEXT,
    source TEXT NOT NULL,
    is_retweet INTEGER NOT NULL DEFAULT 0,
    time_precision TEXT NOT NULL DEFAULT 'datetime',
    new_follows INTEGER,
    calendar_date TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_user_created ON posts(user_id, created_at);
CREATE TABLE IF NOT EXISTS post_metrics (
    post_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    impressions INTEGER,
    organic_impressions INTEGER,
    likes INTEGER,
    reposts INTEGER,
    replies INTEGER,
    quotes INTEGER,
    bookmarks INTEGER,
    url_link_clicks INTEGER,
    user_profile_clicks INTEGER,
    engagements_reported INTEGER,
    source TEXT NOT NULL,
    PRIMARY KEY (post_id, captured_at)
);
CREATE INDEX IF NOT EXISTS idx_metrics_post ON post_metrics(post_id, captured_at);
CREATE TABLE IF NOT EXISTS sync_state (
    user_id TEXT PRIMARY KEY,
    since_id TEXT,
    last_sync_at TEXT
);
CREATE TABLE IF NOT EXISTS account_daily (
    user_id TEXT NOT NULL,
    day TEXT NOT NULL,
    impressions INTEGER,
    engagements INTEGER,
    likes INTEGER,
    reposts INTEGER,
    replies INTEGER,
    posts_published INTEGER,
    new_follows INTEGER,
    unfollows INTEGER,
    source TEXT NOT NULL,
    PRIMARY KEY (user_id, day)
);
"""

USER_VERSION = 3


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(value: str | None, default):
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return default
    return parsed if isinstance(parsed, type(default)) else default


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self._autocommit = True
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self._commit()

    def _commit(self) -> None:
        if self._autocommit:
            self.conn.commit()

    def transaction(self):
        """Batch writes. Nested calls join the transaction that is already open."""
        from contextlib import contextmanager

        @contextmanager
        def _context():
            if not self._autocommit:
                yield self
                return
            self._autocommit = False
            try:
                yield self
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            finally:
                self._autocommit = True

        return _context()

    def _migrate(self) -> None:
        post_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(posts)")}
        if "time_precision" not in post_cols:
            self.conn.execute(
                "ALTER TABLE posts ADD COLUMN time_precision TEXT NOT NULL DEFAULT 'datetime'"
            )
        if "new_follows" not in post_cols:
            self.conn.execute("ALTER TABLE posts ADD COLUMN new_follows INTEGER")
        if "calendar_date" not in post_cols:
            self.conn.execute("ALTER TABLE posts ADD COLUMN calendar_date TEXT")
        daily_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(account_daily)")}
        if "new_follows" not in daily_cols:
            self.conn.execute("ALTER TABLE account_daily ADD COLUMN new_follows INTEGER")
        if "unfollows" not in daily_cols:
            self.conn.execute("ALTER TABLE account_daily ADD COLUMN unfollows INTEGER")
        self.conn.execute(f"PRAGMA user_version = {USER_VERSION}")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._commit()

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def upsert_account(self, account: Account, *, updated_at: datetime) -> None:
        self.conn.execute(
            """
            INSERT INTO accounts(user_id, username, display_name, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = COALESCE(excluded.username, accounts.username),
                display_name = COALESCE(excluded.display_name, accounts.display_name),
                created_at = COALESCE(excluded.created_at, accounts.created_at),
                updated_at = excluded.updated_at
            """,
            (
                account.user_id,
                account.username,
                account.display_name,
                to_utc_iso(account.created_at) if account.created_at else None,
                to_utc_iso(updated_at),
            ),
        )
        self._commit()

    def get_account(self, user_id: str) -> Account | None:
        row = self.conn.execute("SELECT * FROM accounts WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return None
        return Account(
            user_id=row["user_id"],
            username=row["username"],
            display_name=row["display_name"],
            created_at=parse_datetime(row["created_at"]) if row["created_at"] else None,
        )

    def list_accounts(self) -> list[Account]:
        rows = self.conn.execute("SELECT user_id FROM accounts ORDER BY updated_at").fetchall()
        return [account for row in rows if (account := self.get_account(row["user_id"]))]

    def add_follower_snapshot(self, snapshot: FollowerSnapshot) -> None:
        self.conn.execute(
            """
            INSERT INTO follower_snapshots(
                user_id, captured_at, followers_count, following_count, tweet_count, listed_count, source
            ) VALUES(?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, captured_at) DO UPDATE SET
                followers_count = excluded.followers_count,
                following_count = excluded.following_count,
                tweet_count = excluded.tweet_count,
                listed_count = excluded.listed_count,
                source = excluded.source
            """,
            (
                snapshot.user_id,
                to_utc_iso(snapshot.captured_at),
                int(snapshot.followers_count),
                snapshot.following_count,
                snapshot.tweet_count,
                snapshot.listed_count,
                snapshot.source,
            ),
        )
        self._commit()

    def follower_snapshots(self, user_id: str) -> list[FollowerSnapshot]:
        rows = self.conn.execute(
            "SELECT * FROM follower_snapshots WHERE user_id = ? ORDER BY captured_at",
            (user_id,),
        ).fetchall()
        return [
            FollowerSnapshot(
                user_id=row["user_id"],
                captured_at=parse_datetime(row["captured_at"]),
                followers_count=int(row["followers_count"]),
                following_count=row["following_count"],
                tweet_count=row["tweet_count"],
                listed_count=row["listed_count"],
                source=row["source"],
            )
            for row in rows
        ]

    def upsert_post(self, post: Post, *, skip_unchanged_metric: bool = False) -> bool:
        """Insert or update a post. Returns True when a new metric snapshot was stored."""
        self.conn.execute(
            """
            INSERT INTO posts(
                id, user_id, text, note_text, created_at, conversation_id, in_reply_to_user_id,
                lang, refs_json, hashtags_json, urls_json, mentions_json, media_json, permalink,
                source, is_retweet, time_precision, new_follows, calendar_date, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                text = CASE WHEN excluded.text != '' THEN excluded.text ELSE posts.text END,
                note_text = COALESCE(excluded.note_text, posts.note_text),
                created_at = CASE
                    WHEN excluded.time_precision = 'date' AND posts.time_precision = 'datetime'
                    THEN posts.created_at
                    ELSE excluded.created_at
                END,
                time_precision = CASE
                    WHEN posts.time_precision = 'datetime' THEN posts.time_precision
                    ELSE excluded.time_precision
                END,
                conversation_id = COALESCE(excluded.conversation_id, posts.conversation_id),
                in_reply_to_user_id = COALESCE(excluded.in_reply_to_user_id, posts.in_reply_to_user_id),
                lang = COALESCE(excluded.lang, posts.lang),
                refs_json = CASE WHEN excluded.refs_json != '[]' THEN excluded.refs_json ELSE posts.refs_json END,
                hashtags_json = CASE WHEN excluded.hashtags_json != '[]' THEN excluded.hashtags_json ELSE posts.hashtags_json END,
                urls_json = CASE WHEN excluded.urls_json != '[]' THEN excluded.urls_json ELSE posts.urls_json END,
                mentions_json = CASE WHEN excluded.mentions_json != '[]' THEN excluded.mentions_json ELSE posts.mentions_json END,
                media_json = CASE WHEN excluded.media_json != '[]' THEN excluded.media_json ELSE posts.media_json END,
                permalink = COALESCE(excluded.permalink, posts.permalink),
                source = CASE
                    WHEN excluded.time_precision = 'date' AND posts.source = 'api' THEN posts.source
                    ELSE excluded.source
                END,
                is_retweet = excluded.is_retweet,
                new_follows = COALESCE(excluded.new_follows, posts.new_follows),
                calendar_date = CASE
                    WHEN excluded.time_precision = 'date' AND posts.time_precision = 'datetime'
                    THEN posts.calendar_date
                    ELSE COALESCE(excluded.calendar_date, posts.calendar_date)
                END,
                updated_at = excluded.updated_at
            """,
            (
                post.id,
                post.user_id,
                post.text or "",
                post.note_text,
                to_utc_iso(post.created_at),
                post.conversation_id,
                post.in_reply_to_user_id,
                post.lang,
                _dumps(post.refs),
                _dumps(post.hashtags),
                _dumps(post.urls),
                _dumps(post.mentions),
                _dumps(post.media),
                post.permalink,
                post.source,
                1 if post.is_retweet else 0,
                post.time_precision if post.time_precision in {"date", "datetime"} else "datetime",
                post.new_follows,
                post.calendar_date,
                to_utc_iso(post.metrics.captured_at if post.metrics else post.created_at),
            ),
        )
        inserted = False
        if post.metrics is not None:
            inserted = self.add_metric(post.id, post.metrics, skip_unchanged=skip_unchanged_metric)
        for point in post.history:
            if self.add_metric(post.id, point, skip_unchanged=skip_unchanged_metric):
                inserted = True
        self._commit()
        return inserted

    def add_metric(self, post_id: str, metric: Metric, *, skip_unchanged: bool = False) -> bool:
        if skip_unchanged:
            latest = self._latest_metric_row(post_id)
            if latest is not None and _metric_from_row(latest).numbers() == metric.numbers():
                return False
        self.conn.execute(
            """
            INSERT INTO post_metrics(
                post_id, captured_at, impressions, organic_impressions, likes, reposts, replies,
                quotes, bookmarks, url_link_clicks, user_profile_clicks, engagements_reported, source
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(post_id, captured_at) DO UPDATE SET
                impressions = excluded.impressions,
                organic_impressions = excluded.organic_impressions,
                likes = excluded.likes,
                reposts = excluded.reposts,
                replies = excluded.replies,
                quotes = excluded.quotes,
                bookmarks = excluded.bookmarks,
                url_link_clicks = excluded.url_link_clicks,
                user_profile_clicks = excluded.user_profile_clicks,
                engagements_reported = excluded.engagements_reported,
                source = excluded.source
            """,
            (
                post_id,
                to_utc_iso(metric.captured_at),
                metric.impressions,
                metric.organic_impressions,
                metric.likes,
                metric.reposts,
                metric.replies,
                metric.quotes,
                metric.bookmarks,
                metric.url_link_clicks,
                metric.user_profile_clicks,
                metric.engagements_reported,
                metric.source,
            ),
        )
        return True

    def _latest_metric_row(self, post_id: str):
        return self.conn.execute(
            "SELECT * FROM post_metrics WHERE post_id = ? ORDER BY captured_at DESC LIMIT 1",
            (post_id,),
        ).fetchone()

    def load_posts(self, user_id: str) -> list[Post]:
        rows = self.conn.execute(
            "SELECT * FROM posts WHERE user_id = ? ORDER BY created_at, id",
            (user_id,),
        ).fetchall()
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        history: dict[str, list[Metric]] = {post_id: [] for post_id in ids}
        for chunk in _chunks(ids, 400):
            placeholders = ",".join("?" for _ in chunk)
            metric_rows = self.conn.execute(
                f"SELECT * FROM post_metrics WHERE post_id IN ({placeholders}) ORDER BY captured_at",
                chunk,
            ).fetchall()
            for metric_row in metric_rows:
                history[metric_row["post_id"]].append(_metric_from_row(metric_row))
        posts = []
        for row in rows:
            points = history.get(row["id"], [])
            posts.append(_post_from_row(row, points[-1] if points else None, points))
        return posts

    def post_ids_created_since(self, user_id: str, start: datetime) -> list[str]:
        rows = self.conn.execute(
            "SELECT id FROM posts WHERE user_id = ? AND created_at >= ? ORDER BY created_at",
            (user_id, to_utc_iso(start)),
        ).fetchall()
        return [row["id"] for row in rows]

    def get_sync_state(self, user_id: str) -> SyncState:
        row = self.conn.execute("SELECT * FROM sync_state WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return SyncState(user_id=user_id)
        return SyncState(
            user_id=user_id,
            since_id=row["since_id"],
            last_sync_at=parse_datetime(row["last_sync_at"]) if row["last_sync_at"] else None,
        )

    def set_sync_state(self, state: SyncState) -> None:
        self.conn.execute(
            """
            INSERT INTO sync_state(user_id, since_id, last_sync_at) VALUES(?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                since_id = excluded.since_id,
                last_sync_at = excluded.last_sync_at
            """,
            (
                state.user_id,
                state.since_id,
                to_utc_iso(state.last_sync_at) if state.last_sync_at else None,
            ),
        )
        self._commit()

    def upsert_account_daily(
        self,
        *,
        user_id: str,
        day: str,
        impressions: int | None,
        engagements: int | None,
        likes: int | None,
        reposts: int | None,
        replies: int | None,
        posts_published: int | None,
        source: str,
        new_follows: int | None = None,
        unfollows: int | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO account_daily(
                user_id, day, impressions, engagements, likes, reposts, replies, posts_published,
                new_follows, unfollows, source
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, day) DO UPDATE SET
                impressions = excluded.impressions,
                engagements = excluded.engagements,
                likes = excluded.likes,
                reposts = excluded.reposts,
                replies = excluded.replies,
                posts_published = excluded.posts_published,
                new_follows = COALESCE(excluded.new_follows, account_daily.new_follows),
                unfollows = COALESCE(excluded.unfollows, account_daily.unfollows),
                source = excluded.source
            """,
            (
                user_id,
                day,
                impressions,
                engagements,
                likes,
                reposts,
                replies,
                posts_published,
                new_follows,
                unfollows,
                source,
            ),
        )
        self._commit()

    def account_daily(self, user_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM account_daily WHERE user_id = ? ORDER BY day",
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def _chunks(items: list[str], size: int):
    for index in range(0, len(items), size):
        yield items[index : index + size]


def _metric_from_row(row) -> Metric:
    return Metric(
        captured_at=parse_datetime(row["captured_at"]),
        impressions=row["impressions"],
        organic_impressions=row["organic_impressions"],
        likes=row["likes"],
        reposts=row["reposts"],
        replies=row["replies"],
        quotes=row["quotes"],
        bookmarks=row["bookmarks"],
        url_link_clicks=row["url_link_clicks"],
        user_profile_clicks=row["user_profile_clicks"],
        engagements_reported=row["engagements_reported"],
        source=row["source"],
    )


def _post_from_row(row, latest: Metric | None, history: list[Metric]) -> Post:
    return Post(
        id=row["id"],
        user_id=row["user_id"],
        text=row["text"],
        note_text=row["note_text"],
        created_at=parse_datetime(row["created_at"]),
        conversation_id=row["conversation_id"],
        in_reply_to_user_id=row["in_reply_to_user_id"],
        lang=row["lang"],
        refs=_loads(row["refs_json"], []),
        hashtags=_loads(row["hashtags_json"], []),
        urls=_loads(row["urls_json"], []),
        mentions=_loads(row["mentions_json"], []),
        media=_loads(row["media_json"], []),
        permalink=row["permalink"],
        source=row["source"],
        is_retweet=bool(row["is_retweet"]),
        time_precision=row["time_precision"] or "datetime",
        new_follows=row["new_follows"],
        calendar_date=row["calendar_date"],
        metrics=latest,
        history=list(history),
    )
