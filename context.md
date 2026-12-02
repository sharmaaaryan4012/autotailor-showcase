# Agent Context: AutoTailor

Read this whole file before running, debugging, customizing or changing anything in this repo. It is written for coding agents (Claude Code, Antigravity, Cursor, Copilot, Gemini CLI) helping someone set up AutoTailor for themselves or keep it running.

## What AutoTailor does
Two entry points sharing one deterministic resume engine:
1. **Watcher** (`./run.sh` -> `src/main.py`): twice a day it pulls new-grad listings from job feeds and from company job boards, filters and scores them, tailors a one-page resume for the best ones and posts each PDF to Discord.
2. **Manual** (`./manual.sh` -> `src/manual.py`): the user pastes a job description into `manual_input.txt` and gets a tailored PDF plus a report explaining every choice.

**No LLM decides anything on the resume.** Skills come only from `config/skills.yaml`, bullets only from `config/projects.yaml` and the user's base resume. Job selection is rule-based too. Gemini is optional: `--gemini` adds an extra relevance check, and manual runs use it only to guess a blank Company/Role for the file name.

## The repo ships a SAMPLE candidate
Everything in `config/skills.yaml`, `config/projects.yaml`, `config/experience.yaml` and `data/base_resumes/template_master.md` describes a fictional "John Doe". A user customizing AutoTailor replaces all of it with their own content. The same sample lives in `tests/fixtures/`, where the engine tests use it; **never edit the fixtures to match the user's config**.

