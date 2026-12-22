"""Raymont Room Allotment & RA Portal.

Run:  python app.py      then open http://localhost:5000
All data is stored locally in data/raymont.db.
"""
import csv
import io
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import activity
import db
from allocator import Allocator, unit_stats
import interview
import roster

app = Flask(__name__)


def _secret_key():
    path = os.path.join(os.path.dirname(db.DB_PATH), "secret.key")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


HOSTED = bool(os.environ.get("RENDER") or os.environ.get("HOSTED"))

app.config.update(
    HOSTED=HOSTED,
    SECRET_KEY=os.environ.get("RAYMONT_SECRET") or _secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=HOSTED,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
)
if HOSTED:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.teardown_appcontext(db.close_db)
db.init_db()


def _bootstrap_admin():
    """On a hosted install the first admin comes from ADMIN_USERNAME / ADMIN_PASSWORD
    environment variables, so nobody on the internet can claim the setup page."""
    username = os.environ.get("ADMIN_USERNAME", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not username or not password:
        return
    conn = db.connect()
    # RESET_ADMIN_PASSWORD is applied once per distinct value, so a forgotten setting
    # doesn't keep resetting the password every time the server restarts.
    reset_code = os.environ.get("RESET_ADMIN_PASSWORD", "").strip()
    used = conn.execute("SELECT value FROM settings WHERE key='admin_recovery_used'").fetchone()
    reset = bool(reset_code) and reset_code.lower() not in ("0", "false", "no") and (not used or used["value"] != reset_code)
    existing = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if reset:
        conn.execute("INSERT INTO settings (key, value) VALUES ('admin_recovery_used', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (reset_code,))
        # Recovery: make ADMIN_USERNAME an active admin with ADMIN_PASSWORD (must change it after signing in)
        if existing:
            conn.execute("UPDATE users SET password_hash=?, role='admin', active=1, must_change_password=1 WHERE id=?",
                         (generate_password_hash(password), existing["id"]))
        else:
            conn.execute("INSERT INTO users (username, display_name, password_hash, role, must_change_password) "
                         "VALUES (?,?,?, 'admin', 1)", (username, username, generate_password_hash(password)))
        conn.execute("INSERT INTO activity_log (at, user_name, kind, what) VALUES (?, NULL, 'change', ?)",
                     (db.now_local(), f"Admin account {username} recovered from the hosting settings"))
        conn.commit()
        print(f"[recovery] Admin '{username}' reset. Remove RESET_ADMIN_PASSWORD from the environment now.")
    elif conn.execute("SELECT 1 FROM users WHERE role IN ('admin','sra')").fetchone() is None:
        conn.execute("INSERT INTO users (username, display_name, password_hash, role) VALUES (?,?,?, 'admin')",
                     (username, username, generate_password_hash(password)))
        conn.commit()
    conn.close()


# Roles: "admin" and "sra" (Senior RA) both have full access; "ra" sees one unit.
ROLES = {"ra": "RA", "sra": "SRA", "admin": "Admin"}
FULL_ACCESS_ROLES = ("admin", "sra")


def is_full_access(user):
    return user is not None and user["role"] in FULL_ACCESS_ROLES


def _pw_stamp(password_hash):
    """Short fingerprint of the password hash kept in the session: when a password
    changes, every other signed-in session for that user is signed out."""
    return (password_hash or "")[-16:]


def temp_password():
    words = ["koala", "wattle", "river", "jacaranda", "possum", "mango", "brolga", "harbour", "kookaburra", "banksia"]
    return f"{secrets.choice(words)}-{secrets.choice(words)}-{secrets.randbelow(900) + 100}"


def password_problem(pw, username=""):
    if len(pw) < 8:
        return "Password must be at least 8 characters."
    if username and pw.lower() == username.lower():
        return "Password can't be the same as the username."
    return None


_bootstrap_admin()

# simple brute-force protection: 8 failed logins per username per 15 minutes
_failed_logins = {}


def _too_many_attempts(username):
    cutoff = datetime.now().timestamp() - 15 * 60
    attempts = [t for t in _failed_logins.get(username, []) if t > cutoff]
    _failed_logins[username] = attempts
    return len(attempts) >= 8

NOTE_CATEGORIES = ["General", "Wellbeing", "Academic", "Conduct", "Health", "Roommate / unit conflict",
                   "Maintenance", "Positive", "Family / contact", "Other"]
SEVERITIES = ["Info", "Low", "Medium", "High", "Urgent"]
ROUND_STATUSES = ["All clear", "Minor issue", "Issue - follow up", "Escalated"]
ROUND_AREAS = ["Corridors", "Kitchen / common room", "Bathrooms", "Fire exits & extinguishers",
               "Doors & windows secured", "Noise levels", "Laundry", "Outdoor areas"]

# CSV header -> student column. Matching is case/space-insensitive.
CSV_ALIASES = {
    "student_code": ["student_id", "student id", "id", "student number", "student_no", "studentnumber", "code"],
    "name": ["name", "full name", "student name", "full_name"],
    "first_name": ["first name", "first_name", "given name", "firstname"],
    "last_name": ["last name", "last_name", "surname", "family name", "lastname"],
    "email": ["email", "email address", "e-mail"],
    "phone": ["phone", "mobile", "phone number", "contact"],
    "gender": ["gender", "sex"],
    "year_level": ["year", "year level", "year_level", "year of study", "study year"],
    "course": ["course", "degree", "program", "programme", "studying", "what are you studying", "major"],
    "faculty": ["faculty", "school", "discipline", "field"],
    "hobbies": ["hobbies", "interests", "hobbies/interests", "hobbies and interests", "activities"],
    "personality": ["personality", "nature", "describe yourself", "about me", "temperament", "character"],
    "sleep_schedule": ["sleep", "sleep schedule", "sleep_schedule", "bedtime", "sleep time", "early bird or night owl"],
    "cleanliness": ["cleanliness", "tidiness", "clean", "tidy"],
    "noise_tolerance": ["noise", "noise tolerance", "noise_tolerance"],
    "social_level": ["social", "social level", "social_level", "sociability", "introvert/extrovert", "introvert or extrovert"],
    "home_location": ["home", "hometown", "home town", "home_location", "country", "nationality", "state", "from"],
    "preferred_with": ["preferred with", "preferred_with", "roommate request", "want to live with", "friends", "preferred roommates"],
    "avoid_with": ["avoid", "avoid_with", "do not place with", "not with"],
    "other_info": ["notes", "other", "other info", "other_info", "comments", "additional info", "medical", "requirements"],
}
STUDENT_FIELDS = ["student_code", "name", "email", "phone", "gender", "year_level", "course", "faculty",
                  "hobbies", "personality", "sleep_schedule", "cleanliness", "noise_tolerance",
                  "social_level", "home_location", "preferred_with", "avoid_with", "other_info"]


# ------------------------------------------------------------------ auth ---

@app.before_request
def load_user():
    g.user = None
    if request.endpoint in ("static", "healthz"):
        return
    uid = session.get("uid")
    if uid:
        g.user = db.get_db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if g.user is None or session.get("pw") != _pw_stamp(g.user["password_hash"]):
            g.user = None
            session.pop("uid", None)
    if request.method == "POST" and request.endpoint not in ("static",):
        if request.form.get("_csrf") != session.get("csrf"):
            abort(400, "Form expired, please go back and try again.")
    if g.user is not None and g.user["must_change_password"] and request.endpoint not in ("account", "logout"):
        flash("Please choose a new password to continue.", "warn")
        return redirect(url_for("account"))


app.after_request(activity.save)


@app.after_request
def keep_out_of_browser_history(response):
    """Pages hold private student details, so browsers must not keep a copy. Otherwise
    the Back button could show them again after signing out."""
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


def greeting_for(user, visit, hour):
    """The welcome shown once after signing in. visit is "first" or "back"."""
    part = "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening"
    d = db.get_db()
    lines = []
    if user["must_change_password"]:
        pass  # they can't open anything else until they choose a password
    elif is_full_access(user):
        n = d.execute("SELECT COUNT(*) FROM student_notes n JOIN students s ON s.id=n.student_id "
                      "WHERE s.active=1 AND n.follow_up=1 AND n.resolved=0").fetchone()[0]
        lines.append(f"{n} student follow-up{'' if n == 1 else 's'} open across the college." if n
                     else "No student follow-ups are open across the college.")
    elif user["unit_id"]:
        unit = d.execute("SELECT name FROM units WHERE id=?", (user["unit_id"],)).fetchone()
        n = d.execute("SELECT COUNT(*) FROM student_notes n JOIN students s ON s.id=n.student_id "
                      "JOIN allocations a ON a.student_id=s.id "
                      "WHERE s.active=1 AND a.unit_id=? AND n.follow_up=1 AND n.resolved=0", (user["unit_id"],)).fetchone()[0]
        if unit:
            lines.append(f"You're looking after {unit['name']}, with {n or 'no'} open follow-up{'' if n == 1 else 's'}.")
    return {"title": f"Good {part}, {user['display_name']}",
            "welcome": "Welcome to Raymont." if visit == "first" else "Welcome back to Raymont.",
            "lines": lines}


@app.context_processor
def inject():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    user = g.get("user")
    reset_count = 0
    if user is not None and is_full_access(user):
        reset_count = db.get_db().execute(
            "SELECT COUNT(*) FROM users WHERE reset_requested IS NOT NULL AND active=1").fetchone()[0]
    greeting = None
    if user is not None and "greet" in session:
        greeting = greeting_for(user, session.pop("greet"), datetime.now(db.TZ).hour)
    return {"csrf": session["csrf"], "user": user, "reset_count": reset_count, "greeting": greeting,
            "is_admin": is_full_access(user), "role_names": ROLES}


def login_required(role=None):
    """role "admin" lets Admins and SRAs in; "admin_only" is for Admins alone."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if g.user is None:
                return redirect(url_for("login", next=request.path))
            if role == "admin" and not is_full_access(g.user):
                abort(403)
            if role == "admin_only" and g.user["role"] != "admin":
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def has_admin():
    return db.get_db().execute("SELECT 1 FROM users WHERE role IN ('admin','sra')").fetchone() is not None


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if has_admin():
        return redirect(url_for("login"))
    if db.IS_POSTGRES or HOSTED:
        return render_template("error.html", message="No admin account yet. Set the ADMIN_USERNAME and ADMIN_PASSWORD "
                               "environment variables on your host and restart the app (see DEPLOY.md).")
    if request.method == "POST":
        u = request.form["username"].strip().lower()
        p = request.form["password"]
        if not u or len(p) < 8:
            flash("Choose a username and a password of at least 8 characters.", "error")
        else:
            d = db.get_db()
            d.execute("INSERT INTO users (username, display_name, password_hash, role) VALUES (?,?,?, 'admin')",
                      (u, request.form.get("display_name") or u, generate_password_hash(p)))
            d.commit()
            flash("Admin account created. Please sign in.", "ok")
            return redirect(url_for("login"))
    return render_template("setup.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not has_admin():
        return redirect(url_for("setup"))
    if request.method == "POST":
        uname = request.form["username"].strip().lower()
        # what the log may say about this attempt: a real account's name, never unrecognised text
        known = db.get_db().execute("SELECT * FROM users WHERE username=?", (uname,)).fetchone()
        account_ = f"account {uname}" if known else "a username that doesn't exist"
        if _too_many_attempts(uname):
            activity.record("failed", f"Tried {account_} while locked after too many attempts", user=known)
            flash("Too many failed attempts. Wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        row = known if known and known["active"] else None
        if row and check_password_hash(row["password_hash"], request.form["password"]):
            _failed_logins.pop(uname, None)
            session.clear()
            session.permanent = True
            session["uid"] = row["id"]
            session["pw"] = _pw_stamp(row["password_hash"])
            session["greet"] = "back" if row["last_login"] else "first"  # shown once, on the next page
            d = db.get_db()
            d.execute("UPDATE users SET last_login=? WHERE id=?", (db.now_local(), row["id"]))
            d.commit()
            activity.record("signin", "Signed in", user=row)
            nxt = request.args.get("next")
            return redirect(nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
        _failed_logins.setdefault(uname, []).append(datetime.now().timestamp())
        why = "" if not known else ", wrong password" if known["active"] else ", which is deactivated"
        activity.record("failed", f"Tried {account_}{why}", user=known)
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@app.route("/account", methods=["GET", "POST"])
@login_required()
def account():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        if not check_password_hash(g.user["password_hash"], current):
            activity.record("failed", "Wrong current password when changing password")
            flash("Your current password is wrong.", "error")
        elif new != request.form.get("confirm_password", ""):
            flash("The two new passwords don't match.", "error")
        elif password_problem(new, g.user["username"]):
            flash(password_problem(new, g.user["username"]), "error")
        elif check_password_hash(g.user["password_hash"], new):
            flash("Choose a password different from the current one.", "error")
        else:
            h = generate_password_hash(new)
            d = db.get_db()
            d.execute("UPDATE users SET password_hash=?, must_change_password=0, reset_requested=NULL WHERE id=?",
                      (h, g.user["id"]))
            d.commit()
            session["pw"] = _pw_stamp(h)  # stay signed in here; other devices are signed out
            activity.record("change", "Changed their own password")
            flash("Password changed. You've been signed out on your other devices.", "ok")
            return redirect(url_for("home"))
    return render_template("account.html")


@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        uname = request.form.get("username", "").strip().lower()
        d = db.get_db()
        if uname:
            d.execute("UPDATE users SET reset_requested=? WHERE username=? AND active=1", (db.now_local(), uname))
            d.commit()
            who = d.execute("SELECT * FROM users WHERE username=? AND active=1", (uname,)).fetchone()
            if who:
                activity.record("reset", f"Asked for a new password for account {uname}", user=who)
        # Same message whether or not the username exists, so it can't be used to guess usernames
        return render_template("forgot.html", sent=True)
    return render_template("forgot.html", sent=False)


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/logout")
def logout():
    if g.user is not None:
        activity.record("signout", "Signed out")
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required()
def home():
    if is_full_access(g.user):
        return redirect(url_for("admin_dashboard"))
    return redirect(url_for("ra_unit"))


# ----------------------------------------------------------------- helpers -

def units_list():
    return db.get_db().execute("SELECT * FROM units ORDER BY id").fetchall()


def students_with_alloc(where="1=1", params=()):
    return db.get_db().execute(
        f"""SELECT s.*, a.unit_id, a.room_number, a.locked, a.reason, a.method, u.name AS unit_name
            FROM students s
            LEFT JOIN allocations a ON a.student_id = s.id
            LEFT JOIN units u ON u.id = a.unit_id
            WHERE s.active=1 AND {where}
            ORDER BY u.id IS NULL, u.id, a.room_number, s.name""", params).fetchall()


def norm_header(h):
    return " ".join((h or "").replace("﻿", "").strip().lower().replace("_", " ").split())


def map_headers(headers):
    mapping = {}
    for h in headers:
        nh = norm_header(h)
        for field, aliases in CSV_ALIASES.items():
            if nh == norm_header(field) or nh in [norm_header(a) for a in aliases]:
                if field not in mapping.values():
                    mapping[h] = field
                break
    # loose match: header contains alias word (e.g. "What are your hobbies?")
    for h in headers:
        if h in mapping:
            continue
        nh = norm_header(h)
        for field, aliases in CSV_ALIASES.items():
            if field in mapping.values() or field in ("student_code",):
                continue
            if any(len(a) > 3 and norm_header(a) in nh for a in aliases):
                mapping[h] = field
                break
    return mapping


def parse_csv(raw_bytes):
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = reader.fieldnames or []
    mapping = map_headers(headers)
    rows, skipped = [], 0
    for r in reader:
        rec = {f: "" for f in STUDENT_FIELDS}
        extra = {}
        first = last = ""
        for h, v in r.items():
            if h is None:
                continue
            v = (v or "").strip()
            f = mapping.get(h)
            if f == "first_name":
                first = v
            elif f == "last_name":
                last = v
            elif f:
                rec[f] = v if not rec[f] else rec[f] + "; " + v
            elif v:
                extra[h.strip()] = v
        if not rec["name"]:
            rec["name"] = (first + " " + last).strip()
        if not rec["name"]:
            skipped += 1
            continue
        rec["extra_json"] = json.dumps(extra)
        rows.append(rec)
    return rows, mapping, skipped


# ------------------------------------------------------------------ admin --

@app.route("/admin")
@login_required("admin")
def admin_dashboard():
    d = db.get_db()
    units = units_list()
    counts = {r["unit_id"]: r["c"] for r in d.execute(
        "SELECT a.unit_id, COUNT(*) c FROM allocations a JOIN students s ON s.id=a.student_id "
        "WHERE s.active=1 AND a.unit_id IS NOT NULL GROUP BY a.unit_id")}
    ras = {}
    for r in d.execute("SELECT * FROM users WHERE role='ra' AND active=1"):
        ras.setdefault(r["unit_id"], []).append(r["display_name"])
    total_students = d.execute("SELECT COUNT(*) FROM students WHERE active=1").fetchone()[0]
    allocated = sum(counts.values())
    capacity = sum(u["num_rooms"] * u["beds_per_room"] for u in units)
    recent_notes = d.execute(
        "SELECT n.*, s.name AS student_name, u.name AS unit_name FROM student_notes n "
        "JOIN students s ON s.id=n.student_id LEFT JOIN units u ON u.id=n.unit_id "
        "ORDER BY n.created_at DESC LIMIT 8").fetchall()
    recent_rounds = d.execute(
        "SELECT r.*, u.name AS unit_name FROM rounds r JOIN units u ON u.id=r.unit_id "
        "ORDER BY r.round_date DESC, r.start_time DESC LIMIT 8").fetchall()
    return render_template("admin_dashboard.html", units=units, counts=counts, ras=ras,
                           total_students=total_students, allocated=allocated, capacity=capacity,
                           recent_notes=recent_notes, recent_rounds=recent_rounds)


@app.route("/admin/units", methods=["GET", "POST"])
@login_required("admin")
def admin_units():
    d = db.get_db()
    if request.method == "POST":
        before = units_list()
        for u in before:
            uid = u["id"]
            name = request.form.get(f"name_{uid}", u["name"]).strip() or u["name"]
            try:
                rooms = max(0, min(100, int(request.form.get(f"rooms_{uid}", u["num_rooms"]))))
                beds = max(1, min(6, int(request.form.get(f"beds_{uid}", u["beds_per_room"]))))
            except ValueError:
                flash(f"{name}: rooms and beds must be numbers.", "error")
                continue
            policy = request.form.get(f"policy_{uid}", "any")
            if policy not in ("any", "female", "male"):
                policy = "any"
            d.execute("UPDATE units SET name=?, num_rooms=?, beds_per_room=?, gender_policy=?, notes=? WHERE id=?",
                      (name, rooms, beds, policy, request.form.get(f"notes_{uid}", ""), uid))
            # clear room numbers that no longer exist
            d.execute("UPDATE allocations SET room_number=NULL WHERE unit_id=? AND room_number>?", (uid, rooms))
        d.commit()
        after = {u["id"]: dict(u) for u in units_list()}
        changed = [after[u["id"]]["name"] for u in before if dict(u) != after[u["id"]]]
        if changed:
            activity.record("change", f"Edited units: {', '.join(changed)}")
        flash("Units saved.", "ok")
        return redirect(url_for("admin_units"))
    return render_template("admin_units.html", units=units_list())


@app.route("/admin/students", methods=["GET", "POST"])
@login_required("admin")
def admin_students():
    d = db.get_db()
    if request.method == "POST":
        f = request.files.get("csv")
        if not f or not f.filename:
            flash("Choose a CSV file first.", "error")
            return redirect(url_for("admin_students"))
        rows, mapping, skipped = parse_csv(f.read())
        if not rows:
            flash("No students found. The CSV needs at least a name column (or first/last name).", "error")
            return redirect(url_for("admin_students"))
        mode = request.form.get("mode", "append")
        if mode == "replace":
            d.execute("UPDATE students SET active=0")
            d.execute("DELETE FROM allocations")
        added = updated = 0
        for r in rows:
            existing = None
            if r["student_code"]:
                existing = d.execute("SELECT id FROM students WHERE student_code=? AND active=1",
                                     (r["student_code"],)).fetchone()
            if existing:
                d.execute(f"UPDATE students SET {', '.join(f + '=?' for f in STUDENT_FIELDS)}, extra_json=? WHERE id=?",
                          [r[f] for f in STUDENT_FIELDS] + [r["extra_json"], existing["id"]])
                updated += 1
            else:
                d.execute(f"INSERT INTO students ({', '.join(STUDENT_FIELDS)}, extra_json, created_at) VALUES ({', '.join('?' * (len(STUDENT_FIELDS) + 2))})",
                          [r[f] for f in STUDENT_FIELDS] + [r["extra_json"], db.now_local()])
                added += 1
        d.commit()
        activity.record("change", f"Uploaded a student CSV: {added} added, {updated} updated"
                        + (", replacing everyone already there" if mode == "replace" else ""))
        used = ", ".join(f"{h} → {v}" for h, v in mapping.items())
        flash(f"Imported {added} new and updated {updated} students"
              + (f" ({skipped} rows skipped, no name)" if skipped else "") + f". Columns recognised: {used}", "ok")
        return redirect(url_for("admin_students"))
    return render_template("admin_students.html", students=students_with_alloc(), units=units_list(),
                           fields=CSV_ALIASES)


@app.route("/admin/students/new", methods=["GET", "POST"])
@app.route("/admin/students/<int:sid>/edit", methods=["GET", "POST"])
@login_required("admin")
def admin_student_edit(sid=None):
    d = db.get_db()
    s = d.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone() if sid else None
    if sid and not s:
        abort(404)
    if request.method == "POST":
        if request.form.get("delete") and s:
            d.execute("UPDATE students SET active=0 WHERE id=?", (sid,))
            d.execute("DELETE FROM allocations WHERE student_id=?", (sid,))
            d.commit()
            activity.record("change", "Removed student", student_id=sid)
            flash("Student removed (their RA notes are kept in the archive).", "ok")
            return redirect(url_for("admin_students"))
        vals = [request.form.get(f, "").strip() for f in STUDENT_FIELDS]
        if not vals[1]:
            flash("Name is required.", "error")
        else:
            if s:
                d.execute(f"UPDATE students SET {', '.join(f + '=?' for f in STUDENT_FIELDS)} WHERE id=?", vals + [sid])
                changed = [f.replace("_", " ") for f, v in zip(STUDENT_FIELDS, vals) if v != (s[f] or "").strip()]
                what = f"Edited student ({', '.join(changed) or 'nothing different'})"
            else:
                sid = d.execute(f"INSERT INTO students ({', '.join(STUDENT_FIELDS)}, created_at) VALUES ({', '.join('?' * (len(STUDENT_FIELDS) + 1))}) RETURNING id",
                                vals + [db.now_local()]).fetchone()["id"]
                what = "Added student"
            d.commit()
            activity.record("change", what, student_id=sid)
            flash("Student saved.", "ok")
            return redirect(url_for("admin_students"))
    extra = json.loads(s["extra_json"] or "{}") if s else {}
    return render_template("admin_student_edit.html", s=s, fields=STUDENT_FIELDS, extra=extra)


# -------------------------------------------------- new student interviews --
# Speech becomes text in the interviewer's browser (static/interview.js). This app
# never receives audio, only text. Interviews are visible to Admin/SRA only.

def claude_key():
    return db.get_setting("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY")


def get_interview(iid):
    row = db.get_db().execute("SELECT * FROM interviews WHERE id=?", (iid,)).fetchone()
    if row is None:
        abort(404)
    return row


@app.route("/admin/interviews", methods=["GET", "POST"])
@login_required("admin")
def admin_interviews():
    d = db.get_db()
    if request.method == "POST":
        # reuse this person's untouched draft, so repeated clicks don't leave empty rows behind
        row = d.execute("SELECT id FROM interviews WHERE status='draft' AND author_id=? AND transcript='' "
                        "AND consent_at IS NULL ORDER BY id DESC", (g.user["id"],)).fetchone()
        if row is None:
            row = d.execute("INSERT INTO interviews (author_id, author_name, created_at, updated_at) "
                            "VALUES (?,?,?,?) RETURNING id",
                            (g.user["id"], g.user["display_name"], db.now_local(), db.now_local())).fetchone()
            d.commit()
            activity.record("change", f"Started interview #{row['id']}")
        return redirect(url_for("admin_interview", iid=row["id"]))
    rows = d.execute(
        "SELECT i.id, i.status, i.name, i.details_json, i.author_name, i.created_at, s.id AS active_student "
        "FROM interviews i LEFT JOIN students s ON s.id=i.student_id AND s.active=1 "
        "WHERE i.status='saved' OR i.transcript<>'' ORDER BY i.id DESC").fetchall()
    for r in rows:
        r["details"] = json.loads(r["details_json"] or "{}")
    return render_template("admin_interviews.html", interviews=rows)


@app.route("/admin/interviews/<int:iid>", methods=["GET", "POST"])
@login_required("admin")
def admin_interview(iid):
    d = db.get_db()
    row = get_interview(iid)
    if request.method == "POST":
        action = request.form.get("action", "save")
        if action == "delete":
            d.execute("DELETE FROM interviews WHERE id=?", (iid,))
            d.commit()
            activity.record("change", f"Deleted interview #{iid}")
            flash("Interview deleted.", "ok")
            return redirect(url_for("admin_interviews"))
        details = {f: request.form.get(f, "").strip() for f in interview.FIELDS}
        transcript = request.form.get("transcript", "").strip()[:interview.MAX_TRANSCRIPT]
        if not request.form.get("keep_transcript"):
            transcript = ""
        if not details["name"]:
            # keep everything typed so far and show the page again
            flash("Add the student's name, then save again.", "error")
            row.update(summary=request.form.get("summary", ""), transcript=request.form.get("transcript", ""))
            return render_interview(row, details)
        consent = row["consent_at"] or (db.now_local() if request.form.get("consent") else None)
        d.execute("UPDATE interviews SET status='saved', name=?, details_json=?, summary=?, transcript=?, consent_at=?, updated_at=? WHERE id=?",
                  (details["name"], json.dumps(details), request.form.get("summary", "").strip(), transcript,
                   consent, db.now_local(), iid))
        if action == "allot":
            target = request.form.get("target")
            if target is None and interview_matches(row, details):
                d.commit()
                activity.record("change", f"Saved interview #{iid}")
                flash(f"Saved. Someone matching {details['name']} is already in Students. Choose what to do in step 3, "
                      "then press Save and add to room allotment again.", "warn")
                return redirect(url_for("admin_interview", iid=iid))
            message = interview_to_student(iid, details, target or "new")
        else:
            message = f"{details['name']} saved to the new students list."
        d.commit()
        activity.record("change", f"Saved interview #{iid}"
                        + (" and added the student to room allotment" if action == "allot" else ""))
        flash(message, "ok")
        return redirect(url_for("admin_interviews"))
    return render_interview(row, json.loads(row["details_json"] or "{}"))


def interview_matches(row, details):
    """People already in Students who could be this student, so they aren't added twice."""
    return db.get_db().execute(
        "SELECT id, name, student_code FROM students WHERE active=1 AND (id=? OR LOWER(name)=? "
        "OR (student_code<>'' AND student_code=?) OR (email<>'' AND LOWER(email)=?)) ORDER BY name",
        (row["student_id"] or 0, details.get("name", "").lower(), details.get("student_code", ""),
         details.get("email", "").lower())).fetchall()


def render_interview(row, details):
    return render_template("admin_interview.html", i=row, details=details, fields=interview.FIELDS,
                           long_fields=interview.LONG_FIELDS, matches=interview_matches(row, details), has_key=bool(claude_key()))


def interview_to_student(iid, details, target):
    """Copy the checked details into Students. The interview notes and transcript stay
    behind, because RAs can see student records."""
    d = db.get_db()
    fields = list(interview.FIELDS)
    existing = None
    if target.isdigit():
        existing = d.execute("SELECT id FROM students WHERE id=? AND active=1", (int(target),)).fetchone()
    if existing:
        sid = existing["id"]
        filled = [f for f in fields if details[f]]  # blanks never wipe what's already there
        d.execute(f"UPDATE students SET {', '.join(f + '=?' for f in filled)} WHERE id=?",
                  [details[f] for f in filled] + [sid])
    else:
        sid = d.execute(f"INSERT INTO students ({', '.join(fields)}, created_at) "
                        f"VALUES ({', '.join('?' * (len(fields) + 1))}) RETURNING id",
                        [details[f] for f in fields] + [db.now_local()]).fetchone()["id"]
    d.execute("UPDATE interviews SET student_id=? WHERE id=?", (sid, iid))
    return f"{details['name']} {'updated in' if existing else 'added to'} Students, ready for room allotment."


@app.route("/admin/interviews/<int:iid>/autosave", methods=["POST"])
@login_required("admin")
def admin_interview_autosave(iid):
    """Called every few seconds while recording, so a closed tab or flat battery loses little."""
    d = db.get_db()
    row = get_interview(iid)
    consent = row["consent_at"] or (db.now_local() if request.form.get("consent") else None)
    d.execute("UPDATE interviews SET transcript=?, consent_at=?, updated_at=? WHERE id=? AND status='draft'",
              (request.form.get("transcript", "")[:interview.MAX_TRANSCRIPT], consent, db.now_local(), iid))
    d.commit()
    activity.record("change", f"Recorded or typed in interview #{iid}", quiet_minutes=30)
    return {"ok": True}


@app.route("/admin/interviews/<int:iid>/extract", methods=["POST"])
@login_required("admin")
def admin_interview_extract(iid):
    row = get_interview(iid)
    transcript = request.form.get("transcript", "").strip()[:interview.MAX_TRANSCRIPT]
    if not transcript:
        return {"error": "There's no text to read yet."}, 400
    activity.record("view", f"Filled in details from interview #{iid}")
    key = claude_key()
    if not key:
        return {"details": interview.extract_basic(transcript), "method": "basic"}
    if not (row["consent_at"] or request.form.get("consent")):
        return {"error": "Tick the box to confirm the student has agreed first."}, 400
    try:
        details = interview.extract_with_claude(transcript, key, db.get_setting("claude_model") or None)
        return {"details": details, "method": "claude"}
    except Exception as e:  # noqa: BLE001 - any API/network problem: use the built-in version instead
        app.logger.warning("Interview extraction with Claude failed: %s", type(e).__name__)
        return {"details": interview.extract_basic(transcript), "method": "fallback"}


@app.route("/admin/interviews/export.csv")
@login_required("admin")
def admin_interviews_export():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Interview date", "Interviewer"] + [label for label, _ in interview.FIELDS.values()] + ["Interview notes"])
    for r in db.get_db().execute("SELECT * FROM interviews WHERE status='saved' ORDER BY id"):
        details = json.loads(r["details_json"] or "{}")
        w.writerow([r["created_at"], r["author_name"]] + [details.get(f, "") for f in interview.FIELDS] + [r["summary"]])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=new_students.csv"})


@app.route("/admin/allocate", methods=["GET", "POST"])
@login_required("admin")
def admin_allocate():
    d = db.get_db()
    units = [dict(u) for u in units_list()]
    students = [dict(s) for s in d.execute("SELECT * FROM students WHERE active=1")]
    if request.method == "POST":
        if not students:
            flash("Upload students first.", "error")
            return redirect(url_for("admin_students"))
        keep_locked = request.form.get("keep_locked") == "on"
        locked = {}
        if keep_locked:
            for r in d.execute("SELECT * FROM allocations WHERE locked=1 AND unit_id IS NOT NULL"):
                locked[r["student_id"]] = (r["unit_id"], r["room_number"])
        method = request.form.get("method", "algorithm")
        try:
            seed = int(request.form.get("seed") or 42)
        except ValueError:
            seed = 42
        fixed = 0
        if method == "claude":
            key = db.get_setting("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                flash("Add an Anthropic API key in Settings to use Claude mode.", "error")
                return redirect(url_for("admin_allocate"))
            try:
                from claude_alloc import allocate_with_claude
                result, waitlist, fixed = allocate_with_claude(
                    students, units, locked, key, db.get_setting("claude_model") or None)
            except Exception as e:  # noqa: BLE001 - show any API/network error to the admin
                flash(f"Claude mode failed: {e}. Nothing was changed.", "error")
                return redirect(url_for("admin_allocate"))
        else:
            result, waitlist = Allocator(students, units, locked=locked, seed=seed).run()

        d.execute("DELETE FROM allocations")
        for sid, r in result.items():
            d.execute("INSERT INTO allocations (student_id, unit_id, room_number, locked, method, reason, updated_at) VALUES (?,?,?,?,?,?,?)",
                      (sid, r["unit_id"], r["room_number"], 1 if sid in locked else 0, method, r["reason"], db.now_local()))
        d.commit()
        activity.record("change", f"Ran the room allocation for {len(result)} students"
                        + ("" if keep_locked else ", ignoring locked rooms"))
        msg = f"Allocated {len(result)} students using the {'Claude' if method == 'claude' else 'built-in'} method."
        if fixed:
            msg += f" {fixed} placements Claude got wrong or missed were fixed by the algorithm."
        if waitlist:
            msg += f" {len(waitlist)} students could not be placed (not enough beds) and are listed as unallocated."
        flash(msg, "ok" if not waitlist else "warn")
        return redirect(url_for("admin_results"))
    capacity = sum(u["num_rooms"] * u["beds_per_room"] for u in units)
    has_key = bool(db.get_setting("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY"))
    locked_count = d.execute("SELECT COUNT(*) FROM allocations WHERE locked=1").fetchone()[0]
    return render_template("admin_allocate.html", n_students=len(students), capacity=capacity,
                           has_key=has_key, locked_count=locked_count)


@app.route("/admin/results", methods=["GET", "POST"])
@login_required("admin")
def admin_results():
    d = db.get_db()
    units = units_list()
    unit_by_id = {u["id"]: u for u in units}
    if request.method == "POST":
        errors = []
        changes = 0
        moves = []
        for s in students_with_alloc():
            sid = s["id"]
            uval = request.form.get(f"unit_{sid}")
            if uval is None:
                continue
            uid = int(uval) if uval else None
            rval = request.form.get(f"room_{sid}") or ""
            room = int(rval) if rval.isdigit() else None
            if uid and room and room > unit_by_id[uid]["num_rooms"]:
                errors.append(f"{s['name']}: {unit_by_id[uid]['name']} has only {unit_by_id[uid]['num_rooms']} rooms.")
                room = None
            locked = 1 if request.form.get(f"lock_{sid}") else 0
            if (uid, room, locked) != (s["unit_id"], s["room_number"], s["locked"] or 0):
                changes += 1
                reason = s["reason"] if uid == s["unit_id"] else "Moved manually by admin"
                moved = (uid, room) != (s["unit_id"], s["room_number"])
                method = "manual" if moved else (s["method"] or "")
                d.execute("""INSERT INTO allocations (student_id, unit_id, room_number, locked, method, reason, updated_at)
                             VALUES (?,?,?,?,?,?,?)
                             ON CONFLICT(student_id) DO UPDATE SET unit_id=excluded.unit_id,
                             room_number=excluded.room_number, locked=excluded.locked, method=excluded.method,
                             reason=excluded.reason, updated_at=excluded.updated_at""",
                          (sid, uid, room, locked, method, reason, db.now_local()))
                place = f"{unit_by_id[uid]['name']} room {room or '(none)'}" if uid else "unallocated"
                moves.append((f"Moved to {place}" if moved else "Locked room" if locked else "Unlocked room", sid))
        # capacity check
        for u in units:
            rows = d.execute("SELECT room_number, COUNT(*) c FROM allocations a JOIN students s ON s.id=a.student_id "
                             "WHERE s.active=1 AND unit_id=? GROUP BY room_number", (u["id"],)).fetchall()
            total = sum(r["c"] for r in rows)
            if total > u["num_rooms"] * u["beds_per_room"]:
                errors.append(f"{u['name']} is over capacity ({total} students for {u['num_rooms'] * u['beds_per_room']} beds).")
            for r in rows:
                if r["room_number"] and r["c"] > u["beds_per_room"]:
                    errors.append(f"{u['name']} room {r['room_number']} has {r['c']} students but {u['beds_per_room']} bed(s).")
        d.commit()
        for what, sid in moves[:50]:
            activity.record("change", what, student_id=sid)
        if len(moves) > 50:
            activity.record("change", f"Changed rooms or locks for {len(moves) - 50} more students")
        flash(f"Saved {changes} change(s).", "ok")
        for e in errors:
            flash(e, "warn")
        return redirect(url_for("admin_results", view=request.args.get("view", "units")))

    students = students_with_alloc()
    by_unit = {u["id"]: [] for u in units}
    unallocated = []
    for s in students:
        (by_unit[s["unit_id"]] if s["unit_id"] in by_unit else unallocated).append(s)
    stats = unit_stats(None, {uid: [dict(m) for m in ms] for uid, ms in by_unit.items()})
    return render_template("admin_results.html", units=units, by_unit=by_unit, unallocated=unallocated,
                           stats=stats, students=students, view=request.args.get("view", "units"))


@app.route("/admin/results/export.csv")
@login_required("admin")
def admin_export():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Unit", "Room", "Student ID", "Name", "Email", "Gender", "Year", "Course", "Faculty",
                "Hobbies", "Personality", "Sleep", "Cleanliness", "Locked", "Method", "Reason"])
    for s in students_with_alloc():
        w.writerow([s["unit_name"] or "UNALLOCATED", s["room_number"] or "", s["student_code"], s["name"], s["email"],
                    s["gender"], s["year_level"], s["course"], s["faculty"], s["hobbies"], s["personality"],
                    s["sleep_schedule"], s["cleanliness"], "yes" if s["locked"] else "", s["method"] or "", s["reason"] or ""])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=room_allocation_{db.today_local()}.csv"})


@app.route("/admin/ras", methods=["GET", "POST"])
@login_required("admin")
def admin_ras():
    """Staff accounts: RAs and admins."""
    d = db.get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "create":
            u = request.form["username"].strip().lower()
            role = request.form.get("role") if request.form.get("role") in ROLES else "ra"
            unit_id = int(request.form["unit_id"]) if role == "ra" else None
            pw = request.form.get("password", "").strip() or temp_password()
            if not re.fullmatch(r"[a-z0-9._-]{2,40}", u):
                flash("Username: 2–40 letters, numbers, dots, dashes or underscores.", "error")
            elif password_problem(pw, u):
                flash(password_problem(pw, u), "error")
            elif d.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
                flash("That username is taken.", "error")
            else:
                d.execute("INSERT INTO users (username, display_name, password_hash, role, unit_id, must_change_password) "
                          "VALUES (?,?,?,?,?,1)",
                          (u, request.form.get("display_name") or u, generate_password_hash(pw), role, unit_id))
                d.commit()
                activity.record("change", f"Created {ROLES[role]} account {u}")
                session["show_temp"] = {"username": u, "password": pw}
        else:
            target = d.execute("SELECT * FROM users WHERE id=?", (int(request.form["id"]),)).fetchone()
            if not target:
                abort(404)
            active_admins = d.execute("SELECT COUNT(*) FROM users WHERE role IN ('admin','sra') AND active=1").fetchone()[0]
            is_last_admin = is_full_access(target) and target["active"] and active_admins <= 1
            if action == "update":
                if target["role"] == "ra":
                    d.execute("UPDATE users SET unit_id=?, display_name=? WHERE id=?",
                              (int(request.form["unit_id"]), request.form["display_name"], target["id"]))
                else:
                    d.execute("UPDATE users SET display_name=? WHERE id=?", (request.form["display_name"], target["id"]))
                d.commit()
                activity.record("change", f"Edited the name or unit of account {target['username']}")
                flash(f"Saved {target['username']}.", "ok")
            elif action == "reset":
                pw = temp_password()
                d.execute("UPDATE users SET password_hash=?, must_change_password=1, reset_requested=NULL WHERE id=?",
                          (generate_password_hash(pw), target["id"]))
                d.commit()
                activity.record("change", f"Reset the password of {ROLES.get(target['role'], '')} account {target['username']}")
                session["show_temp"] = {"username": target["username"], "password": pw}
            elif action == "toggle":
                if target["id"] == g.user["id"]:
                    flash("You can't deactivate your own account.", "error")
                elif is_last_admin:
                    flash("You can't deactivate the last admin. Add another admin first.", "error")
                else:
                    d.execute("UPDATE users SET active=1-active WHERE id=?", (target["id"],))
                    d.commit()
                    activity.record("change", f"{'Deactivated' if target['active'] else 'Reactivated'} account {target['username']}")
                    flash(f"{target['username']} {'deactivated' if target['active'] else 'reactivated'}.", "ok")
            elif action == "dismiss":
                d.execute("UPDATE users SET reset_requested=NULL WHERE id=?", (target["id"],))
                d.commit()
                activity.record("change", f"Dismissed the password reset request from {target['username']}")
        return redirect(url_for("admin_ras"))
    staff = d.execute("SELECT * FROM users ORDER BY active DESC, role, unit_id, username").fetchall()
    requests_ = [u for u in staff if u["reset_requested"] and u["active"]]
    return render_template("admin_ras.html", staff=staff, units=units_list(), reset_requests=requests_,
                           show_temp=session.pop("show_temp", None))


@app.route("/admin/settings", methods=["GET", "POST"])
@login_required("admin")
def admin_settings():
    if request.method == "POST":
        if request.form.get("clear_key"):
            db.set_setting("anthropic_api_key", "")
            activity.record("change", "Removed the Anthropic API key")
            flash("API key removed.", "ok")
        elif request.form.get("api_key"):
            db.set_setting("anthropic_api_key", request.form["api_key"].strip())
            activity.record("change", "Changed the Anthropic API key")
            flash("API key saved locally.", "ok")
        model = request.form.get("model", "").strip()
        if model != (db.get_setting("claude_model") or ""):
            db.set_setting("claude_model", model)
            activity.record("change", "Changed the Claude model")
        return redirect(url_for("admin_settings"))
    key = db.get_setting("anthropic_api_key") or ""
    return render_template("admin_settings.html", key_set=bool(key), key_tail=key[-4:] if key else "",
                           env_key=bool(os.environ.get("ANTHROPIC_API_KEY")),
                           model=db.get_setting("claude_model") or "")


# ---------------------------------------------------------------- tracking --
# Admins only, not SRAs: the log also covers what SRAs do.

def tracking_filters():
    def day(name, default):
        try:
            return date.fromisoformat(request.args.get(name, "")).isoformat()
        except ValueError:
            return default.isoformat()
    today = db.today_local()
    return {"user_id": request.args.get("person", ""), "kind": request.args.get("kind", ""),
            "start": day("from", today - timedelta(days=30)), "end": day("to", today)}


@app.route("/admin/tracking")
@login_required("admin_only")
def admin_tracking():
    f = tracking_filters()
    page = max(1, min(100000, request.args.get("page", 1, type=int)))
    size = 100
    rows = activity.search(**f, limit=size + 1, offset=(page - 1) * size)
    staff = db.get_db().execute("SELECT id, username, display_name FROM users ORDER BY display_name").fetchall()
    return render_template("admin_tracking.html", rows=rows[:size], more=len(rows) > size, page=page, staff=staff,
                           kinds=activity.KINDS, who=activity.who, summary=activity.summary(), keep_days=activity.KEEP_DAYS,
                           person=f["user_id"], kind=f["kind"], start=f["start"], end=f["end"])


@app.route("/admin/tracking/export.csv")
@login_required("admin_only")
def admin_tracking_export():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["When", "Who", "Role", "What happened", "Details", "Student", "Device", "IP address"])
    for r in activity.search(**tracking_filters()):
        w.writerow([r["at"], activity.who(r), ROLES.get(r["role"], ""), activity.KINDS.get(r["kind"], r["kind"]),
                    r["what"], r["student_name"] or "", r["device"], r["ip"]])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=tracking_{db.today_local()}.csv"})


