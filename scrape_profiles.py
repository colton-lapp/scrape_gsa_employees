"""
GSA Employee Profile Scraper  (step 2 of 2)
Visits each employee's individual profile page to collect salary, calendar year,
and full employment history (past job titles).  Updates the employees table in-place.

Run after scrape_listings.py has finished collecting all profile_urls.

Usage:
  python3 scrape_profiles.py                  # scrape all profiles not yet enriched
  python3 scrape_profiles.py --limit 50       # process at most 50 profiles (good for testing)
  python3 export_csv.py                       # export results to CSV (separate script)
"""
import argparse
import json
import os
import random
import shutil
import sqlite3
import subprocess
import tempfile
import time
import re
from datetime import datetime, timezone
from typing import Optional

from bs4 import BeautifulSoup
import undetected_chromedriver as uc

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "employees.db")
CHROME_VERSION = 138

BACKOFF_DELAYS = [15, 30, 60, 120]
MAX_CONSECUTIVE_EMPTY = 5
DRIVER_RESTART_INTERVAL = 100
MAX_PASSES = 5


# ── Database ──────────────────────────────────────────────────────────────────

def init_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    # Add enrichment columns if they don't exist yet
    for col, typedef in [
        ("salary", "TEXT"),
        ("salary_year", "INTEGER"),
        ("prior_titles", "TEXT"),   # JSON array of {period, title}
        ("detail_scraped_at", "TEXT"),
    ]:
        try:
            conn.execute(f"ALTER TABLE employees ADD COLUMN {col} {typedef}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists
    return conn


def get_pending_profiles(conn: sqlite3.Connection, limit: Optional[int]) -> list[sqlite3.Row]:
    """Return employees that have a profile_url but haven't been enriched yet."""
    q = "SELECT id, name, profile_url FROM employees WHERE profile_url != '' AND detail_scraped_at IS NULL ORDER BY id"
    if limit:
        q += f" LIMIT {limit}"
    return conn.execute(q).fetchall()


def update_employee(conn: sqlite3.Connection, employee_id: int, salary: str, salary_year: Optional[int], prior_titles: list) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """UPDATE employees
           SET salary = ?, salary_year = ?, prior_titles = ?, detail_scraped_at = ?
           WHERE id = ?""",
        (salary, salary_year, json.dumps(prior_titles), now, employee_id),
    )
    conn.commit()


# ── Browser ───────────────────────────────────────────────────────────────────

def kill_stale_chrome_processes() -> None:
    try:
        result = subprocess.run(["pgrep", "-f", "uc_profile_"], capture_output=True, text=True)
        pids = result.stdout.strip().split()
        if pids:
            subprocess.run(["kill"] + pids, capture_output=True)
            time.sleep(1)
    except Exception:
        pass


def quit_driver(driver: uc.Chrome, tmpdir: str) -> None:
    try:
        driver.quit()
    except Exception:
        pass
    time.sleep(1)
    kill_stale_chrome_processes()
    shutil.rmtree(tmpdir, ignore_errors=True)


def make_driver() -> tuple[uc.Chrome, str]:
    kill_stale_chrome_processes()
    tmpdir = tempfile.mkdtemp(prefix="uc_profile_")
    options = uc.ChromeOptions()
    options.add_argument(f"--user-data-dir={tmpdir}")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--no-first-run")
    options.add_argument("--disable-extensions")
    driver = uc.Chrome(options=options, version_main=CHROME_VERSION, use_subprocess=True)
    time.sleep(2)
    return driver, tmpdir


def is_blocked(page_source: str) -> bool:
    markers = ["Sorry, you have been blocked", "Attention Required! | Cloudflare", "cf-error-details"]
    return any(m in page_source for m in markers)


# ── Parsing ───────────────────────────────────────────────────────────────────

def parse_profile(page_source: str) -> dict:
    """
    Extract from an individual employee profile page:
      - salary:       e.g. "$221,900"
      - salary_year:  e.g. 2024
      - prior_titles: list of {period, title} dicts from employment history paragraphs

    HTML patterns (confirmed from Rolando Goco example):
      Salary:      first <strong> containing '$' inside the about <p>
      Year:        <dt>Calendar Year:</dt><dd>2024 ...</dd>
      History:     <p class="employment-history-line"> ... <strong>title</strong> ...
    """
    soup = BeautifulSoup(page_source, "lxml")

    # Salary
    salary = ""
    for strong in soup.find_all("strong"):
        text = strong.get_text(strip=True)
        if text.startswith("$"):
            salary = text
            break

    # Calendar year — grab first 4-digit year from the Calendar Year <dd>
    salary_year = None
    for dt in soup.find_all("dt"):
        if "Calendar Year" in dt.get_text():
            dd = dt.find_next_sibling("dd")
            if dd:
                m = re.search(r"\b(\d{4})\b", dd.get_text())
                if m:
                    salary_year = int(m.group(1))
            break

    # Employment history — extract period (date clause only) and title
    prior_titles = []
    for p in soup.find_all("p", class_="employment-history-line"):
        title_tag = p.find("strong")
        if not title_tag:
            continue
        title = title_tag.get_text(strip=True)
        full_text = p.get_text(" ", strip=True)
        # Pull out the date clause: "From YYYY to YYYY" or "In YYYY"
        m = re.search(r"(From\s+\d{4}\s+to\s+\d{4}|In\s+\d{4})", full_text, re.IGNORECASE)
        period = m.group(1).strip() if m else full_text.split("held the position")[0].strip()
        prior_titles.append({"period": period, "title": title})

    return {"salary": salary, "salary_year": salary_year, "prior_titles": prior_titles}


