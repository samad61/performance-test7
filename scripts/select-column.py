#!/usr/bin/env python3
"""Select the master.csv column for this performance-test run (does NOT advance the rotation).

Rotation A -> B -> C -> D -> A ...: the column to test is the one in data/column-state.json
that has not been completed yet. This script only reads that state; the rotation moves on
only when scripts/complete-column.py is run after a SUCCESSFUL test. So a failed or
cancelled run simply selects the same column again next time.

Writes data/selected_users.csv: every non-blank value of the selected column, under the
header USERNAME,username,selectedValue, for a JMeter "CSV Data Set Config" (shared by all
threads of an engine = a thread-safe counter per engine; recycles at the end of the file).

master.csv: UTF-8 with or without BOM, ',' or ';' delimiter, quoted fields, blank lines
skipped, first line = column names (A,B,C,D or any names).

Refill notice: the first time a cycle loads the notice column (default C), the outputs say
notice=true and list the columns already used in this cycle (A,B) as refill_columns, so
the workflow can email that test data is running out. A failed run that loads C again does
not repeat the notice (scripts/notify-refill.py records it in column-state.json).

Usage:  python3 scripts/select-column.py [--column C] [--notice-column C] [--dry-run]
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APPLICATION = "performance-test"


def fail(message):
    print(f"::error::{message}", file=sys.stderr)
    sys.exit(1)


def warn(message):
    print(f"::warning::{message}", file=sys.stderr)


def write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_csv(path):
    """Return (columns [(position, name)], data_rows)."""
    if not path.is_file():
        fail(f"Missing {path}")
    text = path.read_text(encoding="utf-8-sig")              # utf-8-sig drops a BOM
    first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
    delimiter = ";" if ";" in first_line else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter, skipinitialspace=True)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        fail(f"{path} needs a header row and at least one data row")
    columns = [(pos, name.strip()) for pos, name in enumerate(rows[0]) if name.strip()]
    if not columns:
        fail(f"No column names in the first line of {path}")
    return columns, rows[1:]


def load_state(path):
    state = {"application": APPLICATION, "next_column": None, "completed_runs": 0,
             "last_completed_column": None, "history": []}
    if path.is_file():
        try:
            state.update(json.loads(path.read_text(encoding="utf-8-sig")))
        except json.JSONDecodeError as err:
            fail(f"{path} is not valid JSON: {err}")
    if not isinstance(state.get("history"), list):
        state["history"] = []
    return state


def resolve_next(names, state):
    """Column to test now: next_column if it still exists, else the one after the last
    completed column, else the first column."""
    nxt = state.get("next_column")
    if nxt in names:
        return names.index(nxt)
    last = state.get("last_completed_column")
    if nxt:
        warn(f"next_column '{nxt}' is not in master.csv {names}; working it out again")
    if last in names:
        return (names.index(last) + 1) % len(names)
    return 0


def threads_from_config(config):
    """Thread count (first 'concurrency:') from the Taurus config, else 1."""
    if config.is_file():
        match = re.search(r"^\s*(?:-\s*)?concurrency:\s*(\d+)", config.read_text(encoding="utf-8"), re.M)
        if match:
            return int(match.group(1))
    return 1


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--master", default=str(ROOT / "data" / "master.csv"))
    p.add_argument("--state", default=str(ROOT / "data" / "column-state.json"))
    p.add_argument("--output", default=str(ROOT / "data" / "selected_users.csv"))
    p.add_argument("--config", default=str(ROOT / "config" / "test-config.yml"),
                   help="Taurus config, read for the thread count (minimum usernames per column)")
    p.add_argument("--variables", default="USERNAME,username,selectedValue",
                   help="JMeter variable names = header of the output file")
    p.add_argument("--min-rows", type=int, default=0, help="default: 'concurrency' from --config")
    p.add_argument("--column", default="", help="test this column instead (does not change the rotation)")
    p.add_argument("--test-prefix", default="TEST-")
    p.add_argument("--notice-column", default="C",
                   help="column whose first load sends the refill notice (default C; empty = no notice)")
    p.add_argument("--dry-run", action="store_true", help="print the selection, write nothing")
    args = p.parse_args()

    columns, rows = read_csv(Path(args.master))
    names = [name for _, name in columns]
    state = load_state(Path(args.state))

    forced = args.column.strip()
    if forced:
        idx = next((k for k, n in enumerate(names) if n.lower() == forced.lower()), None)
        if idx is None:
            fail(f"Column '{forced}' not found. Columns: {names}")
    else:
        idx = resolve_next(names, state)
    pos, column = columns[idx]

    values, blank, short = [], 0, 0
    for cells in rows:
        if pos >= len(cells):
            short += 1
        elif cells[pos].strip():
            values.append(cells[pos].strip())
        else:
            blank += 1
    need = max(args.min_rows if args.min_rows > 0 else threads_from_config(Path(args.config)), 1)
    if len(values) < need:
        fail(f"Column '{column}' has {len(values)} usable values, need at least {need} "
             f"(threads in the config; blank {blank}, short rows {short})")
    dupes = [v for v, n in Counter(values).items() if n > 1]
    if dupes:
        warn(f"Column '{column}' repeats {len(dupes)} username(s), e.g. {dupes[:3]}")

    # Refill notice: first load of the notice column in this cycle (not for a hand-picked column).
    # The key is completed_runs, which stays the same while a failed column is retried.
    notice_col = args.notice_column.strip()
    notice_key = int(state.get("completed_runs", 0))
    notice = bool(notice_col) and not forced and column.lower() == notice_col.lower() \
        and state.get("refill_notice_for_run") != notice_key
    refill = names[:idx]
    if notice_col and notice_col.lower() not in [n.lower() for n in names]:
        warn(f"Notice column '{notice_col}' is not in master.csv {names}; no refill notice will be sent")
    if notice:
        print(f"Refill notice: column {column} is loaded; columns {', '.join(refill) or '-'} are used up")

    test_no = int(state.get("completed_runs", 0)) + 1
    test_id = f"{args.test_prefix}{test_no:02d}"
    report_name = f"{state.get('application') or APPLICATION}_{test_id}_{column}"
    print(f"{test_id}: column {column} ({'forced' if forced else 'rotation'}) | columns {names} | "
          f"{len(values)} usernames (blank skipped {blank}, short rows {short}) | report {report_name}")
    if args.dry_run:
        return

    variables = [v.strip() for v in args.variables.split(",") if v.strip()] or ["USERNAME"]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(variables)
    writer.writerows([v] * len(variables) for v in values)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(out, buf.getvalue())

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"column={column}\nindex={idx}\ncolumns={len(names)}\nrows={len(values)}\n"
                     f"test_id={test_id}\nreport_name={report_name}\nforced={'true' if forced else 'false'}\n"
                     f"selected_file={out}\n"
                     f"notice={'true' if notice else 'false'}\nnotice_key={notice_key}\n"
                     f"refill_columns={','.join(refill)}\nlast_column={names[-1]}\nfirst_column={names[0]}\n")


if __name__ == "__main__":
    main()
