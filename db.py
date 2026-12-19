import sqlite3
import json
import os
from datetime import datetime, timedelta

DB_PATH = os.getenv("DB_PATH", "bot_data.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")

    cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        full_name TEXT,
        username TEXT,
        free_points REAL DEFAULT 25.0,
        gift_points REAL DEFAULT 0.0,
        paid_points REAL DEFAULT 0.0,
        last_reset_date TEXT,
        notifications INTEGER DEFAULT 1,
        language TEXT DEFAULT 'ar',
        quiz_mode TEXT DEFAULT '0',
        referred_by INTEGER DEFAULT 0,
        referral_count INTEGER DEFAULT 0,
        channel_bonus_claimed INTEGER DEFAULT 0,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS subjects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE,
        file_name TEXT,
        owner_id INTEGER DEFAULT 0,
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
        explanation TEXT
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
    CREATE TABLE IF NOT EXISTS saved_quizzes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        title TEXT,
        subject_name TEXT,
        difficulty TEXT,
        question_ids TEXT,
        answers TEXT,
        current_idx INTEGER,
        created_at TEXT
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

    cur.execute("""
    CREATE TABLE IF NOT EXISTS gift_codes (
        code TEXT PRIMARY KEY,
        points REAL,
        max_uses INTEGER DEFAULT 1,
        uses INTEGER DEFAULT 0,
        expires_at TEXT,
        active INTEGER DEFAULT 1,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS gift_redemptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        code TEXT,
        redeemed_at TEXT
    )
    """)

    defaults = {
        "questions_per_quiz": "10",
        "point_cost_per_question": "1.0",
        "daily_free_points": "25.0",
        "channel_url": "https://t.me/telegram",
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))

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


def _damascus_now():
    return datetime.utcnow() + timedelta(hours=3)


def _reset_cycle_key():
    now = _damascus_now()
    if now.hour < 20:
        cycle_day = (now - timedelta(days=1)).date()
    else:
        cycle_day = now.date()
    return str(cycle_day)


def _norm_lang(v):
    if v in ("ar", "en"):
        return v
    if v and "English" in v:
        return "en"
    return "ar"


def _norm_mode(v):
    if v in ("0", "1", "2"):
        return v
    old = ["الاختبار العادي فوراً", "اختيار الصعوبة أولاً", "اختيار عدد الأسئلة أولاً"]
    if v in old:
        return str(old.index(v))
    return "0"


