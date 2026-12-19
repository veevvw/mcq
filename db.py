import sqlite3
import json
import os
from datetime import datetime

DB_PATH = os.getenv("DB_PATH", "bot_data.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS subjects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE,
        file_name TEXT,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject_id INTEGER,
        difficulty TEXT,
        question TEXT,
        options TEXT,
        correct_index INTEGER,
        hint TEXT,
        explanation TEXT,
        FOREIGN KEY(subject_id) REFERENCES subjects(id)
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        user_id INTEGER PRIMARY KEY,
        subject_id INTEGER,
        subject_name TEXT,
        difficulty TEXT,
        question_ids TEXT,
        current_idx INTEGER,
        answers TEXT,
        saved_marks TEXT,
        started_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        username TEXT,
        full_name TEXT,
        subject_name TEXT,
        difficulty TEXT,
        score INTEGER,
        total INTEGER,
        details TEXT,
        created_at TEXT
    )
    """)

    defaults = {
        "questions_per_quiz": "10",
        "easy_count": "5",
        "medium_count": "5",
        "hard_count": "5",
    }
    for k, v in defaults.items():
        cur.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
            (k, v)
        )

    conn.commit()
    conn.close()


def get_setting(key, default=None):
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = get_conn()
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value))
    )
    conn.commit()
    conn.close()


def add_subject(name, file_name=""):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO subjects(name, file_name, created_at) VALUES (?, ?, ?)",
        (name, file_name, datetime.utcnow().isoformat())
    )
    conn.commit()
    row = cur.execute("SELECT * FROM subjects WHERE name=?", (name,)).fetchone()
    conn.close()
    return row


def get_subjects():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM subjects ORDER BY id DESC").fetchall()
    conn.close()
    return rows


def delete_subject(subject_id):
    conn = get_conn()
    conn.execute("DELETE FROM questions WHERE subject_id=?", (subject_id,))
    conn.execute("DELETE FROM subjects WHERE id=?", (subject_id,))
    conn.commit()
    conn.close()


def add_question(subject_id, difficulty, q, options, correct_index, hint="", explanation=""):
    conn = get_conn()
    conn.execute(
        """INSERT INTO questions(subject_id, difficulty, question, options,
           correct_index, hint, explanation)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (subject_id, difficulty, q, json.dumps(options, ensure_ascii=False),
         correct_index, hint, explanation)
    )
    conn.commit()
    conn.close()


def count_questions(subject_id, difficulty=None):
    conn = get_conn()
    if difficulty:
        row = conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE subject_id=? AND difficulty=?",
            (subject_id, difficulty)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE subject_id=?",
            (subject_id,)
        ).fetchone()
    conn.close()
    return row["c"]


def get_random_questions(subject_id, difficulty, limit):
    conn = get_conn()
    rows = conn.execute(
        """SELECT * FROM questions
           WHERE subject_id=? AND difficulty=?
           ORDER BY RANDOM() LIMIT ?""",
        (subject_id, difficulty, limit)
    ).fetchall()
    conn.close()
    return rows


def get_questions_by_ids(ids):
    if not ids:
        return []
    conn = get_conn()
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM questions WHERE id IN ({placeholders})", ids
    ).fetchall()
    conn.close()
    mapping = {r["id"]: r for r in rows}
    return [mapping[i] for i in ids if i in mapping]


def save_session(user_id, subject_id, subject_name, difficulty, q_ids,
                 current_idx, answers, saved_marks):
    conn = get_conn()
    conn.execute("""
        INSERT INTO sessions(user_id, subject_id, subject_name, difficulty,
                             question_ids, current_idx, answers, saved_marks, started_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            subject_id=excluded.subject_id,
            subject_name=excluded.subject_name,
            difficulty=excluded.difficulty,
            question_ids=excluded.question_ids,
            current_idx=excluded.current_idx,
            answers=excluded.answers,
            saved_marks=excluded.saved_marks,
            started_at=excluded.started_at
    """, (
        user_id, subject_id, subject_name, difficulty,
        json.dumps(q_ids), current_idx,
        json.dumps(answers), json.dumps(saved_marks),
        datetime.utcnow().isoformat()
    ))
    conn.commit()
    conn.close()


def get_session(user_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM sessions WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return row


def delete_session(user_id):
    conn = get_conn()
    conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()


def save_result(user_id, username, full_name, subject_name, difficulty,
                score, total, details):
    conn = get_conn()
    conn.execute("""
        INSERT INTO results(user_id, username, full_name, subject_name,
                            difficulty, score, total, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        user_id, username, full_name, subject_name, difficulty,
        score, total, json.dumps(details, ensure_ascii=False),
        datetime.utcnow().isoformat()
    ))
    conn.commit()
    conn.close()
