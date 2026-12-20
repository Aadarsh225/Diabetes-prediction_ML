"""Admin overview, roles and user deletion."""
import os
import secrets
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

from .core import FAILED_LOGINS, app, get_db, login_required


# ============================================================
# ADMIN PANEL
# ============================================================
@app.route('/admin_dashboard')
@login_required('admin')
def admin_dashboard():
    with get_db() as conn:
        users = conn.execute("SELECT id, username, role FROM users").fetchall()
        histories = conn.execute("""
            SELECT h.id, u.username, h.result, h.date, h.probability
            FROM history h JOIN users u ON h.user_id=u.id
            ORDER BY h.id DESC
        """).fetchall()
    diabetic = sum(h["result"] == "Diabetic" for h in histories)
    days = [(datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(29, -1, -1)]
    per_day = {d: 0 for d in days}
    buckets = [0] * 10
    for h in histories:
        if h["date"][:10] in per_day:
            per_day[h["date"][:10]] += 1
        if h["probability"] is not None:
            buckets[min(int(h["probability"] // 10), 9)] += 1
    charts = {"days": [d[5:] for d in days], "per_day": list(per_day.values()), "buckets": buckets}
    stats = {
        "users": sum(u["role"] == "user" for u in users),
        "doctors": sum(u["role"] == "doctor" for u in users),
        "tests": len(histories),
        "diabetic_pct": round(100 * diabetic / len(histories), 1) if histories else 0,
    }
    q = request.args.get("q", "").strip()
    shown = [u for u in users if q.lower() in u["username"].lower()]
    return render_template("admin.html", users=shown, q=q, histories=histories, stats=stats, charts=charts)


def delete_user_data(user_id):
    """Remove a user and everything that belongs to them, including uploaded files."""
    with get_db() as conn:
        files = conn.execute("SELECT file_path FROM prescriptions WHERE user_id=?", (user_id,)).fetchall()
        conn.execute("DELETE FROM reminder_doses WHERE reminder_id IN (SELECT id FROM reminders WHERE user_id=?)", (user_id,))
        for table in ("history", "reminders", "prescriptions", "chat_messages", "glucose_logs", "lab_results",
                      "weight_logs", "activity_logs"):
            conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
        for table in ("care_team", "doctor_notes"):
            conn.execute(f"DELETE FROM {table} WHERE patient_id=? OR doctor_id=?", (user_id, user_id))
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    for f in files:
        if os.path.exists(f["file_path"]):
            os.remove(f["file_path"])


@app.route('/admin/user/<int:user_id>/role', methods=['POST'])
@login_required('admin')
def admin_set_role(user_id):
    role = request.form.get("role")
    if role not in ("user", "doctor"):
        abort(400)
    with get_db() as conn:
        conn.execute("UPDATE users SET role=? WHERE id=? AND role!='admin'", (role, user_id))
    app.logger.info("admin %s set user %s role=%s", session["user_id"], user_id, role)
    flash(f"Role changed to {role}.", "success")
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/user/<int:user_id>/reset-password', methods=['POST'])
@login_required('admin')
def admin_reset_password(user_id):
    """Give a locked-out user a one-time password; they must replace it at their next sign-in."""
    temp = secrets.token_urlsafe(9)
    with get_db() as conn:
        user = conn.execute("SELECT username, role FROM users WHERE id=?", (user_id,)).fetchone()
        if not user or user["role"] == "admin":
            abort(404)
        conn.execute("UPDATE users SET password=?, must_change=1, totp_secret=NULL WHERE id=?",
                     (generate_password_hash(temp), user_id))
    FAILED_LOGINS.pop(user["username"].lower(), None)
    app.logger.info("admin %s reset the password of user %s", session["user_id"], user_id)  # never log the password
    flash(f"Temporary password for {user['username']}: {temp}  Give it to them privately. "
          "They will have to choose a new one when they sign in, and two-step sign-in is turned off. It won't be shown again.", "success")
    return redirect(url_for('admin_dashboard'))


@app.route('/admin_delete_user/<int:user_id>', methods=['POST'])
@login_required('admin')
def admin_delete_user(user_id):
    with get_db() as conn:
        user = conn.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if not user or user["role"] == "admin":
            flash("Admin accounts can't be deleted.", "danger")
            return redirect(url_for('admin_dashboard'))
    delete_user_data(user_id)

    app.logger.info("admin %s deleted user %s", session["user_id"], user_id)
    flash("User deleted, with all of their data.", "success")
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/activity')
@login_required('admin')
def admin_activity():
    """Most recent log entries: sign-ins, failed sign-ins, predictions and admin actions."""
    entries = []
    try:
        with open(app.config["LOG_FILE"], encoding="utf-8") as f:
            lines = f.readlines()[-300:]
    except FileNotFoundError:
        lines = []
    for line in reversed(lines):
        parts = line.rstrip("\n").split(" ", 3)  # date, time, level, message
        if len(parts) == 4 and parts[2] in ("INFO", "WARNING", "ERROR"):
            entries.append({"when": f"{parts[0]} {parts[1][:8]}", "level": parts[2], "message": parts[3]})
    return render_template("admin_activity.html", entries=entries)