def get_or_create_user(user_id, full_name="", username=""):
    conn = get_conn()
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        conn.execute("""
            INSERT INTO users(user_id, full_name, username, free_points,
                              last_reset_date, language, quiz_mode, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id, full_name, username,
            float(get_setting("daily_free_points", "25.0")),
            _reset_cycle_key(), "ar", "0",
            datetime.utcnow().isoformat()
        ))
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    else:
        lang = _norm_lang(row["language"])
        mode = _norm_mode(row["quiz_mode"])
        if lang != row["language"] or mode != row["quiz_mode"]:
            conn.execute("UPDATE users SET language=?, quiz_mode=? WHERE user_id=?",
                         (lang, mode, user_id))
            conn.commit()
        conn.execute(
            "UPDATE users SET full_name=?, username=? WHERE user_id=?",
            (full_name or row["full_name"], username or row["username"], user_id)
        )
        conn.commit()
        cycle = _reset_cycle_key()
        if row["last_reset_date"] != cycle:
            free = float(get_setting("daily_free_points", "25.0"))
            conn.execute("UPDATE users SET free_points=?, last_reset_date=? WHERE user_id=?",
                         (free, cycle, user_id))
            conn.commit()
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()

    conn.close()
    return row


def get_total_points(user_id):
    user = get_or_create_user(user_id)
    return float(user["free_points"]) + float(user["gift_points"]) + float(user["paid_points"])


def consume_points(user_id, amount: float) -> bool:
    user = get_or_create_user(user_id)
    free = float(user["free_points"])
    gift = float(user["gift_points"])
    paid = float(user["paid_points"])
    if free + gift + paid + 1e-9 < amount:
        return False
    remaining = amount
    take = min(free, remaining); free -= take; remaining -= take
    if remaining > 0:
        take = min(gift, remaining); gift -= take; remaining -= take
    if remaining > 0:
        take = min(paid, remaining); paid -= take; remaining -= take
    conn = get_conn()
    conn.execute("UPDATE users SET free_points=?, gift_points=?, paid_points=? WHERE user_id=?",
                 (free, gift, paid, user_id))
    conn.commit()
    conn.close()
    return True


def add_points(user_id, amount: float, bucket="gift"):
    get_or_create_user(user_id)
    conn = get_conn()
    if bucket == "free":
        conn.execute("UPDATE users SET free_points = free_points + ? WHERE user_id=?", (amount, user_id))
    elif bucket == "paid":
        conn.execute("UPDATE users SET paid_points = paid_points + ? WHERE user_id=?", (amount, user_id))
    else:
        conn.execute("UPDATE users SET gift_points = gift_points + ? WHERE user_id=?", (amount, user_id))
    conn.commit()
    conn.close()


def toggle_notifications(user_id) -> int:
    user = get_or_create_user(user_id)
    new_val = 0 if user["notifications"] else 1
    conn = get_conn()
    conn.execute("UPDATE users SET notifications=? WHERE user_id=?", (new_val, user_id))
    conn.commit()
    conn.close()
    return new_val


def toggle_language(user_id) -> str:
    user = get_or_create_user(user_id)
    cur = _norm_lang(user["language"])
    new_lang = "en" if cur == "ar" else "ar"
    conn = get_conn()
    conn.execute("UPDATE users SET language=? WHERE user_id=?", (new_lang, user_id))
    conn.commit()
    conn.close()
    return new_lang


def toggle_quiz_mode(user_id) -> str:
    user = get_or_create_user(user_id)
    cur = int(_norm_mode(user["quiz_mode"]))
    new_mode = str((cur + 1) % 3)
    conn = get_conn()
    conn.execute("UPDATE users SET quiz_mode=? WHERE user_id=?", (new_mode, user_id))
    conn.commit()
    conn.close()
    return new_mode


def register_referral(new_user_id, inviter_id):
    conn = get_conn()
    conn.execute("UPDATE users SET referred_by=? WHERE user_id=? AND referred_by=0",
                 (inviter_id, new_user_id))
    conn.execute("UPDATE users SET referral_count = referral_count + 1 WHERE user_id=?",
                 (inviter_id,))
    conn.commit()
    conn.close()
    add_points(inviter_id, 25.0, bucket="gift")
    add_points(new_user_id, 25.0, bucket="gift")


def get_all_user_ids():
    conn = get_conn()
    rows = conn.execute("SELECT user_id FROM users").fetchall()
    conn.close()
    return [r["user_id"] for r in rows]


def reset_all_users_daily():
    conn = get_conn()
    free = float(get_setting("daily_free_points", "25.0"))
    cycle = _reset_cycle_key()
    rows = conn.execute("SELECT user_id, notifications FROM users").fetchall()
    conn.execute("UPDATE users SET free_points=?, last_reset_date=?", (free, cycle))
    conn.commit()
    conn.close()
    return [r["user_id"] for r in rows if r["notifications"]]


def get_stats():
    conn = get_conn()
    c = conn.cursor()
    stats = {
        "users": c.execute("SELECT COUNT(*) c FROM users").fetchone()["c"],
        "subjects": c.execute("SELECT COUNT(*) c FROM subjects").fetchone()["c"],
        "questions": c.execute("SELECT COUNT(*) c FROM questions").fetchone()["c"],
        "results": c.execute("SELECT COUNT(*) c FROM results").fetchone()["c"],
        "saved": c.execute("SELECT COUNT(*) c FROM saved_quizzes").fetchone()["c"],
    }
    conn.close()
    return stats


def add_subject(name, file_name="", owner_id=0):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO subjects(name, file_name, owner_id, created_at) VALUES (?, ?, ?, ?)",
        (name, file_name, owner_id, datetime.utcnow().isoformat())
    )
    conn.commit()
    row = cur.execute("SELECT * FROM subjects WHERE name=?", (name,)).fetchone()
    conn.close()
    return row


def get_subjects(public_only=False):
    conn = get_conn()
    if public_only:
        rows = conn.execute("SELECT * FROM subjects WHERE owner_id=0 ORDER BY id DESC").fetchall()
    else:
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
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO questions(subject_id, difficulty, question, options,
           correct_index, hint, explanation)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (subject_id, difficulty, q, json.dumps(options, ensure_ascii=False),
         correct_index, hint, explanation)
    )
    conn.commit()
    qid = cur.lastrowid
    conn.close()
    return qid


def count_questions(subject_id, difficulty=None):
    conn = get_conn()
    if difficulty:
        row = conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE subject_id=? AND difficulty=?",
            (subject_id, difficulty)
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) c FROM questions WHERE subject_id=?",
                           (subject_id,)).fetchone()
    conn.close()
    return row["c"]


def get_random_questions(subject_id, difficulty, limit):
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM questions WHERE subject_id=? AND difficulty=? ORDER BY RANDOM() LIMIT ?",
        (subject_id, difficulty, limit)
    ).fetchall()
    conn.close()
    return rows


def get_questions_by_ids(ids):
    if not ids:
        return []
    conn = get_conn()
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(f"SELECT * FROM questions WHERE id IN ({placeholders})", ids).fetchall()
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


def save_favorite_quiz(user_id, title, subject_name, difficulty, q_ids, answers, current_idx):
    conn = get_conn()
    cur = conn.cursor()
    qids_json = json.dumps(q_ids)
    existing = cur.execute(
        "SELECT id FROM saved_quizzes WHERE user_id=? AND question_ids=?",
        (user_id, qids_json)
    ).fetchone()
    if existing:
        cur.execute("UPDATE saved_quizzes SET answers=?, current_idx=? WHERE id=?",
                    (json.dumps(answers), current_idx, existing["id"]))
        conn.commit()
        quiz_id = existing["id"]
    else:
        cur.execute("""
            INSERT INTO saved_quizzes(user_id, title, subject_name, difficulty,
                                      question_ids, answers, current_idx, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id, title, subject_name, difficulty,
            qids_json, json.dumps(answers), current_idx,
            datetime.utcnow().isoformat()
        ))
        conn.commit()
        quiz_id = cur.lastrowid
    conn.close()
    return quiz_id


