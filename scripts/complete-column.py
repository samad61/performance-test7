#!/usr/bin/env python3
"""Mark a master.csv column complete after a SUCCESSFUL test, and move to the next column.

Run only when the performance test passed. It records the completed run in
data/column-state.json and sets next_column to the following column
(A -> B -> C -> D -> A ...). A failed test never calls this script, so the same column
is selected again by the next run.

Safety: the column passed with --column must be the one the state says is under test.
If another run already moved the rotation on, nothing is changed and the script fails,
so a column is never skipped or completed twice.

Usage:  python3 scripts/complete-column.py --column B [--run-id 123] [--build 47] [--report-name ...]
"""
import argparse
import csv
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APPLICATION = "performance-test"
HISTORY_LIMIT = 100


def fail(message):
    print(f"::error::{message}", file=sys.stderr)
    sys.exit(1)


def write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def column_names(path):
    if not path.is_file():
        fail(f"Missing {path}")
    text = path.read_text(encoding="utf-8-sig")
    first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
    delimiter = ";" if ";" in first_line else ","
    header = next(csv.reader(io.StringIO(first_line), delimiter=delimiter, skipinitialspace=True), [])
    names = [n.strip() for n in header if n.strip()]
    if not names:
        fail(f"No column names in the first line of {path}")
    return names


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--column", required=True, help="the column the successful test used")
    p.add_argument("--master", default=str(ROOT / "data" / "master.csv"))
    p.add_argument("--state", default=str(ROOT / "data" / "column-state.json"))
    p.add_argument("--run-id", default="")
    p.add_argument("--build", default="")
    p.add_argument("--report-name", default="")
    p.add_argument("--test-prefix", default="TEST-")
    args = p.parse_args()

    names = column_names(Path(args.master))
    state_path = Path(args.state)
    state = {"application": APPLICATION, "next_column": None, "completed_runs": 0,
             "last_completed_column": None, "history": []}
    if state_path.is_file():
        try:
            state.update(json.loads(state_path.read_text(encoding="utf-8-sig")))
        except json.JSONDecodeError as err:
            fail(f"{state_path} is not valid JSON: {err}")
    if not isinstance(state.get("history"), list):
        state["history"] = []

    tested = next((n for n in names if n.lower() == args.column.strip().lower()), None)
    if tested is None:
        fail(f"Column '{args.column}' not found in master.csv. Columns: {names}")

    # The column under test according to the state (same rule as select-column.py)
    nxt, last = state.get("next_column"), state.get("last_completed_column")
    if nxt in names:
        expected = nxt
    elif last in names:
        expected = names[(names.index(last) + 1) % len(names)]
    else:
        expected = names[0]
    if tested != expected:
        fail(f"State expects column {expected} to be under test, not {tested}: another run or a manual "
             f"change moved the rotation meanwhile. Nothing changed.")

    test_no = int(state.get("completed_runs", 0)) + 1
    following = names[(names.index(tested) + 1) % len(names)]
    state["application"] = state.get("application") or APPLICATION
    state["completed_runs"] = test_no
    state["last_completed_column"] = tested
    state["next_column"] = following
    state["history"] = (state["history"] + [{
        "test": f"{args.test_prefix}{test_no:02d}",
        "column": tested,
        "report": args.report_name,
        "build": args.build,
        "run_id": args.run_id,
        "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }])[-HISTORY_LIMIT:]
    write_atomic(state_path, json.dumps(state, indent=2) + "\n")

    wrapped = names.index(following) == 0
    print(f"Completed {args.test_prefix}{test_no:02d} with column {tested}; next run uses column {following}"
          + (" (rotation starts over)" if wrapped else ""))
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"completed_column={tested}\nnext_column={following}\n"
                     f"completed_runs={test_no}\nwrapped={'true' if wrapped else 'false'}\n")


if __name__ == "__main__":
    main()
