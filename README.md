# GSA Employee Scraper

Scrapes publicly available salary data for General Services Administration (GSA) employees from [opengovpay.com](https://opengovpay.com/employer/fd/general-services-administration).

Data source is open federal pay data. ~400 pages, ~25 employees per page (~10,000 total).

## Setup

```bash
uv venv --python 3.11
source .venv/bin/activate
uv sync
```

Requires **Google Chrome 138** installed. The scraper runs Chrome visibly (not headless) to bypass Cloudflare bot detection — expect a Chrome window to open while it runs.

## Workflow

Three scripts run in sequence:

### Step 1 — Scrape listing pages
```bash
python3 scrape_listings.py
```
Scrapes the paginated employer listing (400 pages) to collect names, truncated job titles, and profile URLs. Auto-resumes if interrupted; retries up to 5 passes to catch any skipped pages.

```bash
python3 scrape_listings.py --start-page 50 --end-page 100  # specific range
python3 scrape_listings.py --fill-gaps                      # fill any gaps in the DB
python3 scrape_listings.py --delay-min 5 --delay-max 10     # slower/safer delays
```

### Step 2 — Scrape individual profile pages
```bash
python3 scrape_profiles.py
```
Visits each employee's profile page to collect salary, calendar year, and full employment history. Skips anyone already enriched; retries up to 5 passes automatically.

```bash
python3 scrape_profiles.py --limit 50   # process at most 50 profiles (testing)
```

### Step 3 — Export to CSV
```bash
python3 export_csv.py                   # writes employees.csv
python3 export_csv.py --out results.csv # custom filename
```

## Output

Data is stored in `data/employees.db` (SQLite). The CSV export includes:

| Field | Example | Notes |
|---|---|---|
| name | Robert Stafford | |
| job_title | Am Management | Truncated — from listing page |
| most_recent_role | am management | Last entry from employment history |
| salary | $221,900 | From profile page |
| salary_year | 2024 | |
| employer | GENERAL SERVICES ADMINISTRATION | |
| profile_url | https://opengovpay.com/fd/... | |
| page_number | 1 | |
| scraped_at | 2026-03-28T13:54:47+00:00 | When listing was scraped |
| detail_scraped_at | 2026-03-28T14:50:02+00:00 | When profile was scraped |

> **Note on job titles:** Titles on the listing page appear truncated (e.g. "Am Management", "Ing"). The `most_recent_role` column and the `prior_titles` JSON in the DB contain full historical titles from the profile page, which can be used to infer the full current title.

## Cloudflare block handling

Both scraping scripts use the same strategy if pages start returning empty:
1. Print a snippet of the page content for diagnosis
2. Apply increasing backoff delays: 15s → 30s → 60s → 120s
3. Stop the current pass after **5 consecutive empty pages**, then retry up to 4 more times with a 30s cooldown between passes

## Inspect the database

```bash
sqlite3 data/employees.db "SELECT name, job_title, salary FROM employees LIMIT 10;"
sqlite3 data/employees.db "SELECT COUNT(*) FROM employees;"
sqlite3 data/employees.db "SELECT COUNT(*) FROM employees WHERE detail_scraped_at IS NOT NULL;"
sqlite3 data/employees.db "SELECT MAX(page_number) FROM scraped_pages;"
```
