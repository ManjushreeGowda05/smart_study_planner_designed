---
title: "Smart Study Planner"
subtitle: "Student Study Schedule and Progress Management System"
---

# 1. Project Introduction

The Smart Study Planner is a web-based application that helps students organise their studies. A student can register, add the subjects they are studying, plan study sessions on a timetable, record tasks and assignments with deadlines, time their study with a start/stop timer, and see their progress on a dashboard and in charts.

The system is built with Python (Flask) for the server, SQLite for permanent storage, and HTML, CSS, Bootstrap and Chart.js for the user interface. It runs locally on Windows with a single command, `python app.py`.

# 2. Problem Statement

Students handle several subjects, each with classes, assignments, tests and exams. Most of them rely on notebooks, phone reminders or memory. This leads to:

- missed or last-minute submissions because deadlines are scattered across different places;
- uneven study time, with some subjects neglected;
- no record of how many hours were actually studied;
- no simple way to see overall progress.

A single, easy tool is needed that brings schedules, tasks, deadlines, study time and progress together.

# 3. Objectives

1. To let students register securely and keep their own private study data.
2. To manage subjects, study schedules and tasks with full add, view, edit and delete operations.
3. To warn students about approaching and overdue deadlines.
4. To record the actual time spent studying each subject.
5. To show completion percentage, study hours and subject-wise effort through charts and reports.
6. To store all data permanently in a database and run on an ordinary Windows computer.

# 4. Existing System

Students currently use paper diaries, notes on the phone, general calendar apps or spreadsheets.

| Limitation | Effect |
|---|---|
| No link between subjects, tasks and study time | Hard to see where effort goes |
| Reminders are manual | Deadlines are forgotten |
| No automatic progress calculation | Students cannot measure improvement |
| Data is not organised per subject | Time is spent searching for information |
| No reports or charts | No feedback on study habits |

# 5. Proposed System

The proposed system is a Flask web application with a SQLite database. Its main advantages are:

- one place for subjects, schedules, tasks, deadlines and study time;
- automatic reminders and overdue highlighting;
- a timer that records study sessions without manual calculation;
- a dashboard and Chart.js reports (pie and bar charts) that summarise progress;
- password hashing, CSRF protection and per-user data isolation;
- extra features: recurring sessions, daily goal and streak, calendar, exam countdowns, smart schedule suggestions and an optional e-mail digest.

# 6. Hardware and Software Requirements

**Hardware**

| Item | Minimum |
|---|---|
| Processor | Intel Core i3 or equivalent |
| RAM | 4 GB |
| Disk space | 200 MB free |
| Display | 1366 × 768 or higher |

**Software**

| Item | Requirement |
|---|---|
| Operating system | Windows 10 or 11 |
| Language | Python 3.10 or later |
| Framework | Flask 3 |
| Database | SQLite (included with Python) |
| Front end | HTML5, CSS3, Bootstrap 5.3, Chart.js 4 (loaded from a CDN, so internet access is needed for styling and charts) |
| Editor | Visual Studio Code |
| Browser | Chrome, Edge or Firefox |

# 7. System Architecture

The system uses a three-layer architecture. The browser shows pages rendered from Jinja2 templates. Flask routes receive requests, validate input, apply business rules (deadline calculation, reminders, progress calculation) and read or write the SQLite database using parameterised SQL.

![System architecture](docs/diagrams/arch.png)

# 8. Data Flow Diagrams

## 8.1 DFD Level 0 (context diagram)

The whole system is one process. The student gives details and receives pages, alerts and reports.

![DFD Level 0](docs/diagrams/dfd0.png)

## 8.2 DFD Level 1

![DFD Level 1](docs/diagrams/dfd1.png)

| Process | Description |
|---|---|
| 1.0 Authenticate and Profile | Registers users, checks login, edits profile and password (D1) |
| 2.0 Manage Subjects | Adds, edits and deletes subjects (D2) |
| 3.0 Manage Schedule | Stores planned study sessions (D4) |
| 4.0 Manage Tasks and Deadlines | Stores tasks, marks them done, raises deadline alerts (D3) |
| 5.0 Study Timer | Saves start time, end time and duration (D5) |
| 6.0 Dashboard and Reports | Reads D2 to D5 and produces totals, reminders, charts and reports |

