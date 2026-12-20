"""Gemini-powered assistant with conversation memory."""
import os
from datetime import datetime, timedelta

from flask import flash, redirect, render_template, request, session, url_for

from .care import glucose_stats
from .core import app, get_db, login_required


# ============================================================
# CHATBOT (Gemini, with conversation memory and the user's latest result)
# ============================================================
_client = None


def gemini():
    global _client
    if _client is None and os.getenv("GEMINI_API_KEY"):
        from google import genai
        _client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    return _client


CHAT_LIMIT_PER_HOUR = 20
SYSTEM_PROMPT = (
    "You are a friendly diabetes-care assistant inside a diabetes screening app. "
    "Give clear, practical, evidence-based information about diabetes, diet, exercise and medication habits. "
    "You are not a doctor: never diagnose, and tell the user to see a doctor for urgent symptoms or medication changes. "
    "Keep answers short and use simple language."
)


@app.route('/chatbot', methods=['GET', 'POST'])
@login_required()
def chatbot():
    uid = session["user_id"]
    if request.method == "POST":
        msg = request.form.get('message', '').strip()[:1000]
        client = gemini()
        hour_ago = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        with get_db() as conn:
            sent = conn.execute("SELECT COUNT(*) FROM chat_messages WHERE user_id=? AND role='user' AND created_at>=?",
                                (uid, hour_ago)).fetchone()[0]
        if not client:
            flash("Chatbot is not configured: set GEMINI_API_KEY in .env.", "danger")
        elif sent >= CHAT_LIMIT_PER_HOUR:
            flash(f"You've sent {CHAT_LIMIT_PER_HOUR} questions in the last hour. Try again a little later.", "danger")
        elif msg:
            with get_db() as conn:
                past = conn.execute("SELECT role, text FROM chat_messages WHERE user_id=? ORDER BY id DESC LIMIT 10",
                                    (uid,)).fetchall()[::-1]
                last = conn.execute("SELECT result, probability, glucose, bmi FROM history WHERE user_id=? ORDER BY id DESC LIMIT 1",
                                    (uid,)).fetchone()
                logs = conn.execute("SELECT value FROM glucose_logs WHERE user_id=? ORDER BY taken_at DESC LIMIT 14",
                                    (uid,)).fetchall()
            context = SYSTEM_PROMPT
            if logs:
                context += f" Their last {len(logs)} logged glucose readings average {glucose_stats(logs)['mean']} mg/dL."
            if last:
                context += (f" The user's latest screening: {last['result']} "
                            f"(probability {last['probability']}%, glucose {last['glucose']}, BMI {last['bmi']}).")
            contents = [{"role": r["role"], "parts": [{"text": r["text"]}]} for r in past]
            contents.append({"role": "user", "parts": [{"text": msg}]})
            try:
                from google.genai import types
                response = client.models.generate_content(
                    model="gemini-2.5-flash", contents=contents,
                    config=types.GenerateContentConfig(system_instruction=context))
                now = datetime.now().strftime("%Y-%m-%d %H:%M")
                with get_db() as conn:
                    conn.executemany("INSERT INTO chat_messages (user_id, role, text, created_at) VALUES (?,?,?,?)",
                                     [(uid, "user", msg, now), (uid, "model", response.text or "", now)])
            except Exception as e:
                app.logger.exception("Gemini call failed: %s", e)
                flash("The assistant is unavailable right now. Please try again later.", "danger")
        return redirect(url_for('chatbot'))

    with get_db() as conn:
        messages = conn.execute("SELECT role, text FROM chat_messages WHERE user_id=? ORDER BY id",
                                (uid,)).fetchall()
    return render_template("chatbot.html", messages=messages)


@app.route('/chatbot/clear', methods=['POST'])
@login_required()
def clear_chat():
    with get_db() as conn:
        conn.execute("DELETE FROM chat_messages WHERE user_id=?", (session["user_id"],))
    return redirect(url_for('chatbot'))
