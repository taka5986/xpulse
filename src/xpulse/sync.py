"""Incremental sync of the authenticated creator's own posts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from xpulse.client import XClient
from xpulse.errors import ApiError, AuthError
from xpulse.models import FollowerSnapshot, SyncState
from xpulse.store import Store


@dataclass
class SyncResult:
    user_id: str
    username: str | None
    fetched: int = 0
    refreshed: int = 0
    followers: int | None = None
    since_id: str | None = None
    cursor_advanced: bool = False
    private_metrics: bool = False
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)


def sync_account(
    store: Store,
    client: XClient,
    *,
    username: str | None = None,
    full: bool = False,
    max_posts: int = 3200,
    refresh_days: int = 30,
    include_private: bool = True,
    now: datetime | None = None,
) -> SyncResult:
    """Fetch new posts since the saved cursor and refresh recent metrics.

    The cursor advances only when pagination is finished. A run that stops
    because of `--max-posts` while more pages remain leaves the cursor alone,
    so the next run can retry the gap instead of skipping it.
    """
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if username:
        account, metrics = client.get_user_by_username(username)
    else:
        try:
            account, metrics = client.get_me()
        except ApiError as exc:
            if exc.status in {401, 403}:
                raise AuthError(
                    "Could not call /2/users/me. For an app-only bearer token, "
                    "pass --username. For user login, run `xpulse auth login`."
                ) from exc
            raise
    warnings: list[str] = []
    state = store.get_sync_state(account.user_id)
    since_id = None if full else state.since_id
    # Public fields only. Private metrics on a long timeline can come back
    # as an empty page that still has a next token.
    timeline = client.user_posts(
        account.user_id,
        since_id=since_id,
        max_posts=max_posts,
        include_private=False,
    )
    with store.transaction():
        store.upsert_account(account, updated_at=moment)
        store.set_meta("active_user_id", account.user_id)
        if account.username:
            store.set_meta("active_username", account.username)
        followers = _snapshot_followers(store, account.user_id, metrics, moment)
        for post in timeline.posts:
            if post.metrics is not None:
                post.metrics.captured_at = moment
            store.upsert_post(post)
        cursor_advanced = False
        saved_since = since_id
        if timeline.complete and timeline.newest_id:
            saved_since = timeline.newest_id
            cursor_advanced = saved_since != since_id
        elif not timeline.complete:
            warnings.append(
                f"Stopped after {len(timeline.posts)} posts while more pages remain. "
                "The incremental cursor was not moved. Re-run with a higher --max-posts "
                "to finish this backlog."
            )
        if timeline.skipped:
            warnings.append(f"Skipped {timeline.skipped} posts that could not be parsed.")
        store.set_sync_state(
            SyncState(user_id=account.user_id, since_id=saved_since, last_sync_at=moment)
        )

    fresh_ids = {post.id for post in timeline.posts}
    private_cutoff = moment - timedelta(days=30)
    young_ids = store.post_ids_created_since(account.user_id, private_cutoff)
    # Private fields only for posts under 30 days, including ones just fetched
    # (the timeline itself never asks for those fields).
    private_ids = young_ids if include_private else []
    private_id_set = set(private_ids)
    refresh_cutoff = moment - timedelta(days=refresh_days)
    refresh_ids = [
        post_id
        for post_id in store.post_ids_created_since(account.user_id, refresh_cutoff)
        if post_id not in fresh_ids and post_id not in private_id_set
    ]
    refreshed = 0
    with store.transaction():
        if private_ids:
            looked_up = client.lookup_posts(
                private_ids,
                user_id=account.user_id,
                include_private=True,
            )
            for post in looked_up:
                if post.metrics is not None:
                    post.metrics.captured_at = moment
                if post.user_id != account.user_id:
                    post.user_id = account.user_id
                store.upsert_post(post)
                refreshed += 1
            missing = len(private_ids) - len(looked_up)
            if missing > 0:
                warnings.append(
                    f"{missing} posts from the last 30 days were not returned for a private-metric refresh."
                )
        if refresh_ids:
            looked_up = client.lookup_posts(
                refresh_ids,
                user_id=account.user_id,
                include_private=False,
            )
            for post in looked_up:
                if post.metrics is not None:
                    post.metrics.captured_at = moment
                if post.user_id != account.user_id:
                    post.user_id = account.user_id
                store.upsert_post(post)
                refreshed += 1
    if include_private and young_ids and not client.allow_private:
        warnings.append(
            "The API refused non-public and organic metrics. Public metrics were saved. "
            "Those fields are only available for your own posts with user-context auth."
        )
    return SyncResult(
        user_id=account.user_id,
        username=account.username,
        fetched=len(timeline.posts),
        refreshed=refreshed,
        followers=followers,
        since_id=saved_since,
        cursor_advanced=cursor_advanced,
        private_metrics=include_private and client.allow_private,
        skipped=timeline.skipped,
        warnings=warnings,
    )


def _snapshot_followers(
    store: Store, user_id: str, metrics: dict | None, moment: datetime
) -> int | None:
    if not metrics or metrics.get("followers_count") is None:
        return None
    try:
        followers = int(metrics["followers_count"])
    except (TypeError, ValueError):
        return None
    tweet_count = metrics.get("tweet_count", metrics.get("post_count"))
    try:
        tweet_count = int(tweet_count) if tweet_count is not None else None
    except (TypeError, ValueError):
        tweet_count = None
    following = metrics.get("following_count")
    listed = metrics.get("listed_count")
    store.add_follower_snapshot(
        FollowerSnapshot(
            user_id=user_id,
            captured_at=moment,
            followers_count=followers,
            following_count=int(following) if following is not None else None,
            tweet_count=tweet_count,
            listed_count=int(listed) if listed is not None else None,
            source="api",
        )
    )
    return followers
