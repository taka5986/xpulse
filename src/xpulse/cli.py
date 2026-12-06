"""Command line interface for xpulse."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from xpulse import __version__
from xpulse.analyze import build_comparison, build_report, prepare_posts, rank_posts
from xpulse.auth import (
    SCOPES,
    assert_loopback,
    run_login,
    store_token_response,
)
from xpulse.client import XClient
from xpulse.config import (
    CONFIG_KEYS,
    DEFAULT_REDIRECT,
    config_path,
    load_config,
    resolve_db_path,
    resolve_timezone_name,
    timezone_choice,
    update_config,
)
from xpulse.csv_import import import_csv
from xpulse.demo import DEMO_TIMEZONE, DEMO_USER_ID, seed_demo
from xpulse.errors import AuthError, XPulseError
from xpulse.llm import enrich_report
from xpulse.render import (
    render_best_times,
    render_comparison,
    render_json,
    render_markdown,
    render_top,
    terminal_summary,
    write_report,
)
from xpulse.scheduling import cron_text
from xpulse.secrets import SecretStore
from xpulse.store import Store
from xpulse.sync import sync_account
from xpulse.timeutil import ensure_aware, load_timezone, parse_period


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except XPulseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xpulse",
        description=(
            "Open-source analytics for X creators: find which topics, times, "
            "and formats actually grow your reach. Read-only. Uses the official "
            "X API or an official analytics CSV."
        ),
    )
    parser.add_argument("--version", action="version", version=f"xpulse {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    auth = sub.add_parser("auth", help="Sign in with OAuth 2.0 PKCE or store a bearer token.")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    login = auth_sub.add_parser("login", help="OAuth 2.0 PKCE sign-in for your own account.")
    login.add_argument(
        "--client-id", help="OAuth client id. Defaults to XPULSE_CLIENT_ID or config."
    )
    login.add_argument("--redirect-uri", help=f"Loopback callback. Default: {DEFAULT_REDIRECT}")
    login.add_argument(
        "--confidential",
        action="store_true",
        help="Prompt for a client secret. Prefer XPULSE_CLIENT_SECRET.",
    )
    login.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the authorize URL instead of opening a browser.",
    )
    login.add_argument("--timeout", type=int, default=180)
    login.set_defaults(func=cmd_login)
    status = auth_sub.add_parser(
        "status", help="Show whether credentials are present, not their values."
    )
    status.set_defaults(func=cmd_status)
    logout = auth_sub.add_parser("logout", help="Delete stored OAuth tokens.")
    logout.add_argument(
        "--all", action="store_true", help="Also delete the bearer token and client secret."
    )
    logout.set_defaults(func=cmd_logout)
    bearer = auth_sub.add_parser(
        "bearer", help="Store an app-only bearer token from a prompt or the environment."
    )
    bearer.set_defaults(func=cmd_bearer)

    sync = sub.add_parser("sync", help="Fetch your posts and a follower snapshot.")
    _add_db(sync)
    sync.add_argument(
        "--username",
        help="Required for app-only bearer auth. Ignored when you are signed in, unless set.",
    )
    sync.add_argument(
        "--full", action="store_true", help="Ignore the saved since_id and walk the timeline again."
    )
    sync.add_argument(
        "--max-posts",
        type=int,
        default=3200,
        help="Stop after this many posts. The API itself caps a timeline at 3200.",
    )
    sync.add_argument(
        "--refresh-days", type=int, default=30, help="Re-read metrics for posts newer than this."
    )
    sync.add_argument(
        "--no-private", action="store_true", help="Do not request non-public or organic metrics."
    )
    sync.set_defaults(func=cmd_sync)

    imported = sub.add_parser("import-csv", help="Import X's official analytics CSV export.")
    _add_db(imported)
    imported.add_argument("csv_path")
    imported.add_argument(
        "--user-id", help="Account id to attach the rows to. Defaults to the active account."
    )
    imported.add_argument("--username")
    imported.add_argument(
        "--timezone", help="How to read date-only cells. Defaults to the configured timezone."
    )
    imported.set_defaults(func=cmd_import)

    report = sub.add_parser("report", help="Write a Markdown, HTML, and JSON report.")
    _add_common(report)
    report.add_argument(
        "--weekly",
        action="store_true",
        help="Report the last 7 days. Patterns still use the evidence window.",
    )
    report.add_argument(
        "--days", type=int, help="Length of the reporting period. Default 28, or 7 with --weekly."
    )
    report.add_argument(
        "--evidence-days",
        type=int,
        default=90,
        help="History used for timing, formats, and topics.",
    )
    report.add_argument(
        "--min-posts",
        type=int,
        default=5,
        help="Minimum posts before a day-and-hour cell is listed. Recommendations use hour and weekday.",
    )
    report.add_argument("--output", help="Directory for report.md, report.html, and report.json.")
    report.add_argument("--format", choices=("all", "md", "html", "json"), default="all")
    report.add_argument("--stdout", action="store_true", help="Also print the Markdown report.")
    report.add_argument(
        "--llm",
        action="store_true",
        help=(
            "Opt in to a language-model summary and per-post labels. "
            "Prints the host, model, and request count, then sends post text to your API."
        ),
    )
    report.set_defaults(func=cmd_report)

    top = sub.add_parser("top", help="List the strongest posts.")
    _add_common(top)
    top.add_argument(
        "--metric",
        default="impressions",
        choices=(
            "impressions",
            "engagement-rate",
            "likes",
            "reposts",
            "bookmarks",
            "imp-per-follower",
        ),
    )
    top.add_argument("--limit", type=int, default=10)
    top.add_argument("--days", type=int, default=90)
    top.add_argument("--json", action="store_true")
    top.set_defaults(func=cmd_top)

    times = sub.add_parser("best-times", help="Show the hours and blocks that beat your median.")
    _add_common(times)
    times.add_argument("--days", type=int, default=90)
    times.add_argument("--min-posts", type=int, default=5)
    times.add_argument("--json", action="store_true")
    times.set_defaults(func=cmd_best_times)

    compare = sub.add_parser(
        "compare",
        help="Compare two periods. Default baseline is the previous window of the same length.",
    )
    _add_common(compare)
    compare.add_argument("--period", required=True, help="7d, 30d, or 2026-01-01:2026-01-07")
    compare.add_argument(
        "--baseline", help="Same format as --period. Defaults to the previous window."
    )
    compare.add_argument("--json", action="store_true")
    compare.set_defaults(func=cmd_compare)

    demo = sub.add_parser(
        "demo", help="Write a weekly report from synthetic data. No credentials and no network."
    )
    demo.add_argument("--output", default="./xpulse-demo")
    demo.add_argument("--llm", action="store_true")
    demo.add_argument("--format", choices=("all", "md", "html", "json"), default="all")
    demo.add_argument(
        "--tz", help="Demo posts are generated in America/Los_Angeles unless you override this."
    )
    demo.set_defaults(func=cmd_demo)

    cron = sub.add_parser("cron", help="Print cron, launchd, and GitHub Actions examples.")
    cron.set_defaults(func=cmd_cron)

    config = sub.add_parser(
        "config", help="Show or change local settings. Secrets are not stored here."
    )
    config_sub = config.add_subparsers(dest="config_command", required=True)
    show = config_sub.add_parser("show")
    show.set_defaults(func=cmd_config_show)
    path = config_sub.add_parser("path")
    path.set_defaults(func=cmd_config_path)
    setter = config_sub.add_parser("set")
    setter.add_argument("key")
    setter.add_argument("value")
    setter.set_defaults(func=cmd_config_set)
    return parser


def _add_db(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", help="SQLite path. Overrides XPULSE_DB and the config file.")


def _add_common(parser: argparse.ArgumentParser) -> None:
    _add_db(parser)
    parser.add_argument("--tz", help="IANA timezone, for example America/Los_Angeles.")
    parser.add_argument(
        "--user-id", help="Account to read. Defaults to the account you last synced."
    )
    parser.add_argument(
        "--demo", action="store_true", help="Use synthetic data instead of the local database."
    )


def cmd_login(args: argparse.Namespace) -> int:
    config = load_config()
    client_id = args.client_id or os.environ.get("XPULSE_CLIENT_ID") or config.get("client_id")
    if not client_id:
        try:
            client_id = input("OAuth client id: ").strip()
        except EOFError as exc:
            raise AuthError(
                "A client id is required. Set XPULSE_CLIENT_ID or pass --client-id."
            ) from exc
    if not client_id:
        raise AuthError(
            "A client id is required. Create an app at https://developer.x.com and enable OAuth 2.0."
        )
    redirect_uri = args.redirect_uri or config.get("redirect_uri") or DEFAULT_REDIRECT
    assert_loopback(redirect_uri)
    client_secret = os.environ.get("XPULSE_CLIENT_SECRET")
    if args.confidential and not client_secret:
        client_secret = getpass.getpass("OAuth client secret: ").strip() or None
    body = run_login(
        client_id=client_id,
        redirect_uri=redirect_uri,
        client_secret=client_secret,
        no_browser=args.no_browser,
        timeout=args.timeout,
    )
    store_token_response(SecretStore(), body, client_secret=client_secret)
    update_config(client_id=client_id, redirect_uri=redirect_uri)
    print(f"Signed in. Requested scopes: {SCOPES}.")
    print("Tokens are in the local secret store, not in this repository.")
    try:
        with _build_client(load_config()) as client:
            account, metrics = client.get_me()
    except XPulseError as exc:
        print(f"Saved the token, but could not read the profile yet: {exc}")
        return 0
    _remember_account(account, metrics)
    print(f"Active account: {account.username or account.user_id}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    print(f"config file: {config_path()}")
    for key, source in SecretStore().describe():
        print(f"{key}: {source}")
    db = resolve_db_path(load_config())
    if db.exists():
        with Store(db) as store:
            active = store.get_meta("active_user_id")
            print(f"active user id: {active or 'unset'}")
            print(f"database: {db}")
    else:
        print(f"database: {db} (not created yet)")
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    secrets = SecretStore()
    for key in ("access_token", "refresh_token", "expires_at"):
        secrets.delete(key)
    if args.all:
        secrets.delete("bearer_token")
        secrets.delete("client_secret")
        print("Removed stored OAuth tokens, bearer token, and client secret.")
    else:
        print("Removed stored OAuth tokens. The bearer token, if any, was left in place.")
    return 0


def cmd_bearer(_args: argparse.Namespace) -> int:
    if os.environ.get("XPULSE_BEARER_TOKEN"):
        print("XPULSE_BEARER_TOKEN is set and will be used. Not writing it to disk.")
        return 0
    token = getpass.getpass("Bearer token: ").strip()
    if not token:
        raise AuthError("Empty bearer token.")
    SecretStore().set("bearer_token", token)
    print("Saved the bearer token in the local secret store.")
    print("App-only tokens can read public metrics. Pass --username when you sync.")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    config = load_config()
    secrets = SecretStore()
    user_mode = bool(secrets.get("access_token") or secrets.get("refresh_token"))
    username = args.username or (None if user_mode else config.get("username"))
    if not user_mode and not username:
        raise AuthError(
            "No user login found. Run `xpulse auth login`, or set XPULSE_BEARER_TOKEN and pass --username."
        )
    include_private = user_mode and not args.no_private

    def on_wait(seconds: float, reason: str) -> None:
        print(f"Waiting {seconds:.0f}s because of {reason}.", file=sys.stderr)

    with (
        _build_client(config, on_wait=on_wait) as client,
        Store(resolve_db_path(config, args.db)) as store,
    ):
        result = sync_account(
            store,
            client,
            username=None if user_mode and not args.username else username,
            full=args.full,
            max_posts=args.max_posts,
            refresh_days=args.refresh_days,
            include_private=include_private,
        )
    print(f"Account: {result.username or result.user_id}")
    print(f"Fetched {result.fetched} posts. Refreshed metrics for {result.refreshed}.")
    if result.followers is not None:
        print(f"Followers: {result.followers}")
    if result.cursor_advanced:
        print(f"Incremental cursor advanced to {result.since_id}.")
    elif result.since_id:
        print(f"Incremental cursor remains {result.since_id}.")
    if result.private_metrics:
        print("Requested non-public and organic metrics.")
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    config = load_config()
    tz = load_timezone(args.timezone or resolve_timezone_name(config))
    with Store(resolve_db_path(config, args.db)) as store:
        user_id = args.user_id or store.get_meta("active_user_id") or "csv-import"
        username = args.username or (
            store.get_meta("active_username")
            if user_id == store.get_meta("active_user_id")
            else None
        )
        result = import_csv(
            store,
            args.csv_path,
            user_id=user_id,
            username=username,
            tz=tz,
        )
    if result["kind"] == "posts":
        print(
            f"Imported {result['imported']} posts for {result['user_id']} "
            f"({result['unchanged']} unchanged, {result['skipped']} skipped)."
        )
    else:
        print(
            f"Imported {result['imported']} daily rows for {result['user_id']} ({result['skipped']} skipped)."
        )
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    args.demo = True
    args.weekly = True
    args.days = 7
    args.evidence_days = 90
    args.min_posts = 5
    args.user_id = None
    args.stdout = False
    args.db = None
    return cmd_report(args)


def cmd_report(args: argparse.Namespace) -> int:
    if args.weekly and args.days not in (None, 7):
        raise XPulseError("--weekly is a 7-day report. Remove --days, or set it to 7.")
    if args.weekly:
        days = 7
    else:
        days = args.days or 28
    output = Path(args.output or ("./xpulse-demo" if args.demo else "./xpulse-report"))
    with _session(args) as (store, demo, tz, user_id):
        account = store.get_account(user_id)
        if account is None:
            raise XPulseError(
                "No account is stored yet. Run xpulse sync, xpulse import-csv, or xpulse demo."
            )
        posts = store.load_posts(user_id)
        snapshots = store.follower_snapshots(user_id)
        report = build_report(
            account=account,
            posts=posts,
            snapshots=snapshots,
            now=datetime.now(timezone.utc),
            tz=tz,
            days=days,
            evidence_days=args.evidence_days,
            min_posts=args.min_posts,
            demo=demo,
            account_daily=store.account_daily(user_id),
        )
    if args.llm:
        report["llm"] = enrich_report(report, posts=posts)
    paths = write_report(report, output, args.format)
    print(terminal_summary(report))
    print("Wrote:")
    for path in paths:
        print(f"  {path}")
    if args.stdout:
        print()
        print(render_markdown(report))
    return 0


def cmd_top(args: argparse.Namespace) -> int:
    with _session(args) as (store, _demo, tz, user_id):
        posts = store.load_posts(user_id)
        snapshots = store.follower_snapshots(user_id)
        prepare_posts(posts, snapshots, tz)
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=args.days)
        window = [
            post
            for post in posts
            if start <= ensure_aware(post.created_at) < end
            and not post.is_retweet
            and "retweet" not in post.labels
        ]
        rows = rank_posts(window, metric=args.metric, limit=args.limit, tz=tz)
    if args.json:
        print(render_json(rows))
    else:
        print(render_top(rows, metric=args.metric), end="")
    return 0


def cmd_best_times(args: argparse.Namespace) -> int:
    with _session(args) as (store, demo, tz, user_id):
        account = store.get_account(user_id)
        if account is None:
            raise XPulseError(
                "No account is stored yet. Run xpulse sync, xpulse import-csv, or xpulse demo."
            )
        report = build_report(
            account=account,
            posts=store.load_posts(user_id),
            snapshots=store.follower_snapshots(user_id),
            now=datetime.now(timezone.utc),
            tz=tz,
            days=args.days,
            evidence_days=args.days,
            min_posts=args.min_posts,
            demo=demo,
        )
    if args.json:
        print(
            render_json(
                {
                    "timezone": report["timezone"],
                    "score_basis": report["score_basis"],
                    "best_times": report["best_times"],
                    "weak_times": report["weak_times"],
                    "blocks": report["blocks"],
                }
            )
        )
    else:
        print(render_best_times(report), end="")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    with _session(args) as (store, _demo, tz, user_id):
        now = datetime.now(timezone.utc)
        current = parse_period(args.period, now=now, tz=tz)
        if args.baseline:
            baseline = parse_period(args.baseline, now=now, tz=tz)
        else:
            length = current[1] - current[0]
            baseline = (current[0] - length, current[0], "previous window")
        comparison = build_comparison(
            posts=store.load_posts(user_id),
            snapshots=store.follower_snapshots(user_id),
            tz=tz,
            current=current,
            baseline=baseline,
            account_daily=store.account_daily(user_id),
            user_id=user_id,
        )
    if args.json:
        print(render_json(comparison))
    else:
        print(render_comparison(comparison))
    return 0


def cmd_cron(_args: argparse.Namespace) -> int:
    print(cron_text())
    return 0


def cmd_config_show(_args: argparse.Namespace) -> int:
    config = load_config()
    print(f"config file: {config_path()}")
    print(f"database: {resolve_db_path(config)}")
    print(f"timezone: {resolve_timezone_name(config)}")
    for key in CONFIG_KEYS:
        value = config.get(key) or "unset"
        print(f"{key}: {value}")
    for key, source in SecretStore().describe():
        print(f"secret {key}: {source}")
    return 0


def cmd_config_path(_args: argparse.Namespace) -> int:
    config = load_config()
    print(config_path())
    print(resolve_db_path(config))
    return 0


def cmd_config_set(args: argparse.Namespace) -> int:
    if args.key in {"access_token", "refresh_token", "bearer_token", "client_secret", "api_key"}:
        raise XPulseError(
            "Refusing to put a secret in config.json. Use xpulse auth, or an environment variable."
        )
    if args.key == "redirect_uri":
        assert_loopback(args.value)
    update_config(**{args.key: args.value})
    print(f"Set {args.key}.")
    return 0


class _session:
    """Open either the demo database or the user's database."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.temp = None
        self.store = None

    def __enter__(self):
        args = self.args
        if getattr(args, "demo", False):
            if getattr(args, "db", None) or getattr(args, "user_id", None):
                raise XPulseError(
                    "--demo uses a temporary synthetic database. Drop --db and --user-id."
                )
            self.temp = tempfile.TemporaryDirectory(prefix="xpulse-demo-")
            self.store = Store(Path(self.temp.name) / "demo.sqlite3")
            seed_demo(self.store)
            tz = load_timezone(getattr(args, "tz", None) or DEMO_TIMEZONE)
            return self.store, True, tz, DEMO_USER_ID
        config = load_config()
        self.store = Store(resolve_db_path(config, getattr(args, "db", None)))
        user_id = _resolve_user(self.store, getattr(args, "user_id", None))
        name, source = timezone_choice(config, getattr(args, "tz", None))
        if source == "system":
            print(
                f"Using the system timezone {name}. Run `xpulse config set timezone <name>` to choose one.",
                file=sys.stderr,
            )
        elif source == "utc":
            print(
                "No timezone is configured and none was found on this system, so hours are in UTC. "
                "Run `xpulse config set timezone <name>`.",
                file=sys.stderr,
            )
        tz = load_timezone(name)
        return self.store, False, tz, user_id

    def __exit__(self, *exc) -> None:
        if self.store is not None:
            self.store.close()
        if self.temp is not None:
            self.temp.cleanup()


