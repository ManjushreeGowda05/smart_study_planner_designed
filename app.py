"""Study Planner - Flask application.

Modules
-------
Auth            : registration, login, logout (hashed passwords, session cookies)
Dashboard       : overview of study time, deadlines, reminders and today's schedule
Deadlines       : task / deadline management with per-task reminders
Progress        : reports with charts and CSV export
Subjects        : subject management            (teammate module)
Schedule        : study schedule management     (teammate module)
Study timer     : start / stop session tracking, with session notes (teammate module)
Calendar        : month view of deadlines, exams, planned sessions and study time
Goals           : daily study goal and streaks
Exams           : exam countdowns
Suggestions     : smart schedule suggestions
Digest          : daily email digest (flask --app app send-digests)

Run:  python app.py   then open http://127.0.0.1:5000
"""
import calendar
import csv
import io
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
from email.message import EmailMessage
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlparse

import click
from markupsafe import escape
from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
os.makedirs(INSTANCE_DIR, exist_ok=True)
DB_PATH = os.path.join(INSTANCE_DIR, "planner.db")


def load_secret_key():
    """Use SECRET_KEY from the environment, otherwise create and keep one on disk."""
    env = os.environ.get("SECRET_KEY")
    if env:
        return env
    path = os.path.join(INSTANCE_DIR, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.config.update(
    SECRET_KEY=load_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=1024 * 1024,
)

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    daily_goal_min   INTEGER NOT NULL DEFAULT 120,
    digest_enabled   INTEGER NOT NULL DEFAULT 0,
    digest_last_sent TEXT
);

CREATE TABLE IF NOT EXISTS subjects (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name    TEXT NOT NULL,
    color   TEXT NOT NULL DEFAULT '#6c5ce7',
    UNIQUE (user_id, name)
);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject_id   INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    description  TEXT,
    due_date     TEXT NOT NULL,
    priority     TEXT NOT NULL DEFAULT 'medium',
    status       TEXT NOT NULL DEFAULT 'pending',
    remind_days  INTEGER NOT NULL DEFAULT 1,
    snoozed_on   TEXT,
    completed_at TEXT,
    kind         TEXT NOT NULL DEFAULT 'task'
);

CREATE TABLE IF NOT EXISTS schedules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject_id  INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    study_date  TEXT NOT NULL,
    start_time  TEXT NOT NULL,
    end_time    TEXT NOT NULL,
    description TEXT,
    series_id   INTEGER
);

CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject_id   INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    start_time   TEXT NOT NULL,
    end_time     TEXT,
    session_date TEXT NOT NULL,
    duration_sec INTEGER NOT NULL DEFAULT 0,
    notes        TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_user_due   ON tasks(user_id, due_date);
CREATE INDEX IF NOT EXISTS idx_sched_user_date  ON schedules(user_id, study_date);
CREATE INDEX IF NOT EXISTS idx_sess_user_date   ON sessions(user_id, session_date);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# Columns added after the first version. They are added to an existing database
# automatically on start-up, so nobody has to delete planner.db.
MIGRATIONS = {
    "users": [("daily_goal_min", "INTEGER NOT NULL DEFAULT 120"),
              ("digest_enabled", "INTEGER NOT NULL DEFAULT 0"),
              ("digest_last_sent", "TEXT")],
    "tasks": [("kind", "TEXT NOT NULL DEFAULT 'task'")],
    "schedules": [("series_id", "INTEGER")],
    "sessions": [("notes", "TEXT")],
}


def migrate(con):
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, ddl in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    con.execute("CREATE INDEX IF NOT EXISTS idx_sched_series ON schedules(user_id, series_id)")


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    migrate(con)
    con.commit()
    con.close()


init_db()

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
PRIORITIES = ("low", "medium", "high")
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_FMT = "%Y-%m-%d"


def today():
    return date.today()


def parse_date(value):
    try:
        return datetime.strptime((value or "").strip(), DATE_FMT).date()
    except ValueError:
        return None


def parse_time(value):
    try:
        return datetime.strptime((value or "").strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


@app.template_filter("hm")
def fmt_hm(seconds):
    """Seconds -> '2h 05m' or '45m'."""
    seconds = int(seconds or 0)
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


@app.template_filter("nicedate")
def nice_date(value):
    d = parse_date(value) if isinstance(value, str) else value
    return d.strftime("%a, %d %b %Y") if d else value


def hm_to_min(value):
    """'16:30' -> 990 (minutes since midnight)."""
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def min_to_hm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def clamp_int(raw, low, high, default):
    try:
        return max(low, min(high, int(raw)))
    except (TypeError, ValueError):
        return default


def deadline_info(due_iso):
    """Return (days_left, human label, css class) for a due date."""
    due = parse_date(due_iso)
    left = (due - today()).days
    if left < 0:
        n = -left
        return left, f"Overdue by {n} day{'s' if n != 1 else ''}", "danger"
    if left == 0:
        return left, "Due today", "warning"
    if left == 1:
        return left, "Due tomorrow", "warning"
    return left, f"Due in {left} days", "secondary" if left > 3 else "info"


def get_owned(table, row_id):
    """Fetch a row only if it belongs to the logged-in user, else 404."""
    if table not in ("subjects", "tasks", "schedules", "sessions"):
        abort(500)
    row = get_db().execute(
        f"SELECT * FROM {table} WHERE id = ? AND user_id = ?", (row_id, g.user["id"])
    ).fetchone()
    if row is None:
        abort(404)
    return row


def owned_subject_id(raw):
    """Validate a subject id from a form; return int or None."""
    try:
        sid = int(raw)
    except (TypeError, ValueError):
        return None
    row = get_db().execute(
        "SELECT id FROM subjects WHERE id = ? AND user_id = ?", (sid, g.user["id"])
    ).fetchone()
    return row["id"] if row else None


def safe_next(target):
    """Allow only relative redirects (blocks open-redirect via ?next=)."""
    if not target:
        return None
    parts = urlparse(target)
    if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//"):
        return None
    return target


# --------------------------------------------------------------------------
# Security: login state, CSRF, brute-force throttle
# --------------------------------------------------------------------------
@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid is not None:
        g.user = get_db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if g.user is None:
            session.clear()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, session.get("_csrf", "")):
            abort(400, "Invalid or missing form token. Reload the page and try again.")


FAILED = {}  # key -> list of timestamps
MAX_FAILS, WINDOW = 5, 600


def too_many_attempts(key):
    now = time.time()
    FAILED[key] = [t for t in FAILED.get(key, []) if now - t < WINDOW]
    return len(FAILED[key]) >= MAX_FAILS


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


def reminder_rows(uid):
    """Pending tasks that are overdue or inside their reminder window (and not snoozed today)."""
    t = today().isoformat()
    rows = get_db().execute(
        """SELECT t.*, s.name AS subject, s.color
           FROM tasks t JOIN subjects s ON s.id = t.subject_id
           WHERE t.user_id = ? AND t.status = 'pending'
             AND date(t.due_date) <= date(?, '+' || t.remind_days || ' days')
             AND (t.snoozed_on IS NULL OR t.snoozed_on <> ?)
           ORDER BY t.due_date, t.id""",
        (uid, t, t),
    ).fetchall()
    out = []
    for r in rows:
        left, label, cls = deadline_info(r["due_date"])
        out.append({**dict(r), "days_left": left, "label": label, "cls": cls})
    return out


@app.context_processor
def inject_globals():
    count = len(reminder_rows(g.user["id"])) if g.get("user") else 0
    return {"csrf_token": csrf_token, "reminder_count": count, "today_iso": today().isoformat()}


