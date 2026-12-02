# Automation Setup (macOS launchd)

How to run the AutoTailor watcher on a schedule in the background on macOS.

`launchd` is preferred over `cron` on macOS: if the Mac is asleep at a scheduled time, the job runs as soon as it wakes, and it runs inside your login session.

---

## 1. The runner

`run.sh` is the entry point. With no arguments it does a normal run (`--limit 75 --max-delivered 7 --max-per-day 14`) and appends output to `data/cron.log`. It wraps the run in `caffeinate` so the Mac doesn't sleep mid-run.

```bash
chmod +x run.sh
./run.sh help      # all commands and options
```

---

## 2. LaunchAgent

`run.sh status` looks for a job labelled `com.<your macOS username>.autotailor` (set `AUTOTAILOR_LABEL` to use another label). Create `~/Library/LaunchAgents/com.<your username>.autotailor.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.YOUR_USERNAME.autotailor</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <!-- Absolute path to run.sh in your clone -->
        <string>/Users/YOUR_USERNAME/path/to/autotailor/run.sh</string>
    </array>
    <key>StartCalendarInterval</key>
    <array>
        <!-- Every day at 10:00 and 22:00. Add a Weekday key to limit days. -->
        <dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>22</integer><key>Minute</key><integer>0</integer></dict>
    </array>
    <key>StandardOutPath</key>
    <string>/tmp/autotailor_launchd.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/autotailor_launchd.err</string>
</dict>
</plist>
```

**Schedule**: 10:00 AM and 10:00 PM every day. `run.sh` caps each run at 7 resumes and each calendar day at 14 (tracked in `data/watch_state.json`, so extra manual runs can't exceed it).

---

## 3. Load, check, unload

```bash
# Load (or reload after editing the plist)
launchctl bootout  gui/$(id -u) ~/Library/LaunchAgents/com.$(id -un).autotailor.plist 2>/dev/null
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.$(id -un).autotailor.plist

# Is it loaded, when does it run, what did the last run do?
./run.sh status

# Run once now, watching the output
./run.sh live

# Unload
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.$(id -un).autotailor.plist
```

---

## 4. Logs and reports

```bash
./run.sh logs      # follow data/cron.log
./run.sh report    # last run: counts per source, rejection reasons, ranked shortlist
```

launchd's own output goes to `/tmp/autotailor_launchd.log` and `.err` (useful if a run never starts).
