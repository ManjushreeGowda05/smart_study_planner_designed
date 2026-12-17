# Smart Study Planner – Student Study Schedule and Progress Management System

A Flask + SQLite web application that helps students plan study sessions, track tasks and
deadlines, time their study and see their progress in charts.

**Stack:** Python 3.10+, Flask, SQLite, HTML5, CSS3, Bootstrap 5, Chart.js (the last two load from a CDN, so the pages need internet access).

## Run on Windows (PowerShell)

```powershell
# 1. Go to the project folder (the one containing app.py)
cd path\to\Smart_Study_Planner

# 2. Create a virtual environment
python -m venv venv

# 3. Activate it
.\venv\Scripts\Activate.ps1
#    If PowerShell blocks the script, run this once and activate again:
#    Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

# 4. Install the dependencies
pip install -r requirements.txt

# 5. Create the SQLite database (also happens automatically on first run)
python database.py

# 6. Start the app
python app.py
```

Open <http://127.0.0.1:5000>, register an account, then add a subject first (tasks, schedule
and timer all belong to a subject).

To run the automated tests: `python -m unittest discover -s tests -v`

## Folder structure

```
Smart_Study_Planner/
├── app.py              Flask application: routes, validation, business logic
├── database.py         Creates / upgrades the SQLite database
├── requirements.txt
├── README.md
├── DOCUMENTATION.md    Project report (also as Smart_Study_Planner_Documentation.docx)
├── instance/           planner.db and secret.key are created here on first run
├── templates/          Jinja2 pages (base.html + one file per screen)
├── static/style.css    Styles
├── tests/test_app.py   15 automated end-to-end tests
└── docs/diagrams/      Architecture, DFD and ER diagrams (PNG + Graphviz source)
```

## Sidebar and modules

| Sidebar item | Route | What it does |
|---|---|---|
| Dashboard | `/dashboard` | Totals (subjects, tasks, completed, pending, study time, completion %), reminders, upcoming deadlines, today's plan, daily goal and streak |
| My Subjects | `/subjects` | Add, edit, delete subjects with a colour |
| Study Schedule | `/schedule` | Daily/weekly sessions with date, start/end time and description; recurring entries; smart plan suggestions |
| My Tasks | `/tasks` | Tasks and assignments with subject, priority (High/Medium/Low), deadline; mark done, edit, delete; filter pending / overdue / done |
| Deadlines | `/deadlines` | Overdue, due in 7 days and later; alerts for deadlines within 2 days; red badge in the sidebar |
| Study Timer | `/tracker` | Start/stop a session for a subject, daily and weekly study time, notes |
| Progress Reports | `/reports` | Completion %, Chart.js pie charts (task status, subject-wise hours) and bar charts (daily and weekly hours), daily and weekly report tables, planned vs actual, CSV export |
| Calendar, Exams | `/calendar`, `/exams` | Month view; exam countdowns |
| My Profile | `/profile` | Change name and email, change password, account summary |
| Settings | `/settings` | Daily goal, e-mail digest |
| Logout | button in the sidebar | Ends the session |

## How reminders work

Each task has "remind me N days before" (0–30). A pending task becomes a reminder when
`due_date <= today + N days`; overdue tasks always remind. Reminders appear on the dashboard
(with **Done** and **Hide today**) and as a red badge on the Deadlines link.

## Security built in

- Passwords hashed with werkzeug; minimum 8 characters with a letter and a number
- CSRF token required on every POST form
- Every query is scoped to the logged-in user (other users' ids return 404)
- Login throttle: 5 failures per 10 minutes per IP + email
- `?next=` redirects limited to relative paths
- Parameterised SQL everywhere; Jinja auto-escapes output; CSV export guards against formula injection
- `SECRET_KEY` is generated into `instance/secret.key`, or set the `SECRET_KEY` environment variable

## Notes

- The login throttle is in memory, so it resets when the server restarts.
- Timer start/stop times are stored in UTC; session dates use the computer's local date.
- Existing databases are upgraded automatically on start-up (`migrate()` in `app.py`).

## Email digest (optional)

Set these environment variables to e-mail a daily digest (Gmail example, use an app password):

```
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587            # 465 uses SSL; anything else uses STARTTLS
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your-app-password
SMTP_FROM=you@gmail.com  # optional
```

Without `SMTP_HOST` the digest is only written to the server log. Send digests with
`flask --app app send-digests` (for example from Windows Task Scheduler once a day).
Each user gets at most one digest per day.

## How smart schedule suggestions work

1. Every pending deadline adds weight to its subject: higher priority and a closer due date weigh more, exams count 1.5×, overdue work counts as due today.
2. Subjects studied less than average in the last 7 days get a 25% boost. "Focus on" doubles one subject.
3. Free slots (inside your chosen time window, not overlapping existing sessions) are filled in time order, giving each slot to the subject with the best weight ÷ (blocks already given + 1).
