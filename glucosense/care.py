"""Day-to-day care: prescriptions, medicine reminders, glucose log and diet plan."""
import csv
import io
import os
from datetime import datetime, timedelta

from flask import Response, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename

from .core import ALLOWED_UPLOADS, app, get_db, login_required
from .ml import food_df
from .lifestyle import ACTIVITY_GOAL, week_activity
from .reports import build_visit_summary


# ---------------------------
# PRESCRIPTIONS
# ---------------------------
@app.route("/upload_prescription", methods=["GET", "POST"])
@login_required()
def upload_prescription():
    if request.method == "POST":
        file = request.files.get("prescription")
        ext = file.filename.rsplit(".", 1)[-1].lower() if file and "." in file.filename else ""
        if ext not in ALLOWED_UPLOADS:
            flash("Upload a PNG, JPG or PDF file.", "danger")
            return redirect(url_for("view_prescriptions"))

        filename = f"{session['user_id']}_{datetime.now():%Y%m%d%H%M%S}_{secure_filename(file.filename)}"
        file_path = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        file.save(file_path)

        with get_db() as conn:
            conn.execute("""
                INSERT INTO prescriptions (user_id, visit_date, doctor_note, file_path, uploaded_at)
                VALUES (?, ?, ?, ?, ?)
            """, (session["user_id"], request.form.get("visit_date", "")[:10], request.form.get("doctor_note", "")[:2000],
                  file_path, datetime.now().strftime("%Y-%m-%d %H:%M")))

        flash("Prescription uploaded.", "success")
    return redirect(url_for("view_prescriptions"))


@app.route("/view_prescriptions")
@login_required()
def view_prescriptions():
    with get_db() as conn:
        data = conn.execute("SELECT * FROM prescriptions WHERE user_id=? ORDER BY uploaded_at DESC",
                            (session["user_id"],)).fetchall()
    return render_template("view_prescriptions.html", prescriptions=data)


@app.route("/prescription_file/<int:pid>")
@login_required()
def prescription_file(pid):
    with get_db() as conn:
        row = conn.execute("SELECT file_path FROM prescriptions WHERE id=? AND user_id=?",
                           (pid, session["user_id"])).fetchone()
    if not row or not os.path.exists(row["file_path"]):
        abort(404)
    return send_file(os.path.abspath(row["file_path"]))


# ---------------------------
# REMINDER SYSTEM
# ---------------------------
def parse_when(date_text, time_text):
    return datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M")


def current_dose(r, taken_days, now):
    """The dose of reminder r that matters right now: (due datetime, already taken?).
    A daily reminder's dose is today's (or its first day, if it hasn't started yet)."""
    start = parse_when(r["reminder_date"], r["reminder_time"])
    if r["frequency"] == "daily" and now >= start:
        due = datetime.combine(now.date(), start.time())
        return due, (r["id"], due.strftime("%Y-%m-%d")) in taken_days
    return start, r["status"] == "taken"


def adherence(reminders, taken_days, now, days=7):
    """Share of doses due in the last `days` days that were marked taken."""
    expected = taken = 0
    for back in range(days):
        day = (now - timedelta(days=back)).date()
        for r in reminders:
            start = parse_when(r["reminder_date"], r["reminder_time"])
            due = datetime.combine(day, start.time())
            if due > now or due < start:
                continue
            if r["frequency"] == "daily":
                expected += 1
                taken += (r["id"], day.strftime("%Y-%m-%d")) in taken_days
            elif start.date() == day:
                expected += 1
                taken += r["status"] == "taken"
    return {"percent": round(100 * taken / expected) if expected else None, "taken": taken, "expected": expected}


def load_reminders(uid):
    with get_db() as conn:
        reminders = conn.execute("SELECT * FROM reminders WHERE user_id=? ORDER BY reminder_time", (uid,)).fetchall()
        doses = conn.execute("SELECT reminder_id, dose_date FROM reminder_doses WHERE reminder_id IN "
                             "(SELECT id FROM reminders WHERE user_id=?)", (uid,)).fetchall()
    return reminders, {(d["reminder_id"], d["dose_date"]) for d in doses}


