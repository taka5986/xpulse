"""Markdown, HTML, and JSON renderers. The HTML file does not load remote assets."""

from __future__ import annotations

import html
import json
from pathlib import Path

_DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def write_report(report: dict, directory: Path, formats: str = "all") -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    wanted = ("md", "html", "json") if formats == "all" else (formats,)
    written = []
    if "md" in wanted:
        path = directory / "report.md"
        path.write_text(render_markdown(report), encoding="utf-8")
        written.append(path)
    if "html" in wanted:
        path = directory / "report.html"
        path.write_text(render_html(report), encoding="utf-8")
        written.append(path)
    if "json" in wanted:
        path = directory / "report.json"
        path.write_text(render_json(report), encoding="utf-8")
        written.append(path)
    return written


def render_json(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2) + "\n"


def render_markdown(report: dict) -> str:
    account = _account_label(report)
    summary = report["summary"]
    previous = report["previous"]
    deltas = report["deltas"]
    lines = [
        f"# xpulse report · {account}",
        "",
        f"- Period: {report['period']['start_local']} → {report['period']['end_local']} ({report['timezone']})",
        f"- Evidence window: last {report['evidence']['days']} days, {report['evidence']['posts']} posts ({report['evidence']['original_posts']} original)",
        f"- Generated: {report['generated_at']}",
        f"- Score used for patterns: {report['score_basis_label']}",
    ]
    if report.get("demo"):
        lines.append("- Data: synthetic demo. These posts are not from an X account.")
    lines.extend(["", "## Summary", ""])
    lines.append(_age_note(report))
    lines.append("")
    lines.append("| Metric | This period | Previous | Change |")
    lines.append("| --- | ---: | ---: | ---: |")
    lines.append(
        _md_row("Posts", summary["posts"], previous["posts"], _fmt_signed_int(deltas["posts"]))
    )
    lines.append(
        _md_row(
            "Posts under 48h at window end",
            summary.get("immature_posts", 0),
            previous.get("immature_posts", 0),
            "",
        )
    )
    lines.append(
        _md_row(
            "Impressions (48h+)",
            _fmt_num(summary.get("mature_impressions")),
            _fmt_num(previous.get("mature_impressions")),
            _fmt_lift(deltas.get("mature_impressions_pct")),
        )
    )
    lines.append(
        _md_row(
            "Engagement rate (48h+)",
            _fmt_rate(summary.get("mature_engagement_rate")),
            _fmt_rate(previous.get("mature_engagement_rate")),
            _fmt_points(deltas.get("mature_engagement_rate_points")),
        )
    )
    lines.append(
        _md_row(
            "Median impressions / 1k followers",
            _fmt_num(summary["median_imp_per_1k"]),
            _fmt_num(previous["median_imp_per_1k"]),
            _fmt_lift(deltas["median_imp_per_1k_pct"]),
        )
    )
    lines.append(
        _md_row(
            "Follower change",
            _fmt_signed_int(summary["follower_change"]),
            _fmt_signed_int(previous["follower_change"]),
            "",
        )
    )
    lines.append("")
    lines.append(
        "Engagement rate is total engagements divided by total impressions. "
        f"Original posts: {summary['original_posts']}. Replies: {summary['reply_posts']}."
    )
    lines.extend(["", "## Recommendations", ""])
    if report["recommendations"]:
        for index, item in enumerate(report["recommendations"], start=1):
            lines.append(f"{index}. **{item['title']}** ({item['kind']}). {item['text']}")
    else:
        lines.append("No recommendation cleared the sample-size bar for this window.")
    lines.extend(["", "## Best posting times", ""])
    lines.append(
        f"Original posts only, scored by median {report['score_basis_label']}. Timezone: {report['timezone']}."
    )
    if report.get("score_basis_note"):
        lines.append(report["score_basis_note"])
    lines.append(
        "Posts younger than 48 hours are left out of these patterns. "
        "Day-and-hour cells are exploratory; recommendations use hour of day and day of week."
    )
    lines.extend(["", _times_table(report["best_times"], "Best sampled hours"), ""])
    lines.extend([_times_table(report["weak_times"], "Quiet sampled hours"), ""])
    lines.extend([_block_table(report["blocks"]), ""])
    lines.extend(["## Formats", ""])
    lines.append(
        "A post can have more than one label. Lift compares that label with posts that do not have it. "
        "Thread rows count the opening post only."
    )
    lines.extend(["", _format_table(report["formats"]), ""])
    lines.extend(["## Length", ""])
    for table in report["lengths"]:
        lines.append(f"### {table['label']}")
        lines.append("")
        lines.append(_length_table(table["rows"]))
        lines.append("")
    lines.extend(["## Topics", ""])
    lines.extend(_topic_markdown(report["topics"]))
    lines.extend(["## Languages", ""])
    if report["languages"]:
        lines.append("| Language | Posts | Share | Median impressions | Median ER | Example |")
        lines.append("| --- | ---: | ---: | ---: | ---: | --- |")
        for row in report["languages"]:
            lines.append(
                f"| {_md(row['label'])} | {row['posts']} | {_fmt_rate(row['share'])} | "
                f"{_fmt_num(row['median_impressions'])} | {_fmt_rate(row['median_er'])} | {_md(row['sample'])} |"
            )
        lines.append("")
    lines.extend(["## Top posts", ""])
    lines.append(_posts_table(report["top_posts"]))
    lines.extend(["", "## Outliers and what they share", ""])
    if report["shared_traits"].get("outside_period"):
        lines.append(report["shared_traits"]["outside_period"])
        lines.append("")
    lines.append(report["shared_traits"].get("text") or "")
    lines.append("")
    if report["outliers"]:
        lines.append(_posts_table(report["outliers"]))
        lines.append("")
    lines.extend(["## Follower growth", ""])
    attr = report["follower_attribution"]
    lines.append(attr.get("note") or "")
    lines.append("")
    if attr.get("top_posts"):
        lines.append("| When | Attributed followers | Impressions | Post |")
        lines.append("| --- | ---: | ---: | --- |")
        for row in attr["top_posts"]:
            lines.append(
                f"| {_md(row['local_time'])} | {_fmt_num(row['attributed_followers'])} | "
                f"{_fmt_num(row['impressions'])} | {_md(row['text'])} |"
            )
        lines.append("")
    lines.extend(["## Reach over time", ""])
    if report["decay"]:
        lines.append(
            "Share of each post's highest observed impressions reached by each age. Only posts with two or more snapshots are included."
        )
        lines.append("")
        lines.append("| Age | Posts | Median share of tracked impressions |")
        lines.append("| --- | ---: | ---: |")
        for row in report["decay"]:
            lines.append(
                f"| {row['hours']}h | {row['posts']} | {_fmt_rate(row['median_fraction'])} |"
            )
        lines.append("")
    else:
        lines.append(
            "No decay curve yet. Sync or import again so the same posts have two metric snapshots."
        )
        lines.append("")
    if report.get("llm"):
        lines.extend(["## What worked (language model)", ""])
        llm = report["llm"]
        if llm.get("error"):
            lines.append(llm["error"])
        else:
            for pattern in llm.get("patterns") or []:
                lines.append(f"- {_md(pattern)}")
            if llm.get("experiments"):
                lines.append("")
                lines.append("Experiments to try next:")
                lines.append("")
                for item in llm["experiments"]:
                    lines.append(f"- {_md(item)}")
            if llm.get("topics"):
                lines.append("")
                lines.append("Topic labels:")
                lines.append("")
                for topic in llm["topics"]:
                    words = ", ".join(topic.get("keywords") or [])
                    lines.append(
                        f"- **{_md(topic.get('label') or 'Topic')}** ({_md(words)}). {_md(topic.get('summary') or '')}"
                    )
        lines.append("")
    lines.extend(["## Caveats", ""])
    for note in report["caveats"]:
        lines.append(f"- {note}")
    lines.extend(["", "## Definitions", ""])
    for key, value in report["definitions"].items():
        lines.append(f"- **{key}**: {value}")
    lines.append("")
    return "\n".join(lines)


