"""End-to-end tests. Run from the project folder with:  python -m unittest discover -s tests -v

Each test class uses a throw-away database, so your real data is never touched.
"""
import os
import re
import sys
import tempfile
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as planner  # noqa: E402


def token(client, path):
    html = client.get(path).get_data(as_text=True)
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return m.group(1) if m else ""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        planner.DB_PATH = os.path.join(self.tmp.name, "test.db")
        planner.init_db()
        planner.app.config["TESTING"] = True
        self.c = planner.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, path, data=None, form_page=None, client=None, follow=True):
        client = client or self.c
        data = dict(data or {})
        data["csrf_token"] = token(client, form_page or path)
        return client.post(path, data=data, follow_redirects=follow)

    def register(self, email="a@example.com", name="Asha", client=None):
        return self.post("/register", {"name": name, "email": email, "password": "Passw0rd1",
                                       "confirm": "Passw0rd1"}, client=client)

    def add_subject(self, name="Maths", client=None):
        self.post("/subjects/new", {"name": name, "color": "#4f46e5"}, client=client)
        row = planner.sqlite3.connect(planner.DB_PATH).execute(
            "SELECT id FROM subjects WHERE name = ?", (name,)).fetchone()
        return row[0]


class AuthTests(Base):
    def test_register_login_logout(self):
        r = self.register()
        self.assertIn("Welcome", r.get_data(as_text=True))
        self.post("/logout", form_page="/dashboard")
        self.assertEqual(self.c.get("/dashboard").status_code, 302)
        r = self.post("/login", {"email": "a@example.com", "password": "Passw0rd1"})
        self.assertIn("Hello, Asha", r.get_data(as_text=True))

    def test_password_is_hashed(self):
        self.register()
        stored = planner.sqlite3.connect(planner.DB_PATH).execute("SELECT password_hash FROM users").fetchone()[0]
        self.assertNotIn("Passw0rd1", stored)

    def test_weak_password_and_duplicate_email_rejected(self):
        r = self.post("/register", {"name": "X", "email": "x@example.com", "password": "short", "confirm": "short"})
        self.assertIn("at least 8 characters", r.get_data(as_text=True))
        self.register()
        self.post("/logout", form_page="/dashboard")
        r = self.register()
        self.assertIn("already exists", r.get_data(as_text=True))

    def test_post_without_csrf_is_rejected(self):
        self.assertEqual(self.c.post("/login", data={"email": "a", "password": "b"}).status_code, 400)