# 9. Entity Relationship Diagram

One user owns many subjects, tasks, schedules and sessions. One subject has many tasks, schedules and sessions. Deleting a user or a subject deletes the dependent rows (`ON DELETE CASCADE`).

![ER diagram](docs/diagrams/er.png)

# 10. Database Table Descriptions

Foreign keys are enforced (`PRAGMA foreign_keys = ON`). Column names differ slightly from the original specification (for example `id` instead of `user_id`) but hold the same information.

**users**

| Column | Type | Constraints | Description |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY | User id |
| name | TEXT | NOT NULL | Full name |
| email | TEXT | NOT NULL, UNIQUE | Login e-mail |
| password_hash | TEXT | NOT NULL | Hashed password (never plain text) |
| created_at | TEXT | NOT NULL | Registration time |
| daily_goal_min | INTEGER | NOT NULL, default 120 | Daily study goal in minutes |
| digest_enabled | INTEGER | NOT NULL, default 0 | E-mail digest on/off |
| digest_last_sent | TEXT | | Date of last digest |

**subjects**

| Column | Type | Constraints | Description |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY | Subject id |
| user_id | INTEGER | NOT NULL, FK users(id) | Owner |
| name | TEXT | NOT NULL, UNIQUE per user | Subject name |
| color | TEXT | NOT NULL | Hex colour such as #6c5ce7 |

**tasks**

| Column | Type | Constraints | Description |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY | Task id |
| user_id | INTEGER | NOT NULL, FK users(id) | Owner |
| subject_id | INTEGER | NOT NULL, FK subjects(id) | Related subject |
| title | TEXT | NOT NULL | Task title |
| description | TEXT | | Details |
| due_date | TEXT | NOT NULL | Deadline (YYYY-MM-DD) |
| priority | TEXT | NOT NULL | low, medium or high |
| status | TEXT | NOT NULL | pending or done |
| remind_days | INTEGER | NOT NULL | Days before the deadline to remind |
| snoozed_on | TEXT | | Date the reminder was hidden |
| completed_at | TEXT | | Date completed |
| kind | TEXT | NOT NULL | task or exam |

**schedules**

| Column | Type | Constraints | Description |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY | Schedule id |
| user_id | INTEGER | NOT NULL, FK users(id) | Owner |
| subject_id | INTEGER | NOT NULL, FK subjects(id) | Subject to study |
| study_date | TEXT | NOT NULL | Date |
| start_time | TEXT | NOT NULL | Start (HH:MM) |
| end_time | TEXT | NOT NULL | End (HH:MM), after the start |
| description | TEXT | | What to study |
| series_id | INTEGER | | Groups recurring sessions |

**sessions** (study timer)

| Column | Type | Constraints | Description |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY | Session id |
| user_id | INTEGER | NOT NULL, FK users(id) | Owner |
| subject_id | INTEGER | NOT NULL, FK subjects(id) | Subject studied |
| start_time | TEXT | NOT NULL | Start (UTC) |
| end_time | TEXT | | Stop time; empty while running |
| session_date | TEXT | NOT NULL | Local date of the session |
| duration_sec | INTEGER | NOT NULL | Time studied in seconds |
| notes | TEXT | | Optional note |

# 11. Module Descriptions