@app.route('/reminder', methods=['GET', 'POST'])
@login_required()
def reminder():
    if request.method == "POST":
        name = request.form.get('med_name', '').strip()[:100]
        date_text, time_text = request.form.get('date', ''), request.form.get('time', '')
        frequency = request.form.get('frequency', 'once')
        try:
            parse_when(date_text, time_text)
            if not name or frequency not in ("once", "daily"):
                raise ValueError
        except ValueError:
            flash("Enter the medicine name, a valid date and time, and how often to take it.", "danger")
            return redirect(url_for("show_reminder"))
        with get_db() as conn:
            conn.execute("""
                INSERT INTO reminders (user_id, medicine_name, dosage, reminder_time, reminder_date, frequency)
                VALUES (?,?,?,?,?,?)
            """, (session["user_id"], name, request.form.get('dosage', '').strip()[:50], time_text, date_text, frequency))
        flash("Reminder added.", "success")
    return redirect(url_for("show_reminder"))


@app.route('/show_reminder')
@login_required()
def show_reminder():
    reminders, taken_days = load_reminders(session["user_id"])
    now = datetime.now()
    rows = []
    for r in reminders:
        due, taken = current_dose(r, taken_days, now)
        rows.append({**dict(r), "due": due, "taken": taken, "overdue": not taken and due <= now})
    rows.sort(key=lambda r: (r["taken"], r["due"]))
    return render_template("reminder.html", reminders=rows, overdue={r["id"] for r in rows if r["overdue"]},
                           adherence=adherence(reminders, taken_days, now), today=now.strftime("%Y-%m-%d"))


