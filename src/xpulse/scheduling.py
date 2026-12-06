"""Scheduling snippets for a weekly sync and report.

The supported unattended path is a machine you control, where the refresh token
can rotate inside the local secret file. GitHub Actions is documented for an
app-only bearer token because a hosted runner cannot update a rotated refresh
token by itself.
"""

from __future__ import annotations

CRON_ENV_EXAMPLE = """# Copy to ~/.config/xpulse/cron.env and run: chmod 600 ~/.config/xpulse/cron.env
# Do not commit the copy that contains real credentials.
# `export` is required. A plain KEY=value file is not visible to xpulse.
export XPULSE_CLIENT_ID=
export XPULSE_CLIENT_SECRET=
# App-only alternative. Non-public metrics will be unavailable.
# export XPULSE_BEARER_TOKEN=
# export XPULSE_USERNAME=
export XPULSE_TIMEZONE=America/Los_Angeles
# Optional, only if you also pass --llm
# export XPULSE_LLM_API_KEY=
# export XPULSE_LLM_BASE_URL=https://api.x.ai/v1
# export XPULSE_LLM_MODEL=
"""

LAUNCHD_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.xpulse.weekly</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-lc</string>
    <string>set -a; . "$HOME/.config/xpulse/cron.env"; set +a; xpulse sync &amp;&amp; xpulse report --weekly --output "$HOME/xpulse-reports/latest"</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key>
    <integer>1</integer>
    <key>Hour</key>
    <integer>8</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>/tmp/xpulse.out.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/xpulse.err.log</string>
</dict>
</plist>
"""

GHA_WORKFLOW = """name: xpulse weekly report

# Keep this workflow on a private repository. The uploaded report contains post text,
# and on a public repository any signed-in GitHub user can download Actions artifacts.
# App-only bearer token. Organic and non-public metrics are not available this way.
# Prefer launchd or cron on your own machine when you need user-context metrics,
# because X rotates refresh tokens and this workflow cannot write the new token back.
# actions/cache keeps the SQLite file, so since_id, follower snapshots, and the
# previous period survive from one Monday to the next. A fresh runner would not.
# GitHub evicts a cache that has not been accessed for 7 days. A Monday-only
# job sits on that boundary, so this workflow also runs on Thursday, restores
# the cache, and saves it again under a new key. That access keeps the database
# inside the 7-day window. restore-keys still finds the newest Monday or Thursday save.

on:
  schedule:
    - cron: "0 16 * * 1" # Monday 16:00 UTC. The weekly report.
    - cron: "0 16 * * 4" # Thursday 16:00 UTC. Touch the cache before the 7-day eviction.
  workflow_dispatch:

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Restore the local database
        uses: actions/cache@v4
        with:
          path: ~/.local/share/xpulse
          key: xpulse-db-${{ github.repository }}-${{ github.run_id }}
          restore-keys: |
            xpulse-db-${{ github.repository }}-
      - name: Install xpulse from this checkout
        run: python -m pip install .
      - name: Sync and write the weekly report
        if: github.event_name == 'workflow_dispatch' || github.event.schedule == '0 16 * * 1'
        env:
          XPULSE_BEARER_TOKEN: ${{ secrets.XPULSE_BEARER_TOKEN }}
          XPULSE_USERNAME: ${{ secrets.XPULSE_USERNAME }}
          XPULSE_TIMEZONE: America/Los_Angeles
        run: |
          xpulse sync --username "$XPULSE_USERNAME"
          xpulse report --weekly --output report
      - name: Touch the database so the cache is not evicted
        if: github.event.schedule == '0 16 * * 4'
        run: |
          if [ ! -s "$HOME/.local/share/xpulse/xpulse.sqlite3" ]; then
            echo "No database in the cache yet. The next Monday run syncs from scratch."
            exit 0
          fi
          echo "Restored the database. Saving it again keeps it inside the 7-day cache window."
      - uses: actions/upload-artifact@v4
        if: github.event_name == 'workflow_dispatch' || github.event.schedule == '0 16 * * 1'
        with:
          name: xpulse-weekly
          path: report/
"""


def cron_text() -> str:
    return f"""xpulse weekly schedule

Run the sync and the report on a computer you control. `xpulse auth login`
stores the refresh token locally (mode 0600 file, or the system keychain if
you installed the optional keyring extra). X rotates refresh tokens. A local
job can save the new one. A GitHub-hosted runner cannot.

1. Cron
   Copy the env file, fill it in, and chmod 600 it. The example keys are empty
   on purpose.

   crontab -e
   0 8 * * 1 set -a; . "$HOME/.config/xpulse/cron.env"; set +a; xpulse sync && xpulse report --weekly --output "$HOME/xpulse-reports/$(date +\\%Y-\\%m-\\%d)"

2. macOS launchd
   Save the plist as ~/Library/LaunchAgents/com.xpulse.weekly.plist
   launchctl load ~/Library/LaunchAgents/com.xpulse.weekly.plist
   Weekday 1 is Monday. The job reads the same cron.env file.

3. GitHub Actions
   Use an app-only bearer token in repository secrets. Do not put a user
   refresh token in a hosted workflow unless you have a separate way to store
   the rotated token. Keep the repository private: the artifact contains post
   text. The workflow caches ~/.local/share/xpulse so the database, since_id,
   and follower snapshots survive between runs. GitHub drops a cache that is
   unused for 7 days, so the example also runs on Thursday and saves the
   database again. The key includes the run id, and restore-keys finds the
   newest save for this repository.

--- ~/.config/xpulse/cron.env.example ---
{CRON_ENV_EXAMPLE}
--- ~/Library/LaunchAgents/com.xpulse.weekly.plist ---
{LAUNCHD_PLIST}
--- .github/workflows/xpulse-weekly.yml ---
{GHA_WORKFLOW}
"""
