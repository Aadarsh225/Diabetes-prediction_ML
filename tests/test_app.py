"""Run from the project root:  python -m unittest discover tests"""
import base64
import io
import os
import shutil
from datetime import datetime, timedelta
import tempfile
import unittest

TMP = tempfile.mkdtemp()
os.environ.update(DATABASE=os.path.join(TMP, "test.db"), ADMIN_PASSWORD="admin-test-pw", SECRET_KEY="test",
                  LOG_FILE=os.path.join(TMP, "test.log"))
os.environ.pop("GEMINI_API_KEY", None)

import app as appmod  # noqa: E402  (env must be set first)
import glucosense.assistant as assistant  # noqa: E402
import glucosense.care as care  # noqa: E402

appmod.app.config.update(TESTING=True, UPLOAD_FOLDER=TMP, CSRF_ENABLED=False)
assistant.gemini = lambda: None  # never call the real API from tests

HEALTHY = dict(pregnancies=1, glucose=85, bp=66, skin=29, insulin=0, bmi=22, dpf=0.2, age=25)
AT_RISK = dict(pregnancies=8, glucose=190, bp=80, skin=35, insulin=0, bmi=40, dpf=1.2, age=55)


def tearDownModule():
    for h in list(appmod.app.logger.handlers):  # release the log file so Windows can delete it
        h.close()
    shutil.rmtree(TMP, ignore_errors=True)


