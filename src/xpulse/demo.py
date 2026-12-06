"""Deterministic synthetic history so the report can be read without credentials.

No real handles, user ids, or post ids from X are used. Permalinks point at
example.com, which is a reserved documentation domain.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from xpulse.models import Account, FollowerSnapshot, Metric, Post
from xpulse.store import Store
from xpulse.timeutil import load_timezone

DEMO_USER_ID = "demo-user"
DEMO_USERNAME = "demo_creator"
DEMO_DISPLAY = "Demo Creator"
DEMO_TIMEZONE = "America/Los_Angeles"
_EPOCH_MS = 1288834974657

ENGLISH = [
    "Weekly notes: the smaller export is the one people actually finish.",
    "Weekly notes: I cut the draft in half and the point got clearer.",
    "Weekly notes: one chart, one sentence, then stop.",
    "A quiet writing desk beats another unfinished outline.",
    "I measured the week per follower instead of cheering the raw like count.",
    "The useful post was the one that showed the before and after.",
    "Shipping the boring fix taught me more than the clever idea.",
    "I wrote the conclusion first so the rest of the note had a job.",
    "Short screen recordings are carrying the explanation better than paragraphs.",
    "The link was an appendix. The post itself had to stand alone.",
    "I kept one experiment and deleted three that only felt busy.",
    "Readers stayed when the first line named the result.",
]

CHINESE = [
    "写作节奏：这周先写结论，再补过程，句子短了很多。",
    "写作节奏：把周记收成三句话，比堆一篇长文更容易发出去。",
    "城市散步时不听播客，只记三个看到的细节。",
    "周记不追求完整，先留下明天还能用的一句。",
    "独立开发最难的是把范围删到一个周末能做完。",
    "阅读笔记只写改变了自己做法的那一点。",
    "晚上复盘只问：哪个动作明天还值得重复。",
    "中文长文如果超过一屏，开头先给读者结论。",
]

LONG_EN = (
    "Weekly notes, long version. I kept a single question on the desk all week: which post "
    "earned attention per follower, not which post collected the most replies from people who "
    "already knew the project. The pattern was dull and repeatable. Threads that opened with "
    "the result, then showed one image, outperformed posts that sent people elsewhere. "
    "Late-night links did the opposite. I am not treating that as a law. It is the shape of "
    "this sample, and the next month is for checking whether Tuesday morning still holds."
)
LONG_ZH = (
    "写作节奏的长版本。这周我只盯一个问题：哪条帖子是按关注者归一之后仍然站得住的，而不是哪条帖子收获了更多来自熟人的回复。"
    "看起来很平淡的规律反复出现。先写出结果、再配一张图的串帖，比把读者赶去外链的帖子走得更远。"
    "深夜发出的链接则相反。我不会把这当成定律，它只是这一小段样本的形状。下个月要核对的是，周二早上是不是仍然更稳。"
)


def seed_demo(
    store: Store,
    *,
    now: datetime | None = None,
    seed: int = 20261206,
    days: int = 100,
) -> Account:
    """Fill `store` with about three months of a fictional creator."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc).replace(microsecond=0)
    tz = load_timezone(DEMO_TIMEZONE)
    rng = random.Random(seed)
    account = Account(
        user_id=DEMO_USER_ID,
        username=DEMO_USERNAME,
        display_name=DEMO_DISPLAY,
        created_at=moment - timedelta(days=400),
    )
    store.upsert_account(account, updated_at=moment)
    store.set_meta("active_user_id", DEMO_USER_ID)
    store.set_meta("active_username", DEMO_USERNAME)
    local_today = moment.astimezone(tz).date()
    start_day = local_today - timedelta(days=days)
    followers = 1480
    sequence = 1
    for offset in range(days + 1):
        day = start_day + timedelta(days=offset)
        if day > local_today:
            break
        morning = datetime(day.year, day.month, day.day, 0, 5, tzinfo=tz).astimezone(timezone.utc)
        if morning <= moment:
            store.add_follower_snapshot(
                FollowerSnapshot(
                    user_id=DEMO_USER_ID,
                    captured_at=morning,
                    followers_count=followers,
                    following_count=180,
                    tweet_count=offset * 2,
                    listed_count=4,
                    source="demo",
                )
            )
        latest_hour = moment.astimezone(tz).hour if day == local_today else 24
        viral = offset in {18, 41, 67, 88}
        made_viral = False
        for hour, kind, lang in _plan(offset, day.weekday(), rng):
            if hour >= latest_hour:
                continue
            created = datetime(day.year, day.month, day.day, hour, rng.randint(0, 50), tzinfo=tz)
            created_utc = created.astimezone(timezone.utc)
            if created_utc > moment:
                continue
            is_viral = viral and not made_viral and kind in {"thread", "video", "image"}
            posts, sequence = _make_posts(
                rng,
                created_utc,
                hour=hour,
                dow=day.weekday(),
                kind=kind,
                lang=lang,
                followers=followers,
                sequence=sequence,
                viral=is_viral,
                now=moment,
            )
            if is_viral:
                made_viral = True
                followers += rng.randint(28, 55)
            for post in posts:
                store.upsert_post(post)
        followers += rng.randint(1, 3)
    store.add_follower_snapshot(
        FollowerSnapshot(
            user_id=DEMO_USER_ID,
            captured_at=moment,
            followers_count=followers,
            following_count=180,
            tweet_count=days * 2,
            listed_count=4,
            source="demo",
        )
    )
    return account