def dump_snippet(page_source: str, label: str = "") -> None:
    soup = BeautifulSoup(page_source, "lxml")
    body = soup.find("body")
    text = (body.get_text(" ", strip=True) if body else page_source)[:600].replace("\n", " ")
    print(f"  --- page content {label} ---")
    print(f"  {text}")
    print(f"  --- end ---")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape individual GSA employee profile pages")
    parser.add_argument("--limit", type=int, default=None, help="Max profiles to scrape this run (default: all pending)")
    parser.add_argument("--delay-min", type=float, default=3.0)
    parser.add_argument("--delay-max", type=float, default=6.0)
    args = parser.parse_args()

    conn = init_db(DB_PATH)

    # --limit implies single pass; default mode retries up to MAX_PASSES
    max_passes = 1 if args.limit else MAX_PASSES
    session_total = 0

    try:
        for pass_num in range(1, max_passes + 1):
            pending = get_pending_profiles(conn, args.limit)

            if not pending:
                print("No pending profiles — all employees already enriched.")
                break

            total_this_pass = len(pending)
            if max_passes > 1:
                print(f"\n=== Pass {pass_num}/{max_passes}: {total_this_pass} profiles remaining ===")
            else:
                print(f"Enriching {total_this_pass} employee profiles...")

            driver, tmpdir = make_driver()
            done_this_pass = 0
            consecutive_empty = 0

            try:
                for i, row in enumerate(pending):

                    if i > 0 and i % DRIVER_RESTART_INTERVAL == 0:
                        print(f"  [restart] Recycling Chrome driver after {DRIVER_RESTART_INTERVAL} profiles...")
                        quit_driver(driver, tmpdir)
                        driver, tmpdir = make_driver()

                    try:
                        driver.get(row["profile_url"])
                        time.sleep(random.uniform(args.delay_min, args.delay_max))

                        source = driver.page_source

                        if is_blocked(source):
                            consecutive_empty += 1
                            print(f"  WARNING: Cloudflare block on {row['name']} (consecutive: {consecutive_empty}/{MAX_CONSECUTIVE_EMPTY})")
                            dump_snippet(source, row["name"])
                            if consecutive_empty >= MAX_CONSECUTIVE_EMPTY:
                                print(f"\n  Pass {pass_num} stopping: {consecutive_empty} consecutive blocks.")
                                break
                            backoff = BACKOFF_DELAYS[min(consecutive_empty - 1, len(BACKOFF_DELAYS) - 1)]
                            print(f"  Backing off {backoff}s...")
                            time.sleep(backoff)
                            continue

                        result = parse_profile(source)

                        if not result["salary"] and not result["prior_titles"]:
                            consecutive_empty += 1
                            print(f"  WARNING: nothing parsed for {row['name']} ({row['profile_url']})")
                            dump_snippet(source, row["name"])
                            if consecutive_empty >= MAX_CONSECUTIVE_EMPTY:
                                print(f"\n  Pass {pass_num} stopping: {consecutive_empty} consecutive empty.")
                                break
                            backoff = BACKOFF_DELAYS[min(consecutive_empty - 1, len(BACKOFF_DELAYS) - 1)]
                            time.sleep(backoff)
                            continue

                        consecutive_empty = 0
                        update_employee(conn, row["id"], result["salary"], result["salary_year"], result["prior_titles"])
                        done_this_pass += 1
                        session_total += 1
                        pct = int(session_total / total_this_pass * 100)
                        history_summary = ", ".join(f"{t['title']} ({t['period']})" for t in result["prior_titles"][-2:])
                        print(f"[{session_total} ~{pct}%] {row['name']} — {result['salary']} ({result['salary_year']}) | {history_summary}")

                    except KeyboardInterrupt:
                        raise
                    except Exception as exc:
                        print(f"  ERROR on {row['name']}: {exc} — skipping")

            except KeyboardInterrupt:
                raise
            finally:
                quit_driver(driver, tmpdir)

            print(f"Pass {pass_num} done: {done_this_pass} profiles enriched.")

            still_pending = get_pending_profiles(conn, None)
            if still_pending and pass_num < max_passes:
                print(f"  {len(still_pending)} profiles still pending. Waiting 30s before next pass...")
                time.sleep(30)

    except KeyboardInterrupt:
        print(f"\nStopped. {session_total} profiles enriched this session.")
    finally:
        conn.close()

    print(f"Done. {session_total} profiles enriched this session.")


if __name__ == "__main__":
    main()
