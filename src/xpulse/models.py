"""In-memory records. The SQLite layer converts these to rows and back."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Account:
    user_id: str
    username: str | None = None
    display_name: str | None = None
    created_at: datetime | None = None


@dataclass
class FollowerSnapshot:
    user_id: str
    captured_at: datetime
    followers_count: int
    following_count: int | None = None
    tweet_count: int | None = None
    listed_count: int | None = None
    source: str = "api"


@dataclass
class Metric:
    captured_at: datetime
    impressions: int | None = None
    organic_impressions: int | None = None
    likes: int | None = None
    reposts: int | None = None
    replies: int | None = None
    quotes: int | None = None
    bookmarks: int | None = None
    url_link_clicks: int | None = None
    user_profile_clicks: int | None = None
    engagements_reported: int | None = None
    source: str = "api"

    def numbers(self) -> tuple:
        return (
            self.impressions,
            self.organic_impressions,
            self.likes,
            self.reposts,
            self.replies,
            self.quotes,
            self.bookmarks,
            self.url_link_clicks,
            self.user_profile_clicks,
            self.engagements_reported,
        )


@dataclass
class Post:
    id: str
    user_id: str
    text: str
    created_at: datetime
    note_text: str | None = None
    conversation_id: str | None = None
    in_reply_to_user_id: str | None = None
    lang: str | None = None
    refs: list[dict] = field(default_factory=list)
    hashtags: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    media: list[dict] = field(default_factory=list)
    permalink: str | None = None
    source: str = "api"
    is_retweet: bool = False
    # "date" means the source had no clock time (X's analytics export).
    time_precision: str = "datetime"
    new_follows: int | None = None
    # YYYY-MM-DD for a CSV row that had no clock time. Independent of timezone.
    calendar_date: str | None = None
    metrics: Metric | None = None
    history: list[Metric] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    primary_format: str = ""
    # Filled by analysis. Not stored.
    impressions: int | None = None
    organic_impressions: int | None = None
    engagements: int | None = None
    er: float | None = None
    followers: int | None = None
    imp_per_1k: float | None = None
    local_hour: int | None = None
    local_dow: int | None = None
    followers_approximate: bool = False
    immature: bool = False

    @property
    def display_text(self) -> str:
        return self.note_text or self.text or ""


@dataclass
class SyncState:
    user_id: str
    since_id: str | None = None
    last_sync_at: datetime | None = None