def get_saved_quizzes(user_id, search=None):
    conn = get_conn()
    if search:
        rows = conn.execute(
            """SELECT * FROM saved_quizzes
               WHERE user_id=? AND (title LIKE ? OR subject_name LIKE ?)
               ORDER BY id DESC""",
            (user_id, f"%{search}%", f"%{search}%")
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM saved_quizzes WHERE user_id=? ORDER BY id DESC",
                            (user_id,)).fetchall()
    conn.close()
    return rows


def get_saved_quiz(quiz_id, user_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM saved_quizzes WHERE id=? AND user_id=?",
                       (quiz_id, user_id)).fetchone()
    conn.close()
    return row


def delete_saved_quiz(quiz_id, user_id):
    conn = get_conn()
    conn.execute("DELETE FROM saved_quizzes WHERE id=? AND user_id=?", (quiz_id, user_id))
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


# ---------------- أكواد الهدايا ----------------

def create_gift_code(code, points, max_uses=1, days_valid=30):
    conn = get_conn()
    expires = (datetime.utcnow() + timedelta(days=days_valid)).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO gift_codes(code, points, max_uses, uses, expires_at, active, created_at) "
        "VALUES (?, ?, ?, 0, ?, 1, ?)",
        (code.upper(), points, max_uses, expires, datetime.utcnow().isoformat())
    )
    conn.commit()
    conn.close()


def list_gift_codes():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM gift_codes ORDER BY created_at DESC").fetchall()
    conn.close()
    return rows


def delete_gift_code(code):
    conn = get_conn()
    conn.execute("DELETE FROM gift_codes WHERE code=?", (code.upper(),))
    conn.commit()
    conn.close()


def redeem_gift_code(user_id, code):
    code = code.upper().strip()
    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM gift_codes WHERE code=?", (code,)).fetchone()
    if not row:
        conn.close()
        return False, "invalid", 0
    if not row["active"]:
        conn.close()
        return False, "invalid", 0
    if row["expires_at"] and row["expires_at"] < datetime.utcnow().isoformat():
        conn.close()
        return False, "expired", 0
    if row["uses"] >= row["max_uses"]:
        conn.close()
        return False, "exhausted", 0
    already = cur.execute("SELECT 1 FROM gift_redemptions WHERE user_id=? AND code=?",
                          (user_id, code)).fetchone()
    if already:
        conn.close()
        return False, "used", 0
    cur.execute("UPDATE gift_codes SET uses = uses + 1 WHERE code=?", (code,))
    cur.execute("INSERT INTO gift_redemptions(user_id, code, redeemed_at) VALUES (?, ?, ?)",
                (user_id, code, datetime.utcnow().isoformat()))
    conn.commit()
    conn.close()
    pts = float(row["points"])
    add_points(user_id, pts, bucket="gift")
    return True, "ok", pts


# ---------------- النسخ الاحتياطي ----------------

def backup_db_to(dest_path):
    src = get_conn()
    dst = sqlite3.connect(dest_path)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()


def restore_db_from(src_path):
    src = sqlite3.connect(src_path)
    dst = get_conn()
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