def render_html(report: dict) -> str:
    account = html.escape(_account_label(report))
    banner = ""
    if report.get("demo"):
        banner = (
            '<p class="banner">Synthetic demo data. The posts, counts, and follower numbers '
            "were generated on this machine and do not belong to an X account.</p>"
        )
    recommendations = (
        "".join(
            '<article class="rec rec-{kind}"><p class="kicker">{kind}</p><h3>{title}</h3><p>{text}</p></article>'.format(
                kind=html.escape(item["kind"]),
                title=html.escape(item["title"]),
                text=html.escape(item["text"]),
            )
            for item in report["recommendations"]
        )
        or '<p class="muted">No recommendation cleared the sample-size bar for this window.</p>'
    )
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>xpulse report · {account}</title>",
        f"<style>{_CSS}</style>",
        "</head>",
        "<body>",
        "<main>",
        '<header class="mast">',
        '<p class="wordmark">xpulse</p>',
        f"<h1>{account}</h1>",
        '<p class="lede">Which topics, times, and formats actually grew reach.</p>',
        f'<p class="meta">{html.escape(report["period"]["start_local"])} → {html.escape(report["period"]["end_local"])}'
        f" · {html.escape(report['timezone'])}<br>Evidence: last {report['evidence']['days']} days, "
        f"{report['evidence']['posts']} posts · patterns scored by {html.escape(report['score_basis_label'])}</p>",
        banner,
        "</header>",
        _kpi_row(report),
        f'<p class="muted">{html.escape(_age_note(report))}</p>',
        '<section id="recommendations"><h2>What to do next</h2>' + recommendations + "</section>",
        '<section id="timing"><h2>Posting times</h2>',
        '<p class="muted">Original posts only. Replies are excluded because their reach depends on the post you answered.</p>',
        _heatmap_html(report),
        _block_bars(report),
        _html_table(
            ["Day", "Hour", "Posts", "Median score", "vs median", "ER"],
            [
                [
                    cell["day"],
                    f"{cell['hour']:02d}:00",
                    cell["posts"],
                    _fmt_num(cell["score"]),
                    _fmt_lift(cell["lift"]),
                    _fmt_rate(cell["median_er"]),
                ]
                for cell in report["best_times"]
            ],
            empty="Not enough posts in any single hour yet.",
        ),
        "</section>",
        '<section id="formats"><h2>Formats</h2>',
        '<p class="muted">Lift is this label versus posts without it. Labels overlap. Thread rows count the opening post only.</p>',
        _format_bars(report),
        "</section>",
        '<section id="length"><h2>Length</h2>',
        _length_html(report),
        "</section>",
        '<section id="topics"><h2>Topics</h2>',
        _topic_html(report["topics"]),
        "</section>",
        '<section id="languages"><h2>Languages</h2>',
        _language_html(report),
        "</section>",
        '<section id="charts"><h2>This period</h2>',
        '<div class="charts">',
        _line_card(
            "Impressions by day",
            [(row["date"][5:], row["impressions"] or 0) for row in report["daily"]],
        ),
        _line_card(
            "Followers",
            [(row["captured_at"][5:10], row["followers"]) for row in report["followers"]],
        ),
        "</div></section>",
        '<section id="top"><h2>Top posts this period</h2>',
        _posts_html(report["top_posts"]),
        "</section>",
        '<section id="outliers"><h2>Outliers and shared traits</h2>',
        f"<p>{html.escape(report['shared_traits'].get('text') or '')}</p>",
        _posts_html(report["outliers"]),
        "</section>",
        '<section id="followers"><h2>Follower growth</h2>',
        f"<p>{html.escape(report['follower_attribution'].get('note') or '')}</p>",
        _html_table(
            ["When", "Attributed followers", "Impressions", "Post"],
            [
                [
                    row["local_time"],
                    _fmt_num(row["attributed_followers"]),
                    _fmt_num(row["impressions"]),
                    row["text"],
                ]
                for row in report["follower_attribution"].get("top_posts") or []
            ],
            empty="No follower movement to attribute yet.",
        ),
        "</section>",
        '<section id="decay"><h2>How reach accumulates</h2>',
        _html_table(
            ["Age", "Posts with snapshots", "Median share of tracked impressions"],
            [
                [f"{row['hours']}h", row["posts"], _fmt_rate(row["median_fraction"])]
                for row in report["decay"]
            ],
            empty="Sync again later. Decay needs two snapshots of the same post.",
        ),
        "</section>",
        _llm_html(report),
        '<section id="caveats"><h2>Caveats</h2><ul>',
        "".join(f"<li>{html.escape(note)}</li>" for note in report["caveats"]),
        "</ul></section>",
        "</main>",
        "</body></html>",
    ]
    return "\n".join(parts)


