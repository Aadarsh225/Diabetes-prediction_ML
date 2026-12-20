"""Flask app, configuration, database, authentication helpers, CSRF and error pages."""
import logging
import os
import secrets
import shutil
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from functools import wraps
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from markupsafe import Markup
from werkzeug.security import generate_password_hash

from model import FEATURES

load_dotenv()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_secret_key():
    """SECRET_KEY from .env, else a random key created once and kept in instance/secret_key,
    so sign-ins survive restarts without anyone having to set one."""
    if os.getenv("SECRET_KEY"):
        return os.getenv("SECRET_KEY")
    path = os.path.join(ROOT, "instance", "secret_key")
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


# Passwords that must be replaced at the next sign-in (the old built-in admin default, and common ones).
WEAK_PASSWORDS = {"admin123", "admin", "password", "password1", "12345678", "123456789", "qwerty123"}

app = Flask(__name__, root_path=ROOT)  # templates/ and static/ live in the project root
app.secret_key = load_secret_key()
app.config.update(
    DATABASE=os.getenv("DATABASE", "users.db"),
    UPLOAD_FOLDER="uploads",  # outside /static so files are only served after an ownership check
    IDLE_MINUTES=30,  # sign out after this long without a request
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
    CSRF_ENABLED=True,
    SESSION_COOKIE_HTTPONLY=True,
)
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

app.config["LOG_FILE"] = os.getenv("LOG_FILE", "logs/app.log")
os.makedirs(os.path.dirname(app.config["LOG_FILE"]) or ".", exist_ok=True)
_log_handler = RotatingFileHandler(app.config["LOG_FILE"], maxBytes=1_000_000, backupCount=3, encoding="utf-8")
_log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
app.logger.addHandler(_log_handler)
app.logger.setLevel(logging.INFO)

ALLOWED_UPLOADS = {"png", "jpg", "jpeg", "pdf"}

# Form field -> (model feature, label, min, max). Order matches FEATURES.
FIELDS = {
    "pregnancies": ("Pregnancies", "Pregnancies", 0, 20),
    "glucose": ("Glucose", "Glucose", 0, 300),
    "bp": ("BloodPressure", "Blood Pressure", 0, 200),
    "skin": ("SkinThickness", "Skin Thickness", 0, 100),
    "insulin": ("Insulin", "Insulin", 0, 900),
    "bmi": ("BMI", "BMI", 0, 70),
    "dpf": ("DiabetesPedigreeFunction", "Diabetes Pedigree Function", 0, 3),
    "age": ("Age", "Age", 1, 120),
}
assert [f[0] for f in FIELDS.values()] == FEATURES

