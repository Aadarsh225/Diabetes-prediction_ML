"""Doctor portal: patients who shared their data, and notes for them."""
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, session, url_for

from .care import glucose_flag, glucose_stats
from .core import app, get_db, login_required
from .ml import future_risk_forecast


# ============================================================
# DOCTOR PORTAL
# ============================================================
def linked_patient(patient_id):
    with get_db() as conn:
        return conn.execute("SELECT u.id, u.username, c.next_visit FROM care_team c JOIN users u ON u.id=c.patient_id "
                            "WHERE c.doctor_id=? AND c.patient_id=?", (session["user_id"], patient_id)).fetchone()


@app.route('/doctor')
@login_required('doctor')
def doctor_home():
    now = datetime.now()
    since, week = ((now - timedelta(days=d)).strftime("%Y-%m-%d %H:%M") for d in (30, 7))
    with get_db() as conn:
        patients = conn.execute("""
            SELECT u.id, u.username, c.next_visit,
                   (SELECT COUNT(*) FROM history h WHERE h.user_id=u.id) AS tests,
                   (SELECT probability FROM history h WHERE h.user_id=u.id ORDER BY id DESC LIMIT 1) AS latest,
                   (SELECT date FROM history h WHERE h.user_id=u.id ORDER BY id DESC LIMIT 1) AS latest_date,
                   (SELECT ROUND(AVG(value)) FROM glucose_logs g WHERE g.user_id=u.id AND g.taken_at>=?) AS glucose_avg,
                   (SELECT COUNT(*) FROM glucose_logs g WHERE g.user_id=u.id AND g.taken_at>=? AND g.value<70) AS lows,
                   (SELECT COUNT(*) FROM glucose_logs g WHERE g.user_id=u.id AND g.taken_at>=? AND g.value>=250) AS very_high,
                   (SELECT COUNT(*) FROM doctor_notes n WHERE n.patient_id=u.id AND n.doctor_id=c.doctor_id AND n.from_patient=1
                      AND n.id > (SELECT IFNULL(MAX(id), 0) FROM doctor_notes m WHERE m.patient_id=u.id
                                  AND m.doctor_id=c.doctor_id AND m.from_patient=0)) AS unanswered
            FROM care_team c JOIN users u ON u.id=c.patient_id
            WHERE c.doctor_id=?
        """, (since, week, week, session["user_id"])).fetchall()
    # patients needing attention first, then by latest risk
    today = now.strftime("%Y-%m-%d")
    flagged = lambda p: bool(p["lows"] or p["very_high"] or p["unanswered"] or (p["next_visit"] or "9") < today)  # noqa: E731
    patients = sorted(patients, key=lambda p: (not flagged(p), -(p["latest"] or -1)))
    return render_template("doctor_home.html", patients=patients, attention=sum(map(flagged, patients)), today=today)


@app.route('/doctor/patient/<int:pid>/follow-up', methods=['POST'])
@login_required('doctor')
def set_follow_up(pid):
    if not linked_patient(pid):
        abort(404)
    when = request.form.get("next_visit", "")
    try:
        when = datetime.strptime(when, "%Y-%m-%d").strftime("%Y-%m-%d") if when else None
    except ValueError:
        flash("Enter the follow-up as a date.", "danger")
        return redirect(url_for('doctor_patient', pid=pid))
    with get_db() as conn:
        conn.execute("UPDATE care_team SET next_visit=? WHERE patient_id=? AND doctor_id=?", (when, pid, session["user_id"]))
    flash(f"Follow-up set for {when}." if when else "Follow-up cleared.", "success")
    return redirect(url_for('doctor_patient', pid=pid))


@app.route('/care/message', methods=['POST'])
@login_required('user')
def message_doctor():
    doctor_id = request.form.get("doctor", type=int)
    text = request.form.get("text", "").strip()[:2000]
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM care_team WHERE patient_id=? AND doctor_id=?",
                            (session["user_id"], doctor_id)).fetchone():
            abort(404)
        if text:
            conn.execute("INSERT INTO doctor_notes (patient_id, doctor_id, text, created_at, from_patient) VALUES (?,?,?,?,1)",
                         (session["user_id"], doctor_id, text, datetime.now().strftime("%Y-%m-%d %H:%M")))
            flash("Message sent to your doctor.", "success")
    return redirect(url_for("dashboard") + "#messages")


@app.route('/doctor/patient/<int:pid>', methods=['GET', 'POST'])
@login_required('doctor')
def doctor_patient(pid):
    patient = linked_patient(pid)
    if not patient:
        abort(404)
    if request.method == "POST":
        text = request.form.get("text", "").strip()[:2000]
        if text:
            with get_db() as conn:
                conn.execute("INSERT INTO doctor_notes (patient_id, doctor_id, text, created_at) VALUES (?,?,?,?)",
                             (pid, session["user_id"], text, datetime.now().strftime("%Y-%m-%d %H:%M")))
            flash(f"Message sent. {patient['username']} will see it on their results page.", "success")
        return redirect(url_for('doctor_patient', pid=pid))

    since = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M")
    with get_db() as conn:
        history = conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY id DESC", (pid,)).fetchall()
        logs = conn.execute("SELECT * FROM glucose_logs WHERE user_id=? ORDER BY taken_at DESC", (pid,)).fetchall()
        labs = conn.execute("SELECT * FROM lab_results WHERE user_id=? ORDER BY taken_on DESC LIMIT 5", (pid,)).fetchall()
        notes = conn.execute("SELECT * FROM doctor_notes WHERE patient_id=? AND doctor_id=? ORDER BY id DESC LIMIT 30",
                             (pid, session["user_id"])).fetchall()
        conn.execute("UPDATE doctor_notes SET read_at=? WHERE patient_id=? AND doctor_id=? AND from_patient=1 AND read_at IS NULL",
                     (datetime.now().strftime("%Y-%m-%d %H:%M"), pid, session["user_id"]))
    recent = [r for r in logs if r["taken_at"] >= since]
    chart = {"labels": [r["date"] for r in reversed(history)],
             "glucose": [r["glucose"] for r in reversed(history)],
             "probability": [r["probability"] for r in reversed(history)]}
    return render_template("doctor_patient.html", patient=patient, history=history, logs=logs[:15],
                           stats=glucose_stats(recent), notes=notes, chart=chart, labs=labs,
                           today=datetime.now().strftime("%Y-%m-%d"),
                           forecast=future_risk_forecast(pid), flag=glucose_flag)
