# Architecture

AutoTailor has two entry points that share one deterministic resume engine:

- **Watcher** (`run.sh` -> `src/main.py`): finds new jobs twice a day, ranks them, and sends a tailored resume for the best ones.
- **Manual** (`manual.sh` -> `src/manual.py`): tailors a resume for one job description (or a folder of them).

No LLM is needed anywhere in the default path. Everything the resume can say comes from files you write.

## System diagram

```mermaid
flowchart TB
    subgraph CONFIG["Your configuration (the only source of resume content)"]
        SK["config/skills.yaml<br/>skills + evidence, topics, not_claimed"]
        PR["config/projects.yaml<br/>headers, 4 bullets each, tags"]
        EX["config/experience.yaml<br/>tags for experience bullets"]
        BR["data/base_resumes/base_master.md<br/>education + experience with slots"]
        CP["config/candidate_profile.yaml<br/>name, contact, schools"]
        CO["config/companies.yaml<br/>Greenhouse / Lever / Ashby boards"]
        JS["config/job_search.yaml<br/>feeds, filters, excluded companies"]
    end

    subgraph FIND["Find (watcher only)"]
        FEEDS["GitHub new-grad lists,<br/>SmartRecruiters, Workable"]
        BOARDS["Company boards API<br/>src/scraper/ats_boards.py"]
        GATE["Cheap gates: seen, US, title,<br/>excluded companies"]
        ELIG["Hard rejects on the JD: clearance,<br/>sponsorship, 3+ years, PhD-only<br/>src/filtering/eligibility.py"]
        FIT["Rule-based fit 0-100<br/>src/filtering/fit.py"]
        RANK{"Rank, keep top N above cutoff<br/>7 per run, 14 per day"}
    end

    subgraph ENGINE["Resume engine (src/ai_tailor/, deterministic)"]
        INV["inventory.py<br/>load + cross-validate config"]
        MATCH["jd_matcher.py<br/>word-boundary matches, section weights,<br/>gap list"]
        SEL["selector.py<br/>projects, bullets, skills, track,<br/>order, pins, excludes"]
        BUILD["builder.py<br/>fill slots, reorder experience,<br/>audit, report"]
    end

    subgraph OUT["Render and deliver"]
        PDF["pdf_generator.py<br/>Playwright A4, 1 page,<br/>no line past the margin"]
        ATS["ats_check.py<br/>read the PDF back"]
        DISC["Discord: PDF + fit breakdown,<br/>matched skills, gaps"]
        FILES["data/output/*.pdf + .report.txt"]
    end

    JS --> FEEDS
    CO --> BOARDS
    FEEDS --> GATE
    BOARDS --> GATE
    GATE --> ELIG --> FIT --> RANK
    RANK -->|"JD text"| MATCH
    MANUAL["manual_input.txt<br/>JD + Projects / Skills / Order pins"] --> MATCH

    SK --> INV
    PR --> INV
    EX --> INV
    INV --> MATCH --> SEL --> BUILD
    INV --> FIT
    BR --> BUILD
    BUILD --> PDF
    CP --> PDF
    PDF --> ATS --> FILES
    ATS --> DISC
```

## How a resume gets decided

1. **Match.** `jd_matcher.py` finds every skill and topic from `skills.yaml` that the JD mentions, using exact word-boundary matching on names and aliases. A mention under "Requirements" counts 2.0, under "Responsibilities" 1.5, elsewhere or "preferred" 1.0, and anything under About Us / Benefits / EEO counts 0. Tools listed in `not_claimed` become the gap list.
2. **Projects.** Each project scores the sum of its tagged skills and topics that the JD mentions, weighted by how rare each tag is across your projects (IDF), so a skill every project has counts for little. Pins come first, then the best scores. Near-ties (within 10%) go to live sites, then newer projects.
3. **Layout.** The page has room for 12 project lines: 3 projects shown with 4, 3 and 2 bullets (or 2 projects at 4+4 if you ask). Each project's first bullet always shows; the other slots go to the bullets whose `bullet_tags` best match the JD.
4. **Skills.** Each Skills line is rebuilt: pinned skills, then `always` skills, then JD matches by score, then `default` skills, until the line's character budget is used.
5. **Experience.** Never trimmed or reworded. Within each role the first bullet stays first and the most relevant ones move up.
6. **Track.** AI_ENGINEERING or DATA_SCIENCE, from the title or the balance of topics. It only chooses the certifications line.
7. **Audit.** `builder.audit()` re-reads the built HTML and fails if any skill isn't in the inventory, any project bullet isn't in `projects.yaml`, an experience bullet changed, or a Skills line is too long.
8. **Render and check.** Playwright prints the page; a second page or any line running past the right margin fails the run. `ats_check.py` extracts the PDF's text and links to confirm every skill, project name and link is readable.

## How jobs get picked (watcher)

| Stage | What happens | Where |
| :--- | :--- | :--- |
| Scrape | Feeds from `job_search.yaml` plus the boards in `companies.yaml` (about 100 companies, ~15 s) | `src/scraper/` |
| Cheap gates | Already seen, non-US, feed flags, senior / intern / PhD / research / non-tech titles | `src/main.py`, `eligibility.py` |
| Score | For the most promising listings (best title, freshest): fetch the JD, apply hard rejects, compute fit | `src/main.py`, `fit.py` |
| Fit | coverage of the JD's named tools 35%, matched-skill depth 20%, best project match 20%, title and entry-level signals 25%; +5 if the JD says new grad, -10 for "2+ years" | `src/filtering/fit.py` |
| Deliver | Best scores at or above the cutoff (default 60), up to 7 per run and 14 per calendar day | `src/main.py` |
| Report | Per-source counts, rejection reasons, ranked shortlist with scores | `data/last_run_report.txt` |

Good listings that miss the day's budget stay unseen and compete again in the next run. A listing is marked seen only after Discord accepts it.

## Validation

- `./manual.sh check` (`src/ai_tailor/doctor.py`): config files agree, base resume has every slot, every project line fits on one line, every project fits the page in every slot.
- `pytest`: engine tests run on the sample config in `tests/fixtures/`; `tests/test_config.py` runs the same checks as `check` on your config.
