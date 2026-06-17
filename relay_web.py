"""Garage door relay web interface.

Hardened version: env-based config, CSRF, rate limiting, security headers,
served by waitress behind lighttpd on 127.0.0.1:6798.
"""
import os
import hmac
import time
import threading
import hashlib
from pathlib import Path

from dotenv import dotenv_values
from flask import (Flask, render_template, request, redirect,
                   url_for, session, make_response, abort)
from waitress import serve

# RPi.GPIO is only available on the Pi. Import lazily so the script can be
# linted/syntax-checked on other machines.
try:
    import RPi.GPIO as GPIO
    ON_PI = True
except (ImportError, RuntimeError):
    ON_PI = False
    GPIO = None

ENV_PATH = Path("/opt/relay_web/.env")
_env = dotenv_values(ENV_PATH)
CORRECT_PASSWORD = _env.get("GARAGE_PASSWORD")
FLASK_SECRET_KEY = _env.get("FLASK_SECRET_KEY")
if not CORRECT_PASSWORD or not FLASK_SECRET_KEY:
    raise SystemExit("Missing GARAGE_PASSWORD or FLASK_SECRET_KEY in .env")

RELAY_PIN = 18

# Setup GPIO before the app starts handling requests.
if ON_PI:
    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(RELAY_PIN, GPIO.OUT)
    GPIO.output(RELAY_PIN, GPIO.HIGH)  # active-low relay, HIGH = off

app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY
app.config.update(
    SESSION_COOKIE_SECURE=True,    # requires HTTPS (lighttpd serves HTTPS)
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=3600,  # 1h
)

# ---- CSRF ----
def _csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = os.urandom(32).hex()
    return session["_csrf"]

app.jinja_env.globals["csrf_token"] = _csrf_token

@app.after_request
def _security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    )
    return resp

# ---- Rate limiting (per-IP, in-memory, simple) ----
_LOGIN_ATTEMPTS = {}  # ip -> [timestamps]
_LOGIN_WINDOW = 300    # seconds
_LOGIN_MAX = 5         # attempts per window
_LOGIN_LOCKOUT = 900   # 15 min lockout after limit
_lockouts = {}         # ip -> lockout_until_epoch

def _client_ip():
    # Behind lighttpd; X-Forwarded-For set by lighttpd (only for 127.0.0.1 calls)
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"

def _check_rate_limit():
    ip = _client_ip()
    now = time.time()
    if ip in _lockouts and _lockouts[ip] > now:
        return False
    attempts = [t for t in _LOGIN_ATTEMPTS.get(ip, []) if t > now - _LOGIN_WINDOW]
    if len(attempts) >= _LOGIN_MAX:
        _lockouts[ip] = now + _LOGIN_LOCKOUT
        return False
    return True

def _record_attempt(success):
    ip = _client_ip()
    now = time.time()
    if success:
        _LOGIN_ATTEMPTS.pop(ip, None)
        _lockouts.pop(ip, None)
    else:
        _LOGIN_ATTEMPTS.setdefault(ip, []).append(now)

# ---- Relay ----
def activate_relay():
    print(f"[relay] thread started, ON_PI={ON_PI}", flush=True)
    if not ON_PI:
        print("[relay] ON_PI False, returning", flush=True)
        return
    try:
        print(f"[relay] pin {RELAY_PIN} before: {GPIO.input(RELAY_PIN)}", flush=True)
        print("[relay] setting pin LOW (relay ON)", flush=True)
        GPIO.output(RELAY_PIN, GPIO.LOW)
        time.sleep(1)
        print("[relay] setting pin HIGH (relay OFF)", flush=True)
        GPIO.output(RELAY_PIN, GPIO.HIGH)
        print(f"[relay] pin {RELAY_PIN} after: {GPIO.input(RELAY_PIN)}", flush=True)
        print("[relay] done", flush=True)
    except Exception as e:
        print(f"[relay] ERROR: {e!r}", flush=True)

# Constant-time password compare to avoid timing attacks
def _pw_ok(submitted: str) -> bool:
    return hmac.compare_digest(submitted or "", CORRECT_PASSWORD)

# ---- Routes ----
@app.route("/", methods=["GET", "POST"])
def login():
    if not _check_rate_limit():
        return make_response(render_template("login.html", error="Too many attempts. Try again later."), 429)
    if request.method == "POST":
        submitted = request.form.get("password", "")
        csrf = request.form.get("csrf_token", "")
        if not hmac.compare_digest(csrf, session.get("_csrf", "")):
            _record_attempt(False)
            abort(403)
        if _pw_ok(submitted):
            _record_attempt(True)
            session.clear()
            session["authenticated"] = True
            session.permanent = True
            return redirect(url_for("control"))
        _record_attempt(False)
        return render_template("login.html", error="Incorrect password"), 401
    return render_template("login.html")

@app.route("/control")
def control():
    if not session.get("authenticated"):
        return redirect(url_for("login"))
    return render_template("index.html")

@app.route("/trigger", methods=["POST"])
def trigger():
    print(f"[trigger] hit at {time.time()}, auth={session.get('authenticated')}, ON_PI={ON_PI}", flush=True)
    if not session.get("authenticated"):
        print("[trigger] not authenticated, 403", flush=True)
        abort(403)
    # CSRF check: either header (X-CSRF-Token) or form field (csrf_token)
    header_token = request.headers.get("X-CSRF-Token", "")
    form_token = request.form.get("csrf_token", "")
    token = header_token or form_token
    if not hmac.compare_digest(token, session.get("_csrf", "")):
        print(f"[trigger] csrf mismatch: token={token!r} session={session.get('_csrf','')!r}", flush=True)
        abort(403)
    if ON_PI:
        print("[trigger] firing activate_relay in thread", flush=True)
        threading.Thread(target=activate_relay, daemon=True).start()
    else:
        print("[trigger] ON_PI is False — NOT firing relay!", flush=True)
    # If this is a form submission (no X-CSRF-Token header), redirect back to /control
    # so the user sees the same page after the click. JSON callers get 204.
    if not header_token and request.form.get("csrf_token"):
        return redirect(url_for("control"))
    return "", 204

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# ---- Health endpoint (no auth, no info leak) ----
@app.route("/healthz")
def healthz():
    return "ok", 200

if __name__ == "__main__":
    # Bind to loopback only — lighttpd terminates TLS and proxies to us.
    serve(app, host="127.0.0.1", port=6798, threads=4)
