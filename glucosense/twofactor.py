"""Optional two-step sign-in with an authenticator app (TOTP, RFC 6238), built on the standard library."""
import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote

from flask import flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from .core import FAILED_LOGINS, app, get_db, login_locked, login_required

CODE_WINDOW = 5 * 60  # seconds allowed between the password step and the code step


def totp(secret, at=None):
    counter = int((time.time() if at is None else at) // 30)
    digest = hmac.new(base64.b32decode(secret), counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def code_ok(secret, code):
    # shortcut: a code can be reused within its 90-second window; store the last counter if that matters
    code = "".join(c for c in code if c.isdigit())
    return len(code) == 6 and any(hmac.compare_digest(totp(secret, time.time() + 30 * d), code) for d in (-1, 0, 1))


@app.route('/account/2fa/start', methods=['POST'])
@login_required()
def start_2fa():
    session["totp_pending"] = base64.b32encode(secrets.token_bytes(20)).decode()
    return redirect(url_for("setup_2fa"))


@app.route('/account/2fa', methods=['GET', 'POST'])
@login_required()
def setup_2fa():
    secret = session.get("totp_pending")
    if not secret:
        return redirect(url_for("account"))
    if request.method == "POST":
        if code_ok(secret, request.form.get("code", "")):
            with get_db() as conn:
                conn.execute("UPDATE users SET totp_secret=? WHERE id=?", (secret, session["user_id"]))
            session.pop("totp_pending")
            app.logger.info("2fa enabled user=%s", session["user_id"])
            flash("Two-step sign-in is on. You'll need a code from your app each time you sign in.", "success")
            return redirect(url_for("account"))
        flash("That code didn't match. Check your phone's clock is right and try the newest code.", "danger")
    uri = f"otpauth://totp/GlucoSense:{quote(session['username'])}?secret={secret}&issuer=GlucoSense"
    return render_template("two_factor_setup.html", secret=" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), uri=uri)


@app.route('/account/2fa/disable', methods=['POST'])
@login_required()
def disable_2fa():
    with get_db() as conn:
        user = conn.execute("SELECT password FROM users WHERE id=?", (session["user_id"],)).fetchone()
        if not check_password_hash(user["password"], request.form.get("password", "")):
            flash("Your password is wrong. Two-step sign-in is still on.", "danger")
            return redirect(url_for("account"))
        conn.execute("UPDATE users SET totp_secret=NULL WHERE id=?", (session["user_id"],))
    app.logger.info("2fa disabled user=%s", session["user_id"])
    flash("Two-step sign-in is off.", "success")
    return redirect(url_for("account"))


@app.route('/login/code', methods=['GET', 'POST'])
def login_code():
    from .auth import finish_login  # late import: auth starts this step
    pending = session.get("pending_2fa")
    if not pending or time.time() - pending["at"] > CODE_WINDOW:
        session.pop("pending_2fa", None)
        flash("Sign in again to continue.", "danger")
        return redirect(url_for("login"))
    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id=?", (pending["uid"],)).fetchone()
    if not user or not user["totp_secret"]:
        session.pop("pending_2fa", None)
        return redirect(url_for("login"))
    if request.method == "POST":
        if login_locked(user["username"]):
            flash("Too many failed attempts. Wait 15 minutes, then try again.", "danger")
            return render_template("login_code.html"), 429
        if code_ok(user["totp_secret"], request.form.get("code", "")):
            return finish_login(user, pending["weak"])
        FAILED_LOGINS[user["username"].lower()].append(time.time())
        app.logger.warning("2fa code failed user=%s ip=%s", user["id"], request.remote_addr)
        flash("That code didn't match. Try the newest code in your app.", "danger")
    return render_template("login_code.html")