@app.route('/reminder/<int:rid>/taken', methods=['POST'])
@login_required()
def mark_reminder_taken(rid):
    with get_db() as conn:
        r = conn.execute("SELECT * FROM reminders WHERE id=? AND user_id=?", (rid, session["user_id"])).fetchone()
        if not r:
            abort(404)
        if r["frequency"] == "daily":
            now = datetime.now()
            conn.execute("INSERT OR IGNORE INTO reminder_doses (reminder_id, dose_date, taken_at) VALUES (?,?,?)",
                         (rid, now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d %H:%M")))
        else:
            conn.execute("UPDATE reminders SET status='taken' WHERE id=?", (rid,))
    flash(f"{r['medicine_name']} marked as taken.", "success")
    return redirect(url_for('show_reminder'))


@app.route('/delete_reminder/<int:rid>', methods=['POST'])
@login_required()
def delete_reminder(rid):
    with get_db() as conn:
        conn.execute("DELETE FROM reminder_doses WHERE reminder_id IN (SELECT id FROM reminders WHERE id=? AND user_id=?)",
                     (rid, session["user_id"]))
        conn.execute("DELETE FROM reminders WHERE id=? AND user_id=?", (rid, session["user_id"]))
    flash("Reminder deleted.", "success")
    return redirect(url_for('show_reminder'))


@app.route('/api/reminders/due')
@login_required()
def due_reminders():
    """Doses not yet taken that fell due in the last 12 hours, for browser notifications."""
    reminders, taken_days = load_reminders(session["user_id"])
    now = datetime.now()
    due = []
    for r in reminders:
        when, taken = current_dose(r, taken_days, now)
        if not taken and now - timedelta(hours=12) <= when <= now:
            due.append({"id": r["id"], "key": f"{r['id']}:{when:%Y-%m-%d}", "medicine": r["medicine_name"],
                        "dose": r["dosage"], "time": r["reminder_time"]})
    return jsonify(due=due)


# ============================================================
# GLUCOSE LOG
# ============================================================
GLUCOSE_CONTEXTS = ["Fasting", "Before meal", "After meal (2 h)", "Bedtime", "Random"]


def glucose_flag(value, context):
    """ADA ranges: fasting 100-125 prediabetes, 126+ diabetes; 2-hour/random 140-199 prediabetes, 200+ diabetes."""
    if value < 70:
        return "low"
    high, mid = (126, 100) if context == "Fasting" else (200, 140)
    return "high" if value >= high else ("mid" if value >= mid else "ok")


def hba1c_flag(value):
    """ADA: under 5.7% normal, 5.7-6.4% prediabetes, 6.5% and over diabetes."""
    return "high" if value >= 6.5 else ("mid" if value >= 5.7 else "ok")


@app.route('/lab', methods=['POST'])
@login_required('user')
def add_lab():
    try:
        value = float(request.form.get("hba1c", ""))
        taken_on = datetime.strptime(request.form.get("taken_on", ""), "%Y-%m-%d")
        if not 3 <= value <= 20 or taken_on > datetime.now():
            raise ValueError
    except ValueError:
        flash("Enter an HbA1c between 3 and 20% and a test date that isn't in the future.", "danger")
        return redirect(url_for("glucose") + "#lab")
    with get_db() as conn:
        conn.execute("INSERT INTO lab_results (user_id, hba1c, taken_on) VALUES (?,?,?)",
                     (session["user_id"], round(value, 1), taken_on.strftime("%Y-%m-%d")))
    flash("Lab result saved.", "success")
    return redirect(url_for("glucose") + "#lab")


@app.route('/lab/<int:lid>/delete', methods=['POST'])
@login_required('user')
def delete_lab(lid):
    with get_db() as conn:
        conn.execute("DELETE FROM lab_results WHERE id=? AND user_id=?", (lid, session["user_id"]))
    flash("Lab result deleted.", "success")
    return redirect(url_for("glucose") + "#lab")


def glucose_stats(rows):
    values = [r["value"] for r in rows]
    if not values:
        return None
    mean = sum(values) / len(values)
    return {
        "count": len(values),
        "mean": round(mean),
        "in_range": round(100 * sum(70 <= v <= 180 for v in values) / len(values)),
        "gmi": round(3.31 + 0.02392 * mean, 1),  # Glucose Management Indicator (estimated HbA1c %)
        "lows": sum(v < 70 for v in values),
    }


def week_insights(uid, last_test, now=None):
    """Plain-language notes on the last 7 days for the dashboard."""
    now = now or datetime.now()
    week, fortnight = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M"), (now - timedelta(days=14)).strftime("%Y-%m-%d %H:%M")
    with get_db() as conn:
        this = conn.execute("SELECT value FROM glucose_logs WHERE user_id=? AND taken_at>=?", (uid, week)).fetchall()
        prev = conn.execute("SELECT value FROM glucose_logs WHERE user_id=? AND taken_at>=? AND taken_at<?",
                            (uid, fortnight, week)).fetchall()
    notes = []
    if this:
        s = glucose_stats(this)
        line = f"You logged {s['count']} glucose reading{'s' * (s['count'] != 1)}, averaging {s['mean']} mg/dL"
        if prev:
            change = s["mean"] - glucose_stats(prev)["mean"]
            line += (f", {abs(change)} {'higher' if change > 0 else 'lower'} than the week before" if change else ", the same as the week before")
        notes.append(line + ".")
        if s["lows"]:
            notes.append(f"{s['lows']} reading{'s were' if s['lows'] > 1 else ' was'} below 70 mg/dL. Tell your doctor if lows keep happening.")
    else:
        notes.append("No glucose readings this week. Logging a few helps you and your doctor spot patterns.")
    pct = adherence(*load_reminders(uid), now)["percent"]
    if pct is not None:
        notes.append(f"You took {pct}% of your scheduled doses." + (" Well done." if pct >= 80 else " Reminders can help you keep on track."))
    minutes = week_activity(uid, now)
    if minutes:
        notes.append(f"You met the {ACTIVITY_GOAL}-minute weekly activity goal with {minutes} minutes. Keep it up."
                     if minutes >= ACTIVITY_GOAL else
                     f"You were active for {minutes} minutes, {ACTIVITY_GOAL - minutes} short of the {ACTIVITY_GOAL}-minute weekly goal.")
    with get_db() as conn:
        weights = conn.execute("SELECT kg FROM weight_logs WHERE user_id=? AND taken_on>=? ORDER BY taken_on, id",
                               (uid, (now - timedelta(days=30)).strftime("%Y-%m-%d"))).fetchall()
    if len(weights) > 1:
        change = round(weights[-1]["kg"] - weights[0]["kg"], 1)
        notes.append(f"Your weight is {'down' if change < 0 else 'up'} {abs(change)} kg over the last 30 days."
                     if change else "Your weight has held steady over the last 30 days.")
    if last_test:
        days = (now.date() - datetime.strptime(last_test[:10], "%Y-%m-%d").date()).days
        if days >= 90:
            notes.append(f"Your last risk test was {days} days ago. It's worth taking a new one.")
    return notes


@app.route('/glucose', methods=['GET', 'POST'])
@login_required('user')
def glucose():
    uid = session["user_id"]
    if request.method == "POST":
        context = request.form.get("context", "")
        try:
            value = float(request.form.get("value", ""))
            taken_at = datetime.strptime(request.form.get("taken_at", ""), "%Y-%m-%dT%H:%M")
            if not 20 <= value <= 600 or context not in GLUCOSE_CONTEXTS or taken_at > datetime.now() + timedelta(minutes=5):
                raise ValueError
        except ValueError:
            flash("Enter a reading between 20 and 600 mg/dL, a time that isn't in the future, and when it was taken.", "danger")
            return redirect(url_for("glucose"))
        with get_db() as conn:
            conn.execute("INSERT INTO glucose_logs (user_id, value, context, taken_at, note) VALUES (?,?,?,?,?)",
                         (uid, value, context, taken_at.strftime("%Y-%m-%d %H:%M"), request.form.get("note", "")[:200]))
        flash("Reading saved.", "success")
        if value < 70:
            flash(f"Low reading ({value:g} mg/dL){', which is a serious low' if value < 54 else ''}. Have 15 g of fast-acting sugar "
                  "(half a glass of fruit juice or 3–4 glucose tablets), wait 15 minutes and check again. Repeat if you're "
                  "still under 70. If you feel confused or faint, get help straight away.", "danger")
        elif value >= 300:
            flash(f"Very high reading ({value:g} mg/dL). Drink water and check again in 1–2 hours. If it stays over 300, "
                  "or you feel sick, are vomiting or breathing fast, contact your doctor or emergency services.", "danger")
        return redirect(url_for("glucose"))

    days = request.args.get("days", 30, type=int)
    days = days if days in (7, 30, 90, 0) else 30  # 0 = all time
    context = request.args.get("context", "")
    context = context if context in GLUCOSE_CONTEXTS else ""
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M") if days else ""
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM glucose_logs WHERE user_id=? AND taken_at>=? AND (?='' OR context=?) "
                            "ORDER BY taken_at DESC", (uid, since, context, context)).fetchall()
    recent = rows
    chart = [{"x": r["taken_at"], "y": r["value"], "context": r["context"]} for r in reversed(recent)]
    with get_db() as conn:
        labs = conn.execute("SELECT * FROM lab_results WHERE user_id=? ORDER BY taken_on DESC", (uid,)).fetchall()
    return render_template("glucose.html", rows=rows, stats=glucose_stats(recent), chart=chart, labs=labs,
                           hba1c_flag=hba1c_flag, today=datetime.now().strftime("%Y-%m-%d"),
                           contexts=GLUCOSE_CONTEXTS, flag=glucose_flag, now=datetime.now().strftime("%Y-%m-%dT%H:%M"),
                           days=days, context=context,
                           period=(f"last {days} days" if days else "all time") + (f", {context.lower()}" if context else ""))


@app.route('/glucose/export.csv')
@login_required()
def export_glucose():
    """The user's own readings, or a patient's for a doctor they shared with (?patient=id)."""
    with get_db() as conn:
        uid = allowed_patient(conn)
        rows = conn.execute("SELECT taken_at, value, context, note FROM glucose_logs WHERE user_id=? ORDER BY taken_at",
                            (uid,)).fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["taken_at", "mg_dl", "context", "range", "note"])
    for r in rows:
        note = r["note"] or ""
        if note[:1] in ("=", "+", "-", "@"):  # stop spreadsheets running a note as a formula
            note = "'" + note
        w.writerow([r["taken_at"], r["value"], r["context"], glucose_flag(r["value"], r["context"]), note])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=glucose_{uid}.csv"})