## Helping someone customize it (do these in order)
1. **Environment**: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m playwright install chromium`. `cp .env.example .env` and add `DISCORD_WEBHOOK_URL` (optional; without it PDFs are saved locally). `GEMINI_API_KEY` is optional.
2. **Profile**: `cp config/candidate_profile.example.yaml config/candidate_profile.yaml`; fill in name, contact, schools. Any key there can be used as `{{ key }}` in the base resume.
3. **Base resume**: `cp data/base_resumes/template_master.md data/base_resumes/base_master.md` and rewrite education and experience with the user's real content. Keep every `<!-- ID: ... -->` comment:
   - `SKILLS_LANG`, `SKILLS_SWE`, `SKILLS_AI_ML`, `SKILLS_CERT`, `PROJECTS_START` are slots the builder fills; leave their content as-is.
   - Each experience bullet gets an ID `<ROLE>_<n>` (e.g. `ACME_01`); the role IDs go in `experience_roles` in `skills.yaml`.
4. **Projects** (`config/projects.yaml`): per project a `header` (name | link, dates), exactly 4 bullets in `bullets_4`, hand-picked `bullets_3` and `bullets_2` subsets, `skills`, `topics`, and `bullet_tags` (one list per bullet). **Each bullet must fit on one line** (roughly 100-115 characters). Use only facts the user gives you; never invent numbers.
5. **Skills** (`config/skills.yaml`): every skill the user can honestly claim, each with `row`, optional `aliases`, and `evidence` (project IDs, role IDs, or `BASE`). Set the three `rows` (`always`, `default`, `max_chars`), `certifications` per track, and `not_claimed` (tools they don't have, for the gap report). Add `topics` that describe their project areas.
6. **Experience tags** (`config/experience.yaml`): tags per experience bullet ID. Optional but improves ordering.
7. **Validate**: `./manual.sh check`. Fix everything it lists. Then `./manual.sh examples/sample_jd.txt --dry-run --no-llm` and a real render with `--no-discord`.
8. **Job search**: edit `config/companies.yaml` (Greenhouse / Lever / Ashby board IDs) and `config/job_search.yaml` (`eligibility.needs_visa_sponsorship`, `reject_clearance_roles`, `excluded_companies`, feeds). Try `./run.sh live --dry-run` and read `./run.sh report`.
9. **Schedule**: follow `docs/automation.md` (launchd plist labelled `com.<username>.autotailor`).

## How to run it

| Task | Command |
| :--- | :--- |
| Help menus | `./run.sh help`, `./manual.sh help` |
| Validate config after any edit | `./manual.sh check` |
| Valid project IDs and skills | `./manual.sh list` |
| Tailor for one JD | headers + JD in `manual_input.txt`, then `./manual.sh` |
| See picks without a PDF | `./manual.sh --dry-run` |
| A folder of JDs | `./manual.sh --batch jobs/ --no-discord` |
| Is the schedule loaded? Last run? | `./run.sh status`, full shortlist: `./run.sh report` |
| Watcher test, no side effects | `./run.sh live --dry-run` |
| Real watcher run, visible | `./run.sh live` |
| Tests | `.venv/bin/python -m pytest -q` |

Manual-run headers (top of `manual_input.txt`, then `---` and the JD): `Company`, `Role`, `Projects` (1-3 pins), `Skills` (pins, must be in skills.yaml), `Exclude Projects`, `Exclude Skills`, `Project Count` (3 = 4+3+2 bullets, default; 2 = 4+4), `Order` (`relevance` default, or `recent`), `Track` (`ai`/`ds`, only changes certifications), `URL`.

## Resume engine (`src/ai_tailor/`)
- `inventory.py`: loads and cross-validates the three YAML files (evidence, tags, aliases, bullet subsets, row budgets, header dates).
- `jd_matcher.py`: word-boundary matching of skill/topic aliases, weighted by JD section (requirements 2.0, responsibilities 1.5, other/preferred 1.0, About Us/benefits 0). Unclaimed tools become gaps.
- `selector.py`: projects = pins, then IDF-weighted tag overlap; near-ties (within 10%) go to live sites then newer projects, then `priority`. 3 projects at 4+3+2 bullets fill the page's 12 project lines. Each project's first bullet always shows; other slots go to the best-matching `bullet_tags`. Skills per line = pins, always, JD matches, defaults, within `max_chars`.
- `builder.py`: fills the slots, reorders experience bullets within each role (never removes or rewords), then `audit()` re-checks everything came from the config files. Writes the per-resume report.
- `doctor.py`: `./manual.sh check`.
- `src/renderer/pdf_generator.py`: Playwright A4 print; rejects a second page or any line past the right margin. `src/renderer/ats_check.py` reads the PDF back.

## Watcher (`src/main.py`)
1. **Scrape**: feeds in `config/job_search.yaml` plus `company_boards` (`src/scraper/ats_boards.py`).
2. **Cheap gates**: excluded companies, already seen, non-US, feed flags, ineligible titles.
3. **Score** the most promising `--max-scored` (default 40): fetch JD, hard rejects (`src/filtering/eligibility.py`), then `src/filtering/fit.py` (coverage 35%, depth 20%, project match 20%, title 25%, +5 new-grad JD, -10 "2+ years").
4. **Deliver** the best at or above `--min-fit` / `MIN_FIT_SCORE` (default 60): up to 7 per run, 14 per calendar day (state in `data/watch_state.json`).
5. **Report**: `data/last_run_report.txt`.

## Strict rules (DO NOT VIOLATE)
1. **No invented resume content.** Never let an LLM write, rephrase or choose bullet text or skills, and never invent facts or numbers for the user. Keep `builder.audit()` passing.
2. **Evidence for every skill.** Only add a skill to `skills.yaml` if the user really has it, citing where.
3. **Raw HTML/CSS rendering.** Don't convert templates to Markdown.
4. **One page.** Never relax the 1-page or right-margin checks; shorten content instead.
5. **One-line bullets.** `./manual.sh check` must pass after every config edit.
6. **Don't edit `tests/fixtures/`** to make tests pass with the user's data; `tests/test_config.py` is what checks their config.
7. **Never commit personal files:** `.env`, `config/candidate_profile.yaml`, `data/base_resumes/base_*.md`, `manual_input.txt`, `data/output/`, `data/watch_state.json` (all gitignored).

## Troubleshooting

| Symptom | Likely cause | Fix |
| :--- | :--- | :--- |
| `Resume inventory is inconsistent: ...` | Typo or bad tag in a config YAML | The message names the entry; fix it, run `./manual.sh check` |
| `these wrap to two lines` | A bullet or header is too long | Shorten it |
| `spill onto page 2` / `PDF ... went over 1 page` | Too much content | Shorten experience bullets, or use `Project Count: 2` |
| `'X' is not in config/skills.yaml` | Pinned skill not in inventory | Add it with evidence only if the user has it |
| `Executable doesn't exist` | Chromium missing | `.venv/bin/python -m playwright install chromium` |
| Watcher sends fewer than 7 | Not enough new listings at or above the cutoff | `./run.sh report`; add companies, raise `max_age_days`, or lower `--min-fit` |
| `Company boards that failed to load` | A company changed ATS or ID | Fix or remove it in `config/companies.yaml` |
| Good roles rejected for sponsorship | User doesn't need sponsorship | `eligibility.needs_visa_sponsorship: false` in `config/job_search.yaml` |
| `./run.sh status` says NOT LOADED | launchd job not loaded or label differs | See `docs/automation.md`; set `AUTOTAILOR_LABEL` if the plist label is custom |

## Key files
- `run.sh`, `manual.sh`: entry points with `help` menus.
- `config/skills.yaml`, `config/projects.yaml`, `config/experience.yaml`: resume content and tags.
- `config/candidate_profile.yaml` (from the example): personal details.
- `config/companies.yaml`, `config/job_search.yaml`: where jobs come from and what's filtered.
- `docs/architecture.md` (diagram), `docs/automation.md` (schedule), `docs/decisions.md` (design records).
