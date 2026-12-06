"""Scheduling snippets for a weekly sync and report.

The supported unattended path is a machine you control, where the refresh token
can rotate inside the local secret file. GitHub Actions is documented for an
app-only bearer token because a hosted runner cannot update a rotated refresh
token by itself.
"""

from __future__ import annotations

CRON_ENV_EXAMPLE = """# Copy to ~/.config/xpulse/cron.env and run: chmod 600 ~/.config/xpulse/cron.env
# Do not commit the copy that contains real credentials.
XPULSE_CLIENT_ID=
XPULSE_CLIENT_SECRET=
# App-only alternative. Non-public metrics will be unavailable.
# XPULSE_BEARER_TOKEN=
# XPULSE_USERNAME=
XPULSE_TIMEZONE=America/Los_Angeles
# Optional, only if you also pass --llm
# XPULSE_LLM_API_KEY=
# XPULSE_LLM_BASE_URL=https://api.x.ai/v1
# XPULSE_LLM_MODEL=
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
    <string>. "$HOME/.config/xpulse/cron.env" &amp;&amp; xpulse sync &amp;&amp; xpulse report --weekly --output "$HOME/xpulse-reports/latest"</string>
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

# App-only bearer token. Organic and non-public metrics are not available this way.
# Prefer launchd or cron on your own machine when you need user-context metrics,
# because X rotates refresh tokens and this workflow cannot write the new token back.

on:
  schedule:
    - cron: "0 16 * * 1" # Monday 16:00 UTC. Change it to your morning.
  workflow_dispatch:

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Install xpulse from this checkout
        run: python -m pip install .
      - name: Sync and write the weekly report
        env:
          XPULSE_BEARER_TOKEN: ${{ secrets.XPULSE_BEARER_TOKEN }}
          XPULSE_USERNAME: ${{ secrets.XPULSE_USERNAME }}
          XPULSE_TIMEZONE: America/Los_Angeles
        run: |
          xpulse sync --username "$XPULSE_USERNAME"
          xpulse report --weekly --output report
      - uses: actions/upload-artifact@v4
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
   0 8 * * 1 . "$HOME/.config/xpulse/cron.env" && xpulse sync && xpulse report --weekly --output "$HOME/xpulse-reports/$(date +\\%Y-\\%m-\\%d)"

2. macOS launchd
   Save the plist as ~/Library/LaunchAgents/com.xpulse.weekly.plist
   launchctl load ~/Library/LaunchAgents/com.xpulse.weekly.plist
   Weekday 1 is Monday. The job reads the same cron.env file.

3. GitHub Actions
   Use an app-only bearer token in repository secrets. Do not put a user
   refresh token in a hosted workflow unless you have a separate way to store
   the rotated token. The workflow installs xpulse from the checkout and
   uploads report.md, report.html, and report.json.

--- ~/.config/xpulse/cron.env.example ---
{CRON_ENV_EXAMPLE}
--- ~/Library/LaunchAgents/com.xpulse.weekly.plist ---
{LAUNCHD_PLIST}
--- .github/workflows/xpulse-weekly.yml ---
{GHA_WORKFLOW}
"""
