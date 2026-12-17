"""Create (or upgrade) the SQLite database.

Run:  python database.py

The tables are defined in app.py (SCHEMA). This script just calls the same
initialisation code, so you can set up the database before starting the server.
It is safe to run more than once: existing data is kept.
"""
from app import DB_PATH, init_db

if __name__ == "__main__":
    init_db()
    print(f"Database ready: {DB_PATH}")