def _plan(offset: int, dow: int, rng: random.Random) -> list[tuple[int, str, str]]:
    peak = (8, 12, 20, 21)
    if dow in {1, 2, 3}:
        hours = [peak[offset % 4]]
        if offset % 2 == 0:
            hours.append(peak[(offset + 1) % 4])
    elif dow in {5, 6}:
        hours = [(11, 15, 18)[offset % 3]]
    else:
        hours = [(9, 13, 17, 22)[offset % 4]]
    kinds = ("thread", "video", "image", "link", "text", "image", "text", "video", "thread", "text")
    kind = kinds[offset % len(kinds)]
    lang = "zh" if offset % 5 == 0 else "en"
    planned = [(hour, kind, lang) for hour in hours]
    if offset % 7 == 0:
        planned.append((rng.choice((10, 16, 19)), "reply", "en" if offset % 2 == 0 else "zh"))
    if offset % 11 == 0:
        planned.append((rng.choice(peak), "quote", lang))
    return planned


def _make_posts(
    rng: random.Random,
    created: datetime,
    *,
    hour: int,
    dow: int,
    kind: str,
    lang: str,
    followers: int,
    sequence: int,
    viral: bool,
    now: datetime,
) -> tuple[list[Post], int]:
    if kind == "thread":
        root_id, sequence = _next_id(created, sequence)
        posts = []
        root = _one(
            rng,
            post_id=root_id,
            created=created,
            hour=hour,
            dow=dow,
            kind="thread",
            lang=lang,
            followers=followers,
            viral=viral,
            now=now,
            conversation_id=root_id,
            extra_mult=1.8,
        )
        posts.append(root)
        previous = root_id
        parts = 2 if not viral else 3
        for part in range(parts):
            child_id, sequence = _next_id(created + timedelta(minutes=2 + part), sequence)
            child = _one(
                rng,
                post_id=child_id,
                created=created + timedelta(minutes=2 + part),
                hour=hour,
                dow=dow,
                kind="thread-part",
                lang=lang,
                followers=followers,
                viral=False,
                now=now,
                conversation_id=root_id,
                in_reply_to=DEMO_USER_ID,
                replied_to=previous,
                extra_mult=0.5,
            )
            posts.append(child)
            previous = child_id
        return posts, sequence
    post_id, sequence = _next_id(created, sequence)
    extra = {"video": 2.0, "image": 1.45, "link": 0.62, "reply": 0.18, "quote": 0.9, "text": 1.0}[
        kind
    ]
    in_reply = "demo-other" if kind == "reply" else None
    replied = "demo-parent-post" if kind == "reply" else None
    quoted = "demo-quoted-post" if kind == "quote" else None
    conversation = post_id if kind != "reply" else "demo-conversation"
    post = _one(
        rng,
        post_id=post_id,
        created=created,
        hour=hour,
        dow=dow,
        kind=kind,
        lang=lang,
        followers=followers,
        viral=viral,
        now=now,
        conversation_id=conversation,
        in_reply_to=in_reply,
        replied_to=replied,
        quoted=quoted,
        extra_mult=extra,
    )
    return [post], sequence


