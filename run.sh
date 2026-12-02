#!/bin/bash
# AutoTailor automated job watcher.
# launchd runs this with no arguments at 10:00 and 22:00 every day (see docs/automation.md).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
[ -f "$PYTHON_BIN" ] || PYTHON_BIN="python3"
LOG="$SCRIPT_DIR/data/cron.log"
# launchd job label; set AUTOTAILOR_LABEL if you named your plist differently.
LABEL="${AUTOTAILOR_LABEL:-com.$(id -un).autotailor}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

usage() {
    cat <<'HELP'
AutoTailor watcher: finds new jobs, tailors a resume for each, posts them to Discord.

Usage: ./run.sh [command] [options]

Commands
  (none)            Normal scheduled run (7 resumes max), output appended to data/cron.log
  live              Same run, but printed to this terminal as well as the log
  status            Show the launchd schedule and the last run's report
  report            Print data/last_run_report.txt (sources, rejections, shortlist with scores)
  logs              Follow data/cron.log (Ctrl-C to stop)
  help              Show this menu

Options (passed through to src.main)
  --dry-run         Fetch, filter and score, but send nothing and save no state
  --limit N         New listings to consider (default 75)
  --max-scored N    How many of those get their JD fetched and scored (default 40)
  --max-delivered N Resumes per run (default 7)
  --max-per-day N   Resumes per calendar day across runs (default 14)
  --min-fit N       Fit cutoff 0-100 (default 60, or MIN_FIT_SCORE in .env)
  --gemini          Also ask Gemini to classify relevance (off by default)
  --source NAME     One feed: simplify, speedyapply_ai, zapply_ds, smartrecruiters, raydar,
                    company_boards (or just greenhouse / lever / ashby)

Examples
  ./run.sh live --dry-run          see what the next run would pick up
  ./run.sh live --source simplify  real run against one feed, watching the output
  ./run.sh status

Schedule: every day at 10:00 and 22:00 (max 7 per run, 14 per day).
Companies read directly: config/companies.yaml. Feeds and filters: config/job_search.yaml.
Resume-only runs for a single job: ./manual.sh help
HELP
}

summary() {
    echo "Schedule:"
    if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
        /usr/libexec/PlistBuddy -c "Print :StartCalendarInterval" "$PLIST" 2>/dev/null \
            | awk '/Hour/{h=$3} /Minute/{m=$3} /}/{if(h!=""){printf "  every day at %02d:%02d\n", h, m; h=""}}'
    else
        echo "  NOT LOADED. Load it with: launchctl bootstrap gui/$(id -u) $PLIST"
    fi
    echo
    REPORT="$SCRIPT_DIR/data/last_run_report.txt"
    if [ -f "$REPORT" ]; then
        echo "Last run (full report: ./run.sh report):"
        sed -n '1,/^Shortlist/p' "$REPORT" | sed '$d' | sed 's/^/  /'
    else
        echo "No run report yet (data/last_run_report.txt is written at the end of each run)."
    fi
}

case "$1" in
    help|-h|--help) usage; exit 0 ;;
    status) summary; exit 0 ;;
    report) cat "$SCRIPT_DIR/data/last_run_report.txt" 2>/dev/null || echo "No report yet."; exit 0 ;;
    logs) touch "$LOG"; exec tail -f "$LOG" ;;
    live) shift; caffeinate -dimsu "$PYTHON_BIN" -m src.main --limit 75 --max-delivered 7 --max-per-day 14 "$@" 2>&1 | tee -a "$LOG"; exit "${PIPESTATUS[0]}" ;;
esac

caffeinate -dimsu "$PYTHON_BIN" -m src.main --limit 75 --max-delivered 7 --max-per-day 14 "$@" >> "$LOG" 2>&1