def _resolve_user(store: Store, explicit: str | None) -> str:
    if explicit:
        return explicit
    active = store.get_meta("active_user_id")
    if active:
        return active
    accounts = store.list_accounts()
    if len(accounts) == 1:
        return accounts[0].user_id
    if not accounts:
        raise XPulseError(
            "No account is stored yet. Run xpulse sync, xpulse import-csv, or xpulse --demo."
        )
    raise XPulseError("More than one account is stored. Pass --user-id.")


def _remember_account(account, metrics: dict | None) -> None:
    moment = datetime.now(timezone.utc)
    with Store(resolve_db_path(load_config())) as store:
        store.upsert_account(account, updated_at=moment)
        store.set_meta("active_user_id", account.user_id)
        if account.username:
            store.set_meta("active_username", account.username)
            update_config(username=account.username, user_id=account.user_id)
        if metrics and metrics.get("followers_count") is not None:
            from xpulse.models import FollowerSnapshot

            store.add_follower_snapshot(
                FollowerSnapshot(
                    user_id=account.user_id,
                    captured_at=moment,
                    followers_count=int(metrics["followers_count"]),
                    following_count=_maybe_int(metrics.get("following_count")),
                    tweet_count=_maybe_int(metrics.get("tweet_count", metrics.get("post_count"))),
                    listed_count=_maybe_int(metrics.get("listed_count")),
                    source="api",
                )
            )


