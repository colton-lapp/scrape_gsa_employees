"""
GSA Employee Scraper
Usage:
  python3 scraper.py                          # auto-resume, scrape all 400 pages
  python3 scraper.py --end-page 5             # scrape pages 1-5 (good for testing)
  python3 scraper.py --start-page 50          # start from page 50
  python3 scraper.py --export-csv out.csv     # export DB to CSV and exit
  python3 scraper.py --debug-html             # dump page 1 HTML to debug.html and exit
"""
import argparse
import csv
import os
import random
import shutil
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup
import undetected_chromedriver as uc

BASE_URL = "https://opengovpay.com/employer/fd/general-services-administration"
DB_PATH = os.path.join(os.path.dirname(__file__), "data", "employees.db")
CHROME_VERSION = 138

# Backoff config: how many consecutive zero-row pages before we pause/give up
BACKOFF_DELAYS = [15, 30, 60, 120]   # seconds to wait after each zero-row page
MAX_CONSECUTIVE_EMPTY = 5            # give up after this many consecutive zero-row pages

# Restart the driver every this many pages to avoid Chrome process accumulation
DRIVER_RESTART_INTERVAL = 50


# ── Database ──────────────────────────────────────────────────────────────────

def init_db(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS employees (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT,
            job_title   TEXT,
            employer    TEXT,
            profile_url TEXT,
            page_number INTEGER,
            scraped_at  TEXT
        );
        CREATE TABLE IF NOT EXISTS scraped_pages (
            page_number INTEGER PRIMARY KEY,
            scraped_at  TEXT,
            row_count   INTEGER
        );
    """)
    conn.commit()
    return conn


def get_scraped_pages(conn: sqlite3.Connection) -> set[int]:
    rows = conn.execute("SELECT page_number FROM scraped_pages").fetchall()
    return {r["page_number"] for r in rows}


def insert_employees(conn: sqlite3.Connection, employees: list[dict], page: int) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.executemany(
        """INSERT INTO employees (name, job_title, employer, profile_url, page_number, scraped_at)
           VALUES (:name, :job_title, :employer, :profile_url, :page_number, :scraped_at)""",
        [{**e, "page_number": page, "scraped_at": now} for e in employees],
    )
    conn.execute(
        "INSERT OR REPLACE INTO scraped_pages (page_number, scraped_at, row_count) VALUES (?, ?, ?)",
        (page, now, len(employees)),
    )
    conn.commit()


# ── Browser ───────────────────────────────────────────────────────────────────

def kill_stale_chrome_processes() -> None:
    """Kill any Chrome processes launched by previous scraper sessions (identified by uc_profile_ in args)."""
    try:
        result = subprocess.run(
            ["pgrep", "-f", "uc_profile_"],
            capture_output=True, text=True
        )
        pids = result.stdout.strip().split()
        if pids:
            subprocess.run(["kill"] + pids, capture_output=True)
            time.sleep(1)  # give them a moment to exit
    except Exception:
        pass  # non-fatal


def quit_driver(driver: uc.Chrome, tmpdir: str) -> None:
    """Quit the driver and clean up its temp profile directory."""
    try:
        driver.quit()
    except Exception:
        pass
    time.sleep(1)
    kill_stale_chrome_processes()
    shutil.rmtree(tmpdir, ignore_errors=True)


def make_driver() -> tuple[uc.Chrome, str]:
    """Create a Chrome driver with a fresh temp profile to avoid lock-file conflicts on Mac."""
    kill_stale_chrome_processes()
    tmpdir = tempfile.mkdtemp(prefix="uc_profile_")
    options = uc.ChromeOptions()
    options.add_argument(f"--user-data-dir={tmpdir}")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--no-first-run")
    options.add_argument("--disable-extensions")
    driver = uc.Chrome(options=options, version_main=CHROME_VERSION, use_subprocess=True)
    time.sleep(2)  # let Chrome fully initialize
    return driver, tmpdir


def is_blocked(page_source: str) -> bool:
    """Return True if the page looks like a Cloudflare block page."""
    markers = [
        "Sorry, you have been blocked",
        "Attention Required! | Cloudflare",
        "cf-error-details",
        "Ray ID:",
    ]
    return any(m in page_source for m in markers)


# ── Parsing ───────────────────────────────────────────────────────────────────

def parse_employees(page_source: str) -> list[dict]:
    """Extract employee rows from a loaded page's HTML source.

    Structure (confirmed from debug.html):
      <div class="row-f">
        <div class="col-f"><a href="/fd/..."><span itemprop="name">Name</span></a></div>
        <div class="col-f"><span class="job-title">Title</span></div>
        <div class="col-f"><span class="employer">Employer</span></div>
        <div class="col-f check-salary-btn-col"><a href="/fd/...">Check Salary</a></div>
      </div>
    """
    soup = BeautifulSoup(page_source, "lxml")
    employees = []

    for row in soup.find_all("div", class_="row-f"):
        cols = row.find_all("div", class_="col-f")
        if len(cols) < 3:
            continue

        # Name + profile URL from first column
        name_tag = cols[0].find("span", itemprop="name")
        name = name_tag.get_text(strip=True) if name_tag else cols[0].get_text(strip=True)

        link_tag = cols[0].find("a")
        href = link_tag.get("href", "") if link_tag else ""
        profile_url = ("https://opengovpay.com" + href) if href and not href.startswith("http") else href

        # Job title from second column
        title_tag = cols[1].find("span", class_="job-title")
        job_title = title_tag.get_text(strip=True) if title_tag else cols[1].get_text(strip=True)

        # Employer from third column
        employer_tag = cols[2].find("span", itemprop="name")
        employer = employer_tag.get_text(strip=True) if employer_tag else cols[2].get_text(strip=True)

        if name:
            employees.append({
                "name": name,
                "job_title": job_title,
                "employer": employer,
                "profile_url": profile_url,
            })

    return employees


# ── Export ────────────────────────────────────────────────────────────────────

def export_csv(conn: sqlite3.Connection, path: str) -> None:
    rows = conn.execute(
        "SELECT name, job_title, employer, profile_url, page_number, scraped_at FROM employees ORDER BY page_number, id"
    ).fetchall()
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["name", "job_title", "employer", "profile_url", "page_number", "scraped_at"])
        writer.writeheader()
        writer.writerows([dict(r) for r in rows])
    print(f"Exported {len(rows)} rows to {path}")


# ── Main ──────────────────────────────────────────────────────────────────────

def page_url(page: int) -> str:
    return BASE_URL if page == 1 else f"{BASE_URL}?page={page}"


def dump_page_snippet(page_source: str, label: str = "") -> None:
    """Print the first 800 chars of visible body text for diagnosis."""
    soup = BeautifulSoup(page_source, "lxml")
    body = soup.find("body")
    text = body.get_text(" ", strip=True) if body else page_source
    snippet = text[:800].replace("\n", " ")
    print(f"  --- page content {label} ---")
    print(f"  {snippet}")
    print(f"  --- end ---")


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape GSA employee data from opengovpay.com")
    parser.add_argument("--start-page", type=int, default=None, help="Page to start from (default: auto-resume)")
    parser.add_argument("--end-page", type=int, default=400, help="Last page to scrape (default: 400)")
    parser.add_argument("--delay-min", type=float, default=3.0, help="Min seconds between pages (default: 3)")
    parser.add_argument("--delay-max", type=float, default=6.0, help="Max seconds between pages (default: 6)")
    parser.add_argument("--export-csv", metavar="FILE", help="Export DB to CSV and exit")
    parser.add_argument("--debug-html", action="store_true", help="Dump page 1 HTML to debug.html and exit")
    args = parser.parse_args()

    conn = init_db(DB_PATH)

    if args.export_csv:
        export_csv(conn, args.export_csv)
        return

    scraped = get_scraped_pages(conn)

    if args.debug_html:
        driver, tmpdir = make_driver()
        try:
            url = page_url(1)
            print(f"Loading {url} ...")
            driver.get(url)
            time.sleep(4)
            with open("debug.html", "w", encoding="utf-8") as f:
                f.write(driver.page_source)
            print("Saved page source to debug.html")
            employees = parse_employees(driver.page_source)
            print(f"Parser found {len(employees)} employees:")
            for e in employees[:5]:
                print(f"  {e}")
        finally:
            quit_driver(driver, tmpdir)
        return

    # Determine start page
    if args.start_page is not None:
        start = args.start_page
    elif scraped:
        start = max(scraped) + 1
        print(f"Resuming from page {start} ({len(scraped)} pages already done)")
    else:
        start = 1

    pages_to_scrape = [p for p in range(start, args.end_page + 1) if p not in scraped]

    if not pages_to_scrape:
        print("Nothing to scrape — all pages in range already done.")
        return

    print(f"Scraping pages {pages_to_scrape[0]}–{args.end_page} ({len(pages_to_scrape)} pages)")

    driver, tmpdir = make_driver()
    pages_done = 0
    consecutive_empty = 0

    try:
        for i, page in enumerate(pages_to_scrape):

            # Periodically restart the driver to prevent Chrome process accumulation
            if i > 0 and i % DRIVER_RESTART_INTERVAL == 0:
                print(f"  [restart] Recycling Chrome driver after {DRIVER_RESTART_INTERVAL} pages...")
                quit_driver(driver, tmpdir)
                driver, tmpdir = make_driver()

            url = page_url(page)
            try:
                driver.get(url)
                delay = random.uniform(args.delay_min, args.delay_max)
                time.sleep(delay)

                source = driver.page_source
                employees = parse_employees(source)
                insert_employees(conn, employees, page)

                pages_done += 1
                total_employees = conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0]
                print(f"Page {page}/{args.end_page} — {len(employees)} employees found  (total in DB: {total_employees})")

                if len(employees) == 0:
                    consecutive_empty += 1
                    blocked = is_blocked(source)
                    status = "CLOUDFLARE BLOCK" if blocked else "empty/unexpected page"
                    print(f"  WARNING: 0 rows — {status} (consecutive: {consecutive_empty}/{MAX_CONSECUTIVE_EMPTY})")
                    dump_page_snippet(source, f"page {page}")

                    if consecutive_empty >= MAX_CONSECUTIVE_EMPTY:
                        print(f"\n  GIVING UP: {consecutive_empty} consecutive empty pages. Last page was {page}.")
                        print("  Re-run to resume from this page once the block clears.")
                        break

                    # Exponential-ish backoff: index into BACKOFF_DELAYS, clamp to last value
                    backoff = BACKOFF_DELAYS[min(consecutive_empty - 1, len(BACKOFF_DELAYS) - 1)]
                    print(f"  Backing off {backoff}s before next attempt...")
                    time.sleep(backoff)
                else:
                    consecutive_empty = 0  # reset on any successful page

            except KeyboardInterrupt:
                raise
            except Exception as exc:
                print(f"  ERROR on page {page}: {exc} — skipping")

    except KeyboardInterrupt:
        print(f"\nStopped. {pages_done} pages scraped this session.")
    finally:
        quit_driver(driver, tmpdir)
        conn.close()

    print(f"Done. {pages_done} pages scraped this session.")


if __name__ == "__main__":
    main()
