"""Model loading, input validation, prediction, explanations, risk trend and the food table."""
import json
import joblib

import numpy as np
import pandas as pd

from model import FEATURES, ZERO_MEANS_MISSING

from .core import FIELDS, get_db


# ---------------------------
# MODEL + DATA
# ---------------------------
model = joblib.load("model/pipeline.pkl")
# Training medians from the imputer: the "average patient" each feature is compared against.
baseline = model.named_steps["impute"].statistics_

try:
    metrics = json.load(open("model/metrics.json"))
except FileNotFoundError:
    metrics = None
MODEL_VERSION = (metrics or {}).get("version", "unknown")
# Risk (%) at or above which a result is classed diabetic; chosen during training to catch 80% of cases.
THRESHOLD = round((metrics or {}).get("threshold", 0.5) * 100)


def risk_level(p):
    """'high' at or above the cut-off, 'mid' in the half below it, 'low' otherwise."""
    return "high" if p >= THRESHOLD else ("mid" if p >= THRESHOLD / 2 else "low")


def load_foods(path="data/food.csv"):
    df = pd.read_csv(path)
    num = ["Grams", "Calories", "Protein", "Fat", "Sat.Fat", "Fiber", "Carbs"]
    # The CSV uses "t" for trace amounts and a few thousands separators.
    df[num] = df[num].apply(lambda c: pd.to_numeric(c.astype(str).str.replace(",", ""), errors="coerce")).fillna(0)
    # Drop broken rows: nutrients can't weigh more than the food itself.
    df = df[(df["Grams"] > 0) & (df[["Protein", "Fat", "Carbs"]].sum(axis=1) <= df["Grams"])].copy()
    per100 = 100 / df["Grams"]
    for col in ["Protein", "Fiber", "Sat.Fat"]:
        df[col + "_100g"] = (df[col] * per100).round(1)
    df["NetCarbs_100g"] = ((df["Carbs"] - df["Fiber"]).clip(lower=0) * per100).round(1)
    return df


try:
    food_df = load_foods()
except FileNotFoundError:
    food_df = None
    print("data/food.csv missing; diet page will be empty")


def to_frame(values):
    """Form values -> model input; 0 in a 'not measured' column becomes missing."""
    x = pd.DataFrame([values], columns=FEATURES, dtype=float)
    x[ZERO_MEANS_MISSING] = x[ZERO_MEANS_MISSING].replace(0, np.nan)
    return x


# ============================================================
# EXPLAINABLE AI: per-prediction feature contributions
# ============================================================
def explain_prediction(x):
    """How many percentage points each feature adds to (or removes from) the risk,
    measured by swapping it for the training median and re-predicting."""
    p = model.predict_proba(x)[0, 1]
    variants = pd.concat([x] * len(FEATURES), ignore_index=True)
    for i, f in enumerate(FEATURES):
        variants.loc[i, f] = baseline[i]
    deltas = (p - model.predict_proba(variants)[:, 1]) * 100
    labels = [f[1] for f in FIELDS.values()]
    return sorted(zip(labels, np.round(deltas, 1).tolist()), key=lambda t: -abs(t[1]))


# ============================================================
# FUTURE RISK FORECAST: trend across all of a user's tests
# ============================================================
def future_risk_forecast(user_id):
    with get_db() as conn:
        rows = conn.execute("SELECT glucose, bmi FROM history WHERE user_id=? AND glucose>0 AND bmi>0 ORDER BY id",
                            (user_id,)).fetchall()
    if len(rows) < 3:
        return f"Not enough data yet: {len(rows)} of 3 tests needed for a trend."

    idx = np.arange(len(rows))
    g_slope = np.polyfit(idx, [r["glucose"] for r in rows], 1)[0]
    b_slope = np.polyfit(idx, [r["bmi"] for r in rows], 1)[0]
    if g_slope > 5 or b_slope > 0.5:
        level = "High risk (worsening)"
    elif g_slope > 2 or b_slope > 0.2:
        level = "Moderate risk (slowly rising)"
    else:
        level = "Low risk (stable)"
    return f"{level}: glucose {g_slope:+.1f} mg/dL and BMI {b_slope:+.2f} per test over {len(rows)} tests."


def parse_values(source):
    """Validate the 8 inputs from a form or JSON body. Returns (values, errors)."""
    values, errors = {}, []
    for field, (_, label, lo, hi) in FIELDS.items():
        try:
            v = float(source.get(field, ""))
            if not lo <= v <= hi:
                raise ValueError
            values[field] = v
        except (TypeError, ValueError):
            errors.append(f"{label} must be a number between {lo} and {hi}.")
    return values, errors


def predict(values):
    x = to_frame(list(values.values()))
    probability = round(float(model.predict_proba(x)[0, 1]) * 100, 2)
    return x, probability, "Diabetic" if probability >= THRESHOLD else "Non-Diabetic"
