"""Demo report, CLI commands, and the scheduling examples."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from xpulse.analyze import build_report
from xpulse.cli import main
from xpulse.demo import DEMO_TIMEZONE, DEMO_USER_ID, seed_demo
from xpulse.llm import enrich_report
from xpulse.render import render_html
from xpulse.scheduling import CRON_ENV_EXAMPLE, GHA_WORKFLOW, LAUNCHD_PLIST
from xpulse.store import Store
from xpulse.timeutil import load_timezone

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)


def test_demo_report_recovers_the_planted_pattern(tmp_path):
    store = Store(tmp_path / "demo.sqlite3")
    seed_demo(store, now=NOW)
    account = store.get_account(DEMO_USER_ID)
    report = build_report(
        account=account,
        posts=store.load_posts(DEMO_USER_ID),
        snapshots=store.follower_snapshots(DEMO_USER_ID),
        now=NOW,
        tz=load_timezone(DEMO_TIMEZONE),
        days=7,
        evidence_days=90,
        min_posts=3,
        demo=True,
    )
    assert report["demo"] is True
    assert report["summary"]["posts"] > 0
    assert report["summary"]["follower_change"] > 0
    assert report["score_basis"] == "impressions_per_1k_followers"
    best_hours = {slot["hour"] for slot in report["best_times"][:5]}
    assert best_hours & {8, 12, 20, 21}
    formats = {row["format"]: row for row in report["formats"]}
    assert formats["video"]["median_impressions"] > formats["link"]["median_impressions"]
    assert formats["reply"]["median_impressions"] < formats["text"]["median_impressions"]
    languages = {row["lang"] for row in report["languages"]}
    assert {"en", "zh"} <= languages
    names = {row["name"] for row in report["topics"]}
    assert "buildinpublic" in names or "写作节奏" in names or "周记" in names
    assert report["decay"]
    assert report["decay"] == sorted(report["decay"], key=lambda row: row["hours"])
    fractions = [row["median_fraction"] for row in report["decay"]]
    assert fractions == sorted(fractions)
    assert report["recommendations"]
    page = render_html(report)
    assert "Synthetic demo" in page
    assert "<script" not in page.lower()
    assert "https://x.com" not in page
    assert "https://twitter.com" not in page
    assert any("\u4e00" <= char <= "\u9fff" for char in page)
    store.close()


def test_cli_demo_top_compare_and_cron(tmp_path, capsys):
    output = tmp_path / "out"
    assert main(["demo", "--output", str(output)]) == 0
    assert (output / "report.md").stat().st_size > 0
    assert (output / "report.html").stat().st_size > 0
    payload = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert payload["demo"] is True
    assert payload["account"]["username"] == "demo_creator"
    assert main(["top", "--demo", "--limit", "3"]) == 0
    assert main(["best-times", "--demo", "--days", "90"]) == 0
    assert main(["compare", "--demo", "--period", "7d"]) == 0
    assert main(["cron"]) == 0
    printed = capsys.readouterr().out
    assert "launchd" in printed
    assert "GitHub Actions" in printed or "bearer" in printed
    assert "XPULSE_BEARER_TOKEN" in printed


def test_llm_is_opt_in_and_uses_the_callers_endpoint(monkeypatch):
    report = {
        "demo": True,
        "top_posts": [],
        "formats": [],
        "topics": [],
        "recommendations": [],
        "summary": {},
    }
    skipped = enrich_report(report)
    assert "Nothing was sent" in skipped["error"]

    monkeypatch.setenv("XPULSE_LLM_API_KEY", "llm-key-fixture")
    monkeypatch.setenv("XPULSE_LLM_BASE_URL", "https://llm.example")
    monkeypatch.setenv("XPULSE_LLM_MODEL", "fixture-model")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content.decode())
        content = json.dumps(
            {
                "topics": [
                    {"label": "Weekly notes", "keywords": ["notes"], "summary": "Notes traveled."}
                ],
                "patterns": ["Threads with an image outperformed links."],
                "experiments": ["Repeat the Tuesday morning thread."],
            }
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    enriched = enrich_report(report, transport=httpx.MockTransport(handler))
    assert seen["url"] == "https://llm.example/chat/completions"
    assert seen["auth"] == "Bearer llm-key-fixture"
    assert seen["body"]["model"] == "fixture-model"
    assert "llm-key-fixture" not in json.dumps(seen["body"])
    assert enriched["patterns"] == ["Threads with an image outperformed links."]
    assert enriched["topics"][0]["label"] == "Weekly notes"


def test_cli_llm_without_a_key_still_writes_the_report(tmp_path):
    output = tmp_path / "llm-out"
    assert main(["report", "--demo", "--weekly", "--llm", "--output", str(output)]) == 0
    payload = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert "Nothing was sent" in payload["llm"]["error"]


def test_missing_credentials_for_sync():
    assert main(["sync"]) == 1


def test_scheduling_examples_match_the_command_and_have_no_real_secrets():
    assert (ROOT / "docs/examples/cron.env.example").read_text(encoding="utf-8") == CRON_ENV_EXAMPLE
    assert (ROOT / "docs/examples/com.xpulse.weekly.plist").read_text(
        encoding="utf-8"
    ) == LAUNCHD_PLIST
    assert (ROOT / "docs/examples/weekly-report.yml").read_text(encoding="utf-8") == GHA_WORKFLOW
    blob = CRON_ENV_EXAMPLE + LAUNCHD_PLIST + GHA_WORKFLOW
    assert "tweet.write" not in blob
    assert "sk-" not in blob
    assert "AAAA" not in blob
