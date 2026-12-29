# Job Scraping & Safe Parallel Autofill Workflow

Two-stage workflow tailored for **React Developer / Frontend Developer / Web Developer** roles with **~1 year of experience** in **Pune, Mumbai, or Remote (India / Worldwide eligible)**.

## Files

- [`scrape_jobs.py`](./scrape_jobs.py) — Paginated multi-source scraper that collects listings across all available pages until exhausted and writes:
  - `data/jobs.json` — Deduplicated matched listings ready for the autofill workflow (with `apply_url`, `job_url`, `fit_tier`, `match_score`, `location_tags`, etc.)
  - `data/jobs_all_raw.json` — All scraped listings with match/rejection reasons
  - `data/scrape_summary.json` — Source-by-source page counts, raw counts, matched breakdown, and errors
- [`apply_assistant.py`](./apply_assistant.py) — Safe parallel Playwright form autofiller (opens multiple tabs simultaneously in a visible browser).
- [`profile.template.json`](./profile.template.json) — Template for your personal info (`profile.json`).
- `requirements.txt` — Python dependencies (`beautifulsoup4`, `playwright`).

## Sources Scraped Automatically

| Source | Type | Pagination | Notes |
| --- | --- | --- | --- |
| Internshala | HTML | All pages (`page-1`, `page-2`, ...) | Pune, Mumbai, WFH, React, Frontend, Web Dev + detail experience enrichment |
| Wellfound | SSR Apollo JSON | All pages (`?page=N`) | Pune, Mumbai, India, Remote (React/Frontend/Web) |
| Hasjob | Public JSON API | Single feed | Indian startup tech jobs |
| Remotive | Public JSON API | Multi-query | Remote React/Frontend/Web |
| RemoteOK | Public JSON API | Full feed | Includes direct `apply_url` |
| Jobicy | Public JSON API | Multi-tag | Remote jobs with seniority & geo |
| WeWorkRemotely | Public RSS | Front-end & Full-stack | Remote listings |
| Arbeitnow | Public JSON API | Paginated (`links.next`) | Global/Remote (filtered for India/Worldwide eligibility) |
| Himalayas | Public Search API | Paginated (`page=N`) | React/Frontend/Web (filtered for India/Worldwide eligibility) |

> **Why LinkedIn / Naukri / Cutshort / Hirist / Foundit aren't scraped headlessly here:** LinkedIn returns HTTP `429` rate limits, and the others rely heavily on login walls or client-side JS/anti-bot checks. We intentionally do **not** bypass anti-bot protections or logins.

## Safety Guarantees (`apply_assistant.py`)

1. **NEVER submits or navigates forward** — Does not click `Submit`, `Apply`, `Next`, `Continue`, `Proceed`, `Save & Continue`, `Finish`, or `Confirm`. It even blocks automatic `submit` events while filling and displays a top review banner on every tab.
2. **No CAPTCHA / login bypass** — Detects login pages and human verification challenges (`reCAPTCHA`, `hCaptcha`, `Cloudflare Turnstile`, etc.), pauses the tab, records it in `data/action_required.json`, and alerts you (terminal + optional OS desktop notification) to handle it manually in the visible browser window.
3. **Simultaneous tabs** — Opens tabs concurrently in batches (`--concurrency 5` default, or `--all-at-once` if you want all selected links opened together).
4. **99% accuracy fallback** — Computes `(filled_fields / total_visible_fields) * 100`. Any tab under **99.0%** (or with unfilled/uncertain fields) is flagged as `NEEDS_FALLBACK` with exact field labels, options, reasons, and a full-page screenshot saved to `data/fallback_queue.json` so you can share it back with the AI assistant to draft/fill the remaining fields.

## Usage

### 1. Run / Refresh the Scraper
```bash
pip install -r requirements.txt
python3 scrape_jobs.py
# Optional flags:
python3 scrape_jobs.py --strict-1yr         # exclude 2-yr stretch matches
python3 scrape_jobs.py --no-details         # faster run (skip detail-page exp enrichment)
python3 scrape_jobs.py --api-max-pages 20   # fetch more API pages
```

### 2. Run the Safe Form Autofiller (on your local machine)
> Because login, CAPTCHA solving, and final form submission require **your** interaction in a visible browser window, run `apply_assistant.py` locally (not inside a remote headless VM).

```bash
playwright install chromium
cp profile.template.json profile.json  # or use the profile.json generated from your answers
python3 apply_assistant.py --concurrency 5 --resume /path/to/your_resume.pdf
```

Other helpful flags:
- `--all-at-once` — Open all pending links simultaneously (careful with RAM if there are 50+ jobs!)
- `--limit 10` — Only open the top 10 highest-scored matches
- `--source remotive,remoteok` — Filter to specific job sources
- `--chrome-channel chrome` — Use your installed Google Chrome
- `--user-data-dir ./browser_profile` — Keeps your logins persistent between runs
- `--dry-run` — Inspect fields & report accuracy without typing values

While paused after each batch:
- Manually complete any login or human verification check in the affected tab.
- On job detail pages that don't display the form yet, click `Apply` yourself to open the form.
- Enter `r` in the terminal to re-run autofill on the open tabs (it will fill any newly revealed forms/fields), `n` for the next batch, or `q` to quit.
- Review green (filled) and amber (unfilled) highlighted fields and click `Next` / `Submit` yourself.