def _one(
    rng: random.Random,
    *,
    post_id: str,
    created: datetime,
    hour: int,
    dow: int,
    kind: str,
    lang: str,
    followers: int,
    viral: bool,
    now: datetime,
    conversation_id: str,
    extra_mult: float,
    in_reply_to: str | None = None,
    replied_to: str | None = None,
    quoted: str | None = None,
) -> Post:
    text, note, hashtags, media, urls = _copy(rng, kind, lang, viral)
    multiplier = extra_mult * rng.uniform(0.88, 1.12)
    if hour in {8, 12, 20, 21}:
        multiplier *= 2.05
    elif hour <= 5:
        multiplier *= 0.42
    if dow in {1, 2, 3}:
        multiplier *= 1.28
    if dow in {5, 6}:
        multiplier *= 0.84
    if viral:
        multiplier *= 11
    impressions = max(30, int(followers * 0.055 * multiplier))
    if kind == "reply":
        rate = rng.uniform(0.07, 0.12)
    else:
        rate = rng.uniform(0.028, 0.046)
    if note:
        rate += 0.008
    likes = int(impressions * rate * 0.62)
    reposts = int(impressions * rate * 0.12)
    replies = int(impressions * rate * 0.16)
    quotes = int(impressions * rate * 0.05)
    bookmarks = int(impressions * rate * (0.14 if note else 0.07))
    refs = []
    if replied_to:
        refs.append({"type": "replied_to", "id": replied_to})
    if quoted:
        refs.append({"type": "quoted", "id": quoted})
    final = Metric(
        captured_at=now
        if now - created <= timedelta(days=14)
        else min(created + timedelta(hours=36), now),
        impressions=impressions,
        likes=likes,
        reposts=reposts,
        replies=replies,
        quotes=quotes,
        bookmarks=bookmarks,
        url_link_clicks=int(impressions * 0.01) if urls else None,
        user_profile_clicks=int(impressions * 0.008),
        source="demo",
    )
    history = []
    if now - created <= timedelta(days=14):
        for hours, fraction in ((1, 0.28), (6, 0.52), (24, 0.78)):
            captured = created + timedelta(hours=hours)
            if captured < now and captured < final.captured_at:
                history.append(
                    Metric(
                        captured_at=captured,
                        impressions=max(1, int(impressions * fraction)),
                        likes=max(0, int(likes * fraction)),
                        reposts=max(0, int(reposts * fraction)),
                        replies=max(0, int(replies * fraction)),
                        quotes=max(0, int(quotes * fraction)),
                        bookmarks=max(0, int(bookmarks * fraction)),
                        source="demo",
                    )
                )
    return Post(
        id=post_id,
        user_id=DEMO_USER_ID,
        text=text,
        note_text=note,
        created_at=created,
        conversation_id=conversation_id,
        in_reply_to_user_id=in_reply_to,
        lang=lang,
        refs=refs,
        hashtags=hashtags,
        urls=urls,
        media=media,
        permalink=f"https://example.com/status/{post_id}",
        source="demo",
        is_retweet=False,
        metrics=final,
        history=history,
    )


def _copy(
    rng: random.Random, kind: str, lang: str, viral: bool
) -> tuple[str, str | None, list[str], list[dict], list[str]]:
    if lang == "zh":
        body = rng.choice(CHINESE)
        hashtags = ["周记"]
        if kind in {"thread", "thread-part", "image", "video"} or viral:
            hashtags.append("写作节奏")
    else:
        body = rng.choice(ENGLISH)
        hashtags = ["writing"]
        if kind in {"thread", "thread-part", "video", "image"} or viral:
            hashtags = ["buildinpublic", "writing"]
    note = None
    media: list[dict] = []
    urls: list[str] = []
    if kind == "link":
        hashtags = ["linkdump"]
        urls = ["https://example.com/notes/week"]
        body = body + " Longer version: https://example.com/notes/week"
    elif kind == "video":
        media = [{"media_key": "demo-video", "type": "video"}]
    elif kind == "image" or (kind == "thread" and viral):
        media = [{"media_key": "demo-image", "type": "photo"}]
    elif kind == "reply":
        body = (
            "回复里补充一个边界：" if lang == "zh" else "Replying with the boundary case: "
        ) + body
        hashtags = []
    elif kind == "quote":
        body = ("引用后再补一句：" if lang == "zh" else "Adding one measurement note: ") + body
    if kind in {"text", "image", "thread"} and rng.random() < 0.18:
        note = LONG_ZH if lang == "zh" else LONG_EN
        body = note[:180] + "…"
    return body, note, hashtags, media, urls


def _next_id(created: datetime, sequence: int) -> tuple[str, int]:
    millis = int(created.timestamp() * 1000)
    value = ((millis - _EPOCH_MS) << 22) | (sequence & 4095)
    return str(value), sequence + 1
