# Diabetes Risk Prediction & Care System

A Flask web app that screens for type-2 diabetes risk with a machine-learning model, explains each
prediction, tracks a patient's results over time, and supports day-to-day care (diet plan, medicine
reminders, prescriptions, an AI assistant).

## Features
| Area | What it does |
|---|---|
| **ML pipeline** (`model.py`) | Treats impossible zeros in the Pima dataset as missing (median imputation), compares Logistic Regression, Random Forest and Gradient Boosting by 5-fold cross-validated ROC-AUC, and saves the winner as one sklearn `Pipeline`. The probabilities are calibrated (sigmoid), and the diabetic cut-off is learned from out-of-fold training predictions as the highest one that still catches 80 % of diabetic patients (currently 28 %). Every page, chart and the PDF read that one stored cut-off. |
| **Explainable AI** | For each prediction, shows how many percentage points each feature adds to or removes from the risk, measured against the training-median patient. |
| **Model transparency** (`/model`, public) | Accuracy, precision, recall, F1, ROC-AUC, confusion matrix, model comparison, feature importance, ROC curve, a calibration chart (are the percentages trustworthy?) and a table showing what changes at different cut-offs. |
| **Risk trend forecast** | Fits a linear trend to glucose and BMI across all of a user's tests. |
| **What-if simulator** | Sliders on the result page re-run the model through `/api/predict` to show how changing glucose, BMI, blood pressure or age would change the risk. Nothing is saved. |
| **Glucose log** | Daily meter readings, colour-coded by ADA ranges. Shows the 30-day average, time in range (70–180 mg/dL) and estimated HbA1c (GMI), with a chart of the target band. Readings download as CSV, for the patient and for any doctor they share with. |
| **Dashboard** | A "This week" summary in plain language (glucose average against the week before, low readings, doses taken, a nudge when the last test is over 90 days old), history with a trend chart of glucose and risk, and a designed PDF report for each test (risk bar, readings, the reasons behind the result, model version). |
| **Diet plan** | Built from `data/food.csv`, normalised per 100 g: low net carbs and high fibre/protein for diabetic results. |
| **Reminders** | One-off or daily medicines, with overdue detection, a "mark taken" action, a 7-day adherence score and browser notifications. |
| **Prescriptions** | PNG/JPG/PDF uploads, stored privately and served only to their owner. |
| **AI assistant** | Gemini chat with conversation memory and the user's latest result as context. |
| **Admin panel** | Usage statistics, user search by username, charts of tests per day and how risk is spread, and deleting a user removes all of that user's data. |
| **Doctor portal** | The admin can make any account a doctor. Patients share their data with a doctor by username and can stop at any time. Doctors see their patients ranked by risk, with trends, glucose readings and PDF reports, and leave notes that appear on the patient's dashboard. |
| **Doctor messages** | Patients and their doctors message each other from the dashboard and the patient page. A doctor sees which messages are still waiting for a reply. |
| **Doctor alerts** | The doctor's patient list puts first anyone with a reading under 70 or over 250 mg/dL this week, or a message waiting. |
| **Visit summary PDF** | One page to bring to an appointment: latest risk test, 30 days of glucose (stats, a dot chart against the target band, averages by time of day) and medicines with doses taken. Doctors can download it for patients who share with them. |
| **Follow-up dates** | A doctor sets each patient's next check-up. Patients see it on their dashboard, and overdue follow-ups are flagged on the doctor's list. |
| **Lab HbA1c** | Patients record lab HbA1c results, colour-coded by ADA ranges, next to the estimate from their meter readings. Shown to their doctor and in the visit summary. |
| **Password reset** | The admin can give a locked-out user a one-time temporary password, which must be replaced at the next sign-in. The temporary password is shown once and never logged. |
| **Weight & activity** | Log weight and exercise. Shows progress towards 150 active minutes a week and a weight trend chart, and both feed the dashboard's "This week" summary. |
| **Safety guidance** | Saving a reading under 70 mg/dL shows the 15-15 rule for treating a low; a reading of 300 or more shows when to contact a doctor. |
| **Message badges** | The menu shows how many doctor messages are unread, for patients and for doctors. Opening the conversation clears it. |
| **Glucose filters** | Show the last 7, 30 or 90 days or all time, and one time of day (fasting, after meals, bedtime); stats and chart follow the filter. |
| **Privacy controls** | Download all your data as JSON, or delete your account and everything in it. |
| **Faster test entry** | The form is pre-filled from your last test, and a built-in calculator works out BMI from height and weight. |
| **Installable app** | A web app manifest and service worker let users add GlucoSense to a phone's home screen. Static files are cached; personal pages never are, and an offline page shows when there is no connection. |
| **Activity log** | Admins can see recent sign-ins, failed sign-ins, predictions and admin actions. Health values are never logged. |
| **Public site** | A landing page and a public model report, so the app can be shown without an account. |

