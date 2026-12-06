# xpulse

Open-source analytics for X creators: find which topics, times, and formats actually grow your reach.

xpulse reads **your own** posts through the official X API v2, or from X's official analytics CSV export, and stores them in a local SQLite file. It then shows which hours, formats, lengths, and topics beat your own median, with impressions normalized per follower when a follower snapshot exists.

The tool is read-only. It requests `tweet.read`, `users.read`, and `offline.access`. It does not post, like, repost, reply, follow, or bookmark.

The GitHub default branch is `master`:

```bash
git clone https://github.com/taka5986/xpulse
```

## Install

Python 3.11 or newer.

```bash
pipx install git+https://github.com/taka5986/xpulse.git@master
```

```bash
uv tool install git+https://github.com/taka5986/xpulse.git@master
```

From a checkout:

```bash
pip install .
# or, for tests and lint:
pip install -e ".[dev]"
```

The runtime dependency is `httpx`. The optional `keyring` extra stores tokens in the system keychain:

```bash
pip install "xpulse[keyring]"
```

## See a report without credentials

```bash
xpulse demo
```

This writes `./xpulse-demo/report.md`, `report.html`, and `report.json` from synthetic posts. Nothing is sent over the network. The account is `demo_creator`, the timezone is `America/Los_Angeles` unless you pass `--tz`, and permalinks point at `example.com`.

```bash
xpulse top --demo
xpulse best-times --demo --days 90
xpulse compare --demo --period 7d
```

The same `--demo` flag works on `report`, `top`, `best-times`, and `compare`. It uses a throwaway database and ignores `--db` and `--user-id`.

## Connect the X API