# --------------------------------------------------------------- RA portal --

def current_unit_id():
    """RAs always see their own unit. Admins can look at any unit via ?unit=."""
    if g.user["role"] == "ra":
        uid = g.user["unit_id"]
    else:
        try:
            uid = int(request.args.get("unit") or request.form.get("unit") or 1)
        except ValueError:
            uid = 1
    g.unit_seen = uid  # for the activity log
    return uid


def require_student_in_unit(sid, unit_id):
    s = db.get_db().execute(
        "SELECT s.*, a.unit_id, a.room_number FROM students s LEFT JOIN allocations a ON a.student_id=s.id WHERE s.id=?",
        (sid,)).fetchone()
    if not s:
        abort(404)
    if g.user["role"] == "ra" and s["unit_id"] != unit_id:
        abort(403)
    return s


@app.route("/ra")
@login_required()
def ra_unit():
    d = db.get_db()
    uid = current_unit_id()
    unit = d.execute("SELECT * FROM units WHERE id=?", (uid,)).fetchone()
    if not unit:
        flash("Your account is not linked to a unit. Ask the admin.", "error")
        return render_template("base.html")
    students = students_with_alloc("a.unit_id=?", (uid,))
    rooms = {r: [] for r in range(1, unit["num_rooms"] + 1)}
    no_room = []
    for s in students:
        (rooms[s["room_number"]] if s["room_number"] in rooms else no_room).append(s)
    note_counts = {r["student_id"]: (r["c"], r["open_c"]) for r in d.execute(
        "SELECT student_id, COUNT(*) c, SUM(CASE WHEN follow_up=1 AND resolved=0 THEN 1 ELSE 0 END) open_c "
        "FROM student_notes GROUP BY student_id")}
    open_followups = d.execute(
        "SELECT n.*, s.name AS student_name FROM student_notes n JOIN students s ON s.id=n.student_id "
        "JOIN allocations a ON a.student_id=s.id WHERE a.unit_id=? AND n.follow_up=1 AND n.resolved=0 "
        "ORDER BY n.created_at DESC", (uid,)).fetchall()
    last_round = d.execute("SELECT * FROM rounds WHERE unit_id=? ORDER BY round_date DESC, start_time DESC LIMIT 1",
                           (uid,)).fetchone()
    ras = d.execute("SELECT display_name FROM users WHERE role='ra' AND active=1 AND unit_id=?", (uid,)).fetchall()
    return render_template("ra_unit.html", unit=unit, rooms=rooms, no_room=no_room, students=students,
                           note_counts=note_counts, open_followups=open_followups, last_round=last_round,
                           units=units_list(), ras=ras, today=db.today_local().isoformat())