def _maybe_int(value):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _build_client(config: dict, on_wait=None) -> XClient:
    secrets = SecretStore()

    def refresher() -> str:
        refresh = secrets.get("refresh_token")
        client_id = os.environ.get("XPULSE_CLIENT_ID") or config.get("client_id")
        if not refresh or not client_id:
            raise AuthError(
                "The access token expired and there is no refresh token. Run xpulse auth login."
            )
        from xpulse.auth import refresh_access_token

        body = refresh_access_token(
            client_id=client_id,
            refresh_token=refresh,
            client_secret=secrets.get("client_secret"),
        )
        store_token_response(secrets, body)
        return str(body["access_token"])

    def token_getter() -> str:
        access = secrets.get("access_token")
        expires = secrets.get("expires_at")
        if access and expires:
            try:
                exp = float(expires)
            except ValueError:
                exp = 0
            if exp - 60 > datetime.now(timezone.utc).timestamp():
                return access
            if secrets.get("refresh_token"):
                return refresher()
            return access
        if access:
            return access
        if secrets.get("refresh_token"):
            return refresher()
        bearer = secrets.get("bearer_token")
        if bearer:
            return bearer
        raise AuthError(
            "No X credentials found. Run `xpulse auth login` or set XPULSE_BEARER_TOKEN."
        )

    can_refresh = bool(
        secrets.get("refresh_token")
        and (os.environ.get("XPULSE_CLIENT_ID") or config.get("client_id"))
    )
    return XClient(token_getter, refresher=refresher, can_refresh=can_refresh, on_wait=on_wait)