Create a project and an app in the [X developer console](https://developer.x.com/). In the app's user authentication settings:

1. Turn on OAuth 2.0.
2. Choose a public client (native app, PKCE, no secret) or a confidential client (you will set `XPULSE_CLIENT_SECRET`).
3. Set the callback URL to `http://127.0.0.1:8737/callback`. The port is required. Use `127.0.0.1`, not `localhost`: a browser can resolve `localhost` to `::1`, and the listener binds `127.0.0.1` unless the URI itself is `::1`.
4. Set the app permission to Read.
5. Copy the client ID.

xpulse asks X for these scopes and no others: `tweet.read users.read offline.access`.

```bash
export XPULSE_CLIENT_ID="your-client-id"
xpulse auth login
```

A browser opens to X. After you approve, X redirects to the local callback and xpulse exchanges the code immediately (the code is short-lived). Add `--no-browser` to print the URL instead, or `--confidential` to type a client secret. The secret can also live in `XPULSE_CLIENT_SECRET`.

Check what is stored, without printing the secrets:

```bash
xpulse auth status
```

Sign out:

```bash
xpulse auth logout          # OAuth tokens
xpulse auth logout --all    # also the bearer token and client secret
```

### Where tokens live

Resolution order for each secret:

1. Environment variable
2. System keychain, if `xpulse[keyring]` imports and the backend is not a fail/null keyring
3. `~/.config/xpulse/secrets.json`, created with mode `0600`

| Secret | Environment variable |
| --- | --- |
| Access token | `XPULSE_ACCESS_TOKEN` |
| Refresh token | `XPULSE_REFRESH_TOKEN` |
| Access-token expiry (unix seconds) | `XPULSE_ACCESS_EXPIRES_AT` |
| App-only bearer token | `XPULSE_BEARER_TOKEN` |
| Client secret | `XPULSE_CLIENT_SECRET` |

`xpulse config set` refuses token keys. Client ID, timezone, database path, redirect URI, and username are ordinary settings in `~/.config/xpulse/config.json` (mode `0600`). Override the directory with `XPULSE_CONFIG_DIR`. Force the file backend with `XPULSE_SECRETS_BACKEND=file`.

X rotates refresh tokens. A later refresh response replaces the stored refresh token. Run syncs on a machine that can write that file back.

### App-only bearer token

In the app's keys, generate a bearer token. This path reads public metrics. It cannot call `/2/users/me`, and it does not receive non-public or organic metrics.

```bash
export XPULSE_BEARER_TOKEN="paste-from-the-developer-console"
xpulse sync --username your_handle
```

If `XPULSE_BEARER_TOKEN` is already set, `xpulse auth bearer` does not write it to disk. Otherwise it prompts, with no `--token` flag, so the value stays out of shell history.

A user access token is preferred when one is stored. Bearer sync is used when there is no user token.

## Sync

```bash
xpulse config set timezone America/Los_Angeles
xpulse sync
```

Sync loads your user from `/2/users/me` (or `/2/users/by/username/:username` for a bearer token). Those two calls send `user.fields` only. The only expansion they accept is `pinned_tweet_id`, and xpulse does not send tweet expansions there. It then writes a follower snapshot and pages `GET /2/users/:id/tweets`. Quotes, replies, and self-threads are kept. Plain reposts are excluded. Long text is read from `note_tweet` (or `note_post` if the API rejects the older field names). If `/tweets` returns 404, the client retries `/posts`.

Public metrics requested on the timeline: impressions, likes, reposts (`repost_count` or `retweet_count`), replies, quotes, bookmarks. Private fields (`non_public_metrics`, `organic_metrics`) are not requested on the timeline. A second lookup, by post id, asks for them only for your own posts from the last 30 days. If the API refuses those fields, that lookup retries once with public fields only.

The timeline cursor (`since_id`) advances only after the last page. `--max-posts` (default 3200, which is also the API cap) stops early without moving the cursor, so the next run can cover the gap. Pass `--full` to walk the timeline again from the newest posts. Posts from the last `--refresh-days` (default 30) are looked up again so impressions can move; each lookup adds a metric snapshot. Decay curves need those repeated snapshots.

Rate limits: xpulse sleeps for `retry-after` or until `x-rate-limit-reset`, and retries 429 and 5xx. It will not sleep longer than 15 minutes in one run. A 401 with a refresh token triggers one refresh.

The database defaults to `~/.local/share/xpulse/xpulse.sqlite3`. Override it with `--db`, `XPULSE_DB`, or `xpulse config set db_path ...`.

## Import an analytics CSV

If you do not have API access, export post analytics or account daily analytics from X and import the file. xpulse accepts the official export only. It does not scrape.

```bash
xpulse import-csv ~/Downloads/post-analytics.csv --timezone Asia/Shanghai
```

Post rows need a tweet/post id or a permalink containing `/status/<id>`, plus a time. Daily account rows need a date and no post id. Headers can say Tweet or Post, in any case, with spaces or underscores. Official exports use dates like `Wed, Dec 03, 2025`. A date with no clock time is stored as date-only: it counts for the day of week, and it is left out of hour and time-of-day stats. Re-importing a date-only row does not replace a timestamp that already came from the API, and it does not change `source` from `api` to `csv`. If every row is skipped, the command exits with an error and shows the first value it could not parse.

Component counts (likes, reposts, replies, quotes, bookmarks) are what xpulse calls engagements. The export's broader engagements column, which also includes clicks, is kept only when that breakdown is absent. `Share` is not treated as a repost. `New follows` on a post and `New follows` / `Unfollows` on a daily row are stored. Counts like `1.2K` are accepted. Re-importing the same numbers does not add a duplicate snapshot.

## Reports

```bash
xpulse report                 # last 28 days, patterns from 90 days
xpulse report --weekly        # last 7 days, patterns still from 90 days
xpulse report --days 14 --evidence-days 120 --tz Asia/Shanghai
xpulse report --output ~/xpulse-reports/latest --stdout
```

Each run writes three files:

- `report.md` — tables you can diff or paste
- `report.html` — one file, no remote JavaScript, CSS, or fonts. Heatmap, bars, and line charts are HTML and SVG. The UI is English. Post text is left as written, including Chinese.
- `report.json` — the same numbers, for your own scripts

Patterns are medians, so a couple of viral posts do not define your "best hour". Posts younger than 48 hours stay in the period totals and are left out of timing, format, topic, and outlier patterns, because impressions are still arriving. The impressions and engagement-rate change compares posts that were already at least 48 hours old in each window, and the report says how many posts are still under 48 hours. A day-and-hour cell is listed only after `--min-posts` samples (default 5) and is labeled exploratory. Recommendations prefer hour-of-day and day-of-week, which have more posts behind each number, and a seeded check that the median stays ahead in most resamples. Formats need at least 8 posts, topics at least 4, and a lift of roughly 15%.

```bash
xpulse top --metric impressions --days 90 --limit 10
xpulse top --metric engagement-rate
xpulse top --metric imp-per-follower
xpulse best-times --days 90
xpulse compare --period 7d
xpulse compare --period 2026-01-01:2026-01-07 --baseline 2025-12-01:2025-12-07
```

`--period` takes `7d` (rolling) or an inclusive `YYYY-MM-DD:YYYY-MM-DD` range in your timezone. The default baseline is the previous window of the same length.

### What the numbers mean

- **Engagements** are likes + reposts + replies + quotes + bookmarks.
- **Engagement rate** is engagements / impressions. It is empty when impressions are missing or zero.
- **Impressions per 1,000 followers** uses the latest follower snapshot at or before the post. Posts from before the first snapshot reuse that earliest count and are marked approximate. When the daily CSV has New follows and Unfollows, earlier days are reconstructed backward from that snapshot and marked approximate too. Approximate counts are stored, and they are left out of the per-follower score so an old post is not ranked against a later follower count. The report uses this score when at least half of the scored posts have an exact count. Otherwise it scores raw impressions. The basis, and how many counts are approximate, is written in the report.
- **Timing** uses your timezone (`--tz`, else `XPULSE_TIMEZONE`, else config, else the system zone, else UTC with a warning). The heatmap uses original posts that have a clock time and are at least 48 hours old. Date-only rows still count toward the day of week. The calendar day is stored as written, so a date-only post stays on that weekday when the report timezone differs from the import timezone, and the tables show the date without a made-up 00:00. Replies stay in the totals and the top-post list, because their reach depends on the post you answered.
- **Formats** can overlap: reply, quote, thread, video, image, link, long post, text. A thread row counts the opening post, not each later part. A link is an external URL. Links on x.com, twitter.com, and t.co do not count. Long means note text or more than 280 Unicode code points.
- **Topics** are hashtags plus repeated English words and Chinese, Japanese kana, Korean, and CJK Extension A phrases. A Chinese span is kept when it sits between function characters and is tighter inside than across its edges, so a fragment such as 特运营要 is dropped. Install the optional `topics` extra (`jieba`) if you want dictionary segmentation. The default install does not need it.
- **Outliers** use a robust z-score on log impressions when there are at least 12 scored posts.
- **Follower attribution** splits the change between two snapshots across the posts in that interval, by impression share. It is a timing clue, not proof that a post caused the follow.
- **Decay** is the median share of a post's highest observed impressions reached by 1, 3, 6, 12, 24, 48, 72, and 168 hours. It appears when posts have two or more impression snapshots.

### Optional language-model note

Nothing is sent unless you pass `--llm`.

```bash
export XPULSE_LLM_API_KEY="your-key"
export XPULSE_LLM_BASE_URL="https://api.x.ai/v1"   # or any OpenAI-compatible /v1
export XPULSE_LLM_MODEL="grok-3"
xpulse report --weekly --llm
```

`OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL` are the fallbacks. The default base URL is `https://api.openai.com/v1` and the default model is `gpt-4o-mini`. Before anything is sent, xpulse prints the host, the model, which environment variable supplied the key, how many posts will be labeled, and how many requests that is. It does not print the key. One request writes the summary. Further requests label posts from the report period in batches of 20, and those labels are stored on each post. The prompt forbids invented metrics and engagement manipulation. A failure is stored on the report as `llm.error` and the files are still written.

## Schedule a weekly run

```bash
xpulse cron
```

That prints a cron line, a launchd plist, and a GitHub Actions workflow. The same text is in `docs/examples/`.

Local cron or launchd is the path that works with user login, because the refresh token can be saved after X rotates it. The example uses `set -a; . ~/.config/xpulse/cron.env; set +a` so the variables are exported, and the sample file itself uses `export`. Keep that file mode `0600`. The sample keys are empty.

GitHub Actions in `docs/examples/weekly-report.yml` is for an app-only bearer token in repository secrets (`XPULSE_BEARER_TOKEN`, `XPULSE_USERNAME`, plus `XPULSE_TIMEZONE`). Keep that workflow on a private repository: the artifact contains post text, and on a public repository any signed-in GitHub user can download it. The workflow caches `~/.local/share/xpulse` so the database, `since_id`, and follower snapshots survive between Mondays. GitHub evicts a cache that has not been accessed for 7 days, so the example also runs on Thursday, restores the database, and saves it again under a new key. `restore-keys` finds the newest save. A hosted runner cannot store a rotated user refresh token by itself.

Continuous integration for this repository is `.github/workflows/ci.yml`. It runs on `master` (and on pull requests) with Python 3.11 and 3.12: ruff, pytest, and `xpulse demo`. It does not need API secrets.

## Privacy

Posts, metrics, and follower counts stay in your SQLite file. Tokens stay in the environment, the keychain, or the mode-`0600` secret file. `xpulse auth status` and `xpulse config show` print the source (`env`, `keyring`, `file`, or `missing`), not the value. Error text is redacted before it is printed. The demo dataset contains no real account, user id, or post id.

## Limits

- Official API or official CSV only.
- A user timeline returns at most about 3,200 recent posts.
- Impression fields, non-public metrics, and organic metrics depend on your access tier. Non-public metrics are for your own posts with a user token, and they are often missing on older posts.
- Bearer tokens do not provide owner metrics. Pass `--username`.
- One sync records one follower snapshot. Growth and decay get sharper after several syncs.
- Recommendations are descriptive. They are not a promise about the next post.

## Development

```bash
pip install -e ".[dev]"
ruff check .
ruff format --check .
pytest
xpulse demo --output demo-out
```

Tests use mocked HTTP responses and synthetic rows. They do not call the X API.

## License

MIT. Copyright (c) 2026 taka5986. See [LICENSE](LICENSE).

---

## 中文说明

xpulse 是给 X 创作者用的本地分析工具。它回答的问题是：哪些话题、哪些时间、哪些形式，确实让你的触达相对关注者规模在增长。

数据只来自官方渠道：X API v2，或 X 官方导出的分析 CSV。程序只读，申请的权限是 `tweet.read users.read offline.access`。它不会发帖、点赞、转发、回复、关注或收藏。

GitHub 的默认分支是 `master`：

```bash
git clone https://github.com/taka5986/xpulse
```

报告界面是英文。帖子原文按原样保留，中文不会被翻译或改写。

### 安装

需要 Python 3.11 或更高版本。

```bash
pipx install git+https://github.com/taka5986/xpulse.git@master
```

或：

```bash
uv tool install git+https://github.com/taka5986/xpulse.git@master
```

在源码目录里：

```bash
pip install .
```

运行时依赖只有 `httpx`。如果希望把令牌放进系统钥匙串，再装可选依赖：`pip install "xpulse[keyring]"`。

### 没有 API 时先看演示

```bash
xpulse demo
```

命令在 `./xpulse-demo/` 写出 `report.md`、`report.html`、`report.json`。不联网，不需要凭证。演示账号是 `demo_creator`，时区默认是 `America/Los_Angeles`，帖子链接指向 `example.com`，不是真实帖子。

```bash
xpulse top --demo
xpulse best-times --demo --days 90
xpulse compare --demo --period 7d
```

`--demo` 也可以加在 `report`、`top`、`best-times`、`compare` 上。它使用临时数据库，不能同时再传 `--db` 或 `--user-id`。

下面是一次真实的 `xpulse demo` 输出节选（窗口会随当前时间滚动，所以你自己跑出来的数字会不一样）。这是合成数据，不是某个 X 账号。

```text
Account: demo_creator
Period: 2026-11-28 → 2026-12-05 (America/Los_Angeles)
Posts 17 · impressions 3,325 · ER 3.2% · followers +22

建议（证据窗口为最近 90 天，186 条帖，173 条原创）：
- 原创帖在周三 21:00、周二 21:00、周四 12:00 高于你自己的中位数（约 +108% / +101% / +81%）
- 傍晚 18:00–21:59 的中位数比其他时段高约 27%
- 视频、串帖开头、图片高于没有该标签的帖（约 +159% / +159% / +151%）
- 回复和外部链接偏低（约 -79% / -61%）
- 周五 17:00、周一 09:00 明显低于中位数

表现较好的小时（按每 1000 名关注者的曝光中位数）：
周三 21:00   8 条   +108%
周二 21:00   6 条   +101%
周四 12:00   8 条   +81%

话题标签：#writing、#buildinpublic、#周记、#写作节奏、#linkdump
```

HTML 文件可以离线打开。热力图、条形和折线都画在文件里面，不会去加载外部脚本或字体。

### 配置 X API

打开 [X 开发者控制台](https://developer.x.com/)，创建一个 Project 和一个 App。然后在该应用的 User authentication settings 里：

1. 打开 OAuth 2.0。
2. 应用类型二选一。公开客户端（Native App，使用 PKCE，没有 client secret）最省事。机密客户端需要再设置 `XPULSE_CLIENT_SECRET`。
3. Callback URL / Redirect URI 填 `http://127.0.0.1:8737/callback`。必须是本机地址，而且必须带端口。请写 `127.0.0.1`，不要写 `localhost`：浏览器可能把 `localhost` 解析成 `::1`，而监听默认绑在 `127.0.0.1`。
4. 权限选 Read（只读）。
5. 复制 Client ID。

xpulse 只会向 X 请求这三个 scope：`tweet.read users.read offline.access`。

```bash
export XPULSE_CLIENT_ID="你的-client-id"
xpulse auth login
```

浏览器会打开 X 的授权页。你同意之后，X 跳回本机回调，程序立刻用授权码换访问令牌（授权码大约几十秒就失效）。`--no-browser` 只打印链接，由你自己打开。`--confidential` 会提示输入 client secret。secret 也可以放在环境变量 `XPULSE_CLIENT_SECRET` 里。

查看是否已经登录（只显示密钥放在哪里，不显示密钥本身）：

```bash
xpulse auth status
```

退出：

```bash
xpulse auth logout
xpulse auth logout --all
```

令牌的查找顺序是：环境变量，然后系统钥匙串（安装了 keyring 且后端可用时），最后是 `~/.config/xpulse/secrets.json`（文件权限 `0600`）。

| 内容 | 环境变量 |
| --- | --- |
| 访问令牌 | `XPULSE_ACCESS_TOKEN` |
| 刷新令牌 | `XPULSE_REFRESH_TOKEN` |
| 访问令牌过期时间（Unix 秒） | `XPULSE_ACCESS_EXPIRES_AT` |
| 应用级 Bearer | `XPULSE_BEARER_TOKEN` |
| Client secret | `XPULSE_CLIENT_SECRET` |

`xpulse config set` 拒绝写入任何令牌。时区、数据库路径、client id、回调地址、用户名写在 `~/.config/xpulse/config.json`。目录可以用 `XPULSE_CONFIG_DIR` 改掉。只要文件、不要钥匙串时，设置 `XPULSE_SECRETS_BACKEND=file`。

X 会轮换 refresh token。新的 refresh token 会写回本地。所以用户登录的定时任务要跑在你自己的电脑上，托管的 CI 机器保存不了轮换后的令牌。

#### 只用 Bearer（没有用户登录）

在应用的密钥页生成 Bearer Token。这条路径只能读公开指标，不能调用 `/2/users/me`，也拿不到 non-public / organic 指标。

```bash
export XPULSE_BEARER_TOKEN="从开发者控制台复制"
xpulse sync --username 你的用户名
```

如果环境变量已经设置，`xpulse auth bearer` 不会再把令牌写进磁盘。否则它会用提示输入，没有 `--token` 参数，避免进 shell 历史。

本地已经有用户访问令牌时，同步优先用用户令牌。

### 同步自己的帖子

```bash
xpulse config set timezone Asia/Shanghai
xpulse sync
```

同步会读取你的账号（用户令牌走 `/2/users/me`，Bearer 走 `/2/users/by/username/:username`）。这两个接口只发送 `user.fields`。它们只接受 `pinned_tweet_id` 这一种 expansion，xpulse 不会在这里发送推文字段。然后记一次关注者快照，再翻页拉取 `GET /2/users/:id/tweets`。回复、引用、自己的串帖都会留下。纯转发默认排除。长文从 `note_tweet` 读取；如果接口不再接受旧字段名，客户端会改用 `note_post` 和 `/posts` 路径再试一次。

时间线只请求公开指标：曝光、点赞、转发（`repost_count` 或 `retweet_count`）、回复、引用、书签。`non_public_metrics` 和 `organic_metrics` 不放在时间线请求里。第二次按帖子 id 查询时，只对你自己最近 30 天的帖子请求这些私有字段。接口拒绝时，那一次查询去掉私有字段再试一次。

增量游标 `since_id` 只在翻页全部完成时前移。`--max-posts` 默认 3200，这也是接口本身的上限。提前停下时游标不动，下次可以补上缺口。`--full` 会从最新帖重新走一遍时间线。最近 `--refresh-days`（默认 30）天的帖会再查一次，好让曝光数字更新；每次查询多存一张指标快照。衰减曲线需要同一条帖子的多次快照。

遇到限流时，程序按 `retry-after` 或 `x-rate-limit-reset` 等待，并重试 429 和 5xx。单次运行最多睡 15 分钟，超过就停下来，等你稍后再跑。用户令牌返回 401 时会刷新一次。

数据库默认在 `~/.local/share/xpulse/xpulse.sqlite3`。可以用 `--db`、`XPULSE_DB`，或 `xpulse config set db_path ...`。

曝光、非公开指标和 organic 指标是否返回，取决于你的 API 权限等级。非公开指标只属于你自己的帖子，而且经常只覆盖较近的帖。接口没给的字段就空着，报告不会把空值当成 0 来除。

### 导入官方 CSV

没有 API 权限时，从 X 导出帖子分析或账号按日分析，再导入。程序只认这种官方导出，不会去爬页面。

```bash
xpulse import-csv ~/Downloads/post-analytics.csv --timezone Asia/Shanghai
```

帖子表需要帖子 id，或带 `/status/数字` 的链接，再加上时间。账号按日表需要日期，且没有帖子 id。表头可以是 Tweet 或 Post，大小写不限，空格和下划线都可以。官方导出的日期形如 `Wed, Dec 03, 2025`。只有日期、没有钟点的行记为 date-only：会计入星期几，不会计入小时和时段。用这种行再次导入时，不会覆盖 API 已经记下的具体时间，也不会把 `source` 从 `api` 改成 `csv`。如果每一行都被跳过，命令会报错，并给出第一个无法解析的值。

互动数优先用点赞、转发、回复、引用、书签相加。导出文件里那个更宽的 engagements 列通常还包含点击，只有在没有分项时才拿来用。`Share` 不当成转发。帖子上的 `New follows`，以及按日表里的 `New follows` / `Unfollows`，都会保存。`1.2K` 这种写法可以识别。同一组数字再导入一次，不会多写一张快照。

### 报告和其他命令

```bash
xpulse report                  # 最近 28 天的结果，规律用最近 90 天
xpulse report --weekly         # 最近 7 天，规律仍用 90 天
xpulse report --days 14 --evidence-days 120 --tz Asia/Shanghai
xpulse report --output ~/xpulse-reports/latest --stdout
```

每次写出三份文件：`report.md`、`report.html`、`report.json`。

规律用中位数，避免几条爆款决定“最佳小时”。不满 48 小时的帖子仍计入本期总量，但不进入时段、形式、话题和异常值，因为曝光还在增长。曝光和互动率的环比只比较每个窗口里已经满 48 小时的帖子，报告会写明还有多少帖子不满 48 小时。某个“星期几 × 小时”的格子至少要有 `--min-posts` 条（默认 5）才会列出来，并标明这是探索性的小样本。建议优先看“一天中的小时”和“星期几”。形式至少 8 条，话题至少 4 条，相对其余帖子大约高出或低出 15%。

```bash
xpulse top --metric impressions --days 90 --limit 10
xpulse top --metric engagement-rate
xpulse top --metric imp-per-follower
xpulse best-times --days 90
xpulse compare --period 7d
xpulse compare --period 2026-01-01:2026-01-07 --baseline 2025-12-01:2025-12-07
```

`--period` 可以是 `7d` 这种滚动窗口，也可以是时区里的闭区间日期 `YYYY-MM-DD:YYYY-MM-DD`。不写 `--baseline` 时，对比的是同样长度的上一段。

指标含义：

- 互动 = 点赞 + 转发 + 回复 + 引用 + 书签。
- 互动率 = 互动 / 曝光。曝光缺失或为 0 时，互动率留空。
- 每 1000 关注者曝光 = 曝光 / 发帖时（或之前最近一次）的关注者数 × 1000。第一次快照之前的帖子会借用最早的那次计数，并标成近似。按日 CSV 里有 New follows 和 Unfollows 时，会从那次快照往回推算更早的天数，同样标成近似。近似计数会留下，但不进入每千粉分数，避免旧帖拿后来的关注者数来打分。至少一半计分帖子有精确计数时，报告用这个分数，否则用原始曝光。报告会写明依据，以及有多少计数是近似的。
- 时间按你的时区计算（`--tz`，否则 `XPULSE_TIMEZONE`，否则配置，否则系统时区，再否则 UTC 并给出警告）。热力图只用有钟点、且已满 48 小时的原创帖。只有日期的行仍计入星期几。日历日期按导出原文保存，所以导入时区和报告时区不同时，星期几也不会被挪到前一天，表格里只显示日期，不会补一个并不存在的 00:00。回复仍计入总量和热帖列表。
- 形式可以叠加：回复、引用、串帖、视频、图片、外链、长文、纯文字。串帖只统计开头那一条。x.com、twitter.com、t.co 上的链接不算外链。长文指 note 正文，或超过 280 个 Unicode 码位。
- 话题来自话题标签、重复的英文词，以及中文、日文假名、韩文和 CJK 扩展 A 的短语。中文片段要落在虚词边界上，并且内部比边界两侧更紧密，才会留下，所以像“特运营要”这样的碎片不会出现。需要词典分词时可以安装可选的 `topics` 扩展（jieba）。默认安装不依赖它。
- 异常值在至少 12 条有分数的帖子上，对曝光的对数做稳健 z 分数。
- 关注者归因把两次快照之间的涨跌，按曝光占比分到这段时间发出的帖子上。这只说明时间上挨在一起，不能证明是某条帖子带来的关注。
- 衰减曲线是：到 1、3、6、12、24、48、72、168 小时时，曝光达到该帖已观察到的最高曝光的比例（取中位数）。同一条帖子至少要有两次曝光记录。

### 可选的语言模型摘要

只有加上 `--llm` 才会把报告摘要（含帖子原文）发给模型。密钥来自环境变量，不会写进报告。

```bash
export XPULSE_LLM_API_KEY="你的密钥"
export XPULSE_LLM_BASE_URL="https://api.x.ai/v1"
export XPULSE_LLM_MODEL="grok-3"
xpulse report --weekly --llm
```

也认 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`。不设置地址时默认 `https://api.openai.com/v1`，不设置模型时默认 `gpt-4o-mini`。真正发送之前，程序会在终端打印主机名、模型、密钥来自哪个环境变量、将要标注多少条帖子，以及一共多少次请求，但不会打印密钥本身。一次请求写摘要，其余请求按每批 20 条给报告期内的帖子打标签，标签记在对应帖子上。提示词要求模型不得编造指标，也不得建议刷量、互关或自动点赞。调用失败时，报告里的 `llm.error` 会记下原因，Markdown、HTML、JSON 仍然会写出。

### 每周自动跑

```bash
xpulse cron
```

会打印 cron、macOS launchd 和 GitHub Actions 三份例子，文件也在 `docs/examples/`。

用户登录适合放在你自己的电脑上（cron 或 launchd），因为 refresh token 轮换后要能写回本地。例子用 `set -a; . ~/.config/xpulse/cron.env; set +a` 把变量导出，样例文件里的键也带 `export`。请把这份文件的权限设成 `0600`。仓库里的例子是空的键名，不要把填好的文件提交上去。

`docs/examples/weekly-report.yml` 适合只有 Bearer 的情况。把 `XPULSE_BEARER_TOKEN`、`XPULSE_USERNAME`、`XPULSE_TIMEZONE` 放进仓库 Secrets。请把这个工作流放在私有仓库：产物里有帖子原文，公开仓库的产物任何已登录的 GitHub 用户都能下载。工作流会缓存 `~/.local/share/xpulse`，这样数据库、`since_id` 和关注者快照能留到下一周。GitHub 会清掉 7 天没有被访问的缓存，所以例子在周四也会跑一次：只恢复数据库并换一个新的缓存键再存回去，不上传报告。`restore-keys` 会找到最近一次保存。不要把用户 refresh token 放进托管的 GitHub Actions，除非你另外有地方保存轮换后的新令牌。

本仓库自己的 CI 是 `.github/workflows/ci.yml`，在 `master` 上用 Python 3.11 和 3.12 跑 ruff、pytest 和 `xpulse demo`，不需要 API 密钥。

### 隐私和限制

帖子、指标和关注者数量都在你的 SQLite 里。令牌在环境变量、钥匙串或 `0600` 的秘密文件里。`xpulse auth status` 和 `xpulse config show` 只打印来源（`env`、`keyring`、`file` 或 `missing`）。报错在打印前会抹掉令牌。演示数据里没有真实账号、用户 id 或帖子 id。

- 只要官方 API 或官方 CSV。
- 用户时间线大约最多返回最近 3200 条。
- 曝光和非公开指标取决于权限等级。Bearer 没有主人视角的指标，同步时要加 `--username`。
- 一次同步只记一个关注者快照。多同步几次，增长和衰减才看得清。
- 建议描述的是你已经发出的帖子，不是对下一条帖子的保证。
