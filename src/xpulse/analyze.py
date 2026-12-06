"""Turn stored posts into a report: rates, timing, formats, topics, and recommendations."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from xpulse import __version__
from xpulse.classify import FORMAT_LABELS, classify_posts
from xpulse.models import Account, FollowerSnapshot, Metric, Post
from xpulse.stats import lift, median, robust_z, total
from xpulse.timeutil import day_name, ensure_aware, format_local, timezone_label, to_utc_iso
from xpulse.topics import extract_hashtags, mine_keywords

BLOCKS = (
    ("Late night", 0, 5),
    ("Morning", 6, 9),
    ("Midday", 10, 13),
    ("Afternoon", 14, 17),
    ("Evening", 18, 21),
    ("Late evening", 22, 23),
)
LENGTH_BUCKETS = (
    ("compact", 0, 80),
    ("medium", 81, 180),
    ("full-length", 181, 280),
    ("long-form", 281, 10**9),
)
DECAY_HOURS = (1, 3, 6, 12, 24, 48, 72, 168)
MATURE_AFTER = timedelta(hours=48)
BASIS_PHRASE = {
    "impressions_per_1k_followers": "impressions per 1,000 followers",
    "impressions": "impressions",
    "engagements": "engagements",
    "none": "reach",
}
LANG_NAMES = {
    "en": "English",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt": "Portuguese",
    "und": "Undetermined",
}


def impression_count(metric: Metric | None) -> int | None:
    if metric is None:
        return None
    if metric.impressions is not None:
        return int(metric.impressions)
    if metric.organic_impressions is not None:
        return int(metric.organic_impressions)
    return None


def engagement_count(metric: Metric | None) -> int | None:
    """Public actions over impressions.

    Likes, reposts, replies, quotes, and bookmarks are summed when any of them
    is present. The analytics-export "engagements" column is used only when the
    export did not include that breakdown, because X's column also counts clicks.
    """
    if metric is None:
        return None
    parts = [metric.likes, metric.reposts, metric.replies, metric.quotes, metric.bookmarks]
    known = [int(part) for part in parts if part is not None]
    if known:
        return sum(known)
    if metric.engagements_reported is not None:
        return int(metric.engagements_reported)
    return None


def prepare_posts(posts: list[Post], snapshots: list[FollowerSnapshot], tz: ZoneInfo) -> None:
    classify_posts(posts)
    ordered = sorted(snapshots, key=lambda item: item.captured_at)
    for post in posts:
        post.impressions = impression_count(post.metrics)
        post.organic_impressions = post.metrics.organic_impressions if post.metrics else None
        post.engagements = engagement_count(post.metrics)
        post.er = None
        if post.impressions and post.engagements is not None:
            post.er = post.engagements / post.impressions
        followers, approximate = _followers_asof(ordered, post.created_at)
        post.followers = followers
        post.followers_approximate = approximate
        post.imp_per_1k = None
        # Approximate counts (before the first exact snapshot, including a
        # reconstructed daily series) stay on the post for display and stay
        # out of the per-follower score.
        if post.impressions is not None and post.followers and not approximate:
            post.imp_per_1k = post.impressions / post.followers * 1000
        if post.calendar_date:
            post.local_dow = date.fromisoformat(post.calendar_date).weekday()
            post.local_hour = None
        elif post.time_precision == "date":
            post.local_dow = ensure_aware(post.created_at).date().weekday()
            post.local_hour = None
        else:
            local = ensure_aware(post.created_at).astimezone(tz)
            post.local_dow = local.weekday()
            post.local_hour = local.hour


def build_report(
    *,
    account: Account,
    posts: list[Post],
    snapshots: list[FollowerSnapshot],
    now: datetime,
    tz: ZoneInfo,
    days: int = 28,
    evidence_days: int = 90,
    min_posts: int = 5,
    demo: bool = False,
    account_daily: list[dict] | None = None,
) -> dict:
    moment = ensure_aware(now)
    snapshots = extend_follower_history(snapshots, account_daily or [], account.user_id)
    prepare_posts(posts, snapshots, tz)
    _mark_immature(posts, moment)
    days = max(1, days)
    evidence_days = max(evidence_days, days)
    end = moment
    period_start = moment - timedelta(days=days)
    prev_start = period_start - timedelta(days=days)
    evidence_start = moment - timedelta(days=evidence_days)
    usable = [post for post in posts if "retweet" not in post.labels and not post.is_retweet]
    period_posts = _between(usable, period_start, end, tz)
    previous_posts = _between(usable, prev_start, period_start, tz)
    evidence_posts = _between(usable, evidence_start, end, tz)
    # Patterns ignore posts that are still accumulating impressions.
    pattern_posts = [post for post in evidence_posts if not post.immature]
    originals = [post for post in pattern_posts if "reply" not in post.labels]
    timed = [post for post in originals if post.local_hour is not None]
    basis = _choose_basis(timed or originals or pattern_posts)
    summary = _summarize(period_posts, snapshots, period_start, end)
    previous = _summarize(previous_posts, snapshots, prev_start, period_start)
    # Age-matched windows: drop the last 48 hours of each period so a post that
    # is still accumulating is not compared with a week that has finished.
    current_fair = [post for post in period_posts if not post.immature]
    previous_fair = _between(usable, prev_start, period_start - MATURE_AFTER, tz)
    fair_now = _summarize(current_fair, snapshots, period_start, moment - MATURE_AFTER)
    fair_prev = _summarize(previous_fair, snapshots, prev_start, period_start - MATURE_AFTER)
    summary["immature_posts"] = sum(1 for post in period_posts if post.immature)
    summary["mature_posts"] = fair_now["posts"]
    summary["mature_impressions"] = fair_now["impressions"]
    summary["mature_engagements"] = fair_now["engagements"]
    summary["mature_engagement_rate"] = fair_now["engagement_rate"]
    summary["date_only_posts"] = sum(1 for post in period_posts if post.time_precision == "date")
    # The per-1k median uses the same 48h+ windows as the headline change.
    summary["median_imp_per_1k"] = fair_now["median_imp_per_1k"]
    previous["immature_posts"] = max(0, len(previous_posts) - len(previous_fair))
    previous["mature_posts"] = fair_prev["posts"]
    previous["mature_impressions"] = fair_prev["impressions"]
    previous["mature_engagements"] = fair_prev["engagements"]
    previous["mature_engagement_rate"] = fair_prev["engagement_rate"]
    previous["median_imp_per_1k"] = fair_prev["median_imp_per_1k"]
    cells = _heatmap(timed, basis)
    overall = median([_score(post, basis) for post in timed])
    for cell in cells:
        cell["lift"] = lift(cell["score"], overall)
        cell["confidence"] = _confidence(cell["posts"])
    best = _ranked_cells(cells, min_posts, reverse=True, limit=5)
    weak = _ranked_cells(cells, min_posts, reverse=False, limit=5)
    blocks = _blocks(timed, basis, overall)
    hour_rows = _marginal(timed, basis, "hour")
    weekday_rows = _marginal(originals, basis, "dow")
    _mark_supported(hour_rows, timed, basis, "local_hour")
    _mark_supported(weekday_rows, originals, basis, "local_dow")
    formats = _group_table(pattern_posts, basis, lambda post: post.labels, FORMAT_LABELS, "format")
    lengths = _length_tables(pattern_posts, basis)
    topics, keyword_map = _topics(pattern_posts, basis)
    for post in pattern_posts:
        post_keywords = keyword_map.get(post.id, [])
        post.hashtags = _merged_tags(post)
        post.keywords = post_keywords
    languages = _languages(pattern_posts)
    top_rows = [_post_row(post, tz) for post in _sorted_by_impressions(period_posts)[:8]]
    outliers, shared = _outliers_and_traits(pattern_posts, period_posts, tz)
    attribution = _attribution(evidence_posts, snapshots, evidence_start, end, tz)
    decay = _decay(evidence_posts)
    daily = _daily(period_posts, tz, period_start, end)
    follower_series = [
        {"captured_at": to_utc_iso(item.captured_at), "followers": item.followers_count}
        for item in snapshots
        if period_start - timedelta(days=1) <= ensure_aware(item.captured_at) <= end
    ]
    recommendations = _recommendations(
        tz=tz,
        basis=basis,
        evidence_posts=pattern_posts,
        originals=originals,
        best=best,
        weak=weak,
        blocks=blocks,
        hours=hour_rows,
        weekdays=weekday_rows,
        formats=formats,
        lengths=lengths,
        topics=topics,
        languages=languages,
        attribution=attribution,
        shared=shared,
        min_posts=min_posts,
    )
    approximate = sum(
        1 for post in pattern_posts if post.followers_approximate and post.impressions is not None
    )
    derived_days = sum(1 for item in snapshots if item.source == "derived")
    if approximate:
        basis_note = (
            f"{approximate} posts are from before an exact follower snapshot. "
            "Their follower counts are approximate and are left out of per-follower scores, "
            "so an old post is not ranked against a later follower count."
        )
        if derived_days:
            basis_note += f" {derived_days} earlier days were reconstructed from New follows and Unfollows in the CSV."
    elif basis == "impressions_per_1k_followers":
        basis_note = "Follower counts come from snapshots taken at or before each post."
    else:
        basis_note = "Fewer than half of the scored posts have a follower count, so this report ranks raw impressions."
    report = {
        "tool": "xpulse",
        "version": __version__,
        "demo": demo,
        "generated_at": to_utc_iso(moment),
        "timezone": timezone_label(tz),
        "account": {
            "user_id": account.user_id,
            "username": account.username,
            "display_name": account.display_name,
        },
        "period": _period_dict(period_start, end, days, tz, f"last {days} days"),
        "previous_period": _period_dict(
            prev_start, period_start, days, tz, f"previous {days} days"
        ),
        "evidence": {
            "start": to_utc_iso(evidence_start),
            "end": to_utc_iso(end),
            "days": evidence_days,
            "posts": len(evidence_posts),
            "original_posts": len(originals),
        },
        "score_basis": basis,
        "score_basis_label": BASIS_PHRASE[basis],
        "score_basis_note": basis_note,
        "summary": summary,
        "previous": previous,
        "deltas": _deltas(summary, previous),
        "recommendations": recommendations,
        "best_times": best,
        "weak_times": weak,
        "hours": hour_rows,
        "weekdays": weekday_rows,
        "blocks": blocks,
        "heatmap": cells,
        "formats": formats,
        "lengths": lengths,
        "topics": topics,
        "languages": languages,
        "top_posts": top_rows,
        "outliers": outliers,
        "shared_traits": shared,
        "follower_attribution": attribution,
        "decay": decay,
        "daily": daily,
        "followers": follower_series,
        "sources": dict(Counter(post.source for post in period_posts)),
        "account_daily": _daily_rows(account_daily or [], tz, period_start, end),
        "llm": None,
        "caveats": _caveats(
            demo=demo,
            basis=basis,
            evidence_posts=evidence_posts,
            originals=originals,
            period_posts=period_posts,
        ),
        "definitions": _definitions(),
    }
    return _round_tree(report)


def build_comparison(
    *,
    posts: list[Post],
    snapshots: list[FollowerSnapshot],
    tz: ZoneInfo,
    current: tuple[datetime, datetime, str],
    baseline: tuple[datetime, datetime, str],
    account_daily: list[dict] | None = None,
    user_id: str | None = None,
) -> dict:
    if user_id:
        snapshots = extend_follower_history(snapshots, account_daily or [], user_id)
    prepare_posts(posts, snapshots, tz)
    usable = [post for post in posts if "retweet" not in post.labels and not post.is_retweet]

    def side(window: tuple[datetime, datetime, str]) -> dict:
        start, end, label = window
        _mark_immature(usable, end)
        chosen = _between(usable, start, end, tz)
        mature = [post for post in chosen if not post.immature]
        originals = [
            post for post in mature if "reply" not in post.labels and post.local_hour is not None
        ]
        basis = _choose_basis(originals or mature or chosen)
        summary = _summarize(chosen, snapshots, start, end)
        summary["mature_impressions"] = total([post.impressions for post in mature])
        summary["mature_posts"] = len(mature)
        summary["mature_engagements"] = total([post.engagements for post in mature])
        summary["mature_engagement_rate"] = (
            summary["mature_engagements"] / summary["mature_impressions"]
            if summary["mature_impressions"]
            else None
        )
        summary["immature_posts"] = sum(1 for post in chosen if post.immature)
        summary["median_imp_per_1k"] = median([post.imp_per_1k for post in mature])
        formats = _group_table(
            mature or chosen, basis, lambda post: post.labels, FORMAT_LABELS, "format"
        )
        ranked = [row for row in formats if row["posts"] >= 5 and row["score"] is not None]
        ranked.sort(key=lambda row: row["score"], reverse=True)
        blocks = _blocks(originals, basis, median([_score(post, basis) for post in originals]))
        strong = [block for block in blocks if block["posts"] >= 8 and block["score"] is not None]
        strong.sort(key=lambda block: block["score"], reverse=True)
        return {
            "label": label,
            "start": to_utc_iso(start),
            "end": to_utc_iso(end),
            "start_local": format_local(start, tz),
            "end_local": format_local(end, tz),
            "summary": summary,
            "score_basis": basis,
            "top_format": ranked[0]["format"] if ranked else None,
            "best_block": strong[0]["name"] if strong else None,
        }

    current_side = side(current)
    baseline_side = side(baseline)
    return _round_tree(
        {
            "timezone": timezone_label(tz),
            "current": current_side,
            "baseline": baseline_side,
            "deltas": _deltas(current_side["summary"], baseline_side["summary"]),
        }
    )


def _rank_value(post: Post, metric: str):
    if metric == "engagement-rate":
        return post.er
    if metric == "impressions":
        return post.impressions
    if metric == "likes":
        return post.metrics.likes if post.metrics else None
    if metric == "reposts":
        return post.metrics.reposts if post.metrics else None
    if metric == "bookmarks":
        return post.metrics.bookmarks if post.metrics else None
    if metric == "imp-per-follower":
        return post.imp_per_1k
    raise ValueError(metric)


def rank_posts(
    posts: list[Post],
    *,
    metric: str,
    limit: int,
    tz: ZoneInfo,
) -> list[dict]:
    if metric == "engagement-rate":
        pool = [
            post
            for post in posts
            if post.impressions and post.impressions >= 50 and post.er is not None
        ]
        if not pool:
            pool = [post for post in posts if post.er is not None and post.impressions]
    else:
        pool = [post for post in posts if _rank_value(post, metric) is not None]
    pool.sort(key=lambda post: _rank_value(post, metric) or 0, reverse=True)
    return [_post_row(post, tz) for post in pool[:limit]]


def _between(
    posts: list[Post], start: datetime, end: datetime, tz: ZoneInfo | None = None
) -> list[Post]:
    chosen = []
    start_local = ensure_aware(start).astimezone(tz) if tz is not None else None
    end_local = ensure_aware(end).astimezone(tz) if tz is not None else None
    for post in posts:
        if (
            post.calendar_date
            and start_local is not None
            and end_local is not None
            and tz is not None
        ):
            day = date.fromisoformat(post.calendar_date)
            day_start = datetime(day.year, day.month, day.day, tzinfo=tz)
            day_end = day_start + timedelta(days=1)
            if day_start < end_local and start_local < day_end:
                chosen.append(post)
            continue
        if start <= ensure_aware(post.created_at) < end:
            chosen.append(post)
    return chosen


def posts_in_window(posts: list[Post], start: datetime, end: datetime, tz: ZoneInfo) -> list[Post]:
    """Posts in [start, end), excluding reposts.

    Date-only rows use their calendar day in ``tz``, the same rule as reports.
    """
    return [
        post
        for post in _between(posts, start, end, tz)
        if not post.is_retweet and "retweet" not in post.labels
    ]


def _followers_asof(snapshots: list[FollowerSnapshot], moment: datetime) -> tuple[int | None, bool]:
    """Return (count, approximate).

    Posts from before the first snapshot reuse that earliest count and are
    marked approximate. Those counts are not used as per-follower scores.
    """
    found = None
    approximate = False
    when = ensure_aware(moment)
    for snapshot in snapshots:
        if ensure_aware(snapshot.captured_at) <= when:
            found = snapshot.followers_count
            approximate = snapshot.source == "derived"
        else:
            break
    if found is None and snapshots:
        return snapshots[0].followers_count, True
    return found, approximate


def extend_follower_history(
    snapshots: list[FollowerSnapshot], daily_rows: list[dict], user_id: str
) -> list[FollowerSnapshot]:
    """Walk New follows and Unfollows backward from the earliest absolute snapshot.

    The reconstructed days are marked source ``derived``. Without an absolute
    snapshot there is no base to subtract from, so the list is returned as-is.
    """
    ordered = sorted(snapshots, key=lambda item: ensure_aware(item.captured_at))
    usable = [
        row
        for row in daily_rows
        if row.get("new_follows") is not None or row.get("unfollows") is not None
    ]
    if not ordered or not usable:
        return ordered
    by_day = {str(row.get("day")): row for row in usable}
    anchor = ordered[0]
    count = anchor.followers_count
    day = ensure_aware(anchor.captured_at).date()
    synthetic: list[FollowerSnapshot] = []
    for _ in range(len(by_day) + 1):
        row = by_day.get(day.isoformat())
        if row is None:
            break
        net = int(row.get("new_follows") or 0) - int(row.get("unfollows") or 0)
        count -= net
        day = day - timedelta(days=1)
        if day.isoformat() not in by_day:
            break
        synthetic.append(
            FollowerSnapshot(
                user_id=user_id,
                captured_at=datetime(day.year, day.month, day.day, 23, 59, tzinfo=timezone.utc),
                followers_count=max(count, 0),
                source="derived",
            )
        )
    return sorted(synthetic + ordered, key=lambda item: ensure_aware(item.captured_at))


def _mark_immature(posts: list[Post], moment: datetime) -> None:
    cutoff = ensure_aware(moment) - MATURE_AFTER
    for post in posts:
        post.immature = ensure_aware(post.created_at) > cutoff


def _confidence(posts: int) -> str:
    if posts >= 12:
        return "ok"
    if posts >= 5:
        return "low"
    return "sparse"


def _marginal(posts: list[Post], basis: str, kind: str) -> list[dict]:
    overall = median([_score(post, basis) for post in posts])
    rows = []
    if kind == "hour":
        keys = [(hour, f"{hour:02d}:00") for hour in range(24)]
        attr = "local_hour"
    else:
        keys = [(dow, day_name(dow)) for dow in range(7)]
        attr = "local_dow"
    for key, label in keys:
        group = [post for post in posts if getattr(post, attr) == key]
        score = median([_score(post, basis) for post in group])
        rows.append(
            {
                "key": key,
                "label": label,
                "posts": len(group),
                "score": score,
                "median_er": median([post.er for post in group]),
                "lift": lift(score, overall),
                "confidence": _confidence(len(group)),
                "supported": False,
            }
        )
    return rows


def _mark_supported(rows: list[dict], posts: list[Post], basis: str, attr: str) -> None:
    rng = random.Random(20261206)
    for row in rows:
        if row["posts"] < 8 or row.get("lift") is None or row["lift"] < 0.15:
            row["supported"] = False
            continue
        row["supported"] = _bootstrap_ahead(posts, basis, attr, row["key"], rng)


def _bootstrap_ahead(
    posts: list[Post], basis: str, attr: str, key: int, rng: random.Random
) -> bool:
    """True when a resampled median stays ahead of the other posts in 90% of draws."""
    values = [
        score
        for post in posts
        if getattr(post, attr) == key and (score := _score(post, basis)) is not None
    ]
    rest = [
        score
        for post in posts
        if getattr(post, attr) != key and (score := _score(post, basis)) is not None
    ]
    if len(values) < 8 or not rest:
        return False
    wins = 0
    draws = 200
    for _ in range(draws):
        sample = median([values[rng.randrange(len(values))] for _ in range(len(values))])
        baseline = median([rest[rng.randrange(len(rest))] for _ in range(len(rest))])
        if sample is not None and baseline and sample > baseline:
            wins += 1
    return wins / draws >= 0.9


def _choose_basis(posts: list[Post]) -> str:
    with_impressions = [post for post in posts if post.impressions is not None]
    if not with_impressions:
        if any(post.engagements is not None for post in posts):
            return "engagements"
        return "none"
    with_followers = [post for post in with_impressions if post.imp_per_1k is not None]
    if len(with_followers) >= max(1, int(0.5 * len(with_impressions))):
        return "impressions_per_1k_followers"
    return "impressions"


def _score(post: Post, basis: str) -> float | None:
    if basis == "impressions_per_1k_followers":
        return post.imp_per_1k
    if basis == "engagements":
        return float(post.engagements) if post.engagements is not None else None
    if basis == "impressions" and post.impressions is not None:
        return float(post.impressions)
    return None


def _summarize(
    posts: list[Post], snapshots: list[FollowerSnapshot], start: datetime, end: datetime
) -> dict:
    impressions = total([post.impressions for post in posts])
    engagements = total([post.engagements for post in posts])
    rate = engagements / impressions if impressions else None
    follower_start, follower_end, follower_change = _follower_change(snapshots, start, end)
    return {
        "posts": len(posts),
        "original_posts": sum(1 for post in posts if "reply" not in post.labels),
        "reply_posts": sum(1 for post in posts if "reply" in post.labels),
        "impressions": impressions,
        "engagements": engagements,
        "engagement_rate": rate,
        "median_impressions": median([post.impressions for post in posts]),
        "median_imp_per_1k": median([post.imp_per_1k for post in posts]),
        "median_er": median([post.er for post in posts]),
        "likes": total([post.metrics.likes if post.metrics else None for post in posts]),
        "reposts": total([post.metrics.reposts if post.metrics else None for post in posts]),
        "replies": total([post.metrics.replies if post.metrics else None for post in posts]),
        "quotes": total([post.metrics.quotes if post.metrics else None for post in posts]),
        "bookmarks": total([post.metrics.bookmarks if post.metrics else None for post in posts]),
        "follower_start": follower_start,
        "follower_end": follower_end,
        "follower_change": follower_change,
        "impressions_per_follower": (impressions / follower_end)
        if impressions is not None and follower_end
        else None,
    }


def _follower_change(snapshots: list[FollowerSnapshot], start: datetime, end: datetime):
    ordered = sorted(snapshots, key=lambda item: item.captured_at)
    before = [item for item in ordered if ensure_aware(item.captured_at) <= start]
    after = [item for item in ordered if ensure_aware(item.captured_at) <= end]
    if not after:
        return None, None, None
    end_count = after[-1].followers_count
    if not before:
        return None, end_count, None
    start_count = before[-1].followers_count
    if before[-1].captured_at == after[-1].captured_at:
        return start_count, end_count, None
    return start_count, end_count, end_count - start_count


def _deltas(current: dict, previous: dict) -> dict:
    def pct(key: str):
        left, right = current.get(key), previous.get(key)
        if left is None or right in (None, 0):
            return None
        return left / right - 1

    rate_points = None
    if current.get("engagement_rate") is not None and previous.get("engagement_rate") is not None:
        rate_points = current["engagement_rate"] - previous["engagement_rate"]
    return {
        "posts": (current.get("posts") or 0) - (previous.get("posts") or 0),
        "impressions_pct": pct("impressions"),
        "engagement_rate_points": rate_points,
        "median_imp_per_1k_pct": pct("median_imp_per_1k"),
        "follower_change": current.get("follower_change"),
        "previous_follower_change": previous.get("follower_change"),
        "mature_posts": (current.get("mature_posts") or 0) - (previous.get("mature_posts") or 0),
        "mature_impressions_pct": _pct(
            current.get("mature_impressions"), previous.get("mature_impressions")
        ),
        "mature_engagement_rate_points": _rate_points(
            current.get("mature_engagement_rate"), previous.get("mature_engagement_rate")
        ),
        "comparison": "posts at least 48 hours old in each window",
    }


def _pct(left, right) -> float | None:
    if left is None or right in (None, 0):
        return None
    return left / right - 1


def _rate_points(left, right) -> float | None:
    if left is None or right is None:
        return None
    return left - right


def _heatmap(posts: list[Post], basis: str) -> list[dict]:
    cells = []
    for dow in range(7):
        for hour in range(24):
            group = [post for post in posts if post.local_dow == dow and post.local_hour == hour]
            cells.append(
                {
                    "dow": dow,
                    "day": day_name(dow),
                    "hour": hour,
                    "posts": len(group),
                    "median_impressions": median([post.impressions for post in group]),
                    "median_imp_per_1k": median([post.imp_per_1k for post in group]),
                    "median_er": median([post.er for post in group]),
                    "score": median([_score(post, basis) for post in group]),
                }
            )
    return cells


def _ranked_cells(cells: list[dict], min_posts: int, *, reverse: bool, limit: int) -> list[dict]:
    eligible = [cell for cell in cells if cell["posts"] >= min_posts and cell["score"] is not None]
    eligible.sort(key=lambda cell: cell["score"], reverse=reverse)
    return [dict(cell) for cell in eligible[:limit]]


def _blocks(posts: list[Post], basis: str, overall: float | None) -> list[dict]:
    rows = []
    for name, start, end in BLOCKS:
        group = [
            post
            for post in posts
            if post.local_hour is not None and start <= post.local_hour <= end
        ]
        score = median([_score(post, basis) for post in group])
        rows.append(
            {
                "name": name,
                "start_hour": start,
                "end_hour": end,
                "posts": len(group),
                "score": score,
                "median_er": median([post.er for post in group]),
                "lift": lift(score, overall),
            }
        )
    return rows


def _group_table(posts, basis, labels_of, catalog, key_name: str) -> list[dict]:
    rows = []
    for label in catalog:
        group, rest = _split_label(posts, label, labels_of)
        score = median([_score(post, basis) for post in group])
        rows.append(
            {
                key_name: label,
                "posts": len(group),
                "share": (len(group) / len(posts)) if posts else None,
                "median_impressions": median([post.impressions for post in group]),
                "median_imp_per_1k": median([post.imp_per_1k for post in group]),
                "median_er": median([post.er for post in group]),
                "score": score,
                "lift": lift(score, median([_score(post, basis) for post in rest])),
            }
        )
    return rows


def _split_label(posts, label: str, labels_of) -> tuple[list, list]:
    """Thread stats use the opening post only.

    Later parts are replies to yourself and usually get fewer impressions.
    Counting each part would make a thread look weak even when the post people
    actually see is strong.
    """
    if label == "thread":
        group = [
            post
            for post in posts
            if label in labels_of(post)
            and (not post.conversation_id or post.id == post.conversation_id)
        ]
        rest = [post for post in posts if label not in labels_of(post)]
        return group, rest
    group = [post for post in posts if label in labels_of(post)]
    rest = [post for post in posts if label not in labels_of(post)]
    return group, rest


def _length_tables(posts: list[Post], basis: str) -> list[dict]:
    by_lang: dict[str, list[Post]] = defaultdict(list)
    for post in posts:
        by_lang[_language_code(post)].append(post)
    qualified = [
        (code, group) for code, group in by_lang.items() if len(group) >= 8 and code != "und"
    ]
    tables = []
    if len(qualified) >= 2:
        sources = qualified
    else:
        sources = [("all", posts)]
    for code, group in sources:
        rows = []
        for name, low, high in LENGTH_BUCKETS:
            chosen = [post for post in group if low <= len(post.display_text) <= high]
            rest = [post for post in group if post not in chosen]
            score = median([_score(post, basis) for post in chosen])
            rows.append(
                {
                    "bucket": name,
                    "min_chars": low,
                    "max_chars": None if high > 10000 else high,
                    "posts": len(chosen),
                    "median_impressions": median([post.impressions for post in chosen]),
                    "median_imp_per_1k": median([post.imp_per_1k for post in chosen]),
                    "median_er": median([post.er for post in chosen]),
                    "score": score,
                    "lift": lift(score, median([_score(post, basis) for post in rest])),
                }
            )
        tables.append(
            {
                "language": code,
                "label": "All languages" if code == "all" else _language_label(code),
                "rows": rows,
            }
        )
    return tables


def _topics(posts: list[Post], basis: str) -> tuple[list[dict], dict[str, list[str]]]:
    keyword_map = mine_keywords([(post.id, post.display_text) for post in posts])
    groups: dict[tuple[str, str], list[Post]] = defaultdict(list)
    for post in posts:
        seen: set[str] = set()
        for tag in _merged_tags(post):
            if tag not in seen:
                seen.add(tag)
                groups[("hashtag", tag)].append(post)
        for keyword in keyword_map.get(post.id, []):
            groups[("keyword", keyword)].append(post)
    rows = []
    for (kind, name), group in groups.items():
        if len(group) < 3:
            continue
        rest = [post for post in posts if post not in group]
        score = median([_score(post, basis) for post in group])
        sample = max(group, key=lambda post: post.impressions or 0)
        rows.append(
            {
                "kind": kind,
                "name": name,
                "posts": len(group),
                "median_impressions": median([post.impressions for post in group]),
                "median_imp_per_1k": median([post.imp_per_1k for post in group]),
                "median_er": median([post.er for post in group]),
                "score": score,
                "lift": lift(score, median([_score(post, basis) for post in rest])),
                "sample": _preview(sample.display_text, 120),
            }
        )
    rows.sort(
        key=lambda row: (row["score"] is None, -(row["score"] or 0), -row["posts"], row["name"])
    )
    # Keep both kinds. A few viral phrases would otherwise crowd every hashtag out of the table.
    keywords = [row for row in rows if row["kind"] == "keyword"][:12]
    hashtags = [row for row in rows if row["kind"] == "hashtag"][:8]
    chosen = keywords + hashtags
    chosen.sort(
        key=lambda row: (row["score"] is None, -(row["score"] or 0), -row["posts"], row["name"])
    )
    return chosen, keyword_map


def _languages(posts: list[Post]) -> list[dict]:
    groups: dict[str, list[Post]] = defaultdict(list)
    for post in posts:
        groups[_language_code(post)].append(post)
    rows = []
    for code, group in groups.items():
        sample = max(group, key=lambda post: post.impressions or 0)
        rows.append(
            {
                "lang": code,
                "label": _language_label(code),
                "posts": len(group),
                "share": len(group) / len(posts) if posts else None,
                "median_impressions": median([post.impressions for post in group]),
                "median_imp_per_1k": median([post.imp_per_1k for post in group]),
                "median_er": median([post.er for post in group]),
                "sample": _preview(sample.display_text, 140),
            }
        )
    rows.sort(key=lambda row: (-row["posts"], row["lang"]))
    return rows


def _language_code(post: Post) -> str:
    raw = (post.lang or "").lower().replace("_", "-")
    if raw.startswith("zh"):
        return "zh"
    if raw.startswith("en"):
        return "en"
    if raw and raw not in {"und", "qme", "qht", "zxx"}:
        return raw.split("-", 1)[0]
    return _guess_language(post.display_text)


def _guess_language(text: str) -> str:
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    latin = sum(1 for char in text if ("A" <= char <= "Z") or ("a" <= char <= "z"))
    if cjk >= 2 and cjk >= latin:
        return "zh"
    if latin >= 8 and latin > cjk:
        return "en"
    return "und"


def _language_label(code: str) -> str:
    return LANG_NAMES.get(code, code)


def _merged_tags(post: Post) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for tag in list(post.hashtags) + extract_hashtags(post.display_text):
        norm = tag.lower() if str(tag).isascii() else str(tag)
        norm = norm.lstrip("#")
        if norm and norm not in seen:
            seen.add(norm)
            found.append(norm)
    return found


def _sorted_by_impressions(posts: list[Post]) -> list[Post]:
    return sorted(
        posts,
        key=lambda post: (
            post.impressions is None,
            -(post.impressions or 0),
            -(post.engagements or 0),
        ),
    )


def display_time(post: Post, tz: ZoneInfo) -> str:
    """Date only when the source had no clock. A 00:00 label would be invented."""
    if post.time_precision == "date":
        if post.calendar_date:
            return post.calendar_date
        return ensure_aware(post.created_at).date().isoformat()
    return format_local(post.created_at, tz)


def _post_row(post: Post, tz: ZoneInfo, *, outlier: bool = False, z: float | None = None) -> dict:
    metric = post.metrics
    return {
        "id": post.id,
        "created_at": to_utc_iso(post.created_at),
        "local_time": display_time(post, tz),
        "text": _preview(post.display_text, 220),
        "labels": list(post.labels),
        "primary_format": post.primary_format,
        "lang": _language_code(post),
        "length": len(post.display_text),
        "impressions": post.impressions,
        "organic_impressions": post.organic_impressions,
        "engagements": post.engagements,
        "engagement_rate": post.er,
        "imp_per_1k": post.imp_per_1k,
        "followers": post.followers,
        "likes": metric.likes if metric else None,
        "reposts": metric.reposts if metric else None,
        "replies": metric.replies if metric else None,
        "quotes": metric.quotes if metric else None,
        "bookmarks": metric.bookmarks if metric else None,
        "permalink": post.permalink,
        "outlier": outlier,
        "robust_z": z,
    }


def _outliers_and_traits(evidence: list[Post], period: list[Post], tz: ZoneInfo):
    scored = [post for post in evidence if post.impressions is not None]
    flagged: list[tuple[Post, float]] = []
    if len(scored) >= 12:
        scores = robust_z([math.log1p(post.impressions or 0) for post in scored])
        flagged = [(post, z) for post, z in zip(scored, scores, strict=True) if z >= 3]
        flagged.sort(key=lambda item: item[1], reverse=True)
    period_ids = {post.id for post in period}
    in_period = [item for item in flagged if item[0].id in period_ids]
    chosen = in_period or flagged[:3]
    outlier_rows = [_post_row(post, tz, outlier=True, z=z) for post, z in chosen[:5]]
    note = None
    if flagged and not in_period:
        note = "No statistical outlier fell inside this reporting period. These are the strongest posts in the evidence window."
    originals = [
        post for post in evidence if "reply" not in post.labels and post.impressions is not None
    ]
    originals.sort(key=lambda post: post.impressions or 0, reverse=True)
    take = min(12, max(3, math.ceil(len(originals) * 0.1))) if originals else 0
    top = originals[:take]
    top_ids = {post.id for post in top}
    rest = [post for post in originals if post.id not in top_ids]
    return outlier_rows, {**_shared(top, rest), "outside_period": note}


def _shared(top: list[Post], rest: list[Post]) -> dict:
    if len(top) < 3:
        return {
            "text": "Not enough original posts in the evidence window to describe a shared pattern.",
            "formats": [],
            "keywords": [],
            "block": None,
            "top_posts": len(top),
        }
    formats = []
    for label in FORMAT_LABELS:
        in_top = sum(1 for post in top if label in post.labels) / len(top)
        in_rest = (sum(1 for post in rest if label in post.labels) / len(rest)) if rest else 0
        if in_top >= 0.3 and in_top >= in_rest + 0.1:
            formats.append({"format": label, "share_in_top": in_top, "share_in_rest": in_rest})
    keyword_counts: Counter[str] = Counter()
    for post in top:
        for token in set(_merged_tags(post) + list(getattr(post, "keywords", []) or [])):
            keyword_counts[token] += 1
    rest_counts: Counter[str] = Counter()
    for post in rest:
        for token in set(_merged_tags(post) + list(getattr(post, "keywords", []) or [])):
            rest_counts[token] += 1
    keywords = []
    for token, count in keyword_counts.most_common(8):
        top_share = count / len(top)
        rest_share = (rest_counts[token] / len(rest)) if rest else 0
        if top_share >= 0.25 and top_share >= rest_share * 1.4:
            keywords.append({"name": token, "share_in_top": top_share, "share_in_rest": rest_share})
    block_counts = Counter(
        _block_for_hour(post.local_hour) for post in top if post.local_hour is not None
    )
    block_name, block_count = block_counts.most_common(1)[0] if block_counts else (None, 0)
    sentences = []
    if formats:
        described = ", ".join(
            f"{int(round(item['share_in_top'] * 100))}% {item['format']}" for item in formats[:4]
        )
        sentences.append(
            f"Among the top {len(top)} original posts by impressions, the mix is {described}."
        )
    if keywords:
        names = ", ".join(item["name"] for item in keywords[:4])
        sentences.append(f"Language that shows up more often in those posts: {names}.")
    if block_name and block_count >= math.ceil(len(top) / 2):
        sentences.append(f"{block_count} of {len(top)} were published in the {block_name} block.")
    if not sentences:
        sentences.append(
            "The top posts do not share one format or phrase. Read them one by one before copying a pattern."
        )
    return {
        "text": " ".join(sentences),
        "formats": formats,
        "keywords": keywords[:6],
        "block": block_name,
        "top_posts": len(top),
    }


def _block_for_hour(hour: int | None) -> str | None:
    if hour is None:
        return None
    for name, start, end in BLOCKS:
        if start <= hour <= end:
            return name
    return None


def _attribution(posts, snapshots, start, end, tz: ZoneInfo) -> dict:
    ordered = sorted(snapshots, key=lambda item: item.captured_at)
    if len(ordered) < 2:
        return {
            "available": False,
            "note": "Follower attribution needs at least two follower snapshots. Sync again later, or keep importing daily totals over time.",
            "windows": [],
            "top_posts": [],
        }
    credits: dict[str, float] = defaultdict(float)
    windows = []
    by_id = {post.id: post for post in posts}
    for left, right in zip(ordered, ordered[1:], strict=False):
        if ensure_aware(right.captured_at) < start or ensure_aware(left.captured_at) > end:
            continue
        delta = right.followers_count - left.followers_count
        group = [
            post
            for post in posts
            if ensure_aware(left.captured_at)
            < ensure_aware(post.created_at)
            <= ensure_aware(right.captured_at)
        ]
        weights = [max(post.impressions or 0, 0) for post in group]
        weight_sum = sum(weights)
        if group and weight_sum == 0:
            weights = [1 for _ in group]
            weight_sum = len(group)
        for post, weight in zip(group, weights, strict=True):
            credits[post.id] += delta * (weight / weight_sum)
        preview = []
        if group and weight_sum:
            ranked = sorted(
                zip(group, weights, strict=True), key=lambda item: item[1], reverse=True
            )[:3]
            preview = [_preview(post.display_text, 80) for post, _weight in ranked]
        windows.append(
            {
                "start": to_utc_iso(left.captured_at),
                "end": to_utc_iso(right.captured_at),
                "start_local": format_local(left.captured_at, tz),
                "end_local": format_local(right.captured_at, tz),
                "delta": delta,
                "posts": len(group),
                "preview": preview,
            }
        )
    positive = sorted(
        ((post_id, value) for post_id, value in credits.items() if value > 0),
        key=lambda item: item[1],
        reverse=True,
    )
    top_posts = []
    for post_id, value in positive[:5]:
        post = by_id.get(post_id)
        if post is None:
            continue
        top_posts.append(
            {
                "id": post.id,
                "text": _preview(post.display_text, 140),
                "attributed_followers": value,
                "impressions": post.impressions,
                "local_time": display_time(post, tz),
            }
        )
    windows.sort(key=lambda item: item["delta"], reverse=True)
    return {
        "available": True,
        "note": (
            "Each follower change between two snapshots is split across the posts published in that "
            "interval, in proportion to impressions. It is a clue about timing, not proof that a post caused the follow."
        ),
        "windows": windows[:8],
        "top_posts": top_posts,
    }


def _decay(posts: list[Post]) -> list[dict]:
    rows = []
    for hours in DECAY_HOURS:
        fractions = []
        for post in posts:
            points = []
            series = list(post.history)
            if post.metrics is not None:
                series.append(post.metrics)
            for metric in series:
                value = impression_count(metric)
                if value is not None:
                    points.append((ensure_aware(metric.captured_at), value))
            if len(points) < 2:
                continue
            final = max(value for _, value in points)
            if final <= 0:
                continue
            limit = ensure_aware(post.created_at) + timedelta(hours=hours)
            eligible = [(moment, value) for moment, value in points if moment <= limit]
            if not eligible:
                continue
            latest = max(eligible, key=lambda item: item[0])
            fractions.append(latest[1] / final)
        if len(fractions) >= 3:
            rows.append(
                {"hours": hours, "posts": len(fractions), "median_fraction": median(fractions)}
            )
    return rows


def _daily(posts: list[Post], tz: ZoneInfo, start: datetime, end: datetime) -> list[dict]:
    buckets: dict[str, list[Post]] = defaultdict(list)
    for post in posts:
        buckets[ensure_aware(post.created_at).astimezone(tz).date().isoformat()].append(post)
    first = start.astimezone(tz).date()
    last = (end - timedelta(seconds=1)).astimezone(tz).date()
    rows = []
    day = first
    while day <= last:
        key = day.isoformat()
        group = buckets.get(key, [])
        rows.append(
            {
                "date": key,
                "posts": len(group),
                "impressions": total([post.impressions for post in group]) or 0,
                "engagements": total([post.engagements for post in group]) or 0,
            }
        )
        day += timedelta(days=1)
        if len(rows) > 400:
            break
    return rows


def _daily_rows(rows: list[dict], tz: ZoneInfo, start: datetime, end: datetime) -> list[dict]:
    first = start.astimezone(tz).date().isoformat()
    last = (end - timedelta(seconds=1)).astimezone(tz).date().isoformat()
    picked = []
    for row in rows:
        day = str(row.get("day") or "")
        if first <= day <= last:
            picked.append(
                {
                    "day": day,
                    "impressions": row.get("impressions"),
                    "engagements": row.get("engagements"),
                    "likes": row.get("likes"),
                    "reposts": row.get("reposts"),
                    "replies": row.get("replies"),
                    "posts_published": row.get("posts_published"),
                    "new_follows": row.get("new_follows"),
                    "unfollows": row.get("unfollows"),
                }
            )
    return picked


def _recommendations(
    *,
    tz: ZoneInfo,
    basis: str,
    evidence_posts: list[Post],
    originals: list[Post],
    best: list[dict],
    weak: list[dict],
    blocks: list[dict],
    hours: list[dict],
    weekdays: list[dict],
    formats: list[dict],
    lengths: list[dict],
    topics: list[dict],
    languages: list[dict],
    attribution: dict,
    shared: dict,
    min_posts: int,
) -> list[dict]:
    phrase = BASIS_PHRASE.get(basis, "reach")
    recs: list[dict] = []
    del best
    strong_hours = [row for row in hours if row.get("supported")][:3]
    if strong_hours:
        bits = [
            f"{row['label']} ({row['posts']} posts, {row['lift']:+.0%}, {row['confidence']} confidence)"
            for row in strong_hours
        ]
        recs.append(
            {
                "id": "best-hours",
                "kind": "do-more",
                "title": "Some hours of day tend to run ahead in this sample",
                "text": (
                    f"In {timezone_label(tz)}, grouping posts across weekdays, these hours are ahead of the other hours: "
                    + "; ".join(bits)
                    + f". The score is median {phrase}. "
                    "Day-and-hour cells in the heatmap are exploratory: picking the best of 168 small groups overstates a lucky cell. "
                    "Replies are left out because their reach depends on the post you answered."
                ),
            }
        )
    strong_days = [row for row in weekdays if row.get("supported")][:2]
    if strong_days:
        bits = [f"{row['label']} ({row['posts']} posts, {row['lift']:+.0%})" for row in strong_days]
        recs.append(
            {
                "id": "best-weekdays",
                "kind": "do-more",
                "title": "Some weekdays tend to run ahead in this sample",
                "text": "Across the whole day, these weekdays are ahead of the others: "
                + "; ".join(bits)
                + ".",
            }
        )
    weak_cells = [
        cell
        for cell in weak
        if cell.get("lift") is not None
        and cell["lift"] <= -0.25
        and cell["posts"] >= max(5, min_posts)
    ][:2]
    if weak_cells:
        bits = [
            f"{cell['day']} {cell['hour']:02d}:00 ({cell['posts']} posts, {cell['lift']:+.0%}, {cell.get('confidence', 'low')} confidence)"
            for cell in weak_cells
        ]
        recs.append(
            {
                "id": "weak-windows",
                "kind": "insight",
                "title": "A few day-and-hour cells are quiet, on a small sample",
                "text": "These cells sit below the median. Treat them as a hint, not a rule: "
                + "; ".join(bits)
                + ".",
            }
        )
    strong_blocks = [
        block
        for block in blocks
        if block["posts"] >= max(8, min_posts)
        and block.get("lift") is not None
        and block["lift"] >= 0.15
    ]
    strong_blocks.sort(key=lambda block: block["lift"], reverse=True)
    if strong_blocks:
        block = strong_blocks[0]
        recs.append(
            {
                "id": "best-block",
                "kind": "do-more",
                "title": f"The {block['name'].lower()} block is ahead in this sample",
                "text": (
                    f"{block['name']} ({block['start_hour']:02d}:00–{block['end_hour']:02d}:59, {timezone_label(tz)}) "
                    f"has {block['posts']} original posts and a median {phrase} {block['lift']:+.0%} versus the other hours. "
                    "That is a sample median, not a promise about the next post."
                ),
            }
        )
    weak_blocks = [
        block
        for block in blocks
        if block["posts"] >= max(8, min_posts)
        and block.get("lift") is not None
        and block["lift"] <= -0.2
    ]
    weak_blocks.sort(key=lambda block: block["lift"])
    if weak_blocks:
        block = weak_blocks[0]
        recs.append(
            {
                "id": "weak-block",
                "kind": "do-less",
                "title": f"{block['name']} is behind the other blocks in this sample",
                "text": (
                    f"{block['name']} is {block['lift']:+.0%} versus the other hours across {block['posts']} original posts. "
                    "If growth is the goal, try moving some of those posts into a stronger block. Replies to another timezone are a reason to keep them."
                ),
            }
        )
    more_formats = [
        row
        for row in formats
        if row["posts"] >= 8
        and row.get("lift") is not None
        and row["lift"] >= 0.15
        and row["format"] != "text"
    ]
    more_formats.sort(key=lambda row: row["lift"], reverse=True)
    if more_formats:
        described = ", ".join(
            f"{row['format']} ({row['lift']:+.0%}, {row['posts']} posts)"
            for row in more_formats[:3]
        )
        recs.append(
            {
                "id": "format-more",
                "kind": "do-more",
                "title": "Do more of the formats that beat posts without them",
                "text": f"Compared with posts that lack the label: {described}. A post can carry more than one label, so a thread with an image counts in both.",
            }
        )
    less_formats = [
        row
        for row in formats
        if row["posts"] >= 8
        and row.get("lift") is not None
        and row["lift"] <= -0.15
        and row["format"] != "text"
    ]
    less_formats.sort(key=lambda row: row["lift"])
    if less_formats:
        described = ", ".join(
            f"{row['format']} ({row['lift']:+.0%}, {row['posts']} posts)"
            for row in less_formats[:3]
        )
        recs.append(
            {
                "id": "format-less",
                "kind": "do-less",
                "title": "Do less of the formats that lag",
                "text": "These labels have a lower median than posts without them: "
                + described
                + ".",
            }
        )
    topic_hits = [
        row
        for row in topics
        if row["posts"] >= 4 and row.get("lift") is not None and row["lift"] >= 0.15
    ][:3]
    if topic_hits:
        described = ", ".join(
            f"{'#' if row['kind'] == 'hashtag' else ''}{row['name']} ({row['lift']:+.0%}, {row['posts']} posts)"
            for row in topic_hits
        )
        recs.append(
            {
                "id": "topics",
                "kind": "do-more",
                "title": "Topics that traveled farther than the rest",
                "text": described
                + ". Repeat the underlying subject on purpose; do not add the tag to unrelated posts.",
            }
        )
    for table in lengths:
        winners = [
            row
            for row in table["rows"]
            if row["posts"] >= 8 and row.get("lift") is not None and row["lift"] >= 0.15
        ]
        if not winners:
            continue
        winner = max(winners, key=lambda row: row["lift"])
        recs.append(
            {
                "id": f"length-{table['language']}",
                "kind": "insight",
                "title": f"Length: {winner['bucket']} {table['label'].lower()} posts are ahead",
                "text": (
                    f"In {table['label']}, {winner['bucket']} posts ({winner['posts']}) have median {phrase} "
                    f"{winner['lift']:+.0%} versus other lengths. Length is Unicode code points, not X's weighted character count."
                ),
            }
        )
        break
    if len(evidence_posts) >= 8:
        replies = [post for post in evidence_posts if "reply" in post.labels]
        non_replies = [post for post in evidence_posts if "reply" not in post.labels]
        if replies and non_replies and len(replies) / len(evidence_posts) >= 0.2:
            reply_score = median([_score(post, basis) for post in replies])
            other_score = median([_score(post, basis) for post in non_replies])
            if reply_score is not None and other_score and reply_score < other_score * 0.5:
                recs.append(
                    {
                        "id": "replies",
                        "kind": "do-less",
                        "title": "Replies are a large share of output and a small share of reach",
                        "text": (
                            f"Replies are {len(replies)} of {len(evidence_posts)} posts in the evidence window, "
                            f"with median {phrase} well under half of original posts. "
                            "Keep the replies that start a conversation; move some of that time into original posts if growth is the goal."
                        ),
                    }
                )
    if len(languages) >= 2:
        ranked_langs = [row for row in languages if row["posts"] >= 8 and row["lang"] != "und"]
        if len(ranked_langs) >= 2:
            best_lang = max(
                ranked_langs,
                key=lambda row: row["median_imp_per_1k"] or row["median_impressions"] or 0,
            )
            other = [row for row in ranked_langs if row["lang"] != best_lang["lang"]]
            other_value = median(
                [row["median_imp_per_1k"] or row["median_impressions"] for row in other]
            )
            best_value = best_lang["median_imp_per_1k"] or best_lang["median_impressions"]
            gap = lift(best_value, other_value)
            if gap is not None and gap >= 0.25:
                recs.append(
                    {
                        "id": "language",
                        "kind": "insight",
                        "title": f"{best_lang['label']} posts are reaching further",
                        "text": (
                            f"{best_lang['label']} ({best_lang['posts']} posts) has a median about {gap:+.0%} "
                            f"versus your other languages with enough samples. Check whether the subject, not the language, is doing the work."
                        ),
                    }
                )
    by_day: dict[object, list[Post]] = defaultdict(list)
    for post in originals:
        by_day[ensure_aware(post.created_at).astimezone(tz).date()].append(post)
    single = [post for group in by_day.values() if len(group) == 1 for post in group]
    crowded = [post for group in by_day.values() if len(group) >= 3 for post in group]
    single_days = sum(1 for group in by_day.values() if len(group) == 1)
    crowded_days = sum(1 for group in by_day.values() if len(group) >= 3)
    single_score = median([_score(post, basis) for post in single])
    crowded_score = median([_score(post, basis) for post in crowded])
    if (
        single_days >= 5
        and crowded_days >= 5
        and single_score
        and crowded_score is not None
        and crowded_score < single_score * 0.75
    ):
        recs.append(
            {
                "id": "cadence",
                "kind": "do-less",
                "title": "Days with three or more originals reach less per post",
                "text": (
                    f"On {crowded_days} days with 3+ original posts, median {phrase} was under 75% of "
                    f"one-post days ({single_days} of those). Fewer, stronger posts are beating the busy days."
                ),
            }
        )
    if attribution.get("available") and attribution.get("windows"):
        peak = max(attribution["windows"], key=lambda item: item["delta"])
        if peak["delta"] and peak["delta"] > 0:
            recs.append(
                {
                    "id": "followers",
                    "kind": "insight",
                    "title": "Largest follower gain in the evidence window",
                    "text": (
                        f"Followers rose by {peak['delta']} between {peak['start_local']} and {peak['end_local']}"
                        + (f", across {peak['posts']} posts." if peak["posts"] else ".")
                        + " "
                        + attribution["note"]
                    ),
                }
            )
    if shared.get("text") and shared.get("formats"):
        recs.append(
            {
                "id": "shared-pattern",
                "kind": "insight",
                "title": "What the top posts share",
                "text": shared["text"],
            }
        )
    if len(evidence_posts) < 10:
        recs.append(
            {
                "id": "thin-sample",
                "kind": "caution",
                "title": "The sample is still thin",
                "text": (
                    f"Only {len(evidence_posts)} posts are in the evidence window. "
                    "Treat format and timing advice as a hypothesis until each cell has more posts."
                ),
            }
        )
    # Prefer concrete do-more / do-less items, then insights, and cap the list.
    kind_order = {"do-more": 0, "do-less": 1, "insight": 2, "caution": 3}
    recs.sort(key=lambda item: kind_order.get(item["kind"], 9))
    deduped = []
    seen = set()
    for item in recs:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        deduped.append(item)
    return deduped[:8]


def _caveats(
    *,
    demo: bool,
    basis: str,
    evidence_posts: list[Post],
    originals: list[Post],
    period_posts: list[Post],
) -> list[str]:
    notes = []
    if demo:
        notes.append(
            "This report uses synthetic demo data. The posts, counts, and follower numbers were generated locally and do not belong to an X account."
        )
    if basis == "impressions_per_1k_followers":
        notes.append(
            "Impressions per 1,000 followers use the latest follower snapshot at or before each post."
        )
    elif basis == "impressions":
        notes.append(
            "Per-follower scores were not used because fewer than half of the posts had a follower snapshot. Rankings use raw impressions."
        )
    elif basis == "engagements":
        notes.append(
            "The API or CSV did not include impressions for these posts, so rankings fall back to engagement counts. Public impression counts depend on your X API access level."
        )
    else:
        notes.append(
            "These posts have no impression or engagement numbers yet, so timing and format advice is limited to counts."
        )
    missing = sum(1 for post in period_posts if post.impressions is None)
    if period_posts and missing:
        notes.append(f"{missing} posts in this period have no impression count.")
    notes.append(
        "Engagement rate is (likes + reposts + replies + quotes + bookmarks) / impressions. Link clicks and profile clicks are stored separately and are not inside that rate."
    )
    notes.append(
        "Hour and time-of-day stats use original posts with a real clock time, at least 48 hours old. "
        "Replies are excluded. Date-only CSV rows stay in day-of-week stats and out of the hour heatmap. "
        "Posts younger than 48 hours stay in the period totals and out of timing, format, topic, and outlier patterns. "
        "The impressions and engagement-rate change compares posts that were at least 48 hours old in each window."
    )
    notes.append(
        "Day-and-hour cells are exploratory. Recommendations use hour-of-day and day-of-week, which have more posts behind each number."
    )
    notes.append(
        "The timeline sync requests public metrics only. Non-public and organic metrics are requested by post id, and only for your own posts from the last 30 days."
    )
    notes.append("GET /2/users/:id/tweets returns at most the most recent 3,200 posts.")
    notes.append(
        "Follower changes are split across posts in the same snapshot interval by impression share. Other things you did that day are invisible to this dataset."
    )
    if evidence_posts and not originals:
        notes.append(
            "Every post in the evidence window is a reply, so there is no original-post timing pattern to learn yet."
        )
    return notes


def _definitions() -> dict:
    return {
        "engagements": "likes + reposts + replies + quotes + bookmarks, when those counts exist",
        "engagement_rate": "engagements divided by impressions",
        "impressions_per_1k_followers": "impressions / follower snapshot at or before the post * 1000. Approximate counts from before the first exact snapshot are excluded",
        "impressions_per_follower": "total impressions in the period divided by followers at the end of the period",
        "original_post": "a non-repost that is not a reply to someone else; threads count as original",
        "length": "Unicode code points in the full text, using note text when the post is longer than the truncated text field",
        "evidence_window": "the longer history used for timing, format, topic, and outlier patterns",
    }


def _period_dict(start: datetime, end: datetime, days: int, tz: ZoneInfo, label: str) -> dict:
    return {
        "label": label,
        "days": days,
        "start": to_utc_iso(start),
        "end": to_utc_iso(end),
        "start_local": format_local(start, tz),
        "end_local": format_local(end, tz),
    }


def _preview(text: str, limit: int) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _round_tree(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value, 4)
    if isinstance(value, dict):
        return {key: _round_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_tree(item) for item in value]
    return value


# Imported for callers that want a stable rounding helper without reaching into stats.
__all__ = [
    "build_comparison",
    "build_report",
    "engagement_count",
    "impression_count",
    "prepare_posts",
    "rank_posts",
]