# ---------------------------
# DATABASE
# ---------------------------
@contextmanager
def get_db():
    """`with get_db() as conn:` commits on success, rolls back on error, always closes."""
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE,
                password TEXT,
                role TEXT DEFAULT 'user'
            );
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, result TEXT,
                pregnancies REAL, glucose REAL, bp REAL, skin REAL,
                insulin REAL, bmi REAL, dpf REAL, age REAL, date TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, medicine_name TEXT, dosage TEXT,
                reminder_time TEXT, reminder_date TEXT, status TEXT DEFAULT 'pending',
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS prescriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, visit_date TEXT, doctor_note TEXT,
                file_path TEXT, uploaded_at TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS reminder_doses (
                reminder_id INTEGER, dose_date TEXT, taken_at TEXT,
                PRIMARY KEY (reminder_id, dose_date),
                FOREIGN KEY(reminder_id) REFERENCES reminders(id)
            );
            CREATE TABLE IF NOT EXISTS glucose_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, value REAL, context TEXT, taken_at TEXT, note TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS weight_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, kg REAL, taken_on TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, minutes INTEGER, kind TEXT, taken_on TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS lab_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, hba1c REAL, taken_on TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS care_team (
                patient_id INTEGER, doctor_id INTEGER, created_at TEXT,
                PRIMARY KEY (patient_id, doctor_id),
                FOREIGN KEY(patient_id) REFERENCES users(id), FOREIGN KEY(doctor_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS doctor_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id INTEGER, doctor_id INTEGER, text TEXT, created_at TEXT,
                FOREIGN KEY(patient_id) REFERENCES users(id), FOREIGN KEY(doctor_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, role TEXT, text TEXT, created_at TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
        """)
        # Migrate databases created by the old version.
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(history)")]
        if "probability" not in cols:
            conn.execute("ALTER TABLE history ADD COLUMN probability REAL")
        if "model_version" not in cols:
            conn.execute("ALTER TABLE history ADD COLUMN model_version TEXT")
        if "frequency" not in [r["name"] for r in conn.execute("PRAGMA table_info(reminders)")]:
            conn.execute("ALTER TABLE reminders ADD COLUMN frequency TEXT DEFAULT 'once'")
        if "from_patient" not in [r["name"] for r in conn.execute("PRAGMA table_info(doctor_notes)")]:
            conn.execute("ALTER TABLE doctor_notes ADD COLUMN from_patient INTEGER DEFAULT 0")
        if "next_visit" not in [r["name"] for r in conn.execute("PRAGMA table_info(care_team)")]:
            conn.execute("ALTER TABLE care_team ADD COLUMN next_visit TEXT")
        if "must_change" not in [r["name"] for r in conn.execute("PRAGMA table_info(users)")]:
            conn.execute("ALTER TABLE users ADD COLUMN must_change INTEGER DEFAULT 0")
        if "totp_secret" not in [r["name"] for r in conn.execute("PRAGMA table_info(users)")]:
            conn.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
        if "read_at" not in [r["name"] for r in conn.execute("PRAGMA table_info(doctor_notes)")]:
            conn.execute("ALTER TABLE doctor_notes ADD COLUMN read_at TEXT")

        # Old versions saved uploads under /static, where anyone could open them: move them to the private folder.
        for row in conn.execute("SELECT id, file_path FROM prescriptions WHERE file_path LIKE 'static%'").fetchall():
            if os.path.exists(row["file_path"]):
                new_path = os.path.join(app.config["UPLOAD_FOLDER"], os.path.basename(row["file_path"]))
                shutil.move(row["file_path"], new_path)
                conn.execute("UPDATE prescriptions SET file_path=? WHERE id=?", (new_path, row["id"]))

        if not conn.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            password = os.getenv("ADMIN_PASSWORD") or secrets.token_urlsafe(9)
            conn.execute("INSERT INTO users (username, password, role) VALUES (?, ?, 'admin')",
                         ("admin", generate_password_hash(password)))
            if not os.getenv("ADMIN_PASSWORD"):
                print(f"Created admin account: admin / {password}  (shown once, set ADMIN_PASSWORD to choose it)")


init_db()


# ---------------------------
# AUTH HELPERS
# ---------------------------
def login_required(role=None):
    def deco(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            now = time.time()
            if "user_id" in session and now - session.get("seen", now) > app.config["IDLE_MINUTES"] * 60:
                session.clear()
                flash(f"You were signed out after {app.config['IDLE_MINUTES']} minutes without activity.", "danger")
                return redirect(url_for("login"))
            if request.endpoint != "due_reminders":  # background polling isn't activity
                session["seen"] = now
            if "user_id" in session:
                # Re-read the account each request so role changes and deletions take effect immediately.
                with get_db() as conn:
                    user = conn.execute("SELECT role FROM users WHERE id=?", (session["user_id"],)).fetchone()
                if not user:
                    session.clear()
                else:
                    session["role"] = user["role"]
            if "user_id" not in session or (role and session.get("role") != role):
                return redirect(url_for("login"))
            if session.get("must_change_password") and request.endpoint != "account":
                flash("Your password is too weak. Choose a new one to keep using GlucoSense.", "danger")
                return redirect(url_for("account"))
            return view(*args, **kwargs)
        return wrapped
    return deco


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.context_processor
def inject_csrf():
    return {"csrf": lambda: Markup(f'<input type="hidden" name="csrf_token" value="{csrf_token()}">'),
            "csrf_value": csrf_token}


@app.before_request
def check_csrf():
    if request.method == "POST" and app.config["CSRF_ENABLED"]:
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("csrf", "")
        if not expected or not secrets.compare_digest(sent, expected):
            abort(400)


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


ERRORS = {
    400: ("This form has expired", "Go back, reload the page and try again."),
    404: ("Page not found", "The page or file you asked for doesn't exist, or it belongs to another account."),
    405: ("That action isn't allowed here", "Use the buttons in the app instead of typing the address."),
    500: ("Something went wrong on our side", "Your data is safe. Try again in a moment."),
}


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(500)
def error_page(e):
    heading, message = ERRORS[e.code]
    return render_template("error.html", code=e.code, heading=heading, message=message), e.code


@app.errorhandler(413)
def too_large(_):
    flash("That file is over 5 MB. Upload a smaller photo or PDF.", "danger")
    return redirect(url_for("view_prescriptions"))


# shortcut: failed logins are counted in this process's memory; use Redis or a DB table if you run several workers.
FAILED_LOGINS = defaultdict(deque)
MAX_FAILS, LOCK_SECONDS = 5, 15 * 60


def login_locked(username):
    q = FAILED_LOGINS[username.lower()]
    while q and time.time() - q[0] > LOCK_SECONDS:
        q.popleft()
    return len(q) >= MAX_FAILS


@app.context_processor
def inject_risk():
    from .ml import MODEL_VERSION, THRESHOLD, risk_level  # late import: ml imports from core
    return {"threshold": THRESHOLD, "risk_level": risk_level, "model_version": MODEL_VERSION, "unread": unread_messages()}


def unread_messages():
    """Messages waiting for the signed-in patient or doctor, for the menu badge."""
    role = session.get("role")
    if role not in ("user", "doctor"):
        return 0
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM doctor_notes WHERE read_at IS NULL AND "
                            + ("patient_id=? AND from_patient=0" if role == "user" else "doctor_id=? AND from_patient=1"),
                            (session["user_id"],)).fetchone()[0]
