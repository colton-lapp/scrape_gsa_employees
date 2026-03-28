# GSA Employee Scraper

Scrapes publicly available salary data for General Services Administration (GSA) employees from [opengovpay.com](https://opengovpay.com/employer/fd/general-services-administration).

Data source is open federal pay data. ~400 pages, ~25 employees per page (~10,000 total).

## Setup

```bash
python3 -m pip install beautifulsoup4 requests lxml selenium webdriver-manager undetected-chromedriver
```

Requires **Google Chrome 138** installed. The scraper runs Chrome visibly (not headless) to bypass Cloudflare bot detection — expect a Chrome window to open while it runs.

## Usage

```bash
# Scrape everything (auto-resumes if interrupted)
python3 scraper.py

# Scrape a specific range
python3 scraper.py --start-page 50 --end-page 100

# Export collected data to CSV
python3 scraper.py --export-csv employees.csv

# Adjust delay between pages (default: 3–6s random)
python3 scraper.py --delay-min 5 --delay-max 10
```

## Output

Data is stored in `data/employees.db` (SQLite). Fields captured per employee:

| Field | Example |
|---|---|
| name | Robert Stafford |
| job_title | Am Management |
| employer | GENERAL SERVICES ADMINISTRATION |
| profile_url | https://opengovpay.com/fd/robert-stafford-c/184102343 |
| page_number | 1 |
| scraped_at | 2026-03-28T13:54:47+00:00 |

> Note: job titles appear abbreviated (e.g. "Am Management", "Al Attorney") — this matches how the source site displays OPM occupation codes.

## Resume behavior

The scraper tracks completed pages in `scraped_pages` table. On restart it automatically picks up from the last unfinished page. Override with `--start-page N`.

## Cloudflare block handling

If the site starts returning empty pages (a sign of a soft block), the scraper will:
1. Print the page content snippet so you can see what was returned
2. Apply increasing backoff delays: 15s → 30s → 60s → 120s between retries
3. Give up and exit cleanly after **5 consecutive empty pages**

When this happens, wait a few minutes and re-run — it will resume where it left off.

## Inspect the database

```bash
sqlite3 data/employees.db "SELECT name, job_title FROM employees LIMIT 10;"
sqlite3 data/employees.db "SELECT COUNT(*) FROM employees;"
sqlite3 data/employees.db "SELECT MAX(page_number) FROM scraped_pages;"
```
