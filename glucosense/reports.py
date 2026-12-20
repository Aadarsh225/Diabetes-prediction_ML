"""PDF screening report."""
from datetime import datetime
from io import BytesIO


from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from .core import FIELDS
from .ml import THRESHOLD, explain_prediction, metrics, model, risk_level, to_frame


NAVY, TEAL = colors.HexColor("#14213d"), colors.HexColor("#0e7c7b")
RED, AMBER, GREEN, GREY = (colors.HexColor(c) for c in ("#c8102e", "#b77f00", "#2e7d4f", "#5b6b80"))


def header(c, title, right_lines):
    W, H = A4
    c.setFillColor(NAVY)
    c.rect(0, H - 90, W, 90, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(50, H - 50, "GlucoSense")
    c.setFont("Helvetica", 11)
    c.drawString(50, H - 70, title)
    for i, line in enumerate(right_lines):
        c.drawRightString(W - 50, H - 50 - 20 * i, line)


def build_report_pdf(record):
    values = {f: record[f] for f in FIELDS}
    x = to_frame(list(values.values()))
    p = record["probability"] if record["probability"] is not None else round(float(model.predict_proba(x)[0, 1]) * 100, 2)
    explanation = explain_prediction(x)

    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle("GlucoSense screening report")
    W, H = A4
    L, R = 50, W - 50

    header(c, "Diabetes risk screening report",
           [f"Patient: {record['username']}", f"Test date: {record['date']}   Report #{record['id']}"])

    # Risk score
    level, col = {"high": ("High risk", RED), "mid": ("Moderate risk", AMBER), "low": ("Low risk", GREEN)}[risk_level(p)]
    y = H - 160
    c.setFillColor(col)
    c.setFont("Helvetica-Bold", 48)
    c.drawString(L, y, f"{p:.0f}%")
    c.setFont("Helvetica-Bold", 16)
    c.drawString(L + 130, y + 22, f"{level}: classed {record['result'].lower()}")
    c.setFillColor(GREY)
    c.setFont("Helvetica", 10)
    c.drawString(L + 130, y + 6, f"Estimated chance of type-2 diabetes. {THRESHOLD}% and above is classed as diabetic.")

    # Risk strip with marker
    y -= 40
    width = R - L
    zones = ((0, THRESHOLD / 2, "#9bd3b2"), (THRESHOLD / 2, THRESHOLD, "#f1d27a"), (THRESHOLD, 100, "#ec9aa6"))
    for start, end, hexcol in zones:
        c.setFillColor(colors.HexColor(hexcol))
        c.rect(L + width * start / 100, y, width * (end - start) / 100, 12, stroke=0, fill=1)
    mx = L + width * p / 100
    c.setFillColor(NAVY)
    c.rect(mx - 1.5, y - 5, 3, 22, stroke=0, fill=1)
    c.setFillColor(GREY)
    c.setFont("Helvetica", 8)
    for pos, label in ((0, "Low"), (THRESHOLD / 2, "Moderate"), (THRESHOLD, "High")):
        c.drawString(L + width * pos / 100, y - 14, label)

    # Readings table
    y -= 55
    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(L, y, "Readings")
    units = {"glucose": "mg/dL", "bp": "mm Hg", "skin": "mm", "insulin": "uU/mL", "bmi": "kg/m2", "age": "years"}
    y -= 8
    c.setFont("Helvetica", 10.5)
    items = list(FIELDS.items())
    for i, (f, (_, label, *_r)) in enumerate(items):
        col_x = L if i < 4 else L + width / 2
        row_y = y - 20 * (i % 4 + 1)
        v = values[f]
        shown = "not measured" if v == 0 and f in ("glucose", "bp", "skin", "insulin", "bmi") else f"{v:g} {units.get(f, '')}"
        c.setFillColor(GREY)
        c.drawString(col_x, row_y, label)
        c.setFillColor(NAVY)
        c.drawRightString(col_x + width / 2 - 20, row_y, shown)
    y -= 20 * 4 + 35

    # Contributions
    c.setFont("Helvetica-Bold", 13)
    c.drawString(L, y, "What drives this result")
    c.setFont("Helvetica", 9)
    c.setFillColor(GREY)
    c.drawString(L, y - 14, "Percentage points each reading adds to (red) or takes from (green) the risk, versus a typical patient.")
    y -= 36
    biggest = max(abs(v) for _, v in explanation) or 1
    mid = L + 260
    for label, v in explanation:
        c.setFillColor(NAVY)
        c.setFont("Helvetica", 10)
        c.drawString(L, y, label)
        bar = 110 * abs(v) / biggest
        c.setFillColor(RED if v >= 0.05 else GREEN if v <= -0.05 else GREY)
        c.rect(mid if v > 0 else mid - bar, y - 1, bar, 9, stroke=0, fill=1)
        c.drawRightString(R, y, f"{v:+.1f} pts" if abs(v) >= 0.05 else "none")
        y -= 18
    c.setStrokeColor(colors.HexColor("#d5dde6"))
    c.line(mid, y + 10, mid, y + 18 * len(explanation) + 10)

    # Footer
    c.setStrokeColor(colors.HexColor("#d5dde6"))
    c.line(L, 80, R, 80)
    c.setFillColor(GREY)
    c.setFont("Helvetica", 8.5)
    c.drawString(L, 64, "This is a screening estimate from a machine-learning model, not a medical diagnosis. "
                        "Discuss your results with a doctor.")
    c.drawString(L, 52, f"Model: {(metrics or {}).get('model', 'unknown')}, version {record['model_version'] or 'pre-versioning'}. "
                        f"Generated {datetime.now():%Y-%m-%d %H:%M}.")
    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer


def build_visit_summary(username, latest, logs, stats, adherence, medicines, days=30, lab=None):
    """One page to bring to an appointment: the last `days` of glucose, medicines and the latest risk test."""
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle("GlucoSense visit summary")
    W, H = A4
    L, R = 50, W - 50
    now = datetime.now()
    header(c, f"Visit summary, last {days} days", [f"Patient: {username}", f"Prepared {now:%Y-%m-%d}"])

    def heading(y, text):
        c.setFillColor(NAVY)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(L, y, text)

    def line(y, label, value):
        c.setFont("Helvetica", 10.5)
        c.setFillColor(GREY)
        c.drawString(L, y, label)
        c.setFillColor(NAVY)
        c.drawRightString(R, y, value)

    y = H - 130
    heading(y, "Latest risk screening")
    if latest and latest["probability"] is not None:
        p = latest["probability"]
        c.setFillColor({"high": RED, "mid": AMBER, "low": GREEN}[risk_level(p)])
        c.setFont("Helvetica-Bold", 26)
        c.drawString(L, y - 34, f"{p:.0f}%")
        c.setFillColor(GREY)
        c.setFont("Helvetica", 10)
        c.drawString(L + 75, y - 22, f"{latest['result']} on {latest['date'][:10]}. {THRESHOLD}% and above is classed as diabetic.")
        c.drawString(L + 75, y - 36, f"Glucose {latest['glucose']:g} mg/dL, BMI {latest['bmi']:g}, blood pressure {latest['bp']:g} mm Hg.")
    else:
        c.setFillColor(GREY)
        c.setFont("Helvetica", 10.5)
        c.drawString(L, y - 22, "No risk test taken yet.")
    y -= 75

    heading(y, "Glucose readings")
    y -= 22
    if lab:
        line(y, "Latest lab HbA1c", f"{lab['hba1c']}% on {lab['taken_on']}")
        y -= 17
    if stats:
        for label, value in (("Readings", str(stats["count"])), ("Average", f"{stats['mean']} mg/dL"),
                             ("Time in range (70-180 mg/dL)", f"{stats['in_range']}%"),
                             ("Estimated HbA1c (GMI)", f"{stats['gmi']}%"), ("Readings under 70 mg/dL", str(stats["lows"]))):
            line(y, label, value)
            y -= 17
        # dot chart: each reading against the 70-180 target band
        top, h, lo, hi = y - 10, 150, 40, 300
        start = now.timestamp() - days * 86400
        yv = lambda v: top - h + h * (min(max(v, lo), hi) - lo) / (hi - lo)  # noqa: E731
        c.setFillColor(colors.HexColor("#e3f2f1"))
        c.rect(L, yv(70), R - L, yv(180) - yv(70), stroke=0, fill=1)
        c.setStrokeColor(colors.HexColor("#d5dde6"))
        c.rect(L, top - h, R - L, h, stroke=1, fill=0)
        c.setFont("Helvetica", 7.5)
        c.setFillColor(GREY)
        for v in (70, 180, 250):
            c.drawRightString(L - 4, yv(v) - 2, str(v))
        c.drawString(L, top - h - 11, f"{days} days ago")
        c.drawRightString(R, top - h - 11, "today")
        for r in logs:
            t = datetime.strptime(r["taken_at"], "%Y-%m-%d %H:%M").timestamp()
            c.setFillColor(RED if r["value"] < 70 else AMBER if r["value"] > 180 else TEAL)
            c.circle(L + (R - L) * (t - start) / (days * 86400), yv(r["value"]), 2.6, stroke=0, fill=1)
        y = top - h - 40
        # averages by time of day
        groups = {}
        for r in logs:
            groups.setdefault(r["context"], []).append(r["value"])
        for context, vals in sorted(groups.items()):
            line(y, f"{context} ({len(vals)} readings)", f"average {sum(vals) / len(vals):.0f} mg/dL")
            y -= 17
    else:
        c.setFillColor(GREY)
        c.setFont("Helvetica", 10.5)
        c.drawString(L, y, f"No readings logged in the last {days} days.")
    y -= 25

    heading(y, "Medicines")
    y -= 22
    if adherence["percent"] is not None:
        line(y, "Doses marked taken, last 7 days", f"{adherence['taken']} of {adherence['expected']} ({adherence['percent']}%)")
        y -= 17
    for m in medicines[:8]:
        line(y, f"{m['medicine_name']} {m['dosage'] or ''}".strip(),
             f"every day at {m['reminder_time']}" if m["frequency"] == "daily" else f"once, {m['reminder_date']} {m['reminder_time']}")
        y -= 17
    if not medicines:
        c.setFillColor(GREY)
        c.setFont("Helvetica", 10.5)
        c.drawString(L, y, "No medicines recorded.")

    c.setStrokeColor(colors.HexColor("#d5dde6"))
    c.line(L, 70, R, 70)
    c.setFillColor(GREY)
    c.setFont("Helvetica", 8.5)
    c.drawString(L, 54, "Recorded by the patient in GlucoSense. Readings are self-reported and the risk score is a screening estimate, not a diagnosis.")
    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer
