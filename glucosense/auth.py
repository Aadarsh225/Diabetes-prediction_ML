"""Landing page, health check, sign-up, sign-in, account settings, data export and sharing with a doctor."""
import json
import os
import sqlite3
import time
from datetime import datetime
from io import BytesIO

from flask import flash, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .admin import delete_user_data
from .core import FAILED_LOGINS, WEAK_PASSWORDS, app, get_db, login_locked, login_required
from .ml import MODEL_VERSION, metrics


HOME_FOR_ROLE = {"admin": "admin_dashboard", "doctor": "doctor_home", "user": "index"}


@app.route('/')
def home():
    if "user_id" in session:
        return redirect(url_for(HOME_FOR_ROLE.get(session["role"], "index")))
    return render_template("landing.html", metrics=metrics)


@app.route('/sw.js')
def service_worker():
    # Served from the site root so it can control every page, not just /static/.
    resp = send_from_directory(os.path.join(app.root_path, "static", "js"), "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route('/offline')
def offline():
    return render_template("offline.html")


@app.route('/health')
def health():
    return jsonify(status="ok", model=metrics["model"] if metrics else None, version=MODEL_VERSION)


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not (3 <= len(username) <= 30) or not username.replace("_", "").isalnum():
            flash("Username must be 3-30 letters, digits or underscores.", "danger")
        elif len(password) < 8 or password.lower() in WEAK_PASSWORDS:
            flash("Choose a password of at least 8 characters that isn't a common one.", "danger")
        else:
            try:
                with get_db() as conn:
                    conn.execute("INSERT INTO users (username, password) VALUES (?,?)",
                                 (username, generate_password_hash(password)))
                flash("Account created. Sign in to continue.", "success")
                return redirect(url_for('login'))
            except sqlite3.IntegrityError:
                flash("That username is taken. Choose another.", "danger")

    return render_template("register.html")


def finish_login(user, weak_password):
    FAILED_LOGINS.pop(user["username"].lower(), None)
    app.logger.info("login ok user=%s", user["id"])
    session.clear()
    session.update(user_id=user["id"], username=user["username"], role=user["role"])
    if user["must_change"] or weak_password:
        session["must_change_password"] = True
        return redirect(url_for("account"))
    return redirect(url_for(HOME_FOR_ROLE.get(user["role"], "index")))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if "user_id" in session:
        return redirect(url_for('home'))
    if request.method == "POST":
        username = request.form.get('username', '').strip()
        if login_locked(username):
            flash("Too many failed attempts. Wait 15 minutes, then try again.", "danger")
            return render_template("login.html"), 429
        with get_db() as conn:
            user = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()

        password = request.form.get('password', '')
        if user and check_password_hash(user["password"], password):
            weak = len(password) < 8 or password.lower() in WEAK_PASSWORDS
            if user["totp_secret"]:
                session.clear()
                session["pending_2fa"] = {"uid": user["id"], "weak": weak, "at": time.time()}
                return redirect(url_for("login_code"))
            return finish_login(user, weak)

        FAILED_LOGINS[username.lower()].append(time.time())
        app.logger.warning("login failed username=%r ip=%s", username[:30], request.remote_addr)
        flash("Wrong username or password.", "danger")

    return render_template("login.html")


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    flash("You're signed out.", "success")
    return redirect(url_for('login'))


@app.route('/account', methods=['GET', 'POST'])
@login_required()
def account():
    if request.method == "POST":
        new = request.form.get("new", "")
        with get_db() as conn:
            user = conn.execute("SELECT password FROM users WHERE id=?", (session["user_id"],)).fetchone()
            if not check_password_hash(user["password"], request.form.get("current", "")):
                flash("Your current password is wrong.", "danger")
            elif len(new) < 8 or new.lower() in WEAK_PASSWORDS:
                flash("Choose a password of at least 8 characters that isn't a common one.", "danger")
            elif new != request.form.get("confirm"):
                flash("The two new passwords don't match.", "danger")
            elif new == request.form.get("current"):
                flash("Choose a new password that's different from the current one.", "danger")
            else:
                conn.execute("UPDATE users SET password=?, must_change=0 WHERE id=?",
                             (generate_password_hash(new), session["user_id"]))
                session.pop("must_change_password", None)
                flash("Password changed.", "success")
    with get_db() as conn:
        doctors = conn.execute("SELECT u.id, u.username, c.created_at FROM care_team c JOIN users u ON u.id=c.doctor_id "
                               "WHERE c.patient_id=? ORDER BY u.username", (session["user_id"],)).fetchall()
        two_factor = conn.execute("SELECT totp_secret FROM users WHERE id=?", (session["user_id"],)).fetchone()["totp_secret"]
    return render_template("account.html", doctors=doctors, two_factor=bool(two_factor))


@app.route('/care/share', methods=['POST'])
@login_required('user')
def share_with_doctor():
    name = request.form.get("doctor", "").strip()
    with get_db() as conn:
        doctor = conn.execute("SELECT id FROM users WHERE username=? AND role='doctor'", (name,)).fetchone()
        if not doctor:
            flash(f"No doctor called \"{name}\" uses GlucoSense. Check the username your doctor gave you.", "danger")
        else:
            conn.execute("INSERT OR IGNORE INTO care_team (patient_id, doctor_id, created_at) VALUES (?,?,?)",
                         (session["user_id"], doctor["id"], datetime.now().strftime("%Y-%m-%d %H:%M")))
            flash(f"{name} can now see your results and glucose log.", "success")
    return redirect(url_for('account'))


@app.route('/care/<int:doctor_id>/remove', methods=['POST'])
@login_required('user')
def stop_sharing(doctor_id):
    with get_db() as conn:
        conn.execute("DELETE FROM care_team WHERE patient_id=? AND doctor_id=?", (session["user_id"], doctor_id))
    flash("That doctor can no longer see your data.", "success")
    return redirect(url_for('account'))


@app.route('/account/export')
@login_required()
def export_data():
    """Everything stored about the signed-in user, as one JSON file."""
    uid = session["user_id"]
    with get_db() as conn:
        rows = lambda sql: [dict(r) for r in conn.execute(sql, (uid,)).fetchall()]
        data = {
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "account": rows("SELECT id, username, role FROM users WHERE id=?")[0],
            "tests": rows("SELECT * FROM history WHERE user_id=? ORDER BY id"),
            "glucose_readings": rows("SELECT * FROM glucose_logs WHERE user_id=? ORDER BY taken_at"),
            "weight": rows("SELECT kg, taken_on FROM weight_logs WHERE user_id=? ORDER BY taken_on"),
            "activity": rows("SELECT minutes, kind, taken_on FROM activity_logs WHERE user_id=? ORDER BY taken_on"),
            "lab_hba1c": rows("SELECT hba1c, taken_on FROM lab_results WHERE user_id=? ORDER BY taken_on"),
            "reminders": rows("SELECT * FROM reminders WHERE user_id=? ORDER BY id"),
            "doses_taken": rows("SELECT d.* FROM reminder_doses d JOIN reminders r ON r.id=d.reminder_id WHERE r.user_id=?"),
            "prescriptions": rows("SELECT id, visit_date, doctor_note, uploaded_at FROM prescriptions WHERE user_id=?"),
            "doctor_messages": rows("SELECT n.text, n.created_at, u.username AS doctor, "
                                    "CASE n.from_patient WHEN 1 THEN 'you' ELSE 'doctor' END AS sent_by FROM doctor_notes n "
                                 "JOIN users u ON u.id=n.doctor_id WHERE n.patient_id=? ORDER BY n.id"),
            "assistant_chat": rows("SELECT role, text, created_at FROM chat_messages WHERE user_id=? ORDER BY id"),
        }
    buf = BytesIO(json.dumps(data, indent=2).encode())
    return send_file(buf, as_attachment=True, mimetype="application/json",
                     download_name=f"glucosense-{session['username']}-{datetime.now():%Y%m%d}.json")


@app.route('/account/delete', methods=['POST'])
@login_required()
def delete_account():
    if session["role"] == "admin":
        flash("Admin accounts can't be deleted.", "danger")
        return redirect(url_for('account'))
    with get_db() as conn:
        user = conn.execute("SELECT password FROM users WHERE id=?", (session["user_id"],)).fetchone()
    if not check_password_hash(user["password"], request.form.get("password", "")):
        flash("Password is wrong, so your account was not deleted.", "danger")
        return redirect(url_for('account'))
    app.logger.info("user %s deleted their account", session["user_id"])
    delete_user_data(session["user_id"])
    session.clear()
    flash("Your account and all of your data have been deleted.", "success")
    return redirect(url_for('login'))
