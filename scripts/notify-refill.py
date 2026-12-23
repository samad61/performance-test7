#!/usr/bin/env python3
"""Email that test data is running out, the first time a cycle loads column C.

Called by .github/workflows/orchestrator.yml when scripts/select-column.py reports
notice=true. After the email is sent, it records the notice in data/column-state.json
(refill_notice_for_run), so a failed run that loads column C again does not send it twice.
The next cycle sends it again.

Settings (GitHub: Settings -> Secrets and variables -> Actions):
  variables  PTEST_SMTP_HOST      mail server, e.g. smtp.office365.com
             PTEST_SMTP_PORT      587 (STARTTLS, default) or 465 (SSL)
             PTEST_SMTP_SECURITY  optional: starttls | ssl | none (default: from the port)
             PTEST_MAIL_FROM      sender address
             PTEST_MAIL_TO        recipients, separated by commas
  secrets    PTEST_SMTP_USERNAME  optional: mail account to log in with
             PTEST_SMTP_PASSWORD  optional: its password or app password

Never fails the run: a missing setting or a mail error gives a warning, and the notice is
tried again on the next run that loads the column.

Usage: python3 scripts/notify-refill.py --key 2 --column C --refill A,B [--last D] [--test-id TEST-03]
"""
import argparse
import json
import os
import re
import smtplib
import ssl
import sys
import tempfile
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APPLICATION = "performance-test"


def env(name, default=""):
    return os.environ.get(name, default).strip()


def summary(line):
    path = env("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"- {line}\n")


def warn(message):
    print(f"::warning::{message}")
    summary(f"Refill email not sent: {message}")


def output(key, value):
    path = env("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


def record_notice(state_path, key):
    state = json.loads(state_path.read_text(encoding="utf-8-sig")) if state_path.is_file() else {}
    state["refill_notice_for_run"] = key
    fd, tmp = tempfile.mkstemp(dir=state_path.parent, prefix=f".{state_path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(json.dumps(state, indent=2) + "\n")
    os.replace(tmp, state_path)


def build_message(args):
    refill = [c for c in args.refill.split(",") if c.strip()]
    cols = " and ".join([", ".join(refill[:-1]), refill[-1]] if len(refill) > 1 else refill) or "-"
    subject = f"[{APPLICATION}] Test data running out: refill column{'s' if len(refill) > 1 else ''} {cols}"
    body = (
        f"{APPLICATION}: the run {args.test_id} loads its usernames from column {args.column} of data/master.csv.\n\n"
        f"Column{'s' if len(refill) > 1 else ''} {cols} {'have' if len(refill) > 1 else 'has'} already been used "
        f"in this cycle and need new, unregistered usernames. After column {args.last} the rotation starts "
        f"over at column {refill[0] if refill else 'A'}.\n\n"
        f"What to do:\n"
        f"  1. In data/master.csv on branch {env('REF') or 'main'}, replace the usernames in "
        f"column{'s' if len(refill) > 1 else ''} {cols}\n"
        f"     (keep the first line with the column names, each username only once in the file).\n"
        f"  2. Commit the file. Nothing else to run: the next runs read master.csv as it is.\n"
        f"     Do not change column {args.column} or later columns while they are still to be used.\n\n"
        f"Workflow run: {env('RUN_URL')}\n\nSent by the Performance Test Orchestrator.\n")
    return re.sub(r"[\r\n]+", " ", subject), body


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--key", required=True, type=int, help="notice_key from select-column.py")
    p.add_argument("--column", required=True, help="column loaded now, e.g. C")
    p.add_argument("--refill", required=True, help="columns to refill, e.g. A,B")
    p.add_argument("--last", default="D", help="last column of master.csv")
    p.add_argument("--test-id", default="this run")
    p.add_argument("--state", default=str(ROOT / "data" / "column-state.json"))
    args = p.parse_args()

    subject, body = build_message(args)
    print(f"Notice: {subject}")
    output("sent", "false")

    host, mail_from = env("SMTP_HOST"), env("MAIL_FROM")
    recipients = [a.strip() for a in re.split(r"[,;]", env("MAIL_TO")) if a.strip()]
    if not host or not mail_from or not recipients:
        warn("set the repository variables PTEST_SMTP_HOST, PTEST_MAIL_FROM and PTEST_MAIL_TO "
             "(Settings -> Secrets and variables -> Actions -> Variables) to email this notice.")
        return
    try:
        port = int(env("SMTP_PORT", "587") or "587")
    except ValueError:
        warn(f"PTEST_SMTP_PORT '{env('SMTP_PORT')}' is not a number")
        return
    security = (env("SMTP_SECURITY") or ("ssl" if port == 465 else "starttls")).lower()
    if security not in ("starttls", "ssl", "none"):
        warn(f"PTEST_SMTP_SECURITY must be starttls, ssl or none, not '{security}'")
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = mail_from
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=mail_from.split("@")[-1] or None)
    msg.set_content(body)
    try:
        context = ssl.create_default_context()
        server = (smtplib.SMTP_SSL(host, port, context=context, timeout=30) if security == "ssl"
                  else smtplib.SMTP(host, port, timeout=30))
        with server:
            server.ehlo()
            if security == "starttls":
                server.starttls(context=context)
                server.ehlo()
            if env("SMTP_USERNAME"):
                server.login(env("SMTP_USERNAME"), os.environ.get("SMTP_PASSWORD", ""))
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as err:
        warn(f"could not send through {host}:{port} ({security}): {type(err).__name__}: {err}")
        return

    record_notice(Path(args.state), args.key)
    output("sent", "true")
    print(f"Emailed to {len(recipients)} recipient(s); notice recorded in column-state.json")
    summary(f"Emailed: {subject}")


if __name__ == "__main__":
    try:
        main()
    except Exception as err:  # a notice must never fail the test run
        warn(f"unexpected error: {type(err).__name__}: {err}")
    sys.exit(0)
