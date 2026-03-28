"""
Export employees DB to CSV.

Usage:
  python3 export_csv.py                    # writes employees.csv
  python3 export_csv.py --out results.csv  # custom output path
"""
import argparse
import csv
import json
import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "employees.db")

FIELDS = [
    "name",
    "job_title",
    "most_recent_role",
    "salary",
    "salary_year",
    "employer",
    "profile_url",
    "page_number",
    "scraped_at",
    "detail_scraped_at",
]


def most_recent_role(prior_titles_json) -> str:
    if not prior_titles_json:
        return ""
    try:
        entries = json.loads(prior_titles_json)
        if entries:
            return entries[-1]["title"]
    except (json.JSONDecodeError, KeyError):
        pass
    return ""


def export(db_path: str, out_path: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """SELECT name, job_title, prior_titles, salary, salary_year,
                  employer, profile_url, page_number, scraped_at, detail_scraped_at
           FROM employees
           ORDER BY page_number, id"""
    ).fetchall()
    conn.close()

    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                "name":              row["name"],
                "job_title":         row["job_title"],
                "most_recent_role":  most_recent_role(row["prior_titles"]),
                "salary":            row["salary"] or "",
                "salary_year":       row["salary_year"] or "",
                "employer":          row["employer"],
                "profile_url":       row["profile_url"],
                "page_number":       row["page_number"],
                "scraped_at":        row["scraped_at"],
                "detail_scraped_at": row["detail_scraped_at"] or "",
            })

    print(f"Exported {len(rows)} rows to {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Export GSA employee DB to CSV")
    parser.add_argument("--out", default="employees.csv", help="Output CSV path (default: employees.csv)")
    args = parser.parse_args()
    export(DB_PATH, args.out)


if __name__ == "__main__":
    main()