@app.route("/ra/student/<int:sid>", methods=["GET", "POST"])
@login_required()
def ra_student(sid):
    d = db.get_db()
    uid = current_unit_id()
    s = require_student_in_unit(sid, uid)
    if request.method == "POST":
        action = request.form.get("action", "add")
        if action == "add":
            text = request.form.get("note", "").strip()
            cat = request.form.get("category") if request.form.get("category") in NOTE_CATEGORIES else "General"
            sev = request.form.get("severity") if request.form.get("severity") in SEVERITIES else "Info"
            if text:
                d.execute("INSERT INTO student_notes (student_id, unit_id, author_id, author_name, category, severity, note, follow_up, created_at) "
                          "VALUES (?,?,?,?,?,?,?,?,?)",
                          (sid, s["unit_id"], g.user["id"], g.user["display_name"], cat, sev, text,
                           1 if request.form.get("follow_up") else 0, db.now_local()))
                d.commit()
                activity.record("change", "Added a note about student", student_id=sid)
                flash("Note saved.", "ok")
        elif action == "resolve":
            nid = int(request.form["note_id"])
            d.execute("UPDATE student_notes SET resolved=1 WHERE id=? AND student_id=?", (nid, sid))
            d.commit()
            activity.record("change", "Marked a follow-up as resolved for student", student_id=sid)
            flash("Follow-up marked as resolved.", "ok")
        return redirect(url_for("ra_student", sid=sid, unit=uid if is_full_access(g.user) else None))
    notes = d.execute("SELECT n.*, u.name AS unit_name FROM student_notes n LEFT JOIN units u ON u.id=n.unit_id "
                      "WHERE student_id=? ORDER BY created_at DESC", (sid,)).fetchall()
    extra = json.loads(s["extra_json"] or "{}")
    unitmates = students_with_alloc("a.unit_id=? AND s.id<>?", (s["unit_id"], sid)) if s["unit_id"] else []
    return render_template("ra_student.html", s=s, notes=notes, extra=extra, categories=NOTE_CATEGORIES,
                           severities=SEVERITIES, unit_id=uid, unitmates=unitmates)


