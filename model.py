"""Train the diabetes model.

Run:  python model.py
Writes model/pipeline.pkl (imputer + scaler + classifier in one object)
and model/metrics.json (shown on the /model page).
"""
import json
from datetime import datetime

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV, calibration_curve
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, confusion_matrix, f1_score,
                             precision_score, recall_score, roc_auc_score, roc_curve)
from sklearn.model_selection import StratifiedKFold, cross_val_predict, cross_val_score, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = ["Pregnancies", "Glucose", "BloodPressure", "SkinThickness",
            "Insulin", "BMI", "DiabetesPedigreeFunction", "Age"]
# In the Pima dataset a 0 in these columns means "not measured", not a real zero.
ZERO_MEANS_MISSING = ["Glucose", "BloodPressure", "SkinThickness", "Insulin", "BMI"]


def load_data(path="data/diabetes.csv"):
    df = pd.read_csv(path)
    df[ZERO_MEANS_MISSING] = df[ZERO_MEANS_MISSING].replace(0, np.nan)
    return df[FEATURES], df["Outcome"]


def candidates():
    def pipe(clf):
        return Pipeline([("impute", SimpleImputer(strategy="median")),
                         ("scale", StandardScaler()),
                         ("clf", clf)])
    return {
        "Logistic Regression": pipe(LogisticRegression(max_iter=1000, class_weight="balanced")),
        "Random Forest": pipe(RandomForestClassifier(n_estimators=300, min_samples_leaf=3,
                                                     class_weight="balanced", random_state=42)),
        "Gradient Boosting": pipe(GradientBoostingClassifier(random_state=42)),
    }


def threshold_row(y_true, proba, t):
    pred = (proba >= t).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, pred).ravel()
    return {"threshold": t, "recall": round(tp / (tp + fn), 3), "precision": round(tp / max(tp + fp, 1), 3),
            "missed": int(fn), "false_alarms": int(fp)}


TARGET_RECALL = 0.80  # screening: catch at least 8 in 10 diabetic patients


def calibrated(pipeline):
    """Same pipeline, but the classifier's probabilities are recalibrated (Platt scaling)
    so that "40% risk" really means about 40 in 100 similar patients have diabetes."""
    clf = pipeline.named_steps["clf"]
    return Pipeline(pipeline.steps[:-1] + [("clf", CalibratedClassifierCV(clf, method="sigmoid", cv=5))])


def choose_threshold(y_true, proba):
    """Highest cut-off that still reaches TARGET_RECALL (fewest false alarms at that recall)."""
    for t in np.arange(0.90, 0.04, -0.01):
        if recall_score(y_true, proba >= t) >= TARGET_RECALL:
            return round(float(t), 2)
    return 0.05


def main():
    X, y = load_data()
    x_train, x_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, stratify=y, random_state=42)

    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
    comparison = {}
    for name, p in candidates().items():
        scores = cross_val_score(p, x_train, y_train, cv=cv, scoring="roc_auc")
        comparison[name] = round(float(scores.mean()), 4)
        print(f"{name:20s} CV ROC-AUC {scores.mean():.3f} ± {scores.std():.3f}")

    best_name = max(comparison, key=comparison.get)
    best = calibrated(candidates()[best_name])
    # The cut-off is chosen on out-of-fold training predictions, so the test set stays untouched.
    oof = cross_val_predict(best, x_train, y_train, cv=cv, method="predict_proba")[:, 1]
    threshold = choose_threshold(y_train, oof)
    best.fit(x_train, y_train)

    proba = best.predict_proba(x_test)[:, 1]
    pred = (proba >= threshold).astype(int)
    base = best.named_steps["clf"].calibrated_classifiers_[0].estimator
    importance = (base.feature_importances_ if hasattr(base, "feature_importances_")
                  else np.abs(base.coef_[0]) / np.abs(base.coef_[0]).sum())

    metrics = {
        "model": best_name,
        "version": datetime.now().strftime("%Y.%m.%d-%H%M"),
        "dataset": "Pima Indians Diabetes (768 records)",
        "calibrated": True,
        "threshold": threshold,
        "target_recall": TARGET_RECALL,
        "cv_roc_auc": comparison,
        "test": {
            "accuracy": round(accuracy_score(y_test, pred), 4),
            "precision": round(precision_score(y_test, pred), 4),
            "recall": round(recall_score(y_test, pred), 4),
            "f1": round(f1_score(y_test, pred), 4),
            "roc_auc": round(roc_auc_score(y_test, proba), 4),
        },
        "confusion_matrix": confusion_matrix(y_test, pred).tolist(),
        "roc_curve": [[round(f, 3), round(t, 3)] for f, t in zip(*roc_curve(y_test, proba)[:2])],
        # Of people given ~X% risk, what share actually had diabetes? Close to the diagonal = trustworthy percentages.
        "calibration": [[round(p, 3), round(t, 3)] for t, p in zip(*calibration_curve(y_test, proba, n_bins=5, strategy="quantile"))],
        "thresholds": [threshold_row(y_test, proba, t) for t in sorted({0.2, 0.3, 0.4, 0.5, 0.6, threshold})],
        "feature_importance": dict(zip(FEATURES, np.round(importance, 4).tolist())),
        "train_size": len(x_train),
        "test_size": len(x_test),
    }

    joblib.dump(best, "model/pipeline.pkl")
    with open("model/metrics.json", "w") as f:
        json.dump(metrics, f, indent=2)
    print(f"Saved calibrated {best_name}, cut-off {threshold:.0%}: test metrics {metrics['test']}")


if __name__ == "__main__":
    main()
