#!/usr/bin/env python3
"""
ASU seat watcher: sends a notification when a seat opens in a class section.

Default target: CSE 340, Spring 2027 (term 2271), class #18607 (David Claveau).
Other CSE 340 sections are ignored, even if they have open seats.
No third-party packages needed (Python 3.8+).

Notifications go to:
  - your phone/desktop through ntfy.sh (free, no account; install the ntfy app
    and subscribe to the topic you set below), and
  - a desktop pop-up on macOS / Linux when running on your computer.

Usage:
  python3 asu_seat_watch.py            # check every 3 minutes until you stop it
  python3 asu_seat_watch.py --once     # check once (for cron / GitHub Actions)
  python3 asu_seat_watch.py --list     # show every CSE 340 section and exit
  python3 asu_seat_watch.py --test-notify   # send a test notification
  python3 asu_seat_watch.py --simulate-open # real check + sample "seat open" alert
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

# ---------------------------------------------------------------- settings ---
SUBJECT = "CSE"
CATALOG_NBR = "340"
TERM = "2271"                  # 2271 = Spring 2027
CAMPUS = "A"                   # A = all campuses + online (same as your link)
INSTRUCTOR_MATCH = "clav"      # case-insensitive piece of the instructor's name
                               # ("clav" matches Claveau / Claveu). Set to "" to
                               # watch every section.
CLASS_NUMBERS = ["18607"]      # David Claveau, T Th 10:30-11:45, Tempe COOR170.
                               # When this is set, ONLY these sections are watched
                               # and INSTRUCTOR_MATCH is ignored.

# "any"        -> alert when any seat is open, including reserved seats
# "unreserved" -> alert only when seats open to everyone are available
ALERT_ON = "any"

CHECK_EVERY_SECONDS = 180      # please keep this at 2+ minutes

# Pick a hard-to-guess topic name; anyone who knows it can read the alerts.
# Can also be set with the NTFY_TOPIC environment variable.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")

STATE_FILE = os.environ.get(
    "SEAT_STATE_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "seat_state.json"),
)
# -----------------------------------------------------------------------------

API = "https://eadvs-cscc-catalog-api.apps.asu.edu/catalog-microservices/api/v1/search/classes"
CLASS_PAGE = (
    "https://catalog.apps.asu.edu/catalog/classes/classlist?"
    f"campusOrOnlineSelection={CAMPUS}&catalogNbr={CATALOG_NBR}&honors=F&promod=F"
    f"&searchType=all&subject={SUBJECT}&term={TERM}"
)


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def fetch_sections():
    params = {
        "refine": "Y",
        "campusOrOnlineSelection": CAMPUS,
        "catalogNbr": CATALOG_NBR,
        "honors": "F",
        "promod": "F",
        "searchType": "all",
        "subject": SUBJECT,
        "term": TERM,
    }
    req = urllib.request.Request(
        API + "?" + urllib.parse.urlencode(params),
        headers={
            # The public class search sends this literal header when signed out.
            "Authorization": "Bearer null",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (personal seat watcher)",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)

    classes = data.get("classes") or []
    total = (data.get("total") or {}).get("value")
    if total is not None and total != len(classes):
        log(f"warning: API returned {len(classes)} of {total} sections")
    return [parse_section(c) for c in classes]


def as_int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def parse_section(c):
    clas = c.get("CLAS") or {}
    seats = c.get("seatInfo") or {}
    cap = as_int(seats.get("ENRL_CAP", clas.get("ENRLCAP")))
    tot = as_int(seats.get("ENRL_TOT", clas.get("ENRLTOT")))
    open_all = max(cap - tot, 0)

    open_reserved = 0
    for r in c.get("reservedSeatsInfo") or []:
        open_reserved += max(as_int(r.get("ENRL_CAP")) - as_int(r.get("ENRL_TOT")), 0)
    open_reserved = min(open_reserved, open_all)

    instructors = clas.get("INSTRUCTORSLIST") or []
    if isinstance(instructors, str):
        instructors = [instructors]

    days = c.get("DAYLIST") or clas.get("DAYLIST") or ""
    if isinstance(days, list):
        days = " ".join(days)

    return {
        "nbr": str(clas.get("CLASSNBR", "")),
        "instructors": ", ".join(i for i in instructors if i) or "Staff",
        "days": days,
        "start": clas.get("STARTTIME", ""),
        "end": clas.get("ENDTIME", ""),
        "campus": clas.get("CAMPUS", ""),
        "cap": cap,
        "enrolled": tot,
        "open": open_all,
        "open_unreserved": open_all - open_reserved,
    }


def is_target(s):
    if CLASS_NUMBERS:
        return s["nbr"] in CLASS_NUMBERS
    return INSTRUCTOR_MATCH.lower() in s["instructors"].lower()


def alert_count(s):
    return s["open"] if ALERT_ON == "any" else s["open_unreserved"]


def describe(s):
    when = f"{s['days']} {s['start']}-{s['end']}".strip(" -")
    return (f"#{s['nbr']} {s['instructors']} | {when} | {s['campus']} | "
            f"{s['enrolled']}/{s['cap']} enrolled, {s['open']} open "
            f"({s['open_unreserved']} unreserved)")


def notify(title, message, url=None):
    log(f"NOTIFY: {title} - {message}")
    if NTFY_TOPIC:
        try:
            headers = {"Title": title, "Priority": "urgent", "Tags": "rotating_light"}
            if url:
                headers["Click"] = url
            req = urllib.request.Request(
                f"{NTFY_SERVER}/{NTFY_TOPIC}",
                data=message.encode("utf-8"),
                headers=headers,
                method="POST",
            )
            urllib.request.urlopen(req, timeout=15).close()
        except Exception as e:  # keep watching even if a push fails
            log(f"ntfy push failed: {e}")
    if os.environ.get("GITHUB_ACTIONS"):
        return
    try:
        system = platform.system()
        if system == "Darwin":
            script = f"display notification {json.dumps(message)} with title {json.dumps(title)} sound name \"Glass\""
            subprocess.run(["osascript", "-e", script], check=False)
        elif system == "Linux":
            subprocess.run(["notify-send", "-u", "critical", title, message], check=False)
    except FileNotFoundError:
        pass


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"open": {}, "failures": 0}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def check_once(state):
    try:
        sections = fetch_sections()
    except Exception as e:
        state["failures"] = state.get("failures", 0) + 1
        log(f"check failed ({state['failures']} in a row): {e}")
        if state["failures"] == 5:
            notify("Seat watcher is failing",
                   f"{SUBJECT} {CATALOG_NBR} checks have failed 5 times in a row: {e}")
        return state
    state["failures"] = 0

    targets = [s for s in sections if is_target(s)]
    if not targets:
        log(f"no sections match instructor '{INSTRUCTOR_MATCH}' / {CLASS_NUMBERS} "
            f"out of {len(sections)} - run with --list to check names")
        return state

    previous = state.get("open", {})
    current = {}
    for s in targets:
        n = alert_count(s)
        current[s["nbr"]] = n
        before = previous.get(s["nbr"], 0)
        log(describe(s))
        if n > before:
            notify(f"{SUBJECT} {CATALOG_NBR} seat open! ({n})",
                   f"{describe(s)}\nAdd: https://go.oasis.asu.edu/addclass?STRM={TERM}&ASU_CLASS_NBR={s['nbr']}",
                   url=f"https://go.oasis.asu.edu/addclass?STRM={TERM}&ASU_CLASS_NBR={s['nbr']}")
    state["open"] = current
    return state


def simulate_open():
    """Real ASU check, then send the exact alert you'd get if a seat opened.
    Does not touch the saved seat counts."""
    sections = [s for s in fetch_sections() if is_target(s)]
    if not sections:
        raise SystemExit("no matching section found - the real check would not work")
    for s in sections:
        log("real data: " + describe(s))
        add = f"https://go.oasis.asu.edu/addclass?STRM={TERM}&ASU_CLASS_NBR={s['nbr']}"
        notify(f"TEST - {SUBJECT} {CATALOG_NBR} seat open!",
               f"(Test only, the class is still {s['enrolled']}/{s['cap']}.)\n{describe(s)}\nAdd: {add}",
               url=add)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--once", action="store_true", help="check once and exit")
    p.add_argument("--list", action="store_true", help="list all sections and exit")
    p.add_argument("--test-notify", action="store_true", help="send a test notification")
    p.add_argument("--simulate-open", action="store_true",
                   help="real ASU check, then send a sample 'seat open' alert")
    args = p.parse_args()

    if args.simulate_open:
        simulate_open()
        return
    if args.test_notify:
        notify("Seat watcher test", f"Notifications work. Watching {SUBJECT} {CATALOG_NBR}.", url=CLASS_PAGE)
        return
    if args.list:
        for s in fetch_sections():
            mark = "*" if is_target(s) else " "
            print(f"{mark} {describe(s)}")
        print("\n* = sections this script watches")
        return

    if not NTFY_TOPIC:
        log("NTFY_TOPIC not set: you'll only get desktop pop-ups, not phone alerts")

    state = load_state()
    if args.once:
        save_state(check_once(state))
        return

    log(f"watching {SUBJECT} {CATALOG_NBR} (term {TERM}) every {CHECK_EVERY_SECONDS}s - Ctrl+C to stop")
    while True:
        state = check_once(state)
        save_state(state)
        time.sleep(CHECK_EVERY_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
