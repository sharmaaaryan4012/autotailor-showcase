#!/bin/bash
set -e

# Navigate to project root
cd "$(dirname "$0")"

PYTHON_BIN=".venv/bin/python"
[ -f "$PYTHON_BIN" ] || PYTHON_BIN="python3"

usage() {
    cat <<'HELP'
AutoTailor manual: tailor one resume (or a folder of them) for a job description.

Usage: ./manual.sh [input_file] [options]
       input_file defaults to manual_input.txt

Headers you can put at the top of the input file (all optional), then --- and the JD:
  Company:          Acme                 (used for the file name and Discord)
  Role:             ML Engineer
  Projects:         Sightline, LEDGERFLOW  1 to 3 projects (IDs or names) to force onto the resume
  Skills:           Swift, Go            skills to put first (must be in config/skills.yaml)
  Exclude Projects: PacketLens           keep off this resume
  Exclude Skills:   R
  Project Count:    2 or 3               3 = 4+3+2 bullets (default, fills the page), 2 = 4+4
  Order:            relevance or recent  best match first (default) or newest first
  Track:            ai or ds             only changes the certifications line
  URL:              https://...          apply link for Discord

Commands
  help              Show this menu
  list              Valid project IDs and skills
  check             Validate your config: YAML files agree, base resume slots, every bullet
                    on one line, every project combination fits one page. Run after any edit.

Options
  --dry-run         Show the picks and reasons, no PDF
  --no-discord      Make the PDF but don't post it
  --no-llm          Never call Gemini (it's only used to guess a blank Company/Role)
  --batch DIR       One PDF + report for every .txt in DIR
  -o PATH           Write the PDF somewhere specific
  --projects, --skills, --exclude-projects, --exclude-skills, --project-count, --order, --track
                    Same as the headers, from the command line

Output: data/output/<Company>_<Role>_<date>.pdf plus a .report.txt (picks, gaps, ATS read-back)

Examples
  ./manual.sh --dry-run
  ./manual.sh --no-discord
  ./manual.sh jobs/acme.txt --projects sightline,ledgerflow
  ./manual.sh --batch jobs/ --no-discord
HELP
}

case "$1" in
    help|-h|--help) usage; exit 0 ;;
    list|--list) exec "$PYTHON_BIN" -m src.manual --list ;;
    check|--check) exec "$PYTHON_BIN" -m src.ai_tailor.doctor ;;
esac

if [ "$1" = "--batch" ]; then
    exec "$PYTHON_BIN" -m src.manual "$@"
fi

# Usage: ./manual.sh [input_file] [extra flags, e.g. --dry-run --no-discord]
INPUT_FILE="manual_input.txt"
if [ -n "$1" ] && [ "${1#-}" = "$1" ]; then
    INPUT_FILE="$1"
    shift
fi

if [ ! -f "$INPUT_FILE" ]; then
    echo "[AutoTailor] Error: Input file '$INPUT_FILE' not found."
    echo "Creating a template '$INPUT_FILE' for you..."
    cp manual_input.example.txt "$INPUT_FILE"
    echo "Template created at '$INPUT_FILE'. Paste your job description and re-run ./manual.sh"
    exit 1
fi

echo "[AutoTailor] Processing manual job from '$INPUT_FILE'..."

"$PYTHON_BIN" -m src.manual --from-file "$INPUT_FILE" "$@"
