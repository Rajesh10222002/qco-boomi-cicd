"""
Append one review's summary to deployments/reviews.csv, so what was reviewed
(and how it scored) is kept in the repo after the 30-day `review` artifact
expires.

Reads the review.json review.yml assembles. Pure file I/O, like
update_deployment_ledger.py: no Boomi or GitHub calls; the calling workflow
step does the git commit/push.

Usage:
    python scripts/record_review.py --review review/review.json
    python scripts/record_review.py --review review/review.json --csv deployments/reviews.csv
"""

import argparse
import csv
import json
import os

COLUMNS = [
    "timestamp", "process_name", "component_id", "compare", "status", "blocked_reason",
    "from_package_id", "from_label", "to_package_id", "to_label",
    "checklist_passed", "checklist_failed", "checklist_review", "checklist_total",
    "changes_added", "changes_changed", "changes_removed", "sub_processes_changed",
    "requested_by", "run_url",
]


def summarize(review):
    """One CSV row (dict of strings) from a review.json document."""
    checklist = review.get("checklist") or {}
    counts = checklist.get("counts") or {}
    diff = review.get("diff") or {}
    kinds = {"added": 0, "changed": 0, "removed": 0}
    for ch in diff.get("changes") or []:
        if ch.get("kind") in kinds:
            kinds[ch["kind"]] += 1
    subs = diff.get("sub_processes") or {}
    has_diff = diff.get("available") is True
    has_checklist = bool(counts) and not checklist.get("error")

    def n(value, ok):
        return "" if not ok else str(value)

    return {
        "timestamp": review.get("generated_at", ""),
        "process_name": review.get("process_name", ""),
        "component_id": review.get("component_id", ""),
        "compare": review.get("compare", ""),
        "status": review.get("status", ""),
        "blocked_reason": review.get("blocked_reason", ""),
        "from_package_id": review.get("from_package_id", ""),
        "from_label": diff.get("from_label", "") if has_diff else "",
        "to_package_id": review.get("to_package_id", ""),
        "to_label": diff.get("to_label", "") if has_diff else "",
        "checklist_passed": n(counts.get("passed", 0), has_checklist),
        "checklist_failed": n(counts.get("failed", 0), has_checklist),
        "checklist_review": n(counts.get("review", 0), has_checklist),
        "checklist_total": n(counts.get("total", 0), has_checklist),
        "changes_added": n(kinds["added"], has_diff),
        "changes_changed": n(kinds["changed"], has_diff),
        "changes_removed": n(kinds["removed"], has_diff),
        "sub_processes_changed": n(subs.get("changed", 0), has_diff and subs.get("available") is True),
        "requested_by": review.get("requested_by", ""),
        "run_url": review.get("run_url", ""),
    }


def append(csv_path, row):
    new = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0
    os.makedirs(os.path.dirname(csv_path) or ".", exist_ok=True)
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in COLUMNS})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--review", required=True, help="review.json written by review.yml")
    parser.add_argument("--csv", default="deployments/reviews.csv")
    args = parser.parse_args()
    with open(args.review, encoding="utf-8") as f:
        row = summarize(json.load(f))
    append(args.csv, row)
    print(f"Recorded review of {row['process_name']} ({row['compare']}, {row['status']}) in {args.csv}")


if __name__ == "__main__":
    main()