## Security
- Passwords are hashed and must be at least 8 characters and not a common password. An account that signs in with a weak password (including the default admin) has to change it before it can use the app.
- Roles (patient, doctor, admin) are re-checked on every request, so a role change or deletion takes effect immediately.
- The assistant is limited to 20 questions per user per hour.
- Optional two-step sign-in with any authenticator app (TOTP, RFC 6238, standard library only). Wrong codes count towards the lockout. An admin password reset also turns it off, for users who lose their phone.
- After 5 failed sign-ins, the account is locked for 15 minutes.
- Users are signed out after 30 minutes without activity (`IDLE_MINUTES`). Background reminder checks don't count as activity.
- Every form carries a CSRF token, and every action that changes data uses POST.
- Users can only open their own reports and files. Uploads are type-checked, size-limited and stored outside `/static`.
- Inputs are range-checked.
- Secrets come from `.env`. If `SECRET_KEY` is not set, a random key is created once in `instance/secret_key`, so sign-ins survive restarts. Keep that file private.
- Responses send the security headers `nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy`.

## Design
GlucoSense uses one stylesheet (`static/css/style.css`) and one layout (`templates/base.html`).
The typeface is Atkinson Hyperlegible, designed for low-vision readers.
Red and amber are used only to show risk. Pages work on phones, have visible keyboard focus,
and respect the reduced-motion setting. A dark theme follows the device setting.

## Run
```bash
python -m venv venv && venv\Scripts\activate      # Windows
pip install -r requirements.txt
copy .env.example .env                              # then edit the values
python model.py                                     # train the model (writes model/pipeline.pkl, model/metrics.json)
python app.py                                       # development server: http://127.0.0.1:5000
waitress-serve --port=8000 app:app                  # production server: http://127.0.0.1:8000
python -m unittest discover tests                   # run the tests
```
If `ADMIN_PASSWORD` is not set when the database is first created, a random admin password is printed once.

### Docker
```bash
docker build -t glucosense .
docker run -p 8000:8000 --env-file .env -e DATABASE=/app/data-store/users.db \
  -v glucosense-data:/app/data-store -v glucosense-uploads:/app/uploads glucosense
```
`/health` reports the server and model version; Docker uses it as a health check. GitHub Actions runs the tests on every push (`.github/workflows/tests.yml`).

## API
| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/predict` | JSON with the 8 readings, returns `probability`, `result` and `explanation`. Requires sign-in and an `X-CSRF-Token` header. |
| `GET` | `/api/reminders/due` | Pending reminders that fell due in the last 12 hours. |
| `GET` | `/health` | Server status and model version. |

## Project layout
```
app.py                  entry point (python app.py / waitress-serve app:app)
model.py                training: compares 3 models, saves pipeline + metrics (ROC, calibration, cut-offs)
glucosense/
  core.py               Flask app, config, database + migrations, auth helpers, CSRF, error pages
  ml.py                 model loading, input validation, prediction, explanations, risk trend, food table
  auth.py               landing page, sign-up/in, account, sharing with a doctor, data export, PWA routes
  screening.py          risk test, what-if API, results dashboard, model page, PDF download
  care.py               prescriptions, reminders + adherence, glucose log, diet plan
  doctor.py             doctor portal
  admin.py              admin overview, roles, user deletion, activity log
  assistant.py          Gemini assistant with rate limit
  reports.py            PDF report
templates/              Jinja pages, all extending base.html
static/                 CSS, JS (reminder alerts, service worker), bundled Chart.js and fonts, icons, manifest
tests/test_app.py       unittest suite (36 tests)
```

## Model results (held-out 20 %)
Logistic Regression was selected (CV ROC-AUC 0.84).
After calibration the cut-off is 28 % (target recall 80 %): test accuracy 71 %, precision 56 %, recall 81 %, ROC-AUC 0.81.
Missing a diabetic patient costs more than a follow-up test, so the cut-off favours recall.

> This is a screening estimate from a machine-learning model, not a medical diagnosis.
