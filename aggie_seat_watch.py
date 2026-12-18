#!/usr/bin/env python3
"""
Aggie Seat Watch - fast open-seat alerts for Texas A&M sections.

Polls Howdy's public class search and sends an urgent push notification
(ntfy app) the moment a watched CRN flips from closed to open.

Setup (one time):
  1. Install Python 3 (python.org) on your laptop.
  2. pip install requests
  3. Install the free "ntfy" app on your iPhone, tap +, subscribe to the
     topic name you put in NTFY_TOPIC below (make it long and random).
  4. Edit CRNS below, then run:  python3 aggie_seat_watch.py
  Keep the laptop awake and online (Mac: run  caffeinate -i python3 aggie_seat_watch.py).
"""

import json
import os
import sys
import time
import random
import platform
import subprocess
import threading
import requests

# ---------------- EDIT THESE ----------------
# Watch every section of a course taught by a professor.
# Format: ("SUBJECT", "NUMBER", "professor last name")  - use "" for any professor
COURSES = [
    ("CHEM", "120", "Zhu"),
]
CRNS = []                          # optional: specific CRNs too, e.g. ["12345"]
TERM_CODE = "202711"               # Spring 2027, College Station (YYYY + 1=Spring/2=Summer/3=Fall + 1=CS)
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "aggie-seats-change-this-to-something-random-8273")
POLL_SECONDS = 3                   # fastest safe rate; lower risks Howdy blocking you
MAX_RUNTIME = float(os.environ.get("MAX_RUNTIME", "0"))  # seconds; 0 = forever (GitHub uses this)
LAPTOP_ALARM = os.environ.get("LAPTOP_ALARM", "1") == "1"  # loud sound + popup on a laptop
# --------------------------------------------

HOWDY_URL = "https://howdy.tamu.edu/api/course-sections"
REGISTER_URL = "https://howdy.tamu.edu/uPortal/p/TAMU-Registration"
HEADERS = {
    "Content-Type": "application/json",
    "Accept-Encoding": "gzip",
    "User-Agent": "Mozilla/5.0 (aggie-seat-watch; personal use)",
}


def fetch_sections(session):
    body = {"startRow": 0, "endRow": 0, "termCode": TERM_CODE, "publicSearch": "Y"}
    r = session.post(HOWDY_URL, data=json.dumps(body), headers=HEADERS, timeout=30)
    if r.status_code in (403, 429, 503):
        raise Backoff(f"Howdy said {r.status_code}")
    r.raise_for_status()
    return r.json()


class Backoff(Exception):
    pass


def instructor_text(s):
    """All instructor info for a section, lowercased (handles Howdy's JSON field)."""
    parts = []
    for k, v in s.items():
        if "INSTRCTR" in k.upper() or "INSTRUCTOR" in k.upper() or "PROF" in k.upper():
            parts.append(str(v))
    return " ".join(parts).lower()


def matches(s, crns, courses):
    crn = str(s.get("SWV_CLASS_SEARCH_CRN", "")).strip()
    if crn in crns:
        return True
    subj = str(s.get("SWV_CLASS_SEARCH_SUBJECT", "")).strip().upper()
    num = str(s.get("SWV_CLASS_SEARCH_COURSE", "")).strip()
    for c_subj, c_num, prof in courses:
        if subj == c_subj.upper() and num == str(c_num) and (not prof or prof.lower() in instructor_text(s)):
            return True
    return False


def section_status(rows, crns, courses=()):
    """Return {crn: (is_open, label)} for every watched section."""
    out = {}
    crns = set(crns)
    for s in rows:
        if not matches(s, crns, courses):
            continue
        crn = str(s.get("SWV_CLASS_SEARCH_CRN", "")).strip()
        is_open = str(s.get("STUSEAT_OPEN", "")).upper() == "Y"
        label = "{} {}-{}".format(
            s.get("SWV_CLASS_SEARCH_SUBJECT", "?"),
            s.get("SWV_CLASS_SEARCH_COURSE", "?"),
            s.get("SWV_CLASS_SEARCH_SECTION", "?"),
        )
        out[crn] = (is_open, label)
    return out