def terminal_summary(report: dict) -> str:
    summary = report["summary"]
    lines = []
    if report.get("demo"):
        lines.append("Synthetic demo data.")
    lines.append(f"Account: {_account_label(report)}")
    lines.append(f"Period: {report['period']['start_local']} → {report['period']['end_local']}")
    lines.append(
        f"Posts {summary['posts']} · impressions {_fmt_num(summary['impressions'])} · "
        f"ER {_fmt_rate(summary['engagement_rate'])} · followers {_fmt_signed_int(summary['follower_change'])}"
    )
    lines.append(_age_note(report))
    lines.append(
        f"48h+ impressions {_fmt_num(summary.get('mature_impressions'))} "
        f"({_fmt_lift(report['deltas'].get('mature_impressions_pct'))} vs the previous window's 48h+ posts)"
    )
    for item in report["recommendations"][:3]:
        lines.append(f"{item['kind']}: {item['title']}")
    return "\n".join(lines)


def render_comparison(comparison: dict) -> str:
    current = comparison["current"]
    baseline = comparison["baseline"]
    deltas = comparison["deltas"]
    rows = [
        [
            "Posts",
            current["summary"]["posts"],
            baseline["summary"]["posts"],
            _fmt_signed_int(deltas["posts"]),
        ],
        [
            "Posts under 48h at window end",
            current["summary"].get("immature_posts", 0),
            baseline["summary"].get("immature_posts", 0),
            "",
        ],
        [
            "Impressions (48h+)",
            _fmt_num(current["summary"].get("mature_impressions")),
            _fmt_num(baseline["summary"].get("mature_impressions")),
            _fmt_lift(deltas.get("mature_impressions_pct")),
        ],
        [
            "Engagement rate (48h+)",
            _fmt_rate(current["summary"].get("mature_engagement_rate")),
            _fmt_rate(baseline["summary"].get("mature_engagement_rate")),
            _fmt_points(deltas.get("mature_engagement_rate_points")),
        ],
        [
            "Median imp / 1k followers",
            _fmt_num(current["summary"]["median_imp_per_1k"]),
            _fmt_num(baseline["summary"]["median_imp_per_1k"]),
            _fmt_lift(deltas["median_imp_per_1k_pct"]),
        ],
        [
            "Follower change",
            _fmt_signed_int(current["summary"]["follower_change"]),
            _fmt_signed_int(baseline["summary"]["follower_change"]),
            "",
        ],
        [
            "Strongest format",
            current.get("top_format") or "—",
            baseline.get("top_format") or "—",
            "",
        ],
        [
            "Strongest block",
            current.get("best_block") or "—",
            baseline.get("best_block") or "—",
            "",
        ],
    ]
    immature = current["summary"].get("immature_posts") or 0
    posts = current["summary"].get("posts") or 0
    lines = [
        f"Compare ({comparison['timezone']})",
        f"Current: {current['label']} ({current['start_local']} → {current['end_local']})",
        f"Baseline: {baseline['label']} ({baseline['start_local']} → {baseline['end_local']})",
        (
            f"{immature} of {posts} posts in the current window are still under 48 hours old. "
            "Impressions and engagement rate compare posts that were at least 48 hours old in each window."
        ),
        "",
        _text_table(["Metric", "Current", "Baseline", "Change"], rows),
    ]
    return "\n".join(lines)