class AppTest(unittest.TestCase):
    _n = 0

    def new_user(self):
        AppTest._n += 1
        c = appmod.app.test_client()
        name = f"user{AppTest._n}"
        c.post("/register", data={"username": name, "password": "password123"})
        r = c.post("/login", data={"username": name, "password": "password123"})
        self.assertEqual(r.status_code, 302)
        return c

    def admin(self):
        c = appmod.app.test_client()
        c.post("/login", data={"username": "admin", "password": "admin-test-pw"})
        return c

    def history(self, client):
        with client.session_transaction() as s:
            uid = s["user_id"]
        with appmod.get_db() as conn:
            return conn.execute("SELECT * FROM history WHERE user_id=? ORDER BY id", (uid,)).fetchall()

    def test_register_rejects_weak_password(self):
        c = appmod.app.test_client()
        r = c.post("/register", data={"username": "weakling", "password": "123"}, follow_redirects=True)
        self.assertIn(b"at least 8", r.data)

    def test_prediction_saved_with_probability_and_explained(self):
        c = self.new_user()
        r = c.post("/index", data=AT_RISK)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"What drives this result", r.data)
        rows = self.history(c)
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0]["probability"], 50)

    def test_invalid_input_is_rejected_not_500(self):
        c = self.new_user()
        r = c.post("/index", data={**HEALTHY, "glucose": "abc", "age": 500})
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Glucose must be", r.data)
        self.assertIn(b"Age must be", r.data)
        self.assertEqual(self.history(c), [])

    def test_explanation_direction(self):
        x = appmod.to_frame(list(AT_RISK.values()))
        contrib = dict(appmod.explain_prediction(x))
        self.assertGreater(contrib["Glucose"], 0)  # very high glucose must push risk up
        healthy = dict(appmod.explain_prediction(appmod.to_frame(list(HEALTHY.values()))))
        self.assertLess(healthy["Glucose"], 0)

    def test_forecast_needs_three_tests_then_detects_rise(self):
        c = self.new_user()
        with c.session_transaction() as s:
            uid = s["user_id"]
        c.post("/index", data=HEALTHY)
        self.assertIn("Not enough data", appmod.future_risk_forecast(uid))
        for g in (120, 160):
            c.post("/index", data={**HEALTHY, "glucose": g})
        self.assertIn("High risk", appmod.future_risk_forecast(uid))

    def test_cannot_download_another_users_report(self):
        a, b = self.new_user(), self.new_user()
        a.post("/index", data=HEALTHY)
        rid = self.history(a)[0]["id"]
        self.assertEqual(a.get(f"/report/{rid}").mimetype, "application/pdf")
        self.assertNotEqual(b.get(f"/report/{rid}").mimetype, "application/pdf")
        self.assertEqual(self.admin().get(f"/report/{rid}").mimetype, "application/pdf")

    def test_prescription_upload_validation_and_privacy(self):
        a, b = self.new_user(), self.new_user()
        bad = a.post("/upload_prescription", data={"visit_date": "2026-01-01", "doctor_note": "x",
                                                   "prescription": (io.BytesIO(b"x"), "evil.exe")},
                     content_type="multipart/form-data", follow_redirects=True)
        self.assertIn(b"PNG, JPG or PDF", bad.data)
        a.post("/upload_prescription", data={"visit_date": "2026-01-01", "doctor_note": "x",
                                             "prescription": (io.BytesIO(b"img"), "../../scan.png")},
               content_type="multipart/form-data")
        with appmod.get_db() as conn:
            p = conn.execute("SELECT * FROM prescriptions ORDER BY id DESC").fetchone()
        self.assertTrue(os.path.abspath(p["file_path"]).startswith(os.path.abspath(TMP)))
        with a.get(f"/prescription_file/{p['id']}") as r:
            self.assertEqual(r.status_code, 200)
        self.assertEqual(b.get(f"/prescription_file/{p['id']}").status_code, 404)

    def test_state_changes_need_post(self):
        c = self.new_user()
        self.assertEqual(c.get("/delete_reminder/1").status_code, 405)
        self.assertEqual(self.admin().get("/admin_delete_user/2").status_code, 405)

    def test_reminder_mark_taken(self):
        c = self.new_user()
        c.post("/reminder", data={"med_name": "Metformin", "dosage": "500mg", "time": "08:00", "date": "2020-01-01"})
        page = c.get("/show_reminder").data
        self.assertIn(b"Overdue", page)
        with appmod.get_db() as conn:
            rid = conn.execute("SELECT id FROM reminders WHERE medicine_name='Metformin' ORDER BY id DESC").fetchone()["id"]
        c.post(f"/reminder/{rid}/taken")
        self.assertIn(b"Taken", c.get("/show_reminder").data)

    def test_admin_delete_cascades_and_protects_admin(self):
        c = self.new_user()
        c.post("/index", data=HEALTHY)
        with c.session_transaction() as s:
            uid = s["user_id"]
        adm = self.admin()
        adm.post(f"/admin_delete_user/{uid}")
        with appmod.get_db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM history WHERE user_id=?", (uid,)).fetchone())
            admin_id = conn.execute("SELECT id FROM users WHERE role='admin'").fetchone()["id"]
        adm.post(f"/admin_delete_user/{admin_id}")
        with appmod.get_db() as conn:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM users WHERE id=?", (admin_id,)).fetchone())

    def test_pages_render(self):
        c = self.new_user()
        for _ in range(2):
            c.post("/index", data=AT_RISK)
        for url in ("/dashboard", "/food", "/model", "/chatbot", "/show_reminder", "/view_prescriptions", "/index", "/lifestyle"):
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertIn(b"low in net carbs", c.get("/food").data)
        r = c.post("/chatbot", data={"message": "hi"}, follow_redirects=True)
        self.assertIn(b"not configured", r.data)
        self.assertEqual(self.admin().get("/admin_dashboard").status_code, 200)

    def test_csrf_token_required_when_enabled(self):
        c = self.new_user()
        appmod.app.config["CSRF_ENABLED"] = True
        try:
            self.assertEqual(c.post("/index", data=HEALTHY).status_code, 400)
            page = c.get("/index").data.decode()
            token = page.split('name="csrf_token" value="')[1].split('"')[0]
            self.assertEqual(c.post("/index", data={**HEALTHY, "csrf_token": token}).status_code, 200)
        finally:
            appmod.app.config["CSRF_ENABLED"] = False

    def test_login_lockout_after_repeated_failures(self):
        c = appmod.app.test_client()
        c.post("/register", data={"username": "locky", "password": "password123"})
        for _ in range(appmod.MAX_FAILS):
            c.post("/login", data={"username": "locky", "password": "wrong-pass"})
        r = c.post("/login", data={"username": "locky", "password": "password123"})
        self.assertEqual(r.status_code, 429)

    def test_change_password(self):
        c = self.new_user()
        with c.session_transaction() as s:
            name = s["username"]
        r = c.post("/account", data={"current": "nope", "new": "newpassword1", "confirm": "newpassword1"})
        self.assertIn(b"current password is wrong", r.data)
        c.post("/account", data={"current": "password123", "new": "newpassword1", "confirm": "newpassword1"})
        c.post("/logout")
        r = c.post("/login", data={"username": name, "password": "newpassword1"})
        self.assertEqual(r.status_code, 302)

    def test_error_pages_use_design(self):
        c = self.new_user()
        r = c.get("/no-such-page")
        self.assertEqual(r.status_code, 404)
        self.assertIn(b"Page not found", r.data)
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")


    # ---------- features added in the third round ----------
    def test_public_pages(self):
        c = appmod.app.test_client()
        self.assertIn(b"Create account", c.get("/").data)
        self.assertIn(b"How the model works", c.get("/model").data)
        h = c.get("/health").get_json()
        self.assertEqual(h["status"], "ok")

    def test_what_if_api(self):
        self.assertEqual(appmod.app.test_client().post("/api/predict", json=HEALTHY).status_code, 302)
        c = self.new_user()
        low = c.post("/api/predict", json=HEALTHY).get_json()
        high = c.post("/api/predict", json=AT_RISK).get_json()
        self.assertLess(low["probability"], high["probability"])
        self.assertEqual(len(high["explanation"]), 8)
        self.assertEqual(c.post("/api/predict", json={**HEALTHY, "bmi": 999}).status_code, 400)
        self.assertEqual(self.history(c), [])  # what-if never saves

    def test_api_accepts_csrf_header(self):
        c = self.new_user()
        appmod.app.config["CSRF_ENABLED"] = True
        try:
            token = c.get("/index").data.decode().split('name="csrf-token" content="')[1].split('"')[0]
            self.assertEqual(c.post("/api/predict", json=HEALTHY).status_code, 400)
            self.assertEqual(c.post("/api/predict", json=HEALTHY, headers={"X-CSRF-Token": token}).status_code, 200)
        finally:
            appmod.app.config["CSRF_ENABLED"] = False

    def test_prediction_records_model_version(self):
        c = self.new_user()
        c.post("/index", data=HEALTHY)
        self.assertEqual(self.history(c)[0]["model_version"], appmod.MODEL_VERSION)

    def test_glucose_flags(self):
        f = appmod.glucose_flag
        self.assertEqual(f(65, "Random"), "low")
        self.assertEqual(f(99, "Fasting"), "ok")
        self.assertEqual(f(110, "Fasting"), "mid")
        self.assertEqual(f(130, "Fasting"), "high")
        self.assertEqual(f(130, "After meal (2 h)"), "ok")
        self.assertEqual(f(210, "After meal (2 h)"), "high")

    def test_glucose_log(self):
        a, b = self.new_user(), self.new_user()
        now = datetime.now()
        for v, mins in ((95, 300), (160, 200), (60, 100)):
            a.post("/glucose", data={"value": v, "context": "Random", "taken_at": (now - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M")})
        bad = a.post("/glucose", data={"value": 5, "context": "Random", "taken_at": now.strftime("%Y-%m-%dT%H:%M")}, follow_redirects=True)
        self.assertIn(b"between 20 and 600", bad.data)
        future = (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        a.post("/glucose", data={"value": 100, "context": "Random", "taken_at": future})
        with appmod.get_db() as conn:
            rows = conn.execute("SELECT * FROM glucose_logs WHERE value IN (95,160,60,100)").fetchall()
        self.assertEqual(len(rows), 3)
        page = a.get("/glucose").data
        self.assertIn(b"105", page)  # mean of 95, 160, 60
        b.post(f"/glucose/{rows[0]['id']}/delete")
        with appmod.get_db() as conn:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM glucose_logs WHERE id=?", (rows[0]["id"],)).fetchone())

    def test_due_reminders_api(self):
        c = self.new_user()
        now = datetime.now()
        for name, when in (("Due", now - timedelta(minutes=5)), ("Old", now - timedelta(days=2)), ("Later", now + timedelta(hours=2))):
            c.post("/reminder", data={"med_name": name, "dosage": "1", "date": when.strftime("%Y-%m-%d"), "time": when.strftime("%H:%M")})
        due = [r["medicine"] for r in c.get("/api/reminders/due").get_json()["due"]]
        self.assertEqual(due, ["Due"])

    def test_pdf_report(self):
        c = self.new_user()
        c.post("/index", data=AT_RISK)
        r = c.get(f"/report/{self.history(c)[0]['id']}")
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertTrue(r.data.startswith(b"%PDF"))


    # ---------- doctor portal, privacy, limits ----------
    def make_doctor(self):
        c = self.new_user()
        with c.session_transaction() as s:
            uid, name = s["user_id"], s["username"]
        self.admin().post(f"/admin/user/{uid}/role", data={"role": "doctor"})
        c.post("/logout")
        c.post("/login", data={"username": name, "password": "password123"})
        return c, uid, name

    def test_doctor_sharing_flow(self):
        doc, doc_id, doc_name = self.make_doctor()
        other_doc, _, _ = self.make_doctor()
        patient = self.new_user()
        patient.post("/index", data=AT_RISK)
        with patient.session_transaction() as s:
            pid = s["user_id"]
        rid = self.history(patient)[0]["id"]

        self.assertEqual(doc.get("/index").status_code, 302)          # doctors don't take tests
        self.assertEqual(doc.get(f"/doctor/patient/{pid}").status_code, 404)  # not shared yet
        r = patient.post("/care/share", data={"doctor": "user1"}, follow_redirects=True)  # a patient, not a doctor
        self.assertIn(b"No doctor called", r.data)

        patient.post("/care/share", data={"doctor": doc_name})
        self.assertIn(b"My patients", doc.get("/doctor").data)
        self.assertEqual(doc.get(f"/doctor/patient/{pid}").status_code, 200)
        self.assertEqual(doc.get(f"/report/{rid}").mimetype, "application/pdf")
        self.assertNotEqual(other_doc.get(f"/report/{rid}").mimetype, "application/pdf")
        self.assertEqual(other_doc.get(f"/doctor/patient/{pid}").status_code, 404)

        doc.post(f"/doctor/patient/{pid}", data={"text": "Cut down on sugary drinks."})
        self.assertIn(b"Cut down on sugary drinks.", patient.get("/dashboard").data)

        patient.post(f"/care/{doc_id}/remove")
        self.assertEqual(doc.get(f"/doctor/patient/{pid}").status_code, 404)

    def test_role_change_and_deletion_apply_to_open_sessions(self):
        doc, doc_id, _ = self.make_doctor()
        self.assertEqual(doc.get("/doctor").status_code, 200)
        self.admin().post(f"/admin/user/{doc_id}/role", data={"role": "user"})
        self.assertEqual(doc.get("/doctor").status_code, 302)   # demoted without signing out
        self.admin().post(f"/admin_delete_user/{doc_id}")
        self.assertEqual(doc.get("/dashboard").status_code, 302)  # deleted account is signed out

    def test_export_my_data(self):
        c = self.new_user()
        c.post("/index", data=HEALTHY)
        r = c.get("/account/export")
        data = r.get_json(force=True)
        self.assertEqual(len(data["tests"]), 1)
        self.assertNotIn("password", data["account"])

    def test_delete_own_account(self):
        c = self.new_user()
        c.post("/index", data=HEALTHY)
        with c.session_transaction() as s:
            uid = s["user_id"]
        c.post("/account/delete", data={"password": "wrong"})
        with appmod.get_db() as conn:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone())
        c.post("/account/delete", data={"password": "password123"})
        with appmod.get_db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone())
            self.assertIsNone(conn.execute("SELECT 1 FROM history WHERE user_id=?", (uid,)).fetchone())

    def test_chat_rate_limit(self):
        c = self.new_user()
        with c.session_transaction() as s:
            uid = s["user_id"]
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        with appmod.get_db() as conn:
            conn.executemany("INSERT INTO chat_messages (user_id, role, text, created_at) VALUES (?, 'user', 'q', ?)",
                             [(uid, now)] * appmod.CHAT_LIMIT_PER_HOUR)
        original = assistant.gemini
        assistant.gemini = lambda: object()  # configured, but must not be called
        try:
            r = c.post("/chatbot", data={"message": "one more"}, follow_redirects=True)
        finally:
            assistant.gemini = original
        self.assertIn(b"in the last hour", r.data)

    def test_form_prefilled_from_last_test(self):
        c = self.new_user()
        c.post("/index", data=AT_RISK)
        page = c.get("/index").data
        self.assertIn(b'value="190"', page)
        self.assertIn(b"filled in from your test", page)

    def test_model_page_has_evaluation(self):
        page = appmod.app.test_client().get("/model").data
        self.assertIn(b"ROC curve", page)
        self.assertIn(b"Choosing the cut-off", page)


    # ---------- daily reminders ----------
    def test_adherence_counts_due_doses_only(self):
        now = datetime(2026, 3, 10, 12, 0)
        daily = {"id": 1, "frequency": "daily", "reminder_date": "2026-03-08", "reminder_time": "08:00", "status": "pending"}
        evening = {"id": 2, "frequency": "daily", "reminder_date": "2026-03-10", "reminder_time": "20:00", "status": "pending"}
        once = {"id": 3, "frequency": "once", "reminder_date": "2026-03-09", "reminder_time": "09:00", "status": "taken"}
        taken = {(1, "2026-03-08"), (1, "2026-03-10")}
        a = care.adherence([daily, evening, once], taken, now)
        # daily: 8th, 9th, 10th due (3), 2 taken; evening not due yet; once: due and taken
        self.assertEqual((a["expected"], a["taken"]), (4, 3))
        self.assertEqual(a["percent"], 75)

    def test_daily_reminder_flow(self):
        c = self.new_user()
        now = datetime.now()
        t = now - timedelta(minutes=1) if now.hour or now.minute else now  # a moment ago, still today
        start = (now - timedelta(days=2)).strftime("%Y-%m-%d")
        c.post("/reminder", data={"med_name": "Insulin glargine", "dosage": "10 units", "date": start,
                                  "time": t.strftime("%H:%M"), "frequency": "daily"})
        page = c.get("/show_reminder").data
        self.assertIn(f"Every day at {t:%H:%M}".encode(), page)
        self.assertIn(b"Overdue", page)
        due = c.get("/api/reminders/due").get_json()["due"]
        self.assertEqual(len(due), 1)
        self.assertTrue(due[0]["key"].endswith(datetime.now().strftime("%Y-%m-%d")))
        c.post(f"/reminder/{due[0]['id']}/taken")
        self.assertIn(b"Taken today", c.get("/show_reminder").data)
        self.assertEqual(c.get("/api/reminders/due").get_json()["due"], [])

    def test_reminder_input_validated(self):
        c = self.new_user()
        r = c.post("/reminder", data={"med_name": "X", "dosage": "1", "date": "31-12-2026", "time": "8am"}, follow_redirects=True)
        self.assertIn(b"valid date and time", r.data)


    # ---------- PWA and admin activity ----------
    def test_pwa_files(self):
        c = appmod.app.test_client()
        with c.get("/sw.js") as sw:
            self.assertEqual(sw.status_code, 200)
            self.assertIn("javascript", sw.mimetype)
        self.assertEqual(c.get("/offline").status_code, 200)
        for url in ("/static/manifest.webmanifest", "/static/icons/icon-512.png"):
            with c.get(url) as r:
                self.assertEqual(r.status_code, 200)

    def test_admin_activity_log(self):
        c = self.new_user()
        c.post("/index", data=HEALTHY)
        self.assertEqual(c.get("/admin/activity").status_code, 302)  # patients can't see it
        page = self.admin().get("/admin/activity")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"prediction user=", page.data)

    def test_user_pages_require_login(self):
        c = appmod.app.test_client()
        for url in ("/index", "/dashboard", "/report/1", "/admin_dashboard"):
            self.assertEqual(c.get(url).status_code, 302, url)

    def test_common_password_rejected_and_weak_login_forced_to_change(self):
        c = appmod.app.test_client()
        r = c.post("/register", data={"username": "common", "password": "admin123"}, follow_redirects=True)
        self.assertIn(b"a common one", r.data)
        # an account created before the rule, with a weak password
        from werkzeug.security import generate_password_hash
        with appmod.get_db() as conn:
            conn.execute("INSERT INTO users (username, password, role) VALUES ('legacy', ?, 'user')",
                         (generate_password_hash("admin123"),))
        c.post("/login", data={"username": "legacy", "password": "admin123"})
        self.assertIn("/account", c.get("/dashboard").headers["Location"])
        c.post("/account", data={"current": "admin123", "new": "a-much-better-pw", "confirm": "a-much-better-pw"})
        self.assertEqual(c.get("/dashboard").status_code, 200)

    def test_prediction_uses_learned_cutoff(self):
        from glucosense.ml import THRESHOLD, predict, risk_level
        self.assertTrue(5 <= THRESHOLD <= 90)
        self.assertEqual(risk_level(THRESHOLD), "high")
        self.assertEqual(risk_level(THRESHOLD - 0.1), "mid")
        self.assertEqual(risk_level(THRESHOLD / 2 - 0.1), "low")
        for vals in (HEALTHY, AT_RISK):
            _, p, label = predict({k: float(v) for k, v in vals.items()})
            self.assertEqual(label, "Diabetic" if p >= THRESHOLD else "Non-Diabetic")

    def test_week_insights(self):
        c = self.new_user()
        with c.session_transaction() as s:
            uid = s["user_id"]
        now = datetime.now()
        with appmod.get_db() as conn:
            for days, v in ((1, 150), (2, 60), (9, 120)):
                conn.execute("INSERT INTO glucose_logs (user_id, value, context, taken_at) VALUES (?,?,?,?)",
                             (uid, v, "Random", (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M")))
        notes = care.week_insights(uid, (now - timedelta(days=100)).strftime("%Y-%m-%d"), now)
        self.assertIn("averaging 105 mg/dL, 15 lower than the week before", notes[0])
        self.assertIn("1 reading was below 70", notes[1])
        self.assertIn("100 days ago", notes[-1])
        self.assertIn(b"This week", c.get("/dashboard").data)

    def test_admin_user_search(self):
        self.new_user()
        a = self.admin()
        r = a.get("/admin_dashboard?q=zzz-nobody")
        self.assertIn(b"No users match", r.data)
        self.assertIn(b"user1", a.get("/admin_dashboard?q=USER").data)

    def test_results_from_older_model_are_marked(self):
        c = self.new_user()
        c.post("/index", data=HEALTHY)
        self.assertNotIn(b"earlier model", c.get("/dashboard").data)
        with appmod.get_db() as conn:
            conn.execute("UPDATE history SET model_version=NULL WHERE id=?", (self.history(c)[0]["id"],))
        self.assertIn(b"earlier model", c.get("/dashboard").data)

    def test_patient_doctor_messages_and_alerts(self):
        doc, doc_id, doc_name = self.make_doctor()
        p = self.new_user()
        with p.session_transaction() as s:
            pid = s["user_id"]
        self.assertEqual(p.post("/care/message", data={"doctor": doc_id, "text": "hi"}).status_code, 404)  # not linked
        p.post("/care/share", data={"doctor": doc_name})
        p.post("/care/message", data={"doctor": doc_id, "text": "Felt shaky after lunch."})
        p.post("/glucose", data={"value": 60, "context": "Random",
                                 "taken_at": (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")})
        home = doc.get("/doctor").data
        self.assertIn(b"1 new message", home)
        self.assertIn(b"1 low this week", home)
        self.assertIn(b"needs attention", home)
        self.assertIn(b"Felt shaky after lunch.", doc.get(f"/doctor/patient/{pid}").data)
        doc.post(f"/doctor/patient/{pid}", data={"text": "Have a snack and recheck in 15 minutes."})
        self.assertNotIn(b"new message", doc.get("/doctor").data)  # answered
        dash = p.get("/dashboard").data
        self.assertIn(b"Have a snack", dash)
        self.assertIn(b"You to " + doc_name.encode(), dash)

    def test_visit_summary_pdf(self):
        doc, _, doc_name = self.make_doctor()
        p = self.new_user()
        with p.session_transaction() as s:
            pid = s["user_id"]
        p.post("/index", data=AT_RISK)
        p.post("/glucose", data={"value": 140, "context": "Fasting",
                                 "taken_at": (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")})
        p.post("/reminder", data={"med_name": "Metformin", "dosage": "500 mg", "date": "2026-01-01", "time": "08:00",
                                  "frequency": "daily"})
        r = p.get("/visit-summary")
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertEqual(self.new_user().get("/visit-summary").mimetype, "application/pdf")  # empty account works too
        self.assertEqual(doc.get(f"/visit-summary?patient={pid}").status_code, 404)
        p.post("/care/share", data={"doctor": doc_name})
        self.assertEqual(doc.get(f"/visit-summary?patient={pid}").mimetype, "application/pdf")

    def test_admin_password_reset_forces_change(self):
        import re
        p = self.new_user()
        with p.session_transaction() as s:
            uid, name = s["user_id"], s["username"]
        r = self.admin().post(f"/admin/user/{uid}/reset-password", follow_redirects=True)
        temp = re.search(rb"Temporary password for \w+: ([\w-]+)", r.data).group(1).decode()
        c = appmod.app.test_client()
        self.assertEqual(c.post("/login", data={"username": name, "password": "password123"}).status_code, 200)  # old one is gone
        self.assertIn("/account", c.post("/login", data={"username": name, "password": temp}).headers["Location"])
        self.assertIn("/account", c.get("/dashboard").headers["Location"])
        r = c.post("/account", data={"current": temp, "new": temp, "confirm": temp}, follow_redirects=True)
        self.assertIn(b"different from the current one", r.data)
        c.post("/account", data={"current": temp, "new": "brand-new-pw-1", "confirm": "brand-new-pw-1"})
        self.assertEqual(c.get("/dashboard").status_code, 200)
        c.post("/logout")
        self.assertIn("/index", c.post("/login", data={"username": name, "password": "brand-new-pw-1"}).headers["Location"])
        self.assertEqual(self.admin().post("/admin/user/1/reset-password").status_code, 404)  # not for admins

    def test_follow_up_dates(self):
        doc, _, doc_name = self.make_doctor()
        p = self.new_user()
        with p.session_transaction() as s:
            pid = s["user_id"]
        self.assertEqual(doc.post(f"/doctor/patient/{pid}/follow-up", data={"next_visit": "2030-01-01"}).status_code, 404)
        p.post("/care/share", data={"doctor": doc_name})
        doc.post(f"/doctor/patient/{pid}/follow-up", data={"next_visit": "2030-01-15"})
        self.assertIn(b"2030-01-15 with " + doc_name.encode(), p.get("/dashboard").data)
        doc.post(f"/doctor/patient/{pid}/follow-up", data={"next_visit": "2020-01-15"})
        self.assertIn(b"follow-up overdue", doc.get("/doctor").data)
        doc.post(f"/doctor/patient/{pid}/follow-up", data={"next_visit": ""})
        self.assertNotIn(b"Next check-up", p.get("/dashboard").data)

    def test_lab_hba1c(self):
        p = self.new_user()
        self.assertIn(b"between 3 and 20", p.post("/lab", data={"hba1c": "45", "taken_on": "2026-01-01"},
                                                  follow_redirects=True).data)
        p.post("/lab", data={"hba1c": "6.8", "taken_on": "2026-01-01"})
        page = p.get("/glucose").data
        self.assertIn(b"6.8%", page)
        with appmod.get_db() as conn:
            lid = conn.execute("SELECT id FROM lab_results ORDER BY id DESC").fetchone()["id"]
        self.new_user().post(f"/lab/{lid}/delete")  # someone else can't delete it
        self.assertIn(b"6.8%", p.get("/glucose").data)
        self.assertEqual(p.get("/visit-summary").mimetype, "application/pdf")
        p.post(f"/lab/{lid}/delete")
        self.assertNotIn(b"6.8%", p.get("/glucose").data)

    def test_lifestyle_log_and_insights(self):
        p = self.new_user()
        with p.session_transaction() as s:
            uid = s["user_id"]
        today = datetime.now()
        day = lambda n: (today - timedelta(days=n)).strftime("%Y-%m-%d")  # noqa: E731
        self.assertIn(b"Check the values", p.post("/lifestyle", data={"type": "weight", "kg": "999", "taken_on": day(0)},
                                                  follow_redirects=True).data)
        p.post("/lifestyle", data={"type": "weight", "kg": "82.5", "taken_on": day(20)})
        p.post("/lifestyle", data={"type": "weight", "kg": "81", "taken_on": day(1)})
        for n, m in ((1, 40), (3, 30)):
            p.post("/lifestyle", data={"type": "activity", "kind": "Walking", "minutes": m, "taken_on": day(n)})
        p.post("/lifestyle", data={"type": "activity", "kind": "Walking", "minutes": 60, "taken_on": day(10)})  # not this week
        page = p.get("/lifestyle").data
        self.assertIn(b"70 min", page)
        self.assertIn(b"-1.5 kg", page)
        notes = " ".join(care.week_insights(uid, None, today))
        self.assertIn("active for 70 minutes, 80 short", notes)
        self.assertIn("down 1.5 kg", notes)
        with appmod.get_db() as conn:
            wid = conn.execute("SELECT id FROM weight_logs WHERE user_id=? ORDER BY id DESC", (uid,)).fetchone()["id"]
        self.new_user().post(f"/lifestyle/weight/{wid}/delete")  # not theirs
        p.post(f"/lifestyle/weight/{wid}/delete")
        self.assertNotIn(b"-1.5 kg", p.get("/lifestyle").data)

    def test_low_and_very_high_readings_give_guidance(self):
        p = self.new_user()
        now = datetime.now().strftime("%Y-%m-%dT%H:%M")
        r = p.post("/glucose", data={"value": 50, "context": "Random", "taken_at": now}, follow_redirects=True)
        self.assertIn(b"serious low", r.data)
        self.assertIn(b"15 g of fast-acting sugar", r.data)
        r = p.post("/glucose", data={"value": 320, "context": "Random", "taken_at": now}, follow_redirects=True)
        self.assertIn(b"Very high reading", r.data)
        r = p.post("/glucose", data={"value": 110, "context": "Random", "taken_at": now}, follow_redirects=True)
        self.assertNotIn(b"Very high reading", r.data)

    def test_idle_sign_out(self):
        p = self.new_user()
        self.assertEqual(p.get("/dashboard").status_code, 200)
        with p.session_transaction() as s:
            s["seen"] -= 31 * 60
        self.assertEqual(p.get("/api/reminders/due").status_code, 302)  # polling doesn't keep it alive
        r = p.get("/dashboard", follow_redirects=True)
        self.assertIn(b"Sign in", r.data)

    def test_totp_matches_rfc6238_vector(self):
        from glucosense.twofactor import totp
        secret = base64.b32encode(b"12345678901234567890").decode()  # RFC 6238 test key (SHA-1)
        self.assertEqual(totp(secret, 59), "287082")
        self.assertEqual(totp(secret, 1111111109), "081804")

    def test_two_step_sign_in(self):
        from glucosense.twofactor import totp
        p = self.new_user()
        with p.session_transaction() as s:
            name = s["username"]
        p.post("/account/2fa/start")
        with p.session_transaction() as s:
            secret = s["totp_pending"]
        self.assertIn(b"didn&#39;t match", p.post("/account/2fa", data={"code": "000000"}, follow_redirects=True).data)
        p.post("/account/2fa", data={"code": totp(secret)})
        self.assertIn(b"Turn off two-step sign-in", p.get("/account").data)

        c = appmod.app.test_client()
        r = c.post("/login", data={"username": name, "password": "password123"})
        self.assertIn("/login/code", r.headers["Location"])
        self.assertEqual(c.get("/dashboard").status_code, 302)  # password alone isn't enough
        c.post("/login/code", data={"code": "123456" if totp(secret) != "123456" else "654321"})
        self.assertEqual(c.get("/dashboard").status_code, 302)
        self.assertIn("/index", c.post("/login/code", data={"code": totp(secret)}).headers["Location"])
        self.assertEqual(c.get("/dashboard").status_code, 200)

        p.post("/account/2fa/disable", data={"password": "wrong-password"})
        self.assertIn(b"Turn off two-step sign-in", p.get("/account").data)
        p.post("/account/2fa/disable", data={"password": "password123"})
        self.assertIn("/index", appmod.app.test_client().post("/login", data={"username": name, "password": "password123"})
                      .headers["Location"])

    def test_unread_message_badges(self):
        doc, doc_id, doc_name = self.make_doctor()
        p = self.new_user()
        with p.session_transaction() as s:
            pid = s["user_id"]
        p.post("/care/share", data={"doctor": doc_name})
        p.post("/care/message", data={"doctor": doc_id, "text": "Question about my dose"})
        self.assertIn(b'class="badge">1', doc.get("/doctor").data)
        doc.get(f"/doctor/patient/{pid}")  # reading it clears the badge
        self.assertNotIn(b'class="badge"', doc.get("/doctor").data)
        doc.post(f"/doctor/patient/{pid}", data={"text": "Take it with food."})
        self.assertIn(b'class="badge">1', p.get("/glucose").data)
        p.get("/dashboard")
        self.assertNotIn(b'class="badge"', p.get("/glucose").data)

    def test_glucose_filters(self):
        p = self.new_user()
        for days, v, ctx in ((2, 101, "Fasting"), (3, 199, "Bedtime"), (60, 222, "Fasting")):
            p.post("/glucose", data={"value": v, "context": ctx,
                                     "taken_at": (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")})
        page = p.get("/glucose").data
        self.assertIn(b"199", page)
        self.assertNotIn(b"222", page)  # default is the last 30 days
        self.assertIn(b"222", p.get("/glucose?days=90").data)
        page = p.get("/glucose?days=0&context=Fasting").data
        self.assertIn(b"222", page)
        self.assertNotIn(b">199<", page)
        self.assertIn(b"No readings match", p.get("/glucose?days=7&context=Random").data)
        self.assertEqual(p.get("/glucose?days=12345&context=<x>").status_code, 200)  # bad values fall back

    def test_glucose_csv_export_permissions(self):
        doc, _, doc_name = self.make_doctor()
        p = self.new_user()
        with p.session_transaction() as s:
            pid = s["user_id"]
        p.post("/glucose", data={"value": 65, "context": "Fasting", "taken_at": "2026-01-02T08:00", "note": "=HYPERLINK(1)"})
        r = p.get("/glucose/export.csv")
        self.assertEqual(r.mimetype, "text/csv")
        self.assertIn("2026-01-02 08:00,65.0,Fasting,low,'=HYPERLINK(1)", r.get_data(as_text=True))
        self.assertEqual(doc.get(f"/glucose/export.csv?patient={pid}").status_code, 404)   # not shared
        p.post("/care/share", data={"doctor": doc_name})
        self.assertIn(b"65.0", doc.get(f"/glucose/export.csv?patient={pid}").data)
        self.assertEqual(self.new_user().get(f"/glucose/export.csv?patient={pid}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
