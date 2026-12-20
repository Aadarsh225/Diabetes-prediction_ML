"""Risk test, what-if API, results dashboard, model report page and PDF download."""
from datetime import datetime

from flask import flash, jsonify, redirect, render_template, request, send_file, session, url_for

from .care import week_insights
from .core import FIELDS, app, get_db, login_required
from .ml import MODEL_VERSION, explain_prediction, future_risk_forecast, metrics, parse_values, predict
from .reports import build_report_pdf


@app.route('/api/predict', methods=['POST'])
@login_required('user')
def api_predict():
    """What-if simulator: predicts without saving."""
    values, errors = parse_values(request.get_json(silent=True) or {})
    if errors:
        return jsonify(errors=errors), 400
    x, probability, result = predict(values)
    return jsonify(probability=probability, result=result, explanation=explain_prediction(x))


@app.route('/index', methods=['GET', 'POST'])
@login_required('user')
def index():
    if request.method == 'POST':
        values, errors = parse_values(request.form)
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template("index.html", form=request.form, fields=FIELDS)

        x, probability, result = predict(values)

        with get_db() as conn:
            cur = conn.execute("""
                INSERT INTO history (user_id, result, pregnancies, glucose, bp, skin, insulin, bmi, dpf, age, date, probability, model_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (session['user_id'], result, *values.values(),
                  datetime.now().strftime("%Y-%m-%d %H:%M"), probability, MODEL_VERSION))
        app.logger.info("prediction user=%s result=%s", session['user_id'], result)

        return render_template(
            "result.html", result=result, risk_probability=probability, **values, values=values,
            history_id=cur.lastrowid,
            future_risk=future_risk_forecast(session['user_id']),  # includes this test
            explanation=explain_prediction(x),
        )

    with get_db() as conn:
        last = conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY id DESC LIMIT 1", (session['user_id'],)).fetchone()
    form = {f: f"{last[f]:g}" for f in FIELDS} if last else {}
    return render_template("index.html", form=form, fields=FIELDS, last_date=last["date"][:10] if last else None)


@app.route('/dashboard')
@login_required('user')
def dashboard():
    with get_db() as conn:
        records = conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY id DESC",
                               (session['user_id'],)).fetchall()
    chronological = records[::-1]
    chart = {
        "labels": [r["date"] for r in chronological],
        "glucose": [r["glucose"] for r in chronological],
        "probability": [r["probability"] for r in chronological],
    }
    with get_db() as conn:
        doctors = conn.execute("SELECT u.id, u.username, c.next_visit FROM care_team c JOIN users u ON u.id=c.doctor_id "
                               "WHERE c.patient_id=? ORDER BY u.username", (session['user_id'],)).fetchall()
        notes = conn.execute("SELECT n.text, n.created_at, n.from_patient, u.username AS doctor FROM doctor_notes n "
                             "JOIN users u ON u.id=n.doctor_id WHERE n.patient_id=? ORDER BY n.id DESC LIMIT 8",
                             (session['user_id'],)).fetchall()
        conn.execute("UPDATE doctor_notes SET read_at=? WHERE patient_id=? AND from_patient=0 AND read_at IS NULL",
                     (datetime.now().strftime("%Y-%m-%d %H:%M"), session['user_id']))
    insights = week_insights(session['user_id'], records[0]["date"] if records else None)
    return render_template("dashboard.html", history=records, chart=chart, notes=notes, doctors=doctors, insights=insights)


@app.route('/model')
def model_info():
    return render_template("model_info.html", metrics=metrics, labels={f: label for f, label, *_ in FIELDS.values()})


@app.route('/report/<int:history_id>')
@login_required()
def report(history_id):
    with get_db() as conn:
        sql = "SELECT h.*, u.username FROM history h JOIN users u ON u.id=h.user_id WHERE h.id=?"
        if session["role"] == "admin":
            record = conn.execute(sql, (history_id,)).fetchone()
        elif session["role"] == "doctor":
            record = conn.execute(sql + " AND h.user_id IN (SELECT patient_id FROM care_team WHERE doctor_id=?)",
                                  (history_id, session["user_id"])).fetchone()
        else:
            record = conn.execute(sql + " AND h.user_id=?", (history_id, session["user_id"])).fetchone()

    if not record:
        flash("Report not found!", "danger")
        return redirect(url_for('home'))

    pdf = build_report_pdf(record)
    return send_file(pdf, as_attachment=True, mimetype="application/pdf",
                     download_name=f"GlucoSense_report_{record['date'][:10]}.pdf")