def render_top(rows: list[dict], *, metric: str) -> str:
    if not rows:
        return "No posts matched."
    lines = [f"Top posts by {metric}", ""]
    for index, row in enumerate(rows, start=1):
        labels = ", ".join(row["labels"]) or "text"
        lines.append(
            f"{index}. {_fmt_num(row['impressions'])} impressions · {_fmt_rate(row['engagement_rate'])} ER · "
            f"{_fmt_num(row['imp_per_1k'])} per 1k followers"
        )
        lines.append(f"   {row['local_time']} · {labels}")
        lines.append(f"   {row['text']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_best_times(report: dict) -> str:
    lines = [
        f"Best times · {report['timezone']}",
        f"Scored by median {report['score_basis_label']} on original posts at least 48 hours old.",
        f"Evidence: last {report['evidence']['days']} days, {report['evidence']['original_posts']} original posts.",
        "Hour of day and day of week drive the recommendations. A single day-and-hour cell is exploratory.",
        "",
        "Hour of day:",
    ]
    for row in report.get("hours") or []:
        if not row.get("posts"):
            continue
        lines.append(
            f"  {row['label']:<8} posts {row['posts']:<4} score {_fmt_num(row['score']):>8}  "
            f"{_fmt_lift(row['lift'])}  {row.get('confidence', '')}"
        )
    lines.extend(["", "Day and hour (exploratory):"])
    if not report.get("best_times"):
        lines.append("  none yet")
    for cell in report.get("best_times") or []:
        lines.append(
            f"  {cell['day']:<10} {cell['hour']:02d}:00  posts {cell['posts']:<4} "
            f"{_fmt_lift(cell['lift'])}  {cell.get('confidence', '')}"
        )
    lines.extend(["", "Blocks:"])
    for block in report["blocks"]:
        lines.append(
            f"  {block['name']:<14} {block['start_hour']:02d}-{block['end_hour']:02d}  "
            f"posts {block['posts']:<4} score {_fmt_num(block['score']):>8}  {_fmt_lift(block['lift'])}"
        )
    return "\n".join(lines) + "\n"


def _account_label(report: dict) -> str:
    account = report.get("account") or {}
    return (
        account.get("username")
        or account.get("display_name")
        or account.get("user_id")
        or "account"
    )


def _md(value) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\\", "\\\\").replace("\r", " ").replace("\n", " ")
    for char in ("*", "_", "`", "[", "]", "<", ">", "|"):
        text = text.replace(char, "\\" + char)
    return text


def _md_row(label, current, previous, change) -> str:
    return f"| {label} | {current} | {previous} | {change} |"


def _fmt_num(value) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if abs(number - round(number)) < 0.05:
        return f"{int(round(number)):,}"
    return f"{number:,.1f}"


def _fmt_rate(value) -> str:
    if value is None:
        return "—"
    return f"{float(value):.1%}"


def _fmt_lift(value) -> str:
    if value is None:
        return "—"
    return f"{float(value):+.0%}"


def _fmt_points(value) -> str:
    if value is None:
        return "—"
    return f"{float(value):+.1%}"


def _fmt_signed_int(value) -> str:
    if value is None:
        return "—"
    return f"{int(round(float(value))):+,}"


def _times_table(cells: list[dict], title: str) -> str:
    lines = [
        f"### {title}",
        "",
        "| Day | Hour | Posts | Score | vs median | ER |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    if not cells:
        lines.append("| — | — | 0 | — | — | — |")
        return "\n".join(lines)
    for cell in cells:
        lines.append(
            f"| {cell['day']} | {cell['hour']:02d}:00 | {cell['posts']} | {_fmt_num(cell['score'])} | "
            f"{_fmt_lift(cell['lift'])} | {_fmt_rate(cell['median_er'])} |"
        )
    return "\n".join(lines)


def _block_table(blocks: list[dict]) -> str:
    lines = [
        "### Time of day",
        "",
        "| Block | Hours | Posts | Score | vs median |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for block in blocks:
        lines.append(
            f"| {block['name']} | {block['start_hour']:02d}:00–{block['end_hour']:02d}:59 | {block['posts']} | "
            f"{_fmt_num(block['score'])} | {_fmt_lift(block['lift'])} |"
        )
    return "\n".join(lines)


def _format_table(rows: list[dict]) -> str:
    lines = [
        "| Format | Posts | Share | Median impressions | Imp / 1k | ER | Lift |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        if not row["posts"]:
            continue
        lines.append(
            f"| {row['format']} | {row['posts']} | {_fmt_rate(row['share'])} | {_fmt_num(row['median_impressions'])} | "
            f"{_fmt_num(row['median_imp_per_1k'])} | {_fmt_rate(row['median_er'])} | {_fmt_lift(row['lift'])} |"
        )
    return "\n".join(lines)


def _length_table(rows: list[dict]) -> str:
    lines = [
        "| Bucket | Posts | Median impressions | Imp / 1k | Lift |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {row['bucket']} | {row['posts']} | {_fmt_num(row['median_impressions'])} | "
            f"{_fmt_num(row['median_imp_per_1k'])} | {_fmt_lift(row['lift'])} |"
        )
    return "\n".join(lines)


def _posts_table(rows: list[dict]) -> str:
    if not rows:
        return "_No posts in this slice._"
    lines = [
        "| When | Impressions | ER | Per 1k | Labels | Post |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| {_md(row['local_time'])} | {_fmt_num(row['impressions'])} | {_fmt_rate(row['engagement_rate'])} | "
            f"{_fmt_num(row['imp_per_1k'])} | {_md(', '.join(row['labels']))} | {_md(row['text'])} |"
        )
    return "\n".join(lines)


def _text_table(headers: list[str], rows: list[list]) -> str:
    text_rows = [[_cell(value) for value in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in text_rows:
        for index, value in enumerate(row):
            widths[index] = max(widths[index], len(value))

    def fmt(row: list[str]) -> str:
        return "  ".join(value.ljust(widths[index]) for index, value in enumerate(row))

    lines = [fmt(headers), fmt(["-" * width for width in widths])]
    lines.extend(fmt(row) for row in text_rows)
    return "\n".join(lines)


def _age_note(report: dict) -> str:
    summary = report.get("summary") or {}
    posts = summary.get("posts") or 0
    immature = summary.get("immature_posts") or 0
    if posts and immature:
        return (
            f"{immature} of {posts} posts are still under 48 hours old. "
            f"Impressions including those posts: {_fmt_num(summary.get('impressions'))}. "
            "The impressions and engagement-rate change compare posts that were at least 48 hours old in each window."
        )
    return "The impressions and engagement-rate change compare posts that were at least 48 hours old in each window."


def _cell(value) -> str:
    return "—" if value is None else str(value)


def _kpi_row(report: dict) -> str:
    summary = report["summary"]
    cards = [
        (
            "Posts",
            _fmt_num(summary["posts"]),
            _fmt_signed_int(report["deltas"]["posts"]) + " vs previous",
        ),
        (
            "Impressions (48h+)",
            _fmt_num(summary.get("mature_impressions")),
            _fmt_lift(report["deltas"].get("mature_impressions_pct")) + " vs previous 48h+",
        ),
        (
            "Engagement rate (48h+)",
            _fmt_rate(summary.get("mature_engagement_rate")),
            _fmt_points(report["deltas"].get("mature_engagement_rate_points"))
            + " vs previous 48h+",
        ),
        ("Followers", _fmt_signed_int(summary["follower_change"]), "change during this period"),
    ]
    body = "".join(
        f'<article class="kpi"><p class="kicker">{html.escape(label)}</p><p class="kpi-value">{html.escape(value)}</p><p class="muted">{html.escape(detail)}</p></article>'
        for label, value, detail in cards
    )
    return f'<section class="kpis">{body}</section>'


def _heatmap_html(report: dict) -> str:
    cells = {(cell["dow"], cell["hour"]): cell for cell in report["heatmap"]}
    scores = [
        cell["score"] for cell in report["heatmap"] if cell["posts"] and cell["score"] is not None
    ]
    peak = max(scores) if scores else 0
    header = (
        "<tr><th></th>"
        + "".join(f"<th>{hour if hour % 3 == 0 else ''}</th>" for hour in range(24))
        + "</tr>"
    )
    body = []
    for dow, name in enumerate(_DAY_SHORT):
        row = [f'<th scope="row">{name}</th>']
        for hour in range(24):
            cell = cells[(dow, hour)]
            if not cell["posts"] or cell["score"] is None or peak <= 0:
                color = "#f3f0ea"
                ink = "#8a8178"
                label = "·" if not cell["posts"] else _fmt_num(cell["score"])
            else:
                shade = max(0.0, min(1.0, float(cell["score"]) / peak))
                color = _mix((244, 239, 228), (14, 107, 88), shade)
                ink = "#ffffff" if shade > 0.62 else "#1f1a17"
                label = _fmt_num(cell["score"])
            title = html.escape(
                f"{cell['day']} {hour:02d}:00 · {cell['posts']} posts · score {label} · {_fmt_lift(cell.get('lift'))}"
            )
            row.append(
                f'<td title="{title}" style="background:{color};color:{ink}">{html.escape(label)}</td>'
            )
        body.append("<tr>" + "".join(row) + "</tr>")
    return '<div class="heat-wrap"><table class="heat">' + header + "".join(body) + "</table></div>"


def _mix(low: tuple[int, int, int], high: tuple[int, int, int], shade: float) -> str:
    channels = [round(low[index] + (high[index] - low[index]) * shade) for index in range(3)]
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def _block_bars(report: dict) -> str:
    scores = [block["score"] for block in report["blocks"] if block["score"] is not None]
    peak = max(scores) if scores else 0
    rows = []
    for block in report["blocks"]:
        width = (
            0 if not peak or block["score"] is None else max(4, round(100 * block["score"] / peak))
        )
        rows.append(
            '<div class="bar-row"><span class="bar-label">{name}</span>'
            '<span class="bar-track"><span class="bar-fill" style="width:{width}%"></span></span>'
            '<span class="bar-value">{score} · {lift}</span></div>'.format(
                name=html.escape(
                    f"{block['name']} {block['start_hour']:02d}–{block['end_hour']:02d}"
                ),
                width=width,
                score=html.escape(_fmt_num(block["score"])),
                lift=html.escape(_fmt_lift(block["lift"])),
            )
        )
    return '<div class="bars">' + "".join(rows) + "</div>"


def _format_bars(report: dict) -> str:
    rows = [row for row in report["formats"] if row["posts"]]
    scores = [row["median_imp_per_1k"] or row["median_impressions"] or 0 for row in rows]
    peak = max(scores) if scores else 0
    body = []
    for row, score in zip(rows, scores, strict=True):
        width = 0 if not peak else max(4, round(100 * score / peak))
        body.append(
            '<div class="bar-row"><span class="bar-label">{name}<br><span class="muted">{posts} posts</span></span>'
            '<span class="bar-track"><span class="bar-fill" style="width:{width}%"></span></span>'
            '<span class="bar-value">{score}<br>{lift}</span></div>'.format(
                name=html.escape(row["format"]),
                posts=row["posts"],
                width=width,
                score=html.escape(_fmt_num(row["median_imp_per_1k"] or row["median_impressions"])),
                lift=html.escape(_fmt_lift(row["lift"])),
            )
        )
    return '<div class="bars">' + "".join(body) + "</div>"


def _length_html(report: dict) -> str:
    chunks = []
    for table in report["lengths"]:
        chunks.append(f"<h3>{html.escape(table['label'])}</h3>")
        chunks.append(
            _html_table(
                ["Bucket", "Posts", "Median impressions", "Imp / 1k", "Lift"],
                [
                    [
                        row["bucket"],
                        row["posts"],
                        _fmt_num(row["median_impressions"]),
                        _fmt_num(row["median_imp_per_1k"]),
                        _fmt_lift(row["lift"]),
                    ]
                    for row in table["rows"]
                ],
            )
        )
    return "".join(chunks)


def _topic_markdown(topics: list[dict]) -> list[str]:
    if not topics:
        return ["No hashtag or keyword was shared by at least three posts.", ""]
    lines: list[str] = []
    for kind, title in (("hashtag", "Hashtags"), ("keyword", "Keywords")):
        rows = [row for row in topics if row["kind"] == kind][:8]
        if not rows:
            continue
        lines.append(f"### {title}")
        lines.append("")
        lines.append("| Topic | Posts | Median imp/1k | Median ER | Lift |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for row in rows:
            name = f"#{row['name']}" if kind == "hashtag" else row["name"]
            lines.append(
                "| {name} | {posts} | {imp} | {er} | {lift} |".format(
                    name=_md(name),
                    posts=row["posts"],
                    imp=_fmt_num(row["median_imp_per_1k"]),
                    er=_fmt_rate(row["median_er"]),
                    lift=_fmt_lift(row["lift"]),
                )
            )
        lines.append("")
    return lines


def _topic_html(topics: list[dict]) -> str:
    if not topics:
        return '<p class="muted">No hashtag or keyword was shared by at least three posts.</p>'
    chunks = []
    for kind, title in (("hashtag", "Hashtags"), ("keyword", "Keywords")):
        rows = [row for row in topics if row["kind"] == kind][:8]
        if not rows:
            continue
        chunks.append(f"<h3>{html.escape(title)}</h3>")
        chunks.append(
            _html_table(
                ["Topic", "Posts", "Imp / 1k", "ER", "Lift"],
                [
                    [
                        ("#" if kind == "hashtag" else "") + row["name"],
                        row["posts"],
                        _fmt_num(row["median_imp_per_1k"]),
                        _fmt_rate(row["median_er"]),
                        _fmt_lift(row["lift"]),
                    ]
                    for row in rows
                ],
            )
        )
    return "\n".join(chunks)


def _language_html(report: dict) -> str:
    return _html_table(
        ["Language", "Posts", "Share", "Median impressions", "ER", "Example"],
        [
            [
                row["label"],
                row["posts"],
                _fmt_rate(row["share"]),
                _fmt_num(row["median_impressions"]),
                _fmt_rate(row["median_er"]),
                row["sample"],
            ]
            for row in report["languages"]
        ],
        empty="No posts to classify.",
    )


def _posts_html(rows: list[dict]) -> str:
    return _html_table(
        ["When", "Impressions", "ER", "Per 1k", "Labels", "Post"],
        [
            [
                row["local_time"],
                _fmt_num(row["impressions"]),
                _fmt_rate(row["engagement_rate"]),
                _fmt_num(row["imp_per_1k"]),
                ", ".join(row["labels"]),
                row["text"],
            ]
            for row in rows
        ],
        empty="No posts in this slice.",
    )


def _html_table(headers: list[str], rows: list[list], *, empty: str = "") -> str:
    if not rows:
        return f'<p class="muted">{html.escape(empty)}</p>' if empty else ""
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    body = []
    for row in rows:
        body.append(
            "<tr>" + "".join(f"<td>{html.escape(_cell(value))}</td>" for value in row) + "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        + f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></div>"
    )


def _line_card(title: str, points: list[tuple[str, float]]) -> str:
    return f'<article class="chart-card"><h3>{html.escape(title)}</h3>{_line_svg(points)}</article>'


def _line_svg(points: list[tuple[str, float]]) -> str:
    numeric = [(label, float(value or 0)) for label, value in points]
    if len(numeric) < 2:
        return '<p class="muted">Not enough points.</p>'
    width, height, pad = 640, 180, 18
    values = [value for _, value in numeric]
    low, high = min(values), max(values)
    if high == low:
        high = low + 1
    span = len(numeric) - 1

    def xpos(index: int) -> float:
        return pad + (width - 2 * pad) * index / span

    def ypos(value: float) -> float:
        return pad + (height - 2 * pad) * (1 - (value - low) / (high - low))

    path = " ".join(
        f"{'M' if index == 0 else 'L'}{xpos(index):.1f},{ypos(value):.1f}"
        for index, (_, value) in enumerate(numeric)
    )
    area = path + f" L{xpos(span):.1f},{height - pad} L{xpos(0):.1f},{height - pad} Z"
    first = html.escape(numeric[0][0])
    last = html.escape(numeric[-1][0])
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">'
        f'<path d="{area}" fill="rgba(14,107,88,0.12)"></path>'
        f'<path d="{path}" fill="none" stroke="#0e6b58" stroke-width="2"></path>'
        f'<text x="{pad}" y="{height - 2}" font-size="11" fill="#6b645c">{first}</text>'
        f'<text x="{width - pad}" y="{height - 2}" font-size="11" fill="#6b645c" text-anchor="end">{last}</text>'
        "</svg>"
    )


def _llm_html(report: dict) -> str:
    llm = report.get("llm")
    if not llm:
        return ""
    if llm.get("error"):
        body = f"<p>{html.escape(llm['error'])}</p>"
    else:
        patterns = "".join(
            f"<li>{html.escape(str(item))}</li>" for item in llm.get("patterns") or []
        )
        experiments = "".join(
            f"<li>{html.escape(str(item))}</li>" for item in llm.get("experiments") or []
        )
        topics = "".join(
            "<li><strong>{label}</strong> ({words}). {summary}</li>".format(
                label=html.escape(str(topic.get("label") or "Topic")),
                words=html.escape(", ".join(topic.get("keywords") or [])),
                summary=html.escape(str(topic.get("summary") or "")),
            )
            for topic in llm.get("topics") or []
        )
        body = ""
        if patterns:
            body += f"<ul>{patterns}</ul>"
        if experiments:
            body += f"<h3>Experiments</h3><ul>{experiments}</ul>"
        if topics:
            body += f"<h3>Topic labels</h3><ul>{topics}</ul>"
    return f'<section id="llm"><h2>What worked</h2>{body}</section>'


_CSS = """
:root { color-scheme: light; }
body { margin: 0; background: #efeae2; color: #1f1a17;
  font-family: "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Noto Sans SC", "Microsoft YaHei", sans-serif;
  line-height: 1.45; }
main { max-width: 1080px; margin: 0 auto; padding: 32px 20px 80px; }
h1, h2, h3 { font-weight: 640; letter-spacing: -0.02em; }
h1 { font-size: 2.1rem; margin: 0.1rem 0; }
h2 { margin-top: 2.2rem; }
.wordmark { letter-spacing: 0.16em; text-transform: uppercase; font-size: 0.78rem; margin: 0; color: #0e6b58; }
.lede, .meta, .muted, .kicker { color: #6b645c; }
.banner { background: #fff6d8; border: 1px solid #e4d39a; padding: 10px 12px; border-radius: 10px; }
.kpis, .charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.kpi, .chart-card, .rec { background: #fffdf9; border: 1px solid #e4ddd2; border-radius: 14px; padding: 14px 16px; }
.kpi-value { font-size: 1.7rem; margin: 0.15rem 0; font-variant-numeric: tabular-nums; }
.rec { margin: 10px 0; border-left: 4px solid #0e6b58; }
.rec-do-less { border-left-color: #9f1239; }
.rec-caution { border-left-color: #b45309; }
.kicker { text-transform: uppercase; letter-spacing: 0.08em; font-size: 0.72rem; margin: 0; }
.table-wrap, .heat-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; background: #fffdf9; font-variant-numeric: tabular-nums; }
th, td { border-bottom: 1px solid #eee6dc; text-align: left; padding: 6px 8px; vertical-align: top; font-size: 0.92rem; }
th { color: #6b645c; font-weight: 600; }
.heat td, .heat th { text-align: center; font-size: 10px; min-width: 28px; padding: 4px 2px; }
.bars { display: grid; gap: 8px; margin: 12px 0 18px; }
.bar-row { display: grid; grid-template-columns: 160px 1fr 120px; gap: 8px; align-items: center; }
.bar-track { background: #f3f0ea; border-radius: 999px; height: 12px; }
.bar-fill { display: block; height: 12px; background: #0e6b58; border-radius: 999px; }
.bar-value, .bar-label { font-size: 0.88rem; }
.chart { width: 100%; height: auto; }
@media (max-width: 720px) {
  .bar-row { grid-template-columns: 1fr; }
  h1 { font-size: 1.6rem; }
}
"""
