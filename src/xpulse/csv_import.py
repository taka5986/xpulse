"""Import X's official analytics CSV export.

Post-level exports (a tweet/post id column) become posts. Account-level daily
exports (a date and impressions, no post id) become daily totals. Column names
are matched case-insensitively, so older "Tweet" headers and newer "Post"
headers both work.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path

from xpulse.errors import XPulseError
from xpulse.models import Account, Metric, Post
from xpulse.parse import is_external_url
from xpulse.store import Store
from xpulse.timeutil import calendar_day, parse_timestamp
from xpulse.topics import extract_hashtags

_ALIASES = {
    "post_id": ["tweet id", "post id", "tweet_id", "post_id", "id"],
    "text": ["tweet text", "post text", "text", "content"],
    "time": ["time", "date", "posted at", "created at", "created_at"],
    "permalink": ["tweet permalink", "post permalink", "permalink", "post link", "tweet link"],
    "impressions": ["impressions", "impression count", "views", "impression"],
    "engagements": ["engagements", "engagement"],
    "likes": ["likes", "like count", "like"],
    "reposts": ["retweets", "reposts", "repost count", "retweet count"],
    "replies": ["replies", "reply count", "reply"],
    "quotes": ["quotes", "quote tweets", "quote posts"],
    "bookmarks": ["bookmarks", "bookmark count"],
    "url_clicks": ["url clicks", "url link clicks", "link clicks"],
    "profile_clicks": ["user profile clicks", "profile visits", "profile clicks"],
    "posts_published": ["tweets published", "posts published", "posts", "tweets"],
    "new_follows": ["new follows", "new follow"],
    "unfollows": ["unfollows", "unfollow"],
}


def import_csv(
    store: Store,
    path: str | Path,
    *,
    user_id: str,
    username: str | None = None,
    display_name: str | None = None,
    tz=None,
    now: datetime | None = None,
    activate: bool = True,
) -> dict:
    file_path = Path(path)
    if not file_path.is_file():
        raise XPulseError(f"CSV file not found: {file_path}")
    rows, headers = _read_rows(file_path)
    if not rows:
        raise XPulseError(f"{file_path} has no data rows.")
    columns = _map_columns(headers)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    with store.transaction():
        store.upsert_account(
            Account(user_id=user_id, username=username, display_name=display_name),
            updated_at=moment,
        )
        if activate:
            store.set_meta("active_user_id", user_id)
            if username:
                store.set_meta("active_username", username)
        if "post_id" not in columns and "permalink" not in columns:
            if "time" not in columns:
                raise XPulseError(
                    "This CSV has neither a post id nor a date column. "
                    "Export post activity or account daily analytics from X."
                )
            return _import_daily(store, rows, columns, user_id=user_id, tz=tz)
        return _import_posts(store, rows, columns, user_id=user_id, tz=tz, captured_at=moment)


def _import_posts(store, rows, columns, *, user_id: str, tz, captured_at: datetime) -> dict:
    imported = 0
    skipped = 0
    unchanged = 0
    first_bad = None
    for row in rows:
        post_id = _cell(row, columns, "post_id")
        permalink = _cell(row, columns, "permalink")
        if not post_id and permalink:
            post_id = _id_from_permalink(permalink)
        if not post_id:
            skipped += 1
            first_bad = first_bad or permalink or "(row without a post id)"
            continue
        raw_time = _cell(row, columns, "time")
        if not raw_time:
            skipped += 1
            first_bad = first_bad or "(missing date)"
            continue
        try:
            created, precision = parse_timestamp(raw_time, tz=tz)
        except XPulseError:
            skipped += 1
            first_bad = first_bad or raw_time
            continue
        calendar = calendar_day(raw_time) if precision == "date" else None
        if calendar:
            year, month, day = (int(part) for part in calendar.split("-"))
            # Noon UTC stays on this calendar day from UTC-12 through UTC+12.
            # Display and weekday read calendar_date, not this clock time.
            created = datetime(year, month, day, 12, 0, tzinfo=timezone.utc)
        text = _cell(row, columns, "text") or ""
        urls = [
            match
            for match in re.findall(r"https?://\S+", text)
            if is_external_url(match.rstrip(".,)"))
        ]
        post = Post(
            id=post_id,
            user_id=user_id,
            text=text,
            created_at=created,
            lang=_guess_lang(text),
            hashtags=extract_hashtags(text),
            urls=urls,
            permalink=permalink
            or (f"https://x.com/i/web/status/{post_id}" if post_id.isdigit() else None),
            source="csv",
            is_retweet=text.startswith("RT @"),
            time_precision=precision,
            new_follows=_number(_cell(row, columns, "new_follows")),
            calendar_date=calendar,
            metrics=Metric(
                captured_at=captured_at,
                impressions=_number(_cell(row, columns, "impressions")),
                likes=_number(_cell(row, columns, "likes")),
                reposts=_number(_cell(row, columns, "reposts")),
                replies=_number(_cell(row, columns, "replies")),
                quotes=_number(_cell(row, columns, "quotes")),
                bookmarks=_number(_cell(row, columns, "bookmarks")),
                url_link_clicks=_number(_cell(row, columns, "url_clicks")),
                user_profile_clicks=_number(_cell(row, columns, "profile_clicks")),
                engagements_reported=_number(_cell(row, columns, "engagements")),
                source="csv",
            ),
        )
        if len(text) > 280:
            post.note_text = text
        wrote = store.upsert_post(post, skip_unchanged_metric=True)
        if wrote:
            imported += 1
        else:
            unchanged += 1
    _require_some_rows(
        kind="posts", imported=imported, unchanged=unchanged, skipped=skipped, sample=first_bad
    )
    return {
        "kind": "posts",
        "imported": imported,
        "unchanged": unchanged,
        "skipped": skipped,
        "user_id": user_id,
    }


def _import_daily(store, rows, columns, *, user_id: str, tz) -> dict:
    imported = 0
    skipped = 0
    first_bad = None
    for row in rows:
        raw_time = _cell(row, columns, "time")
        if not raw_time:
            skipped += 1
            first_bad = first_bad or "(missing date)"
            continue
        try:
            created, _precision = parse_timestamp(raw_time, tz=tz)
        except XPulseError:
            skipped += 1
            first_bad = first_bad or raw_time
            continue
        day = calendar_day(raw_time)
        if day is None:
            day = (
                created.astimezone(tz).date().isoformat()
                if tz is not None
                else created.date().isoformat()
            )
        store.upsert_account_daily(
            user_id=user_id,
            day=day,
            impressions=_number(_cell(row, columns, "impressions")),
            engagements=_number(_cell(row, columns, "engagements")),
            likes=_number(_cell(row, columns, "likes")),
            reposts=_number(_cell(row, columns, "reposts")),
            replies=_number(_cell(row, columns, "replies")),
            posts_published=_number(_cell(row, columns, "posts_published")),
            new_follows=_number(_cell(row, columns, "new_follows")),
            unfollows=_number(_cell(row, columns, "unfollows")),
            source="csv",
        )
        imported += 1
    _require_some_rows(
        kind="daily rows", imported=imported, unchanged=0, skipped=skipped, sample=first_bad
    )
    return {
        "kind": "daily",
        "imported": imported,
        "skipped": skipped,
        "unchanged": 0,
        "user_id": user_id,
    }


def _require_some_rows(
    *, kind: str, imported: int, unchanged: int, skipped: int, sample: str | None
) -> None:
    if imported or unchanged:
        return
    if skipped == 0:
        raise XPulseError(f"Imported 0 {kind}. The file had no data rows.")
    shown = sample if sample else "(no value)"
    raise XPulseError(
        f"Imported 0 {kind}. All {skipped} rows were skipped. "
        f"First unparseable value: {shown!r}. "
        "X analytics exports use dates like Wed, Dec 03, 2025."
    )


def _read_rows(path: Path) -> tuple[list[dict], list[str]]:
    raw = path.read_text(encoding="utf-8-sig")
    sample = raw[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, dialect=dialect)
        if not reader.fieldnames:
            raise XPulseError(f"{path} is missing a header row.")
        headers = [header for header in reader.fieldnames if header]
        rows = []
        for row in reader:
            if row is None:
                continue
            if not any((value or "").strip() for value in row.values() if value is not None):
                continue
            rows.append(row)
    return rows, headers


def _normalize(header: str) -> str:
    text = header.replace("\ufeff", "").strip().lower().replace("_", " ")
    return re.sub(r"\s+", " ", text)


def _map_columns(headers: list[str]) -> dict[str, str]:
    normalized = {_normalize(header): header for header in headers}
    mapping = {}
    for key, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                mapping[key] = normalized[alias]
                break
    return mapping


def _cell(row: dict, columns: dict[str, str], key: str) -> str:
    header = columns.get(key)
    if not header:
        return ""
    value = row.get(header)
    return "" if value is None else str(value).strip()


def _number(value: str) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"n/a", "na", "-", "null"}:
        return None
    text = text.replace(",", "").replace("%", "").replace(" ", "")
    suffix = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)([km])", text.lower())
    if suffix:
        scale = 1_000 if suffix.group(2) == "k" else 1_000_000
        return int(float(suffix.group(1)) * scale)
    try:
        return int(float(text))
    except ValueError:
        return None


def _id_from_permalink(permalink: str) -> str:
    match = re.search(r"/status(?:es)?/(\d+)", permalink)
    return match.group(1) if match else ""


def _guess_lang(text: str) -> str | None:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if cjk >= 2 and cjk >= latin:
        return "zh"
    if latin >= 8 and latin > cjk:
        return "en"
    return None