@app.route("/ra/notes")
@login_required()
def ra_notes():
    d = db.get_db()
    uid = current_unit_id()
    q = request.args.get("q", "").strip()
    cat = request.args.get("category", "")
    sql = ("SELECT n.*, s.name AS student_name, s.id AS sid FROM student_notes n JOIN students s ON s.id=n.student_id "
           "LEFT JOIN allocations a ON a.student_id=s.id WHERE (a.unit_id=?"
           + (" OR n.unit_id=?)" if is_full_access(g.user) else ")"))
    params = [uid, uid] if is_full_access(g.user) else [uid]
    if q:
        sql += " AND (LOWER(n.note) LIKE ? OR LOWER(s.name) LIKE ?)"
        params += [f"%{q.lower()}%", f"%{q.lower()}%"]
    if cat:
        sql += " AND n.category=?"
        params.append(cat)
    notes = d.execute(sql + " ORDER BY n.created_at DESC", params).fetchall()
    unit = d.execute("SELECT * FROM units WHERE id=?", (uid,)).fetchone()
    return render_template("ra_notes.html", notes=notes, unit=unit, q=q, category=cat,
                           categories=NOTE_CATEGORIES, units=units_list())


@app.route("/ra/rounds", methods=["GET", "POST"])
@login_required()
def ra_rounds():
    d = db.get_db()
    uid = current_unit_id()
    unit = d.execute("SELECT * FROM units WHERE id=?", (uid,)).fetchone()
    if not unit:
        abort(404)
    if request.method == "POST":
        rd = request.form.get("round_date") or db.today_local().isoformat()
        status = request.form.get("status") if request.form.get("status") in ROUND_STATUSES else "All clear"
        d.execute("INSERT INTO rounds (unit_id, author_id, author_name, round_date, start_time, end_time, areas_checked, "
                  "status, observations, actions_taken, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (uid, g.user["id"], g.user["display_name"], rd, request.form.get("start_time"),
                   request.form.get("end_time"), "; ".join(request.form.getlist("areas")), status,
                   request.form.get("observations", "").strip(), request.form.get("actions_taken", "").strip(), db.now_local()))
        d.commit()
        activity.record("change", f"Logged a nightly round for {unit['name']}")
        flash("Round logged.", "ok")
        return redirect(url_for("ra_rounds", unit=uid if is_full_access(g.user) else None))
    start = request.args.get("from") or (db.today_local() - timedelta(days=30)).isoformat()
    end = request.args.get("to") or db.today_local().isoformat()
    rounds = d.execute("SELECT * FROM rounds WHERE unit_id=? AND round_date BETWEEN ? AND ? "
                       "ORDER BY round_date DESC, start_time DESC", (uid, start, end)).fetchall()
    now = datetime.now(db.TZ)
    return render_template("ra_rounds.html", unit=unit, rounds=rounds, start=start, end=end,
                           statuses=ROUND_STATUSES, areas=ROUND_AREAS, units=units_list(),
                           today=now.date().isoformat(), now=now.strftime("%H:%M"))