# --------------------------------------------------------------------------
# Auth: registration, login, logout
# --------------------------------------------------------------------------
@app.route("/")
def index():
    return redirect(url_for("dashboard" if g.user else "login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("dashboard"))
    form = {"name": "", "email": ""}
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        form = {"name": name, "email": email}
        errors = []
        if not (1 <= len(name) <= 60):
            errors.append("Enter your name (up to 60 characters).")
        if not EMAIL_RE.match(email) or len(email) > 120:
            errors.append("Enter a valid email address.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        elif not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
            errors.append("Password must contain at least one letter and one number.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if not errors:
            db = get_db()
            try:
                cur = db.execute(
                    "INSERT INTO users (name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (name, email, generate_password_hash(password), datetime.now().isoformat(timespec="seconds")),
                )
                db.commit()
            except sqlite3.IntegrityError:
                errors.append("An account with this email already exists.")
            else:
                session.clear()
                session["uid"] = cur.lastrowid
                session.permanent = True
                flash(f"Welcome, {name}! Start by adding your subjects.", "success")
                return redirect(url_for("dashboard"))
        for e in errors:
            flash(e, "danger")
    return render_template("register.html", form=form)


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("dashboard"))
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        key = f"{request.remote_addr}|{email}"
        if too_many_attempts(key):
            flash("Too many failed attempts. Try again in a few minutes.", "danger")
        else:
            user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if user and check_password_hash(user["password_hash"], password):
                FAILED.pop(key, None)
                session.clear()
                session["uid"] = user["id"]
                session.permanent = bool(request.form.get("remember"))
                flash(f"Welcome back, {user['name']}!", "success")
                return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
            FAILED.setdefault(key, []).append(time.time())
            flash("Incorrect email or password.", "danger")
    return render_template("login.html", email=email)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# --------------------------------------------------------------------------
# Shared queries for dashboard and reports
# --------------------------------------------------------------------------
def study_seconds(uid, since=None, until=None):
    sql = "SELECT COALESCE(SUM(duration_sec), 0) FROM sessions WHERE user_id = ? AND end_time IS NOT NULL"
    args = [uid]
    if since:
        sql += " AND session_date >= ?"
        args.append(since.isoformat())
    if until:
        sql += " AND session_date <= ?"
        args.append(until.isoformat())
    return get_db().execute(sql, args).fetchone()[0]


def daily_series(uid, days):
    """Study seconds for each of the last `days` days (oldest first), with bar heights."""
    start = today() - timedelta(days=days - 1)
    rows = get_db().execute(
        """SELECT session_date, SUM(duration_sec) AS secs FROM sessions
           WHERE user_id = ? AND end_time IS NOT NULL AND session_date >= ?
           GROUP BY session_date""",
        (uid, start.isoformat()),
    ).fetchall()
    by_day = {r["session_date"]: r["secs"] for r in rows}
    series = []
    for i in range(days):
        d = start + timedelta(days=i)
        series.append({"date": d, "secs": by_day.get(d.isoformat(), 0)})
    peak = max((s["secs"] for s in series), default=0)
    for s in series:
        s["pct"] = round(100 * s["secs"] / peak) if peak else 0
    return series


def task_counts(uid):
    t = today().isoformat()
    row = get_db().execute(
        """SELECT COUNT(*) AS total,
                  SUM(status = 'done') AS done,
                  SUM(status = 'pending') AS pending,
                  SUM(status = 'pending' AND due_date < ?) AS overdue
           FROM tasks WHERE user_id = ?""",
        (t, uid),
    ).fetchone()
    return {k: (row[k] or 0) for k in ("total", "done", "pending", "overdue")}


def goal_stats(uid, goal_min):
    """Today's progress toward the daily goal, plus the current and best streak.

    A day "counts" when its study time reaches the goal (or at least one minute
    when the goal is switched off). Today never breaks a streak: if today's goal
    is not met yet, the streak is counted up to yesterday.
    """
    t = today()
    start = t - timedelta(days=399)
    rows = get_db().execute(
        """SELECT session_date, SUM(duration_sec) AS secs FROM sessions
           WHERE user_id = ? AND end_time IS NOT NULL AND session_date >= ?
           GROUP BY session_date""",
        (uid, start.isoformat()),
    ).fetchall()
    by_day = {r["session_date"]: r["secs"] for r in rows}
    goal_sec = goal_min * 60
    need = max(goal_sec, 60)

    def met(d):
        return by_day.get(d.isoformat(), 0) >= need

    d = t if met(t) else t - timedelta(days=1)
    streak = 0
    while streak < 400 and met(d):
        streak += 1
        d -= timedelta(days=1)
    best = run = 0
    for i in range(400):
        if met(start + timedelta(days=i)):
            run += 1
            best = max(best, run)
        else:
            run = 0
    today_sec = by_day.get(t.isoformat(), 0)
    return {
        "goal_min": goal_min, "goal_sec": goal_sec, "today_sec": today_sec,
        "pct": min(100, round(100 * today_sec / goal_sec)) if goal_sec else None,
        "remaining": max(0, goal_sec - today_sec), "met_today": met(t),
        "streak": streak, "best": best,
        "week": [{"date": t - timedelta(days=6 - i), "met": met(t - timedelta(days=6 - i)),
                  "secs": by_day.get((t - timedelta(days=6 - i)).isoformat(), 0)} for i in range(7)],
    }


def exam_rows(uid, limit=None):
    """Upcoming pending exams with a countdown and the time studied for that subject this week."""
    sql = """SELECT t.*, s.name AS subject, s.color FROM tasks t JOIN subjects s ON s.id = t.subject_id
             WHERE t.user_id = ? AND t.kind = 'exam' AND t.status = 'pending' AND t.due_date >= ?
             ORDER BY t.due_date, t.id"""
    args = [uid, today().isoformat()]
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    db = get_db()
    week_start = (today() - timedelta(days=6)).isoformat()
    out = []
    for r in db.execute(sql, args).fetchall():
        left = (parse_date(r["due_date"]) - today()).days
        week_secs = db.execute(
            """SELECT COALESCE(SUM(duration_sec), 0) FROM sessions
               WHERE user_id = ? AND subject_id = ? AND end_time IS NOT NULL AND session_date >= ?""",
            (uid, r["subject_id"], week_start),
        ).fetchone()[0]
        out.append({**dict(r), "days_left": left, "week_secs": week_secs,
                    "cls": "danger" if left <= 3 else "warning" if left <= 7 else "primary"})
    return out


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------
@app.route("/dashboard")
@login_required
def dashboard():
    uid = g.user["id"]
    db = get_db()
    t = today()
    upcoming = []
    for r in db.execute(
        """SELECT t.*, s.name AS subject, s.color FROM tasks t JOIN subjects s ON s.id = t.subject_id
           WHERE t.user_id = ? AND t.status = 'pending' ORDER BY t.due_date, t.id LIMIT 5""",
        (uid,),
    ):
        left, label, cls = deadline_info(r["due_date"])
        upcoming.append({**dict(r), "label": label, "cls": cls})
    todays = db.execute(
        """SELECT c.*, s.name AS subject, s.color FROM schedules c JOIN subjects s ON s.id = c.subject_id
           WHERE c.user_id = ? AND c.study_date = ? ORDER BY c.start_time""",
        (uid, t.isoformat()),
    ).fetchall()
    per_subject = db.execute(
        """SELECT s.name, s.color,
                  COUNT(t.id) AS total, COALESCE(SUM(t.status = 'done'), 0) AS done
           FROM subjects s LEFT JOIN tasks t ON t.subject_id = s.id
           WHERE s.user_id = ? GROUP BY s.id ORDER BY s.name COLLATE NOCASE""",
        (uid,),
    ).fetchall()
    subjects = [
        {**dict(r), "pct": round(100 * r["done"] / r["total"]) if r["total"] else 0} for r in per_subject
    ]
    counts = task_counts(uid)
    active = db.execute(
        """SELECT x.*, s.name AS subject FROM sessions x JOIN subjects s ON s.id = x.subject_id
           WHERE x.user_id = ? AND x.end_time IS NULL""",
        (uid,),
    ).fetchone()
    return render_template(
        "dashboard.html",
        today_sec=study_seconds(uid, since=t, until=t),
        week_sec=study_seconds(uid, since=t - timedelta(days=6)),
        total_sec=study_seconds(uid),
        counts=counts,
        completion=round(100 * counts["done"] / counts["total"]) if counts["total"] else 0,
        reminders=reminder_rows(uid),
        upcoming=upcoming,
        todays=todays,
        subjects=subjects,
        series=daily_series(uid, 7),
        active=active,
        goal=goal_stats(uid, g.user["daily_goal_min"]),
        exams=exam_rows(uid, limit=3),
    )


# --------------------------------------------------------------------------
# Deadline and reminder management
# --------------------------------------------------------------------------
def read_task_form():
    """Validate the task form. Returns (data, errors)."""
    f = request.form
    title = f.get("title", "").strip()
    desc = f.get("description", "").strip()
    due = parse_date(f.get("due_date"))
    priority = f.get("priority", "medium")
    sid = owned_subject_id(f.get("subject_id"))
    kind = f.get("kind", "task")
    try:
        remind = int(f.get("remind_days", "1"))
    except ValueError:
        remind = -1
    errors = []
    if kind not in ("task", "exam"):
        errors.append("Choose a valid type.")
        kind = "task"
    if not (1 <= len(title) <= 120):
        errors.append("Title is required (up to 120 characters).")
    if len(desc) > 500:
        errors.append("Description can be at most 500 characters.")
    if due is None:
        errors.append("Enter a valid due date.")
    if priority not in PRIORITIES:
        errors.append("Choose a valid priority.")
    if sid is None:
        errors.append("Choose one of your subjects.")
    if not (0 <= remind <= 30):
        errors.append("Reminder must be between 0 and 30 days before the deadline.")
    data = {
        "title": title, "description": desc, "due_date": f.get("due_date", ""),
        "priority": priority, "subject_id": sid, "remind_days": remind, "kind": kind,
    }
    return data, errors


def subject_choices():
    rows = get_db().execute(
        "SELECT id, name FROM subjects WHERE user_id = ? ORDER BY name COLLATE NOCASE", (g.user["id"],)
    ).fetchall()
    return [(r["id"], r["name"]) for r in rows]


@app.route("/tasks")
@login_required
def tasks():
    uid = g.user["id"]
    status = request.args.get("status", "pending")
    if status not in ("pending", "overdue", "done", "all"):
        status = "pending"
    subj = request.args.get("subject", type=int)
    sql = """SELECT t.*, s.name AS subject, s.color FROM tasks t JOIN subjects s ON s.id = t.subject_id
             WHERE t.user_id = ?"""
    args = [uid]
    if status == "pending":
        sql += " AND t.status = 'pending'"
    elif status == "overdue":
        sql += " AND t.status = 'pending' AND t.due_date < ?"
        args.append(today().isoformat())
    elif status == "done":
        sql += " AND t.status = 'done'"
    if subj:
        sql += " AND t.subject_id = ?"
        args.append(subj)
    sql += " ORDER BY (t.status = 'done'), t.due_date, t.id"
    rows = []
    for r in get_db().execute(sql, args):
        left, label, cls = deadline_info(r["due_date"])
        if r["status"] == "done":
            label, cls = "Completed", "success"
        rows.append({**dict(r), "label": label, "cls": cls})
    return render_template("tasks.html", rows=rows, status=status, subject_filter=subj, subjects=subject_choices())


@app.route("/tasks/new", methods=["GET", "POST"])
@login_required
def task_new():
    subjects = subject_choices()
    if not subjects:
        flash("Add a subject first, then you can create deadlines for it.", "warning")
        return redirect(url_for("subject_new"))
    kind = "exam" if request.args.get("kind") == "exam" else "task"
    form = {"title": "", "description": "", "due_date": today().isoformat(), "priority": "medium",
            "subject_id": request.args.get("subject", type=int),
            "remind_days": 7 if kind == "exam" else 1, "kind": kind}
    if request.method == "POST":
        data, errors = read_task_form()
        form = {**data, "subject_id": request.form.get("subject_id", type=int)}
        if not errors:
            db = get_db()
            db.execute(
                """INSERT INTO tasks (user_id, subject_id, title, description, due_date, priority,
                                      remind_days, kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (g.user["id"], data["subject_id"], data["title"], data["description"],
                 data["due_date"], data["priority"], data["remind_days"], data["kind"]),
            )
            db.commit()
            flash("Deadline added.", "success")
            return redirect(url_for("tasks"))
        for e in errors:
            flash(e, "danger")
    return render_template("task_form.html", form=form, subjects=subjects, editing=False)


@app.route("/tasks/<int:i>/edit", methods=["GET", "POST"])
@login_required
def task_edit(i):
    row = get_owned("tasks", i)
    form = dict(row)
    if request.method == "POST":
        data, errors = read_task_form()
        form = {**data, "id": i, "subject_id": request.form.get("subject_id", type=int)}
        if not errors:
            db = get_db()
            # Changing the due date means the old "snooze" no longer applies.
            db.execute(
                """UPDATE tasks SET subject_id = ?, title = ?, description = ?, due_date = ?,
                          priority = ?, remind_days = ?, kind = ?, snoozed_on = NULL
                   WHERE id = ? AND user_id = ?""",
                (data["subject_id"], data["title"], data["description"], data["due_date"],
                 data["priority"], data["remind_days"], data["kind"], i, g.user["id"]),
            )
            db.commit()
            flash("Deadline updated.", "success")
            return redirect(url_for("tasks"))
        for e in errors:
            flash(e, "danger")
    return render_template("task_form.html", form=form, subjects=subject_choices(), editing=True)


@app.route("/tasks/<int:i>/toggle", methods=["POST"])
@login_required
def task_toggle(i):
    row = get_owned("tasks", i)
    db = get_db()
    if row["status"] == "pending":
        db.execute("UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?",
                   (today().isoformat(), i))
        flash(f"Nice work! “{row['title']}” marked as done.", "success")
    else:
        db.execute("UPDATE tasks SET status = 'pending', completed_at = NULL WHERE id = ?", (i,))
        flash(f"“{row['title']}” moved back to pending.", "info")
    db.commit()
    return redirect(safe_next(request.form.get("next")) or url_for("tasks"))


@app.route("/tasks/<int:i>/snooze", methods=["POST"])
@login_required
def task_snooze(i):
    get_owned("tasks", i)
    db = get_db()
    db.execute("UPDATE tasks SET snoozed_on = ? WHERE id = ?", (today().isoformat(), i))
    db.commit()
    flash("Reminder hidden for today. It will come back tomorrow.", "info")
    return redirect(safe_next(request.form.get("next")) or url_for("dashboard"))


@app.route("/tasks/<int:i>/delete", methods=["POST"])
@login_required
def task_delete(i):
    get_owned("tasks", i)
    db = get_db()
    db.execute("DELETE FROM tasks WHERE id = ?", (i,))
    db.commit()
    flash("Deadline deleted.", "info")
    return redirect(url_for("tasks"))



# --------------------------------------------------------------------------
# Deadlines page: overdue / due this week / later, with approaching-deadline alerts
# --------------------------------------------------------------------------
@app.route("/deadlines")
@login_required
def deadlines():
    uid = g.user["id"]
    rows = get_db().execute(
        """SELECT t.*, s.name AS subject, s.color FROM tasks t JOIN subjects s ON s.id = t.subject_id
           WHERE t.user_id = ? AND t.status = 'pending' ORDER BY t.due_date, t.id""",
        (uid,),
    ).fetchall()
    groups = {"overdue": [], "week": [], "later": []}
    for r in rows:
        left, label, cls = deadline_info(r["due_date"])
        item = {**dict(r), "label": label, "cls": cls, "days_left": left}
        key = "overdue" if left < 0 else "week" if left <= 7 else "later"
        groups[key].append(item)
    soon = [x for x in groups["week"] if x["days_left"] <= 2]
    return render_template("deadlines.html", groups=groups, soon=soon, reminders=reminder_rows(uid))


# --------------------------------------------------------------------------
# Profile: edit name / email, change password, account summary
# --------------------------------------------------------------------------
def password_errors(password):
    if len(password) < 8:
        return ["Password must be at least 8 characters."]
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        return ["Password must contain at least one letter and one number."]
    return []


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    uid = g.user["id"]
    db = get_db()
    form = {"name": g.user["name"], "email": g.user["email"]}
    if request.method == "POST":
        action = request.form.get("action")
        if action == "info":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            form = {"name": name, "email": email}
            errors = []
            if not (1 <= len(name) <= 60):
                errors.append("Enter your name (up to 60 characters).")
            if not EMAIL_RE.match(email) or len(email) > 120:
                errors.append("Enter a valid email address.")
            if not errors:
                try:
                    db.execute("UPDATE users SET name = ?, email = ? WHERE id = ?", (name, email, uid))
                    db.commit()
                except sqlite3.IntegrityError:
                    errors.append("Another account already uses this email.")
                else:
                    flash("Profile updated.", "success")
                    return redirect(url_for("profile"))
            for e in errors:
                flash(e, "danger")
        elif action == "password":
            current = request.form.get("current_password", "")
            new = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            errors = []
            if not check_password_hash(g.user["password_hash"], current):
                errors.append("Your current password is not correct.")
            errors += password_errors(new)
            if new != confirm:
                errors.append("The new passwords do not match.")
            if not errors:
                db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                           (generate_password_hash(new), uid))
                db.commit()
                flash("Password changed.", "success")
                return redirect(url_for("profile"))
            for e in errors:
                flash(e, "danger")
        else:
            abort(400, "Unknown form action.")
    counts = task_counts(uid)
    stats = {
        "subjects": db.execute("SELECT COUNT(*) FROM subjects WHERE user_id = ?", (uid,)).fetchone()[0],
        "tasks": counts["total"], "done": counts["done"],
        "study_secs": study_seconds(uid),
        "member_since": g.user["created_at"][:10],
    }
    return render_template("profile.html", form=form, stats=stats)


# --------------------------------------------------------------------------
# Progress tracking and reports
# --------------------------------------------------------------------------
RANGES = {"7": 7, "30": 30, "90": 90, "all": None}


def plan_vs_actual(uid, range_key):
    """Compare scheduled study time with what was really tracked.

    For every (day, subject) the planned time is the sum of its schedule blocks and the
    actual time is the tracked sessions. The part of the plan that was kept is
    min(planned, actual), so studying more than planned never hides a missed day.
    Blocks that have not ended yet today are not counted.
    """
    db = get_db()
    now = datetime.now()
    t = today()
    days = RANGES[range_key]
    since_iso = (t - timedelta(days=days - 1)).isoformat() if days else "0000-01-01"

    planned, n_blocks = {}, 0
    for b in db.execute(
        """SELECT study_date, start_time, end_time, subject_id FROM schedules
           WHERE user_id = ? AND study_date >= ? AND study_date <= ?""",
        (uid, since_iso, t.isoformat()),
    ):
        if b["study_date"] == t.isoformat() and b["end_time"] > now.strftime("%H:%M"):
            continue
        key = (b["study_date"], b["subject_id"])
        planned[key] = planned.get(key, 0) + (hm_to_min(b["end_time"]) - hm_to_min(b["start_time"])) * 60
        n_blocks += 1
    actual = {
        (r["session_date"], r["subject_id"]): r["secs"]
        for r in db.execute(
            """SELECT session_date, subject_id, SUM(duration_sec) AS secs FROM sessions
               WHERE user_id = ? AND end_time IS NOT NULL AND session_date >= ?
               GROUP BY session_date, subject_id""",
            (uid, since_iso))
    }

    subs = {}
    for r in db.execute("SELECT id, name, color FROM subjects WHERE user_id = ?", (uid,)):
        subs[r["id"]] = {"name": r["name"], "color": r["color"], "planned": 0, "actual": 0, "kept": 0}
    kept_days = 0
    for (d, sid), p in planned.items():
        a = actual.get((d, sid), 0)
        subs[sid]["planned"] += p
        subs[sid]["kept"] += min(p, a)
        if a >= 0.8 * p:
            kept_days += 1
    for (d, sid), a in actual.items():
        subs[sid]["actual"] += a
    rows = []
    for v in subs.values():
        if v["planned"] or v["actual"]:
            v["adherence"] = round(100 * v["kept"] / v["planned"]) if v["planned"] else None
            rows.append(v)
    rows.sort(key=lambda v: (-v["planned"], v["name"].lower()))

    planned_total = sum(planned.values())
    kept_total = sum(v["kept"] for v in subs.values())
    actual_total = sum(actual.values())

    series_days = min(days or 14, 14)
    start = t - timedelta(days=series_days - 1)
    series = []
    for k in range(series_days):
        d = (start + timedelta(days=k))
        iso = d.isoformat()
        series.append({
            "date": d,
            "planned": sum(v for (dd, _), v in planned.items() if dd == iso),
            "actual": sum(v for (dd, _), v in actual.items() if dd == iso),
        })
    peak = max((max(x["planned"], x["actual"]) for x in series), default=0)
    for x in series:
        x["planned_pct"] = round(100 * x["planned"] / peak) if peak else 0
        x["actual_pct"] = round(100 * x["actual"] / peak) if peak else 0

    return {
        "has_plan": planned_total > 0,
        "blocks": n_blocks, "planned_total": planned_total, "actual_total": actual_total,
        "adherence": round(100 * kept_total / planned_total) if planned_total else None,
        "unplanned": max(0, actual_total - kept_total),
        "kept_days": kept_days, "plan_days": len(planned),
        "subjects": rows, "series": series,
    }


def weekly_series(uid, weeks=8):
    """Study seconds per 7-day block for the last `weeks` weeks (oldest first)."""
    start = today() - timedelta(days=7 * weeks - 1)
    rows = get_db().execute(
        """SELECT session_date, SUM(duration_sec) AS secs FROM sessions
           WHERE user_id = ? AND end_time IS NOT NULL AND session_date >= ?
           GROUP BY session_date""",
        (uid, start.isoformat()),
    ).fetchall()
    by_day = {r["session_date"]: r["secs"] for r in rows}
    out = []
    for w in range(weeks):
        first = start + timedelta(days=7 * w)
        last = first + timedelta(days=6)
        secs = sum(by_day.get((first + timedelta(days=i)).isoformat(), 0) for i in range(7))
        out.append({"label": f"{first:%d %b} – {last:%d %b}", "short": f"{first:%d %b}", "secs": secs})
    return out


def report_data(uid, range_key):
    db = get_db()
    days = RANGES[range_key]
    since = today() - timedelta(days=days - 1) if days else None
    since_iso = since.isoformat() if since else "0000-01-01"

    sess = db.execute(
        """SELECT COUNT(*) AS n, COALESCE(SUM(duration_sec), 0) AS secs,
                  COUNT(DISTINCT session_date) AS active_days
           FROM sessions WHERE user_id = ? AND end_time IS NOT NULL AND session_date >= ?""",
        (uid, since_iso),
    ).fetchone()
    done_in_range = db.execute(
        "SELECT COUNT(*) FROM tasks WHERE user_id = ? AND status = 'done' AND completed_at >= ?",
        (uid, since_iso),
    ).fetchone()[0]
    on_time = db.execute(
        """SELECT COUNT(*) AS done, COALESCE(SUM(completed_at <= due_date), 0) AS ok
           FROM tasks WHERE user_id = ? AND status = 'done'""",
        (uid,),
    ).fetchone()
    per_subject = db.execute(
        """SELECT s.id, s.name, s.color,
                  (SELECT COALESCE(SUM(x.duration_sec), 0) FROM sessions x
                    WHERE x.subject_id = s.id AND x.end_time IS NOT NULL AND x.session_date >= ?) AS secs,
                  (SELECT COUNT(*) FROM tasks t WHERE t.subject_id = s.id) AS total,
                  (SELECT COUNT(*) FROM tasks t WHERE t.subject_id = s.id AND t.status = 'done') AS done
           FROM subjects s WHERE s.user_id = ? ORDER BY secs DESC, s.name COLLATE NOCASE""",
        (since_iso, uid),
    ).fetchall()
    total_secs = sess["secs"]
    subjects = []
    for r in per_subject:
        subjects.append({
            **dict(r),
            "share": round(100 * r["secs"] / total_secs) if total_secs else 0,
            "pct": round(100 * r["done"] / r["total"]) if r["total"] else 0,
        })
    counts = task_counts(uid)
    series = daily_series(uid, min(days or 30, 30))
    weekly_rows = weekly_series(uid, 8)
    hours = lambda secs: round(secs / 3600, 2)
    charts = {
        "status": {"labels": ["Completed", "Pending", "Overdue"],
                   "data": [counts["done"], counts["pending"] - counts["overdue"], counts["overdue"]]},
        "subjects": {"labels": [x["name"] for x in subjects if x["secs"]],
                     "data": [hours(x["secs"]) for x in subjects if x["secs"]],
                     "colors": [x["color"] for x in subjects if x["secs"]]},
        "daily": {"labels": [x["date"].strftime("%d %b") for x in series],
                  "data": [hours(x["secs"]) for x in series]},
        "weekly": {"labels": [x["short"] for x in weekly_rows],
                   "data": [hours(x["secs"]) for x in weekly_rows]},
    }
    return {
        "charts": charts,
        "daily7": daily_series(uid, 7),
        "weekly": weekly_rows,
        "sessions": sess["n"],
        "total_secs": total_secs,
        "avg_per_day": total_secs // sess["active_days"] if sess["active_days"] else 0,
        "active_days": sess["active_days"],
        "done_in_range": done_in_range,
        "on_time_pct": round(100 * on_time["ok"] / on_time["done"]) if on_time["done"] else None,
        "counts": counts,
        "completion": round(100 * counts["done"] / counts["total"]) if counts["total"] else 0,
        "subjects": subjects,
        "series": series,
        "plan": plan_vs_actual(uid, range_key),
    }


@app.route("/reports")
@login_required
def reports():
    range_key = request.args.get("range", "7")
    if range_key not in RANGES:
        range_key = "7"
    return render_template("reports.html", range_key=range_key, r=report_data(g.user["id"], range_key))


def csv_safe(value):
    """Stop spreadsheet formula injection when a CSV is opened in Excel."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.route("/reports/export/<kind>.csv")
@login_required
def export_csv(kind):
    uid = g.user["id"]
    db = get_db()
    out = io.StringIO()
    w = csv.writer(out)
    if kind == "sessions":
        w.writerow(["Date", "Subject", "Start (UTC)", "End (UTC)", "Duration (minutes)", "Notes"])
        for r in db.execute(
            """SELECT x.session_date, s.name, x.start_time, x.end_time, x.duration_sec, x.notes
               FROM sessions x JOIN subjects s ON s.id = x.subject_id
               WHERE x.user_id = ? AND x.end_time IS NOT NULL ORDER BY x.start_time""", (uid,)):
            w.writerow([r["session_date"], csv_safe(r["name"]), r["start_time"], r["end_time"],
                        round(r["duration_sec"] / 60, 1), csv_safe(r["notes"])])
    elif kind == "tasks":
        w.writerow(["Title", "Type", "Subject", "Due date", "Priority", "Status", "Completed on"])
        for r in db.execute(
            """SELECT t.title, t.kind, s.name, t.due_date, t.priority, t.status, t.completed_at
               FROM tasks t JOIN subjects s ON s.id = t.subject_id
               WHERE t.user_id = ? ORDER BY t.due_date""", (uid,)):
            w.writerow([csv_safe(r["title"]), r["kind"], csv_safe(r["name"]), r["due_date"], r["priority"],
                        r["status"], r["completed_at"] or ""])
    else:
        abort(404)
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={kind}-{today().isoformat()}.csv"})


# --------------------------------------------------------------------------
# Subject management (teammate module)
# --------------------------------------------------------------------------
def read_subject_form():
    name = request.form.get("name", "").strip()
    color = request.form.get("color", "#6c5ce7")
    errors = []
    if not (1 <= len(name) <= 60):
        errors.append("Subject name is required (up to 60 characters).")
    if not HEX_COLOR.match(color):
        errors.append("Choose a valid colour.")
    return {"name": name, "color": color}, errors


@app.route("/subjects")
@login_required
def subjects():
    rows = get_db().execute(
        """SELECT s.id, s.name, s.color,
                  (SELECT COUNT(*) FROM tasks t WHERE t.subject_id = s.id) AS tasks,
                  (SELECT COALESCE(SUM(x.duration_sec), 0) FROM sessions x
                    WHERE x.subject_id = s.id AND x.end_time IS NOT NULL) AS secs
           FROM subjects s WHERE s.user_id = ? ORDER BY s.name COLLATE NOCASE""",
        (g.user["id"],),
    ).fetchall()
    return render_template("subjects.html", rows=rows)


@app.route("/subjects/new", methods=["GET", "POST"])
@login_required
def subject_new():
    form = {"name": "", "color": "#6c5ce7"}
    if request.method == "POST":
        form, errors = read_subject_form()
        if not errors:
            db = get_db()
            try:
                db.execute("INSERT INTO subjects (user_id, name, color) VALUES (?, ?, ?)",
                           (g.user["id"], form["name"], form["color"]))
                db.commit()
            except sqlite3.IntegrityError:
                errors.append("You already have a subject with that name.")
            else:
                flash("Subject added.", "success")
                return redirect(url_for("subjects"))
        for e in errors:
            flash(e, "danger")
    return render_template("subject_form.html", form=form, editing=False)


@app.route("/subjects/<int:i>/edit", methods=["GET", "POST"])
@login_required
def subject_edit(i):
    row = get_owned("subjects", i)
    form = {"name": row["name"], "color": row["color"]}
    if request.method == "POST":
        form, errors = read_subject_form()
        if not errors:
            db = get_db()
            try:
                db.execute("UPDATE subjects SET name = ?, color = ? WHERE id = ? AND user_id = ?",
                           (form["name"], form["color"], i, g.user["id"]))
                db.commit()
            except sqlite3.IntegrityError:
                errors.append("You already have a subject with that name.")
            else:
                flash("Subject updated.", "success")
                return redirect(url_for("subjects"))
        for e in errors:
            flash(e, "danger")
    return render_template("subject_form.html", form=form, editing=True, subject_id=i)


@app.route("/subjects/<int:i>/delete", methods=["POST"])
@login_required
def subject_delete(i):
    get_owned("subjects", i)
    db = get_db()
    db.execute("DELETE FROM subjects WHERE id = ?", (i,))  # tasks, schedules, sessions cascade
    db.commit()
    flash("Subject and everything linked to it were deleted.", "info")
    return redirect(url_for("subjects"))


# --------------------------------------------------------------------------
# Study schedule management (teammate module)
# --------------------------------------------------------------------------
def read_schedule_form():
    f = request.form
    sid = owned_subject_id(f.get("subject_id"))
    d = parse_date(f.get("study_date"))
    start, end = parse_time(f.get("start_time")), parse_time(f.get("end_time"))
    desc = f.get("description", "").strip()
    errors = []
    if sid is None:
        errors.append("Choose one of your subjects.")
    if d is None:
        errors.append("Enter a valid date.")
    if start is None or end is None:
        errors.append("Enter valid start and end times.")
    elif end <= start:
        errors.append("End time must be after the start time.")
    if len(desc) > 300:
        errors.append("Description can be at most 300 characters.")
    return {"subject_id": sid, "study_date": f.get("study_date", ""), "start_time": start or "",
            "end_time": end or "", "description": desc}, errors


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAX_REPEAT_DAYS = 365
MAX_OCCURRENCES = 200


def read_repeat_form(first):
    """Work out every date of a repeating study session. Returns (dates, errors)."""
    f = request.form
    mode = f.get("repeat", "none")
    if mode not in ("none", "daily", "weekly"):
        return [], ["Choose a valid repeat option."]
    if mode == "none":
        return [first], []
    until = parse_date(f.get("repeat_until"))
    if until is None or until < first:
        return [], ["Choose a 'repeat until' date on or after the first session."]
    if (until - first).days > MAX_REPEAT_DAYS:
        return [], [f"A repeating session can run for at most {MAX_REPEAT_DAYS} days."]
    days = set()
    if mode == "weekly":
        days = {int(v) for v in f.getlist("weekdays") if v.isdigit() and 0 <= int(v) <= 6}
        if not days:  # nothing ticked: repeat on the weekday of the first session
            days = {first.weekday()}
    dates, d = [], first
    while d <= until:
        if mode == "daily" or d.weekday() in days:
            dates.append(d)
        d += timedelta(days=1)
    if len(dates) > MAX_OCCURRENCES:
        return [], [f"That would create {len(dates)} sessions. The limit is {MAX_OCCURRENCES}."]
    return dates, []


@app.route("/schedule")
@login_required
def schedule():
    view = request.args.get("view", "week")
    if view not in ("day", "week", "all"):
        view = "week"
    t = today()
    sql = """SELECT c.*, s.name AS subject, s.color FROM schedules c
             JOIN subjects s ON s.id = c.subject_id WHERE c.user_id = ?"""
    args = [g.user["id"]]
    if view == "day":
        sql += " AND c.study_date = ?"
        args.append(t.isoformat())
    elif view == "week":
        sql += " AND c.study_date BETWEEN ? AND ?"
        args += [t.isoformat(), (t + timedelta(days=6)).isoformat()]
    sql += " ORDER BY c.study_date, c.start_time"
    days = {}
    for r in get_db().execute(sql, args):
        days.setdefault(nice_date(r["study_date"]), []).append(r)
    return render_template("schedule.html", days=days, view=view)


@app.route("/schedule/new", methods=["GET", "POST"])
@login_required
def schedule_new():
    subjects_ = subject_choices()
    if not subjects_:
        flash("Add a subject first, then you can schedule study sessions.", "warning")
        return redirect(url_for("subject_new"))
    form = {"subject_id": None, "study_date": today().isoformat(), "start_time": "16:00",
            "end_time": "17:00", "description": "", "repeat": "none", "repeat_until": "", "weekdays": []}
    if request.method == "POST":
        data, errors = read_schedule_form()
        form = {**data, "subject_id": request.form.get("subject_id", type=int),
                "repeat": request.form.get("repeat", "none"),
                "repeat_until": request.form.get("repeat_until", ""),
                "weekdays": [int(v) for v in request.form.getlist("weekdays") if v.isdigit()]}
        dates = []
        if not errors:
            dates, errors = read_repeat_form(parse_date(data["study_date"]))
        if not errors:
            db = get_db()
            uid = g.user["id"]
            series = None
            if len(dates) > 1:  # one id shared by every session of the repeating series
                series = db.execute("SELECT COALESCE(MAX(series_id), 0) + 1 FROM schedules WHERE user_id = ?",
                                    (uid,)).fetchone()[0]
            db.executemany(
                """INSERT INTO schedules (user_id, subject_id, study_date, start_time, end_time,
                                          description, series_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [(uid, data["subject_id"], d.isoformat(), data["start_time"], data["end_time"],
                  data["description"], series) for d in dates])
            db.commit()
            flash(f"{len(dates)} study sessions scheduled." if len(dates) > 1 else "Study session scheduled.",
                  "success")
            return redirect(url_for("schedule", view="all"))
        for e in errors:
            flash(e, "danger")
    return render_template("schedule_form.html", form=form, subjects=subjects_, editing=False)


@app.route("/schedule/<int:i>/edit", methods=["GET", "POST"])
@login_required
def schedule_edit(i):
    row = get_owned("schedules", i)
    form = dict(row)
    if request.method == "POST":
        data, errors = read_schedule_form()
        form = {**data, "subject_id": request.form.get("subject_id", type=int),
                "series_id": row["series_id"]}
        if not errors:
            db = get_db()
            uid = g.user["id"]
            changed = 1
            # "Apply to this and all following sessions" keeps each session's own date
            # and only changes subject, times and description.
            if request.form.get("scope") == "following" and row["series_id"]:
                cur = db.execute(
                    """UPDATE schedules SET subject_id = ?, start_time = ?, end_time = ?, description = ?
                       WHERE user_id = ? AND series_id = ? AND study_date >= ? AND id <> ?""",
                    (data["subject_id"], data["start_time"], data["end_time"], data["description"],
                     uid, row["series_id"], row["study_date"], i))
                changed += cur.rowcount
            db.execute(
                """UPDATE schedules SET subject_id = ?, study_date = ?, start_time = ?, end_time = ?,
                          description = ? WHERE id = ? AND user_id = ?""",
                (data["subject_id"], data["study_date"], data["start_time"], data["end_time"],
                 data["description"], i, uid))
            db.commit()
            flash(f"{changed} study sessions updated." if changed > 1 else "Study session updated.", "success")
            return redirect(url_for("schedule", view="all"))
        for e in errors:
            flash(e, "danger")
    return render_template("schedule_form.html", form=form, subjects=subject_choices(), editing=True)


@app.route("/schedule/<int:i>/delete", methods=["POST"])
@login_required
def schedule_delete(i):
    row = get_owned("schedules", i)
    db = get_db()
    if request.form.get("scope") == "following" and row["series_id"]:
        cur = db.execute(
            "DELETE FROM schedules WHERE user_id = ? AND series_id = ? AND study_date >= ?",
            (g.user["id"], row["series_id"], row["study_date"]))
        flash(f"{cur.rowcount} repeating sessions deleted.", "info")
    else:
        db.execute("DELETE FROM schedules WHERE id = ?", (i,))
        flash("Study session deleted.", "info")
    db.commit()
    return redirect(url_for("schedule", view="all"))


# --------------------------------------------------------------------------
# Study timer / task tracking (teammate module)
# --------------------------------------------------------------------------
def active_session(uid):
    return get_db().execute(
        """SELECT x.*, s.name AS subject FROM sessions x JOIN subjects s ON s.id = x.subject_id
           WHERE x.user_id = ? AND x.end_time IS NULL""", (uid,)).fetchone()


@app.route("/tracker")
@login_required
def tracker():
    uid = g.user["id"]
    t = today()
    recent = get_db().execute(
        """SELECT x.id, x.session_date, x.duration_sec, x.notes, s.name AS subject, s.color
           FROM sessions x JOIN subjects s ON s.id = x.subject_id
           WHERE x.user_id = ? AND x.end_time IS NOT NULL
           ORDER BY x.start_time DESC LIMIT 10""", (uid,)).fetchall()
    return render_template(
        "tracker.html",
        active=active_session(uid),
        subjects=subject_choices(),
        today_sec=study_seconds(uid, since=t, until=t),
        week_sec=study_seconds(uid, since=t - timedelta(days=6)),
        recent=recent,
    )


@app.route("/tracker/start", methods=["POST"])
@login_required
def tracker_start():
    uid = g.user["id"]
    sid = owned_subject_id(request.form.get("subject_id"))
    if sid is None:
        flash("Choose a subject to study.", "danger")
    elif active_session(uid):
        flash("A session is already running. Stop it first.", "warning")
    else:
        db = get_db()
        db.execute(
            "INSERT INTO sessions (user_id, subject_id, start_time, session_date) VALUES (?, ?, ?, ?)",
            (uid, sid, datetime.now(timezone.utc).isoformat(timespec="seconds"), today().isoformat()))
        db.commit()
        flash("Timer started. Happy studying!", "success")
    return redirect(url_for("tracker"))


@app.route("/tracker/stop", methods=["POST"])
@login_required
def tracker_stop():
    act = active_session(g.user["id"])
    if act is None:
        flash("No session is running.", "warning")
    else:
        now = datetime.now(timezone.utc)
        started = datetime.fromisoformat(act["start_time"])
        secs = max(0, int((now - started).total_seconds()))
        notes = request.form.get("notes", "").strip()[:500]
        db = get_db()
        db.execute("UPDATE sessions SET end_time = ?, duration_sec = ?, notes = ? WHERE id = ?",
                   (now.isoformat(timespec="seconds"), secs, notes or None, act["id"]))
        db.commit()
        flash(f"Session saved: {fmt_hm(secs)} of {act['subject']}.", "success")
    return redirect(url_for("tracker"))


@app.route("/tracker/<int:i>/note", methods=["POST"])
@login_required
def tracker_note(i):
    """Add or edit the "what did I cover?" note of a finished session."""
    row = get_owned("sessions", i)
    if row["end_time"] is None:
        abort(400, "Stop the session before adding a note.")
    notes = request.form.get("notes", "").strip()[:500]
    db = get_db()
    db.execute("UPDATE sessions SET notes = ? WHERE id = ?", (notes or None, i))
    db.commit()
    flash("Session note saved.", "success")
    return redirect(safe_next(request.form.get("next")) or url_for("tracker"))


# --------------------------------------------------------------------------
# Calendar: deadlines, exams, planned sessions and study time in one month view
# --------------------------------------------------------------------------
@app.route("/calendar")
@login_required
def calendar_view():
    uid = g.user["id"]
    db = get_db()
    t = today()
    try:
        first = datetime.strptime(request.args.get("month", ""), "%Y-%m").date()
    except ValueError:
        first = t.replace(day=1)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    start, end = weeks[0][0].isoformat(), weeks[-1][-1].isoformat()

    days = {}

    def day(iso):
        return days.setdefault(iso, {"chips": []})

    for r in db.execute(
        """SELECT t.title, t.due_date, t.kind, t.status, s.color FROM tasks t
           JOIN subjects s ON s.id = t.subject_id
           WHERE t.user_id = ? AND t.due_date BETWEEN ? AND ?
           ORDER BY (t.kind = 'exam') DESC, t.status, t.title""", (uid, start, end)):
        is_exam = r["kind"] == "exam"
        day(r["due_date"])["chips"].append({
            "kind": "exam" if is_exam else "task", "done": r["status"] == "done",
            "text": ("📝 " if is_exam else "") + r["title"], "color": r["color"]})
    for r in db.execute(
        """SELECT c.study_date, c.start_time, s.name, s.color FROM schedules c
           JOIN subjects s ON s.id = c.subject_id
           WHERE c.user_id = ? AND c.study_date BETWEEN ? AND ? ORDER BY c.start_time""", (uid, start, end)):
        day(r["study_date"])["chips"].append(
            {"kind": "plan", "done": False, "text": f"{r['start_time']} {r['name']}", "color": r["color"]})
    for r in db.execute(
        """SELECT session_date, SUM(duration_sec) AS secs FROM sessions
           WHERE user_id = ? AND end_time IS NOT NULL AND session_date BETWEEN ? AND ?
           GROUP BY session_date""", (uid, start, end)):
        day(r["session_date"])["chips"].append(
            {"kind": "study", "done": False, "text": f"⏱ {fmt_hm(r['secs'])}", "color": "#4f46e5"})

    sel = parse_date(request.args.get("day"))
    if sel is None:
        sel = t if (t.year, t.month) == (first.year, first.month) else first
    sel_iso = sel.isoformat()
    detail = {
        "tasks": db.execute(
            """SELECT t.id, t.title, t.kind, t.status, t.priority, s.name AS subject, s.color
               FROM tasks t JOIN subjects s ON s.id = t.subject_id
               WHERE t.user_id = ? AND t.due_date = ? ORDER BY (t.kind = 'exam') DESC, t.title""",
            (uid, sel_iso)).fetchall(),
        "plans": db.execute(
            """SELECT c.id, c.start_time, c.end_time, c.description, c.series_id, s.name AS subject, s.color
               FROM schedules c JOIN subjects s ON s.id = c.subject_id
               WHERE c.user_id = ? AND c.study_date = ? ORDER BY c.start_time""", (uid, sel_iso)).fetchall(),
        "sessions": db.execute(
            """SELECT x.id, x.duration_sec, x.notes, s.name AS subject, s.color
               FROM sessions x JOIN subjects s ON s.id = x.subject_id
               WHERE x.user_id = ? AND x.session_date = ? AND x.end_time IS NOT NULL
               ORDER BY x.start_time""", (uid, sel_iso)).fetchall(),
    }
    return render_template(
        "calendar.html", first=first, weeks=weeks, days=days, sel=sel, detail=detail,
        month_key=first.strftime("%Y-%m"),
        prev_key=(first - timedelta(days=1)).strftime("%Y-%m"),
        next_key=(first + timedelta(days=32)).strftime("%Y-%m"),
        this_key=t.strftime("%Y-%m"),
    )


# --------------------------------------------------------------------------
# Exam countdowns
# --------------------------------------------------------------------------
@app.route("/exams")
@login_required
def exams():
    return render_template("exams.html", rows=exam_rows(g.user["id"]))


# --------------------------------------------------------------------------
# Smart schedule suggestions
# --------------------------------------------------------------------------
PRIORITY_WEIGHT = {"low": 1, "medium": 2, "high": 3}


def read_suggest_params(args):
    start = parse_time(args.get("start")) or "16:00"
    end = parse_time(args.get("end")) or "21:00"
    if end <= start:
        start, end = "16:00", "21:00"
    return {
        "days": clamp_int(args.get("days"), 1, 14, 7),
        "per_day": clamp_int(args.get("per_day"), 1, 6, 2),
        "minutes": clamp_int(args.get("minutes"), 25, 180, 60),
        "start": start, "end": end,
        "focus": owned_subject_id(args.get("focus")),
    }


def subject_weights(uid, focus=None):
    """How much study time each subject should get.

    Every pending deadline adds to its subject's weight: higher priority and a closer
    due date count more, exams count 1.5x, overdue work counts as "due today". Subjects
    that got less than the average study time in the last 7 days get a 25% boost, and a
    subject picked with ?focus= counts double. Every subject keeps a small base weight.
    """
    db = get_db()
    t = today()
    subs = {r["id"]: dict(r) for r in db.execute(
        "SELECT id, name, color FROM subjects WHERE user_id = ?", (uid,))}
    weights = {sid: 0.15 for sid in subs}
    open_tasks = {sid: [] for sid in subs}
    for r in db.execute(
        """SELECT subject_id, title, due_date, priority, kind FROM tasks
           WHERE user_id = ? AND status = 'pending' ORDER BY due_date, id""", (uid,)):
        left = (parse_date(r["due_date"]) - t).days
        urgency = 1.0 if left <= 0 else 1.0 / (1 + left)
        score = PRIORITY_WEIGHT.get(r["priority"], 2) * (0.5 + 4 * urgency)
        if r["kind"] == "exam":
            score *= 1.5
        weights[r["subject_id"]] += score
        open_tasks[r["subject_id"]].append(dict(r))
    studied = {sid: 0 for sid in subs}
    for r in db.execute(
        """SELECT subject_id, SUM(duration_sec) AS secs FROM sessions
           WHERE user_id = ? AND end_time IS NOT NULL AND session_date >= ? GROUP BY subject_id""",
        (uid, (t - timedelta(days=6)).isoformat())):
        studied[r["subject_id"]] = r["secs"]
    avg = sum(studied.values()) / len(studied) if studied else 0
    for sid in weights:
        if studied[sid] < avg:
            weights[sid] *= 1.25
        if focus == sid:
            weights[sid] *= 2
    return subs, weights, open_tasks


def free_slots(uid, p):
    """Free study blocks for the next p['days'] days that do not overlap anything already scheduled."""
    t = today()
    now = datetime.now()
    now_min = now.hour * 60 + now.minute
    taken = {}
    for r in get_db().execute(
        "SELECT study_date, start_time, end_time FROM schedules WHERE user_id = ? AND study_date BETWEEN ? AND ?",
        (uid, t.isoformat(), (t + timedelta(days=p["days"])).isoformat())):
        taken.setdefault(r["study_date"], []).append((hm_to_min(r["start_time"]), hm_to_min(r["end_time"])))
    win_start, win_end = hm_to_min(p["start"]), hm_to_min(p["end"])
    length, gap = p["minutes"], 10
    slots = []
    for k in range(p["days"]):
        d = t + timedelta(days=k)
        busy = taken.get(d.isoformat(), [])
        cur, count = win_start, 0
        while cur + length <= win_end and count < p["per_day"]:
            end = cur + length
            if (d == t and cur < now_min) or any(cur < b and a < end for a, b in busy):
                cur += 15  # slide forward until the slot is free
                continue
            slots.append((d, cur, end))
            count += 1
            cur = end + gap
    return slots


def build_suggestions(uid, p):
    subs, weights, open_tasks = subject_weights(uid, p["focus"])
    if not subs:
        return []
    t = today()
    assigned = {sid: 0 for sid in subs}
    last_on_day = {}
    items = []
    for d, a, b in free_slots(uid, p):
        # Proportional allocation: a subject's score drops as it receives blocks, and the
        # same subject twice in a row on one day is discouraged.
        best, best_score = None, -1.0
        for sid, w in weights.items():
            score = w / (1 + assigned[sid])
            if last_on_day.get(d) == sid:
                score *= 0.8
            if score > best_score:
                best, best_score = sid, score
        assigned[best] += 1
        last_on_day[d] = best
        task = next((x for x in open_tasks[best] if parse_date(x["due_date"]) < t), None) or \
            next((x for x in open_tasks[best] if x["due_date"] >= d.isoformat()), None)
        if task:
            desc = ("Revise for: " if task["kind"] == "exam" else "Work on: ") + task["title"]
        else:
            desc = "Review and practice"
        item = {"sid": best, "name": subs[best]["name"], "color": subs[best]["color"],
                "date": d.isoformat(), "start": min_to_hm(a), "end": min_to_hm(b), "desc": desc[:300]}
        item["json"] = json.dumps({k: item[k] for k in ("sid", "date", "start", "end", "desc")})
        items.append(item)
    return items


@app.route("/schedule/suggest")
@login_required
def schedule_suggest():
    subjects_ = subject_choices()
    if not subjects_:
        flash("Add a subject first, then I can suggest a study plan.", "warning")
        return redirect(url_for("subject_new"))
    p = read_suggest_params(request.args)
    return render_template("schedule_suggest.html", p=p, subjects=subjects_,
                           items=build_suggestions(g.user["id"], p))


@app.route("/schedule/suggest/accept", methods=["POST"])
@login_required
def schedule_suggest_accept():
    uid = g.user["id"]
    db = get_db()
    existing = {}
    for r in db.execute("SELECT study_date, start_time, end_time FROM schedules WHERE user_id = ? AND study_date >= ?",
                        (uid, today().isoformat())):
        existing.setdefault(r["study_date"], []).append((hm_to_min(r["start_time"]), hm_to_min(r["end_time"])))
    added = skipped = 0
    for raw in request.form.getlist("item")[:100]:
        try:
            it = json.loads(raw) if len(raw) <= 600 else None
            sid = owned_subject_id(it["sid"])
            d, start, end = parse_date(it["date"]), parse_time(it["start"]), parse_time(it["end"])
            desc = str(it.get("desc", ""))[:300]
        except (ValueError, KeyError, TypeError, AttributeError):
            skipped += 1
            continue
        if sid is None or d is None or d < today() or not start or not end or end <= start:
            skipped += 1
            continue
        a, b = hm_to_min(start), hm_to_min(end)
        if any(a < y and x < b for x, y in existing.get(d.isoformat(), [])):
            skipped += 1  # something was scheduled there since the preview
            continue
        db.execute(
            """INSERT INTO schedules (user_id, subject_id, study_date, start_time, end_time, description)
               VALUES (?, ?, ?, ?, ?, ?)""", (uid, sid, d.isoformat(), start, end, desc))
        existing.setdefault(d.isoformat(), []).append((a, b))
        added += 1
    db.commit()
    if added:
        flash(f"Added {added} suggested study session{'s' if added != 1 else ''} to your schedule."
              + (f" {skipped} skipped." if skipped else ""), "success")
    else:
        flash("Nothing was added." + (f" {skipped} sessions were skipped." if skipped else ""), "warning")
    return redirect(url_for("schedule", view="week"))


# --------------------------------------------------------------------------
# Settings (daily goal, email digest) and the daily digest e-mail
# --------------------------------------------------------------------------
@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        try:
            goal = int(request.form.get("daily_goal_min", ""))
        except ValueError:
            goal = -1
        if not 0 <= goal <= 1440:
            flash("Daily goal must be between 0 and 1440 minutes (0 turns the goal off).", "danger")
        else:
            db = get_db()
            db.execute("UPDATE users SET daily_goal_min = ?, digest_enabled = ? WHERE id = ?",
                       (goal, 1 if request.form.get("digest_enabled") else 0, g.user["id"]))
            db.commit()
            flash("Settings saved.", "success")
            return redirect(url_for("settings"))
    return render_template("settings.html", smtp_configured=bool(os.environ.get("SMTP_HOST")))


def build_digest(user):
    """Return (subject, plain_text, html) for one user's daily digest."""
    uid, t, db = user["id"], today(), get_db()
    todays = db.execute(
        """SELECT c.start_time, c.end_time, c.description, s.name AS subject FROM schedules c
           JOIN subjects s ON s.id = c.subject_id WHERE c.user_id = ? AND c.study_date = ?
           ORDER BY c.start_time""", (uid, t.isoformat())).fetchall()
    gs = goal_stats(uid, user["daily_goal_min"])
    yesterday = study_seconds(uid, since=t - timedelta(days=1), until=t - timedelta(days=1))

    plan = [f"{r['start_time']}-{r['end_time']}  {r['subject']}" + (f" - {r['description']}" if r["description"] else "")
            for r in todays] or ["Nothing scheduled today."]
    reminders = [f"{r['title']} ({r['subject']}) - {r['label']}" for r in reminder_rows(uid)] or ["No reminders. You are on top of things!"]
    exam_lines = [f"{e['title']} ({e['subject']}) - " + ("today!" if e["days_left"] == 0 else f"{e['days_left']} days to go")
                  for e in exam_rows(uid, limit=3)]
    progress = [f"Yesterday you studied {fmt_hm(yesterday)}.",
                f"Current streak: {gs['streak']} day{'s' if gs['streak'] != 1 else ''} (best: {gs['best']})."]
    if gs["goal_sec"]:
        progress.append(f"Daily goal: {fmt_hm(gs['goal_sec'])}.")
    sections = [("Today's study plan", plan), ("Reminders", reminders)]
    if exam_lines:
        sections.append(("Exam countdown", exam_lines))
    sections.append(("Your progress", progress))

    greeting = f"Good morning, {user['name']}!"
    text = greeting + "\n\n" + "\n\n".join(
        title + "\n" + "\n".join("- " + line for line in lines) for title, lines in sections) + "\n"
    html = f"<p>{escape(greeting)}</p>" + "".join(
        f"<h3 style='margin-bottom:4px'>{escape(title)}</h3><ul>"
        + "".join(f"<li>{escape(line)}</li>" for line in lines) + "</ul>"
        for title, lines in sections)
    return f"Study digest for {t.strftime('%a, %d %b')}", text, str(html)


def send_email(to, subject, text, html):
    """Send through SMTP (configured with SMTP_* environment variables).

    Returns "sent", or "logged" when SMTP_HOST is not set (the mail is only written to the log,
    which is handy while developing).
    """
    host = os.environ.get("SMTP_HOST")
    if not host:
        app.logger.warning("SMTP_HOST is not set. Digest for %s was not sent:\n%s\n%s", to, subject, text)
        return "logged"
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER") or "planner@localhost"
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    port = int(os.environ.get("SMTP_PORT", "587"))
    ctx = ssl.create_default_context()
    smtp = smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) if port == 465 else smtplib.SMTP(host, port, timeout=20)
    with smtp as conn:
        if port != 465 and os.environ.get("SMTP_STARTTLS", "1") != "0":
            conn.starttls(context=ctx)
        if os.environ.get("SMTP_USER"):
            conn.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        conn.send_message(msg)
    return "sent"


def deliver_digest(user):
    subject, text, html = build_digest(user)
    return send_email(user["email"], subject, text, html)


@app.route("/settings/test-digest", methods=["POST"])
@login_required
def settings_test_digest():
    if time.time() - session.get("_digest_test", 0) < 30:
        flash("Please wait a few seconds before sending another test.", "warning")
        return redirect(url_for("settings"))
    session["_digest_test"] = time.time()
    try:
        status = deliver_digest(g.user)
    except (smtplib.SMTPException, OSError) as exc:
        app.logger.error("Digest e-mail failed: %s", exc)
        flash("Could not send the e-mail. Check the SMTP settings in the server log.", "danger")
    else:
        if status == "sent":
            flash(f"Test digest sent to {g.user['email']}.", "success")
        else:
            flash("E-mail is not configured on the server (SMTP_HOST is missing), "
                  "so the digest was written to the server log instead.", "info")
    return redirect(url_for("settings"))


@app.cli.command("send-digests")
def send_digests_command():
    """Send today's digest to every user who turned it on. Run once a day from cron."""
    db = get_db()
    t = today().isoformat()
    users = db.execute(
        "SELECT * FROM users WHERE digest_enabled = 1 AND (digest_last_sent IS NULL OR digest_last_sent <> ?)",
        (t,)).fetchall()
    sent = 0
    for u in users:
        try:
            status = deliver_digest(u)
        except (smtplib.SMTPException, OSError) as exc:
            click.echo(f"Failed for user {u['id']}: {exc}")
            continue
        if status == "sent":
            db.execute("UPDATE users SET digest_last_sent = ? WHERE id = ?", (t, u["id"]))
            db.commit()
            sent += 1
    click.echo(f"Digests sent: {sent} of {len(users)}.")


@app.cli.command("init-db")
def init_db_command():
    """Create the SQLite tables (safe to run again)."""
    init_db()
    click.echo(f"Database ready: {DB_PATH}")


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="That page does not exist."), 404


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, message=getattr(e, "description", "Bad request.")), 400


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