def allowed_patient(conn):
    """?patient=id lets a doctor the patient shares with see that patient's data; anyone else gets 404."""
    uid = request.args.get("patient", session["user_id"], type=int)
    if uid != session["user_id"] and not conn.execute(
            "SELECT 1 FROM care_team WHERE patient_id=? AND doctor_id=?", (uid, session["user_id"])).fetchone():
        abort(404)
    return uid


@app.route('/visit-summary')
@login_required()
def visit_summary():
    since = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M")
    with get_db() as conn:
        uid = allowed_patient(conn)
        username = conn.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()["username"]
        latest = conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        logs = conn.execute("SELECT * FROM glucose_logs WHERE user_id=? AND taken_at>=? ORDER BY taken_at",
                            (uid, since)).fetchall()
        lab = conn.execute("SELECT * FROM lab_results WHERE user_id=? ORDER BY taken_on DESC LIMIT 1", (uid,)).fetchone()
    reminders, taken = load_reminders(uid)
    pdf = build_visit_summary(username, latest, logs, glucose_stats(logs), adherence(reminders, taken, datetime.now()),
                              reminders, lab=lab)
    return send_file(pdf, as_attachment=True, mimetype="application/pdf",
                     download_name=f"GlucoSense_visit_summary_{datetime.now():%Y-%m-%d}.pdf")


