"""Activity log: who signed in, what they opened, and what they changed.

Rules for what goes in the log:
- never passwords, keys, or the text of notes, interviews and search boxes
- students are stored by id and interviews by number, so no student details are copied here
- a mistyped username is not stored, because people sometimes type their password there

Page views are recorded automatically after each request (see VIEWS). Changes are recorded
by the code that makes them, calling record() once the change is saved.
"""
from datetime import datetime, timedelta

from flask import current_app, g, request

import db

KEEP_DAYS = 365

KINDS = {
    "signin": "Signed in",
    "signout": "Signed out",
    "failed": "Failed sign-in",
    "reset": "Password reset request",
    "denied": "Blocked page",
    "view": "Opened",
    "change": "Changed",
    "download": "Downloaded",
}

# endpoint -> (kind, description). {unit} is the unit being looked at, {iid} the interview number.
VIEWS = {
    "admin_dashboard": ("view", "Dashboard"),
    "admin_units": ("view", "Units"),
    "admin_students": ("view", "Students list"),
    "admin_student_edit": ("view", "Student details"),
    "admin_interviews": ("view", "New students list"),
    "admin_interview": ("view", "Interview #{iid}"),
    "admin_interviews_export": ("download", "New students and interview notes (CSV)"),
    "admin_allocate": ("view", "Allocate"),
    "admin_results": ("view", "Results"),
    "admin_export": ("download", "Room allocation with student details (CSV)"),
    "admin_ras": ("view", "Staff accounts"),
    "admin_settings": ("view", "Settings"),
    "admin_roster": ("view", "Duty roster (admin)"),
    "admin_tracking": ("view", "Tracking"),
    "admin_tracking_export": ("download", "Tracking log (CSV)"),
    "ra_unit": ("view", "RA portal, {unit}"),
    "ra_student": ("view", "Student profile and notes"),
    "ra_notes": ("view", "Student notes, {unit}"),
    "ra_rounds": ("view", "Nightly rounds, {unit}"),
    "ra_rounds_export": ("download", "Nightly rounds, {unit} (CSV)"),
    "roster_view": ("view", "Duty roster"),
    "roster_export": ("download", "Duty roster (CSV)"),
    "account": ("view", "My account"),
}

# Anyone on the internet can cause these, so they are capped to stop someone filling the database.
OPEN_KINDS = ("failed", "reset")
MAX_PER_ADDRESS = 50  # per hour
MAX_TOTAL = 500  # per hour


def client_ip():
    # Render sits behind Cloudflare, which sets this header itself and drops any copy a visitor sends.
    if current_app.config["HOSTED"]:
        ip = request.headers.get("CF-Connecting-IP")
        if ip:
            return ip[:45]
    return (request.remote_addr or "")[:45]


