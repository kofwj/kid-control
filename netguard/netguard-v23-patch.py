#!/usr/bin/env python3
"""netguard v2.3 patch (run on 200.5 as root, in /opt/netguard).
Adds:
  - db.set_remaining_grant / db.resume_session
  - POST /profiles/{name}/pause (block, keep remaining) and /resume (un-block
    without adding time; clamps a previous 1e6 unlimited grant to daily-used)
  - scheduler_tick: device profiles only tick when one of their IPs had a DNS
    query in AdGuard in the last ACTIVITY_WINDOW_MIN minutes (default 5).
    Querylog fetch failure -> old behaviour (tick), with a warning log.
Existing endpoints (/grant /subtract /block /unblock) are untouched.
"""
import sys

DB_PATH = "/opt/netguard/db.py"
APP_PATH = "/opt/netguard/app.py"


def replace(path, old, new, count=1):
    src = open(path).read()
    n = src.count(old)
    assert n == count, f"{path}: expected {count}x, found {n}x: {old[:90]!r}"
    open(path, "w").write(src.replace(old, new))
    print(f"patched {path}: {old[:60]!r}...")


# ---- db.py ---------------------------------------------------------------
replace(DB_PATH,
"""def set_status(name: str, status: str, reset_session: bool = False):""",
"""def set_remaining_grant(name: str, minutes: float):
    \"\"\"Ustawia pozostały przyznany czas (korekta, np. po odblokowaniu bez limitu).\"\"\"
    with get_conn() as conn:
        conn.execute(
            "UPDATE profiles SET remaining_grant_min = MAX(0, ?), "
            "updated_at = ? WHERE name = ?",
            (minutes, time.time(), name),
        )


def resume_session(name: str):
    \"\"\"Wznawia dostęp bez dodawania czasu (zachowuje remaining_grant_min).\"\"\"
    with get_conn() as conn:
        conn.execute(
            "UPDATE profiles SET status='allowed', "
            "session_started_at=COALESCE(session_started_at, ?), "
            "last_notified_min=0, updated_at=? WHERE name=?",
            (time.time(), time.time(), name),
        )


def set_status(name: str, status: str, reset_session: bool = False):""")

# ---- app.py: imports ------------------------------------------------------
replace(APP_PATH,
"""import asyncio
import ipaddress
import logging
import os
import time
from pathlib import Path""",
"""import asyncio
import ipaddress
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path""")

# ---- app.py: activity window constant ------------------------------------
replace(APP_PATH,
"""TICK_SECONDS = float(os.environ.get("TICK_SECONDS", "30"))""",
"""TICK_SECONDS = float(os.environ.get("TICK_SECONDS", "30"))
ACTIVITY_WINDOW_MIN = float(os.environ.get("ACTIVITY_WINDOW_MIN", "5"))""")

# ---- app.py: activity helpers (insert before scheduler_tick) --------------
replace(APP_PATH,
"""async def scheduler_tick(force_reconcile: bool = False):""",
'''def _parse_query_time(ts: str):
    """Parsuje czas AdGuard (np. 2026-12-09T15:11:29.985592444+08:00, nanosekundy)."""
    try:
        if "." in ts:
            head, rest = ts.split(".", 1)
            i = 0
            while i < len(rest) and rest[i].isdigit():
                i += 1
            ts = head + "." + rest[:6] + rest[i:]
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:  # noqa: BLE001
        return None


async def _recently_active_ips():
    """IP, które pytały o DNS w ostatnich ACTIVITY_WINDOW_MIN minutach.

    Zwraca None, gdy querylog nie dał się pobrać (nie wiadomo -> liczymy jak dawniej).
    """
    try:
        log = await adguard.get_querylog(500)
    except Exception:  # noqa: BLE001
        logger.warning("Nie udało się pobrać querylog do kontroli aktywności - liczę czas jak dawniej")
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=ACTIVITY_WINDOW_MIN)
    active: set[str] = set()
    for e in log.get("data", []):
        ts = _parse_query_time(e.get("time") or "")
        if ts is None or ts < cutoff:
            continue
        c = e.get("client")
        if c:
            active.add(c)
    return active


async def scheduler_tick(force_reconcile: bool = False):''')

# ---- app.py: gate the tick on activity ------------------------------------
replace(APP_PATH,
"""    for p in db.list_profiles():
        db.reset_daily_if_needed(p["name"])
        if p["status"] != "allowed":
            continue

        db.apply_tick(p["name"], elapsed_min)""",
"""    active_ips = None  # leniwe: pobieramy querylog tylko, gdy jest dozwolony profil urządzenia
    for p in db.list_profiles():
        db.reset_daily_if_needed(p["name"])
        if p["status"] != "allowed":
            continue

        if p["kind"] == "device":
            # Urządzenie bez ruchu DNS nie zużywa czasu (np. wyłączony laptop).
            if active_ips is None:
                active_ips = await _recently_active_ips()
            if active_ips is not None and not (set(p["ips"]) & active_ips):
                continue

        db.apply_tick(p["name"], elapsed_min)""")

# ---- app.py: pause / resume endpoints (insert before /events) -------------
replace(APP_PATH,
"""@app.get("/events")""",
'''@app.post("/profiles/{name}/pause")
async def api_pause(name: str):
    """Pauza: blokuje, ale ZACHOWUJE remaining_grant_min (w przeciwieństwie do /block)."""
    p = db.get_profile(name)
    if not p:
        raise HTTPException(404, "brak takiego profilu")
    db.set_status(name, "blocked", reset_session=False)
    db.add_event(name, "paused", "pauza - pozostały czas zachowany")
    await apply_for(p["kind"], "paused")
    return _present(db.get_profile(name))


@app.post("/profiles/{name}/resume")
async def api_resume(name: str):
    """Wznowienie bez dodawania czasu. Poprzednie odblokowanie 'bez limitu'
    (remaining ~1e6) przycina do sensownej wartości: dzienny limit minus zużyte."""
    p = db.get_profile(name)
    if not p:
        raise HTTPException(404, "brak takiego profilu")
    if p["remaining_grant_min"] > UNLIMITED_THRESHOLD_MIN:
        daily = p["daily_limit_min"] or 0
        sane = max(0.0, daily - p["used_today_min"]) if daily else 60.0
        db.set_remaining_grant(name, sane)
        db.add_event(name, "resume_clamped",
                     f"pozostały czas był bez limitu - przycięty do {sane:.1f} min")
    db.resume_session(name)
    db.add_event(name, "resumed", "wznowienie - bez dodawania czasu")
    await apply_for(p["kind"], "resumed")
    return _present(db.get_profile(name))


@app.get("/events")''')

print("netguard v2.3 patch applied OK")