1. **User Registration and Login.** Registration with name, e-mail and password (8+ characters with a letter and number), hashed storage, login, logout, session management and a login throttle. Each user sees only their own data.
2. **Dashboard.** Total subjects, total tasks, completed, pending, upcoming deadlines, total study time, overall completion percentage, reminders, today's plan, daily goal with streak and exam countdowns.
3. **Subject Management.** Add, view, edit and delete subjects; each has a colour used throughout the app.
4. **Study Schedule.** Daily and weekly sessions with subject, date, start and end time and description, shown as an organised list; edit and delete; recurring sessions; smart suggestions.
5. **Task Management.** Tasks with subject, priority (High, Medium, Low) and deadline; mark as completed; edit and delete; filters for pending, completed and overdue.
6. **Deadline and Reminder Management.** The Deadlines page groups work into overdue, due within 7 days and later, with alert banners for items due within two days. Reminders also appear on the dashboard and as a badge on the sidebar.
7. **Study Time Tracker.** Choose a subject, start and stop the timer; duration is calculated and saved; daily and weekly totals are shown.
8. **Progress Tracking and Reports.** Completion percentage, completed and pending statistics, daily and weekly reports, subject-wise hours, Chart.js pie charts (task status, subject-wise hours) and bar charts (daily and weekly hours), planned-versus-actual comparison and CSV export.
9. **My Profile and Settings.** Update name and e-mail, change password, set the daily goal and e-mail digest.

# 12. Screenshots and Output Explanation

Take each screenshot after registering and adding sample data (two or three subjects, some tasks, one study session). Paste it under the matching heading.

| Screen | URL | What the output shows |
|---|---|---|
| Registration and Login | /register, /login | Forms with validation messages for weak passwords, wrong passwords and duplicate e-mails |
| Dashboard | /dashboard | Summary cards, reminders with Done and Hide-today buttons, today's plan, goal progress and streak |
| My Subjects | /subjects | Colour-coded subject list with edit and delete |
| Study Schedule | /schedule | Timetable of planned sessions grouped by day |
| My Tasks | /tasks | Task table with priority badges, due labels and status filters |
| Deadlines | /deadlines | Overdue, this-week and later groups with alert banners |
| Study Timer | /tracker | Running timer, today and last-7-day totals, recent sessions |
| Progress Reports | /reports | Pie and bar charts, daily and weekly tables, subject-wise breakdown |
| My Profile | /profile | Account details, password change, account summary |

# 13. Testing and Results

Fifteen automated end-to-end tests (`python -m unittest discover -s tests -v`) run against a temporary database. Result: **15 run, 15 passed, 0 failed.**

| No. | Test case | Expected result | Result |
|---|---|---|---|
| 1 | Register, log out, log in | Welcome message, dashboard shown after login | Pass |
| 2 | Inspect stored password | Plain password is not stored (hash only) | Pass |
| 3 | Short password; duplicate e-mail | Error messages shown, no account created | Pass |
| 4 | POST without CSRF token | Rejected with HTTP 400 | Pass |
| 5 | Subject add, duplicate name, edit, delete | Saved once, renamed, removed | Pass |
| 6 | Add tasks (overdue, soon, later); view Deadlines | Correct groups and alerts shown | Pass |
| 7 | Mark a task done from Deadlines | Leaves Deadlines, appears under Done | Pass |
| 8 | Task with empty title, bad priority, bad date | Validation errors shown | Pass |
| 9 | Schedule with end before start | Error; valid session is saved and listed | Pass |
| 10 | Start and stop timer; open all report ranges | Session saved; all four ranges load; charts present | Pass |
| 11 | Dashboard totals and all pages | Totals shown; every page returns HTTP 200 | Pass |
| 12 | Sidebar order | Matches the specified order | Pass |
| 13 | Edit profile; e-mail already used | Updated; duplicate e-mail rejected | Pass |
| 14 | Change password (wrong current, then correct) | Wrong rejected; new password works at login | Pass |
| 15 | Second user opens first user's data | No data shown; edit and delete return 404 | Pass |

The tests do not open a real browser, so charts, layout and the live timer display were not checked visually. Check these manually when taking the screenshots.

# 14. Conclusion

The Smart Study Planner brings subjects, schedules, tasks, deadlines, study time and progress into one application. It validates input, protects accounts and data, stores everything in SQLite and runs locally on Windows. It reduces missed deadlines and gives students measurable feedback on their study habits.

# 15. Future Enhancements

- Mobile application or installable web app (PWA) with push notifications.
- Sharing study plans with classmates or teachers.
- Importing the college timetable from a file.
- Exporting reports as PDF.
- Moving from SQLite to MySQL or PostgreSQL for many users.
- Dark theme and more languages.
- Study-pattern analysis to recommend the best time of day for each subject.