@app.route("/ra/rounds/export.csv")
@login_required()
def ra_rounds_export():
    uid = current_unit_id()
    rows = db.get_db().execute("SELECT r.*, u.name AS unit_name FROM rounds r JOIN units u ON u.id=r.unit_id "
                               "WHERE unit_id=? ORDER BY round_date DESC, start_time DESC", (uid,)).fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Unit", "Date", "Start", "End", "RA", "Status", "Areas checked", "Observations", "Actions taken", "Logged at"])
    for r in rows:
        w.writerow([r["unit_name"], r["round_date"], r["start_time"], r["end_time"], r["author_name"], r["status"],
                    r["areas_checked"], r["observations"], r["actions_taken"], r["created_at"]])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=rounds_unit{uid}_{db.today_local()}.csv"})


# ---------------------------------------------------------------- roster ---

def roster_staff():
    """People who can be rostered on duty: active RAs and SRAs."""
    return db.get_db().execute(
        "SELECT * FROM users WHERE active=1 AND role IN ('ra','sra') ORDER BY role, display_name").fetchall()


def roster_data():
    d = db.get_db()
    weeks = [dict(w) for w in d.execute("SELECT * FROM duty_weeks ORDER BY week_start, id")]
    for w in weeks:
        w["nice"] = week_label(w)
    prefs = {(r["user_id"], r["week_id"]): r["pref"] for r in d.execute("SELECT * FROM duty_prefs")}
    assigned = {w["id"]: set() for w in weeks}
    for r in d.execute("SELECT * FROM duty_assignments"):
        assigned.setdefault(r["week_id"], set()).add(r["user_id"])
    return weeks, prefs, assigned