class FeatureTests(Base):
    def setUp(self):
        super().setUp()
        self.register()
        self.sid = self.add_subject()

    def test_subject_crud_and_duplicate(self):
        r = self.post("/subjects/new", {"name": "Maths", "color": "#4f46e5"})
        self.assertNotIn("Traceback", r.get_data(as_text=True))
        self.assertEqual(planner.sqlite3.connect(planner.DB_PATH).execute(
            "SELECT COUNT(*) FROM subjects").fetchone()[0], 1)
        self.post(f"/subjects/{self.sid}/edit", {"name": "Physics", "color": "#ef4444"})
        self.assertIn("Physics", self.c.get("/subjects").get_data(as_text=True))
        self.post(f"/subjects/{self.sid}/delete", form_page="/subjects")
        self.assertNotIn("Physics", self.c.get("/subjects").get_data(as_text=True))

    def test_task_lifecycle_and_deadlines_page(self):
        today = date.today()
        for title, delta in (("Old essay", -2), ("Lab report", 1), ("Project", 20)):
            self.post("/tasks/new", {"title": title, "subject_id": self.sid, "priority": "high",
                                     "due_date": (today + timedelta(days=delta)).isoformat(),
                                     "remind_days": 2, "kind": "task", "description": ""})
        html = self.c.get("/deadlines").get_data(as_text=True)
        for text in ("Old essay", "Lab report", "Project", "overdue", "coming up within 2 days"):
            self.assertIn(text, html)
        tid = planner.sqlite3.connect(planner.DB_PATH).execute(
            "SELECT id FROM tasks WHERE title = 'Lab report'").fetchone()[0]
        self.post(f"/tasks/{tid}/toggle", {"next": "/deadlines"}, form_page="/deadlines")
        self.assertNotIn("Lab report", self.c.get("/deadlines").get_data(as_text=True))
        self.assertIn("Lab report", self.c.get("/tasks?status=done").get_data(as_text=True))

    def test_invalid_task_rejected(self):
        r = self.post("/tasks/new", {"title": "", "subject_id": self.sid, "priority": "urgent",
                                     "due_date": "not-a-date", "remind_days": 1, "kind": "task"})
        html = r.get_data(as_text=True)
        self.assertIn("Title is required", html)
        self.assertIn("valid due date", html)

    def test_schedule_validation_and_create(self):
        d = date.today().isoformat()
        r = self.post("/schedule/new", {"subject_id": self.sid, "study_date": d, "start_time": "10:00",
                                        "end_time": "09:00", "description": "", "repeat": "none"})
        self.assertIn("End time must be after", r.get_data(as_text=True))
        self.post("/schedule/new", {"subject_id": self.sid, "study_date": d, "start_time": "09:00",
                                    "end_time": "10:00", "description": "Revise", "repeat": "none"})
        self.assertIn("Revise", self.c.get("/schedule").get_data(as_text=True))

    def test_timer_and_reports_with_charts(self):
        self.post("/tracker/start", {"subject_id": self.sid}, form_page="/tracker")
        self.post("/tracker/stop", {"notes": "chapter 1"}, form_page="/tracker")
        con = planner.sqlite3.connect(planner.DB_PATH)
        con.execute("INSERT INTO sessions (user_id, subject_id, start_time, end_time, session_date, duration_sec)"
                    " VALUES (1, ?, '2026-01-01T10:00:00', '2026-01-01T11:00:00', ?, 3600)",
                    (self.sid, date.today().isoformat()))
        con.commit(); con.close()
        for rng in ("7", "30", "90", "all"):
            r = self.c.get(f"/reports?range={rng}")
            self.assertEqual(r.status_code, 200)
        html = self.c.get("/reports").get_data(as_text=True)
        for text in ("chart.umd.min.js", "dailyChart", "subjectChart", "weeklyChart", "statusChart",
                     "Daily report", "Weekly report"):
            self.assertIn(text, html)

    def test_dashboard_totals_and_all_pages(self):
        html = self.c.get("/dashboard").get_data(as_text=True)
        for text in ("total tasks", "total study time", "overall completion"):
            self.assertIn(text, html)
        for path in ("/subjects", "/schedule", "/tasks", "/deadlines", "/tracker", "/reports",
                     "/calendar", "/exams", "/profile", "/settings"):
            self.assertEqual(self.c.get(path).status_code, 200, path)

    def test_sidebar_order(self):
        html = self.c.get("/dashboard").get_data(as_text=True)
        names = ["Dashboard", "My Subjects", "Study Schedule", "My Tasks", "Deadlines",
                 "Study Timer", "Progress Reports", "My Profile"]
        pos = [html.index(n) for n in names]
        self.assertEqual(pos, sorted(pos))


class ProfileTests(Base):
    def setUp(self):
        super().setUp()
        self.register()

    def test_update_details(self):
        self.post("/profile", {"action": "info", "name": "Asha K", "email": "new@example.com"})
        self.assertIn("Asha K", self.c.get("/profile").get_data(as_text=True))

    def test_email_taken_by_other_user(self):
        other = planner.app.test_client()
        self.register("b@example.com", "Bala", client=other)
        r = self.post("/profile", {"action": "info", "name": "Asha", "email": "b@example.com"})
        self.assertIn("already uses this email", r.get_data(as_text=True))

    def test_change_password(self):
        r = self.post("/profile", {"action": "password", "current_password": "wrong",
                                   "new_password": "NewPass123", "confirm_password": "NewPass123"})
        self.assertIn("current password is not correct", r.get_data(as_text=True))
        r = self.post("/profile", {"action": "password", "current_password": "Passw0rd1",
                                   "new_password": "NewPass123", "confirm_password": "NewPass123"})
        self.assertIn("Password changed", r.get_data(as_text=True))
        self.post("/logout", form_page="/dashboard")
        r = self.post("/login", {"email": "a@example.com", "password": "NewPass123"})
        self.assertIn("Hello, Asha", r.get_data(as_text=True))


class IsolationTests(Base):
    def test_users_cannot_see_or_change_each_others_data(self):
        self.register("a@example.com", "Asha")
        sid = self.add_subject("Secret subject")
        self.post("/tasks/new", {"title": "Private task", "subject_id": sid, "priority": "low",
                                 "due_date": date.today().isoformat(), "remind_days": 1, "kind": "task"})
        other = planner.app.test_client()
        self.register("b@example.com", "Bala", client=other)
        for path in ("/subjects", "/tasks", "/deadlines", "/dashboard", "/reports"):
            self.assertNotIn("Secret subject", other.get(path).get_data(as_text=True), path)
            self.assertNotIn("Private task", other.get(path).get_data(as_text=True), path)
        self.assertEqual(other.get(f"/subjects/{sid}/edit").status_code, 404)
        self.assertEqual(other.get("/tasks/1/edit").status_code, 404)
        r = self.post("/tasks/1/delete", client=other, form_page="/tasks", follow=False)
        self.assertEqual(r.status_code, 404)
        r = self.post("/tracker/start", {"subject_id": sid}, client=other, form_page="/tracker")
        self.assertIn("Choose a subject", r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