def device_name(ua):
    """'Chrome on Windows' from a browser's User-Agent header."""
    def first(options):
        return next((name for mark, name in options if mark in ua), None)
    browser = first([("Edg", "Edge"), ("OPR/", "Opera"), ("SamsungBrowser", "Samsung Internet"),
                     ("Firefox/", "Firefox"), ("FxiOS", "Firefox"), ("CriOS", "Chrome"), ("Chrome/", "Chrome"),
                     ("Safari/", "Safari")])
    system = first([("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
                    ("Mac OS X", "Mac"), ("CrOS", "Chromebook"), ("Linux", "Linux")])
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Unknown device"


def record(kind, what, student_id=None, user=None, quiet_minutes=0):
    """Add an entry for this request. It is written once the request has finished.
    quiet_minutes skips it if the same person already has the same entry that recently."""
    user = user or g.get("user")
    g.setdefault("activity", []).append((kind, what[:300], student_id, user, quiet_minutes))


def ago(**kw):
    return (datetime.now(db.TZ) - timedelta(**kw)).strftime("%Y-%m-%d %H:%M:%S")


def _record_page(response):
    user = g.get("user")
    if user is None or not request.endpoint:
        return
    if response.status_code == 403:
        record("denied", f"Tried to open {request.path}", student_id=(request.view_args or {}).get("sid"))
    elif request.method == "GET" and response.status_code == 200:
        if request.endpoint in ("login", "forgot") or (request.endpoint == "admin_tracking" and request.args):
            return  # nothing private there, or just filtering and paging inside the log
        kind, what = VIEWS.get(request.endpoint, ("view", request.path))
        args = request.view_args or {}
        if "{unit}" in what:
            uid = g.get("unit_seen")
            unit = db.get_db().execute("SELECT name FROM units WHERE id=?", (uid,)).fetchone() if uid else None
            what = what.replace("{unit}", unit["name"] if unit else "no unit")
        what = what.replace("{iid}", str(args.get("iid", "")))
        if request.endpoint == "admin_student_edit" and not args.get("sid"):
            what = "Add a student"
        record(kind, what, student_id=args.get("sid"))


def _over_limit(d, ip):
    """None to write normally, otherwise 'last' (write one closing entry) or 'skip'."""
    row = d.execute("SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN ip=? THEN 1 ELSE 0 END), 0) AS mine "
                    "FROM activity_log WHERE at>=? AND kind IN ('failed','reset')", (ip, ago(hours=1))).fetchone()
    if row["mine"] > MAX_PER_ADDRESS or row["total"] > MAX_TOTAL:
        return "skip"
    if row["mine"] == MAX_PER_ADDRESS or row["total"] == MAX_TOTAL:
        return "last"
    return None


def save(response):
    """Runs after every request. A problem with the log must never break the page itself."""
    if request.endpoint in ("static", "healthz"):
        return response
    try:
        d = db.get_db()
        if response.status_code >= 400:
            d.rollback()  # drop whatever a failed request left half done
        _record_page(response)
        ip, device = client_ip(), device_name(request.headers.get("User-Agent", ""))
        entries = g.pop("activity", [])
        for kind, what, student_id, user, quiet_minutes in entries:
            if kind in OPEN_KINDS:
                limit = _over_limit(d, ip)
                if limit == "skip":
                    continue
                if limit == "last":
                    what, user = "Very many attempts. More in the next hour may not be listed.", None
            uid = user["id"] if user else None
            if quiet_minutes and d.execute("SELECT 1 FROM activity_log WHERE user_id=? AND kind=? AND what=? AND at>=?",
                                           (uid, kind, what, ago(minutes=quiet_minutes))).fetchone():
                continue
            d.execute("INSERT INTO activity_log (at, user_id, user_name, role, kind, what, student_id, ip, device) "
                      "VALUES (?,?,?,?,?,?,?,?,?)",
                      (db.now_local(), uid, user["display_name"] if user else None, user["role"] if user else None,
                       kind, what, student_id, ip, device))
            if kind == "signin":
                d.execute("DELETE FROM activity_log WHERE at<?", (ago(days=KEEP_DAYS),))
        if entries:
            d.commit()
    except Exception:  # noqa: BLE001
        current_app.logger.exception("Could not write to the activity log")
    return response


def who(row):
    """Name for the Who column. Before sign-in we only know which account was used, not the person."""
    if row["user_id"] is None:
        return "Unknown"
    return f"Someone, as {row['user_name']}" if row["kind"] in OPEN_KINDS else row["user_name"]


def search(user_id="", kind="", start="", end="", limit=None, offset=0):
    where, params = ["l.at BETWEEN ? AND ?"], [start, end + " 23:59:59"]
    if user_id == "none":
        where.append("l.user_id IS NULL")
    elif user_id.isdigit():
        where.append("l.user_id=?")
        params.append(int(user_id))
    if kind in KINDS:
        where.append("l.kind=?")
        params.append(kind)
    sql = ("SELECT l.*, s.name AS student_name FROM activity_log l LEFT JOIN students s ON s.id=l.student_id "
           f"WHERE {' AND '.join(where)} ORDER BY l.id DESC")
    if limit:
        sql += " LIMIT ? OFFSET ?"
        params += [limit, offset]
    return db.get_db().execute(sql, params).fetchall()


def summary():
    d = db.get_db()
    today = db.today_local().isoformat()
    week = (db.today_local() - timedelta(days=6)).isoformat()
    counts = {r["kind"]: r["c"] for r in d.execute(
        "SELECT kind, COUNT(*) AS c FROM activity_log WHERE at>=? GROUP BY kind", (week,))}
    people = d.execute("SELECT COUNT(DISTINCT user_id) FROM activity_log WHERE at>=? AND kind NOT IN ('failed','reset')",
                       (today,)).fetchone()[0]
    return {"people_today": people, "failed": counts.get("failed", 0), "denied": counts.get("denied", 0),
            "download": counts.get("download", 0), "today": today, "week": week}