@app.route('/glucose/<int:gid>/delete', methods=['POST'])
@login_required('user')
def delete_glucose(gid):
    with get_db() as conn:
        conn.execute("DELETE FROM glucose_logs WHERE id=? AND user_id=?", (gid, session["user_id"]))
    flash("Reading deleted.", "success")
    return redirect(url_for("glucose"))


# ============================================================
# DIET RECOMMENDATION (data-driven from data/food.csv)
# ============================================================
@app.route("/food")
@login_required()
def food():
    with get_db() as conn:
        row = conn.execute("SELECT result FROM history WHERE user_id=? ORDER BY id DESC LIMIT 1",
                           (session["user_id"],)).fetchone()
    diabetic = bool(row) and row["result"] == "Diabetic"

    foods = avoid = []
    if food_df is not None:
        skip = food_df["Category"].str.contains("Fats|Drinks|Jams|Desserts")
        carb_limit = 10 if diabetic else 25
        good = food_df[~skip & (food_df["NetCarbs_100g"] <= carb_limit) & (food_df["Sat.Fat_100g"] <= 5)]
        # Best two per food group, so the plan mixes vegetables, fish, dairy and so on.
        foods = (good.assign(score=good["Fiber_100g"] + good["Protein_100g"])
                 .sort_values("score", ascending=False).groupby("Category").head(2)
                 .nlargest(15, "score").to_dict("records"))
        bad_by = "NetCarbs_100g" if diabetic else "Sat.Fat_100g"
        avoid = food_df.nlargest(10, bad_by).to_dict("records")

    return render_template("food.html", diabetic=diabetic, foods=foods, avoid=avoid, has_test=bool(row))