def laptop_alarm(title, msg):
    """Instant local alert - no internet hop."""
    try:
        osname = platform.system()
        if osname == "Darwin":
            subprocess.Popen(["osascript", "-e", f'display notification "{msg}" with title "{title}" sound name "Sosumi"'])
            for _ in range(3):
                subprocess.Popen(["afplay", "/System/Library/Sounds/Sosumi.aiff"])
        elif osname == "Windows":
            import winsound
            for _ in range(5):
                winsound.Beep(1500, 250)
        else:
            print("\a" * 5)
    except Exception as e:
        print("  ! laptop alarm failed:", e)


def notify(title, msg, urgent=True):
    """Fire-and-forget so the next check is never delayed."""
    threading.Thread(target=_send, args=(title, msg, urgent), daemon=True).start()
    if urgent and LAPTOP_ALARM:
        threading.Thread(target=laptop_alarm, args=(title, msg), daemon=True).start()


def _send(title, msg, urgent):
    try:
        requests.post(
            "https://ntfy.sh/" + NTFY_TOPIC,
            data=msg.encode("utf-8"),
            headers={
                "Title": title,
                "Priority": "5" if urgent else "3",
                "Tags": "rotating_light" if urgent else "information_source",
                "X-Priority": "5" if urgent else "3",
                "Click": REGISTER_URL,
            },
            timeout=10,
        )
    except requests.RequestException as e:
        print("  ! notify failed:", e)


def main():
    if not CRNS and not COURSES:
        sys.exit("Add COURSES or CRNS at the top of the file first.")
    session = requests.Session()
    last = {}
    fails = 0
    what = [f"{a} {b}" + (f" ({p})" if p else "") for a, b, p in COURSES] + [f"CRN {c}" for c in CRNS]
    print(f"Watching {', '.join(what)} for term {TERM_CODE} every {POLL_SECONDS}s. Ctrl+C to stop.")
    if os.environ.get("QUIET_START", "").lower() not in ("true", "1"):
        notify("Seat watch started", "Watching: " + ", ".join(what), urgent=False)

    start = time.monotonic()
    while True:
        if MAX_RUNTIME and time.monotonic() - start > MAX_RUNTIME:
            print("\nRuntime limit reached, handing off to next run.")
            return
        t0 = time.monotonic()
        try:
            status = section_status(fetch_sections(session), CRNS, COURSES)
            took = time.monotonic() - t0
            fails = 0
            if not last:
                missing = [c for c in CRNS if c not in status]
                if missing:
                    print("  ! CRN(s) not found:", ", ".join(missing), "- check CRN/TERM_CODE")
                if not status:
                    print("  ! No matching sections found - check course, professor spelling, TERM_CODE")
                else:
                    found = ", ".join(f"{l} (CRN {c}) {'OPEN' if o else 'closed'}" for c, (o, l) in status.items())
                    print("Found sections:", found)
                    notify("Found your sections", found, urgent=False)
                if not status:
                    notify("No sections matched", "Check course/professor/term", urgent=False)
            for crn, (is_open, label) in status.items():
                was_open = last.get(crn)
                if is_open and not was_open:
                    msg = f"{label} (CRN {crn}) just OPENED. Register NOW - tap to open Howdy."
                    print(time.strftime("%H:%M:%S"), "OPEN ->", label, crn)
                    notify(f"OPEN: {label}", msg)
                elif was_open and not is_open:
                    print(time.strftime("%H:%M:%S"), "closed again ->", label, crn)
                last[crn] = is_open
            n_open = sum(1 for o, _ in status.values() if o)
            print(time.strftime("%H:%M:%S"), f"[{took:.1f}s]", f"{len(status)} sections watched, {n_open} open   ", end="\r")
        except Backoff as e:
            print("\n  ! slowing down:", e)
            notify("Seat watch slowed down", str(e) + " - backing off 60s", urgent=False)
            time.sleep(60)
            continue
        except Exception as e:
            fails += 1
            print("\n  ! check failed:", e)
            if fails == 20:
                notify("Seat watch having trouble", f"20 failed checks in a row: {e}", urgent=False)
            took = time.monotonic() - t0
        # start the next check POLL_SECONDS after this one STARTED (download time counts)
        time.sleep(max(0.5, POLL_SECONDS - took) + random.uniform(0, 0.5))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
