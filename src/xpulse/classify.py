"""Label posts by format. A post may carry more than one label."""

from __future__ import annotations

from xpulse.models import Post
from xpulse.parse import is_external_url

FORMAT_LABELS = ("reply", "quote", "thread", "video", "image", "link", "long", "text")
MEDIA_IMAGE = {"photo", "image", "animated_gif"}


def classify_posts(posts: list[Post]) -> None:
    """Set `labels` and `primary_format` on each post, using the whole catalog."""
    own_ids = {post.id for post in posts}
    self_replies: set[str] = set()
    thread_conversations: set[str] = set()
    for post in posts:
        if post.is_retweet:
            continue
        if _is_self_reply(post, own_ids):
            self_replies.add(post.id)
            if post.conversation_id:
                thread_conversations.add(post.conversation_id)
    for post in posts:
        post.labels = _labels(post, own_ids, self_replies, thread_conversations)
        post.primary_format = next(
            (label for label in FORMAT_LABELS if label in post.labels),
            post.labels[0] if post.labels else "text",
        )


def _is_self_reply(post: Post, own_ids: set[str]) -> bool:
    if post.in_reply_to_user_id and post.in_reply_to_user_id == post.user_id:
        return True
    return any(ref.get("type") == "replied_to" and ref.get("id") in own_ids for ref in post.refs)


def _is_reply_to_other(post: Post, own_ids: set[str], self_replies: set[str]) -> bool:
    if post.id in self_replies or post.is_retweet:
        return False
    if post.in_reply_to_user_id and post.in_reply_to_user_id != post.user_id:
        return True
    return any(
        ref.get("type") == "replied_to" and ref.get("id") not in own_ids for ref in post.refs
    )


def _in_own_thread(post: Post, self_replies: set[str], thread_conversations: set[str]) -> bool:
    if not post.conversation_id or post.conversation_id not in thread_conversations:
        return False
    if post.id == post.conversation_id or post.id in self_replies:
        return True
    # Another of the author's posts in a conversation they continued.
    return post.in_reply_to_user_id in (None, post.user_id)


def _labels(
    post: Post,
    own_ids: set[str],
    self_replies: set[str],
    thread_conversations: set[str],
) -> list[str]:
    if post.is_retweet:
        return ["retweet"]
    labels: list[str] = []
    in_thread = _in_own_thread(post, self_replies, thread_conversations)
    if _is_reply_to_other(post, own_ids, self_replies) and not in_thread:
        labels.append("reply")
    if any(ref.get("type") == "quoted" for ref in post.refs):
        labels.append("quote")
    if in_thread:
        labels.append("thread")
    types = {str(item.get("type") or "") for item in post.media}
    if "video" in types:
        labels.append("video")
    elif types & MEDIA_IMAGE:
        labels.append("image")
    if any(is_external_url(url) for url in post.urls):
        labels.append("link")
    if post.note_text or len(post.display_text) > 280:
        labels.append("long")
    if not labels:
        labels.append("text")
    return labels