def min_picks_for(user_id, semester, sem_weeks, exceptions=None):
    """How many weeks (Preferred + Available) this RA must pick in this semester."""
    base = int(db.get_setting("roster_min_picks", "4"))
    if exceptions is None:
        row = db.get_db().execute("SELECT min_picks FROM duty_exceptions WHERE user_id=? AND semester=?",
                                  (user_id, semester)).fetchone()
        exc = row["min_picks"] if row else None
    else:
        exc = exceptions.get((user_id, semester))
    required = exc if exc is not None else base
    return max(0, min(required, len(sem_weeks)))


def load_exceptions():
    return {(r["user_id"], r["semester"]): r["min_picks"]
            for r in db.get_db().execute("SELECT * FROM duty_exceptions")}


def week_label(w):
    try:
        start = date.fromisoformat(w["week_start"])
        rng = f"{start.strftime('%d %b')} – {(start + timedelta(days=6)).strftime('%d %b')}"
    except ValueError:
        rng = w["week_start"]
    return (w["label"] + " · " if w.get("label") else "") + rng


@app.route("/roster", methods=["GET", "POST"])
@login_required()
def roster_view():
    d = db.get_db()
    weeks, prefs, assigned = roster_data()
    is_open = db.get_setting("roster_open", "1") == "1"
    published = db.get_setting("roster_published", "0") == "1"
    can_mark = g.user["role"] in ("ra", "sra")
    if request.method == "POST":
        if not can_mark or not is_open or published:
            flash("Preferences are closed right now.", "error")
            return redirect(url_for("roster_view"))
        submitted = {w["id"]: request.form.get(f"pref_{w['id']}", "") for w in weeks}
        problems = []
        for sem, sem_weeks in roster.by_semester(weeks).items():
            need = min_picks_for(g.user["id"], sem, sem_weeks)
            picked = sum(1 for w in sem_weeks if submitted[w["id"]] in ("preferred", "available"))
            if picked < need:
                problems.append(f"{sem or 'This semester'}: you picked {picked} week(s), please mark at least {need} "
                                f"as Preferred or Available")
        if problems:
            for msg in problems:
                flash(msg + ". Nothing was saved yet.", "error")
            flash("If you really can't do that many weeks, ask an admin or SRA for an exception.", "warn")
            for w in weeks:  # show what they entered so they don't lose it
                prefs[(g.user["id"], w["id"])] = submitted[w["id"]] or None
            return roster_page(weeks, prefs, assigned, is_open, published, can_mark)
        for w in weeks:
            v = request.form.get(f"pref_{w['id']}", "")
            if v in roster.PREFS:
                d.execute("INSERT INTO duty_prefs (user_id, week_id, pref, updated_at) VALUES (?,?,?,?) "
                          "ON CONFLICT(user_id, week_id) DO UPDATE SET pref=excluded.pref, updated_at=excluded.updated_at",
                          (g.user["id"], w["id"], v, db.now_local()))
            elif v == "":
                d.execute("DELETE FROM duty_prefs WHERE user_id=? AND week_id=?", (g.user["id"], w["id"]))
        d.commit()
        activity.record("change", "Saved their duty week preferences")
        flash("Your preferences are saved. You can change them until the roster is published.", "ok")
        return redirect(url_for("roster_view"))
    return roster_page(weeks, prefs, assigned, is_open, published, can_mark)


