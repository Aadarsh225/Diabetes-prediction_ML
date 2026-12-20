"""Weight and physical activity log."""
from datetime import datetime, timedelta

from flask import flash, redirect, render_template, request, session, url_for

from .core import app, get_db, login_required

ACTIVITY_GOAL = 150  # minutes a week: WHO and ADA advice for adults
ACTIVITY_KINDS = ("Walking", "Cycling", "Swimming", "Yoga", "Strength training", "Sport", "Other")


def week_activity(uid, now=None):
    """Minutes of activity in the last 7 days, today included."""
    since = ((now or datetime.now()) - timedelta(days=6)).strftime("%Y-%m-%d")
    with get_db() as conn:
        return conn.execute("SELECT IFNULL(SUM(minutes), 0) AS m FROM activity_logs WHERE user_id=? AND taken_on>=?",
                            (uid, since)).fetchone()["m"]


def parse_day(text):
    day = datetime.strptime(text, "%Y-%m-%d")
    if day > datetime.now():
        raise ValueError
    return day.strftime("%Y-%m-%d")


@app.route('/lifestyle', methods=['GET', 'POST'])
@login_required('user')
def lifestyle():
    uid = session["user_id"]
    if request.method == "POST":
        try:
            day = parse_day(request.form.get("taken_on", ""))
            if request.form.get("type") == "weight":
                kg = float(request.form.get("kg", ""))
                if not 20 <= kg <= 350:
                    raise ValueError
                sql, args, done = "INSERT INTO weight_logs (user_id, kg, taken_on) VALUES (?,?,?)", (uid, round(kg, 1), day), "Weight saved."
            else:
                minutes, kind = int(request.form.get("minutes", "")), request.form.get("kind", "")
                if not 1 <= minutes <= 600 or kind not in ACTIVITY_KINDS:
                    raise ValueError
                sql, args, done = ("INSERT INTO activity_logs (user_id, minutes, kind, taken_on) VALUES (?,?,?,?)",
                                   (uid, minutes, kind, day), "Activity saved.")
        except ValueError:
            flash("Check the values: weight 20–350 kg, activity 1–600 minutes, and a date that isn't in the future.", "danger")
            return redirect(url_for("lifestyle"))
        with get_db() as conn:
            conn.execute(sql, args)
        flash(done, "success")
        return redirect(url_for("lifestyle"))

    with get_db() as conn:
        weights = conn.execute("SELECT * FROM weight_logs WHERE user_id=? ORDER BY taken_on DESC, id DESC", (uid,)).fetchall()
        activity = conn.execute("SELECT * FROM activity_logs WHERE user_id=? ORDER BY taken_on DESC, id DESC LIMIT 30",
                                (uid,)).fetchall()
    return render_template("lifestyle.html", weights=weights, activity=activity, week=week_activity(uid),
                           goal=ACTIVITY_GOAL, kinds=ACTIVITY_KINDS, today=datetime.now().strftime("%Y-%m-%d"),
                           chart=[{"x": w["taken_on"], "y": w["kg"]} for w in reversed(weights)])


@app.route('/lifestyle/<kind>/<int:rid>/delete', methods=['POST'])
@login_required('user')
def delete_lifestyle(kind, rid):
    table = {"weight": "weight_logs", "activity": "activity_logs"}.get(kind)
    if table:
        with get_db() as conn:
            conn.execute(f"DELETE FROM {table} WHERE id=? AND user_id=?", (rid, session["user_id"]))
        flash("Entry deleted.", "success")
    return redirect(url_for("lifestyle"))