def roster_page(weeks, prefs, assigned, is_open, published, can_mark):
    d = db.get_db()
    names = {u["id"]: u["display_name"] for u in d.execute("SELECT id, display_name FROM users")}
    semesters = roster.by_semester(weeks)
    status = {}
    for sem, sem_weeks in semesters.items():
        need = min_picks_for(g.user["id"], sem, sem_weeks)
        picked = sum(1 for w in sem_weeks if prefs.get((g.user["id"], w["id"])) in ("preferred", "available"))
        status[sem] = {"need": need, "picked": picked}
    for w in weeks:
        w["names"] = sorted(names.get(u, "?") for u in assigned.get(w["id"], set()))
        w["mine"] = g.user["id"] in assigned.get(w["id"], set())
        w["my_pref"] = prefs.get((g.user["id"], w["id"]), "")
    return render_template("roster.html", semesters=semesters, sem_status=status, weeks=weeks, is_open=is_open,
                           published=published, can_mark=can_mark, quota=int(db.get_setting("roster_quota", "1")),
                           prefs=roster.PREFS, deadline=db.get_setting("roster_deadline", ""),
                           my_count=sum(1 for w in weeks if w["mine"]))


@app.route("/admin/roster", methods=["GET", "POST"])
@login_required("admin")
def admin_roster():
    d = db.get_db()
    if request.method == "POST":
        action = request.form.get("action")
        weeks, prefs, assigned = roster_data()
        staff_ids = [u["id"] for u in roster_staff()]
        if action == "generate":
            try:
                start = date.fromisoformat(request.form["start"])
                n = max(1, min(30, int(request.form.get("count") or 13)))
                needed = max(1, min(20, int(request.form.get("needed") or 2)))
            except ValueError:
                flash("Pick a start date and a number of weeks.", "error")
                return redirect(url_for("admin_roster"))
            start = start - timedelta(days=start.weekday())  # snap to Monday
            semester = request.form.get("semester", "").strip() or f"Semester starting {start.isoformat()}"
            existing = {w["week_start"] for w in weeks}
            added = 0
            for i in range(n):
                ws = (start + timedelta(weeks=i)).isoformat()
                if ws in existing:
                    continue
                d.execute("INSERT INTO duty_weeks (week_start, semester, label, needed) VALUES (?,?,?,?)",
                          (ws, semester, f"Week {i + 1}", needed))
                added += 1
            d.commit()
            activity.record("change", f"Added {added} duty weeks to {semester}")
            flash(f"Added {added} week(s).", "ok")
        elif action == "save":
            for w in weeks:
                wid = w["id"]
                if request.form.get(f"delete_{wid}"):
                    d.execute("DELETE FROM duty_assignments WHERE week_id=?", (wid,))
                    d.execute("DELETE FROM duty_prefs WHERE week_id=?", (wid,))
                    d.execute("DELETE FROM duty_weeks WHERE id=?", (wid,))
                    continue
                try:
                    needed = max(0, min(20, int(request.form.get(f"needed_{wid}", w["needed"]))))
                except ValueError:
                    needed = w["needed"]
                d.execute("UPDATE duty_weeks SET label=?, needed=?, notes=? WHERE id=?",
                          (request.form.get(f"label_{wid}", w["label"]), needed,
                           request.form.get(f"notes_{wid}", w["notes"] or ""), wid))
                d.execute("DELETE FROM duty_assignments WHERE week_id=?", (wid,))
                for u in staff_ids:
                    if request.form.get(f"a_{wid}_{u}"):
                        d.execute("INSERT INTO duty_assignments (week_id, user_id) VALUES (?,?)", (wid, u))
            db.set_setting("roster_deadline", request.form.get("deadline", "").strip())
            try:
                db.set_setting("roster_quota", str(max(1, min(10, int(request.form.get("quota") or 1)))))
                if request.form.get("min_picks", "").strip():
                    db.set_setting("roster_min_picks", str(max(0, min(30, int(request.form["min_picks"])))))
            except ValueError:
                pass
            d.commit()
            activity.record("change", "Saved the duty roster")
            flash("Roster saved.", "ok")
        elif action and (action.startswith("delete_week:") or action.startswith("delete_sem:")):
            if action.startswith("delete_week:"):
                ids = [int(action.split(":", 1)[1])]
                what = "week"
            else:
                sem = action.split(":", 1)[1]
                ids = [w["id"] for w in weeks if (w["semester"] or "") == sem]
                what = f"semester '{sem or 'Weeks'}' ({len(ids)} weeks)"
                d.execute("DELETE FROM duty_exceptions WHERE semester=?", (sem,))
            for wid in ids:
                d.execute("DELETE FROM duty_assignments WHERE week_id=?", (wid,))
                d.execute("DELETE FROM duty_prefs WHERE week_id=?", (wid,))
                d.execute("DELETE FROM duty_weeks WHERE id=?", (wid,))
            d.commit()
            activity.record("change", f"Deleted duty roster {what}")
            flash(f"Deleted {what}, with the RAs' answers and assignments for it.", "ok")
        elif action == "exception":
            try:
                uid_ = int(request.form["exc_user"])
                n = max(0, min(30, int(request.form.get("exc_min") or 0)))
            except (KeyError, ValueError):
                flash("Pick an RA and a number.", "error")
                return redirect(url_for("admin_roster"))
            sem = request.form.get("exc_semester", "")
            d.execute("INSERT INTO duty_exceptions (user_id, semester, min_picks) VALUES (?,?,?) "
                      "ON CONFLICT(user_id, semester) DO UPDATE SET min_picks=excluded.min_picks", (uid_, sem, n))
            d.commit()
            activity.record("change", f"Set a duty roster exception for {sem}")
            flash(f"Exception saved: that RA now needs to pick at least {n} week(s) in {sem}.", "ok")
        elif action and action.startswith("unexcept:"):
            uid_, sem = action[len("unexcept:"):].split(":", 1)
            d.execute("DELETE FROM duty_exceptions WHERE user_id=? AND semester=?", (int(uid_), sem))
            d.commit()
            activity.record("change", f"Removed a duty roster exception for {sem}")
            flash("Exception removed.", "ok")
        elif action and action.startswith("spread:"):
            sem = action[len("spread:"):]
            sem_weeks = [w for w in weeks if (w["semester"] or "") == sem]
            quota = int(db.get_setting("roster_quota", "1"))
            for w, n in zip(sem_weeks, roster.suggested_needed(len(sem_weeks), len(staff_ids), quota)):
                d.execute("UPDATE duty_weeks SET needed=? WHERE id=?", (n, w["id"]))
            d.commit()
            activity.record("change", f"Spread duty weeks evenly for {sem}")
            flash(f"{sem}: spread {len(staff_ids)} RA(s) × {quota} week(s) evenly over {len(sem_weeks)} weeks.", "ok")
        elif action in ("auto", "auto_fill"):
            keep = assigned if action == "auto_fill" else None
            result = roster.auto_assign(weeks, staff_ids, prefs, quota=int(db.get_setting("roster_quota", "1")), keep=keep)
            d.execute("DELETE FROM duty_assignments")
            for wid, users in result.items():
                for u in users:
                    d.execute("INSERT INTO duty_assignments (week_id, user_id) VALUES (?,?)", (wid, u))
            d.commit()
            activity.record("change", "Auto-assigned the duty roster")
            flash("Auto-assigned. Check the highlighted weeks, adjust if needed, then publish.", "ok")
        elif action == "toggle_open":
            was_open = db.get_setting("roster_open", "1") == "1"
            db.set_setting("roster_open", "0" if was_open else "1")
            activity.record("change", f"{'Closed' if was_open else 'Opened'} duty week preferences")
        elif action == "toggle_publish":
            pub = db.get_setting("roster_published", "0") == "1"
            db.set_setting("roster_published", "0" if pub else "1")
            activity.record("change", f"{'Unpublished' if pub else 'Published'} the duty roster")
            if not pub:
                db.set_setting("roster_open", "0")
                flash("Roster published. RAs can now see it, and preferences are closed.", "ok")
            else:
                flash("Roster unpublished (hidden from RAs again).", "ok")
        return redirect(url_for("admin_roster"))

    weeks, prefs, assigned = roster_data()
    staff = roster_staff()
    quota = int(db.get_setting("roster_quota", "1"))
    week_info, sem_info = roster.analyse(weeks, staff, prefs, assigned, quota)
    exceptions = load_exceptions()
    names = {u["id"]: u["display_name"] for u in staff}
    for sem, sem_weeks in roster.by_semester(weeks).items():
        info = sem_info[sem]
        not_submitted, below = [], []
        for u in staff:
            r = info["per_ra"][u["id"]]
            r["need"] = min_picks_for(u["id"], sem, sem_weeks, exceptions)
            r["picks"] = sum(1 for w in sem_weeks if prefs.get((u["id"], w["id"])) in ("preferred", "available"))
            r["exception"] = exceptions.get((u["id"], sem))
            if r["answered"] == 0:
                r["flag"] = "not submitted"
                not_submitted.append(names[u["id"]])
            elif r["picks"] < r["need"]:
                r["flag"] = f"only {r['picks']}/{r['need']}"
                below.append(f"{names[u['id']]} ({r['picks']}/{r['need']})")
            else:
                r["flag"] = ""
        if not_submitted:
            info["issues"].insert(0, ("bad", f"Haven't submitted preferences: {', '.join(not_submitted)}"))
        if below:
            info["issues"].insert(0, ("bad", f"Below the minimum of weeks picked: {', '.join(below)}"))
        info["exceptions"] = [(u, exceptions[(u["id"], sem)]) for u in staff if (u["id"], sem) in exceptions]
    return render_template("admin_roster.html", semesters=roster.by_semester(weeks), staff=staff, prefs=prefs,
                           assigned=assigned, week_info=week_info, sem_info=sem_info, quota=quota,
                           pref_names=roster.PREFS, has_weeks=bool(weeks),
                           min_picks=int(db.get_setting("roster_min_picks", "4")),
                           is_open=db.get_setting("roster_open", "1") == "1",
                           published=db.get_setting("roster_published", "0") == "1",
                           deadline=db.get_setting("roster_deadline", ""),
                           next_monday=(db.today_local() + timedelta(days=(7 - db.today_local().weekday()) % 7)).isoformat())


@app.route("/roster/export.csv")
@login_required()
def roster_export():
    if not is_full_access(g.user) and db.get_setting("roster_published", "0") != "1":
        abort(403)
    weeks, prefs, assigned = roster_data()
    names = {u["id"]: u["display_name"] for u in db.get_db().execute("SELECT id, display_name FROM users")}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Semester", "Week", "Starts (Mon)", "Ends (Sun)", "RAs needed", "On duty", "Notes"])
    for wk in weeks:
        start = date.fromisoformat(wk["week_start"])
        w.writerow([wk["semester"], wk["label"], wk["week_start"], (start + timedelta(days=6)).isoformat(), wk["needed"],
                    "; ".join(sorted(names.get(u, "?") for u in assigned.get(wk["id"], set()))), wk["notes"] or ""])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=duty_roster.csv"})


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", message="You don't have access to that page."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", message="Not found."), 404


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    print(f"\n  Raymont Rooms running at http://{'localhost' if host == '127.0.0.1' else host}:{port}\n")
    app.run(host=host, port=port, debug=False)
