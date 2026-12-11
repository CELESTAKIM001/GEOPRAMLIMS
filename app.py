"""GEOPRAM LIMS - Flask app (Vercel zero-config entry: `app`).

Local:   pip install -r requirements.txt  &&  flask --app app run --debug
Vercel:  push to GitHub, import the repo; static files are served from public/.
"""
import os
import re
import secrets
from datetime import timedelta
from urllib.parse import urlparse

from flask import Flask, abort, flash, redirect, render_template, request, session

from core import (cfg, current_user, get_db, is_admin, load_config, money, settings, to_local)

BASE = os.path.dirname(os.path.abspath(__file__))


def create_app():
    gp = load_config()
    # Locally Flask serves public/static at /static; on Vercel the CDN serves public/** directly.
    app = Flask(__name__, static_folder=os.path.join(BASE, "public", "static"), static_url_path="/static",
                template_folder=os.path.join(BASE, "templates"))
    app.config.update(
        GP=gp,
        SECRET_KEY=gp["SECRET_KEY"],
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=gp["APP_ENV"] == "production",
        SESSION_COOKIE_NAME="gp_lims",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
        MAX_CONTENT_LENGTH=int((gp["MAX_UPLOAD_MB"] + 0.4) * 1024 * 1024),
        SEND_FILE_MAX_AGE_DEFAULT=86400,
    )

    from routes_auth import bp as auth_bp
    from routes_admin import bp as admin_bp
    from routes_tutor import bp as tutor_bp
    from courses import bp as courses_bp
    from routes_inst import bp as inst_bp
    from routes_exam import bp as exam_bp
    from routes_pay import bp as pay_bp
    from certificates import bp as certs_bp
    from routes_dash import bp as dash_bp
    from makeups import bp as makeups_bp
    for b in (auth_bp, admin_bp, tutor_bp, courses_bp, inst_bp, exam_bp, pay_bp, certs_bp, dash_bp, makeups_bp):
        app.register_blueprint(b)
    # Secret admin path from ADMIN_ROUTE (e.g. /admintyuiopoiuytr)
    from routes_auth import admin_login
    app.add_url_rule(gp["ADMIN_ROUTE"], "admin_login", admin_login, methods=["GET", "POST"])

    @app.before_request
    def canonical_host():
        """In production, send *.vercel.app and other hosts to PUBLIC_BASE_URL."""
        if gp["APP_ENV"] != "production" or request.path.startswith(("/api/mpesa/", "/api/cron/")):
            return None
        want = urlparse(gp["PUBLIC_BASE_URL"]).netloc
        if want and request.host != want:
            return redirect(gp["PUBLIC_BASE_URL"] + request.full_path.rstrip("?"), code=301)
        return None

    @app.before_request
    def csrf_protect():
        if request.method == "POST" and not request.path.startswith("/api/mpesa/"):
            sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not sent or sent != session.get("csrf"):
                abort(400, "Your session expired. Reload the page and try again.")

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if gp["APP_ENV"] == "production":
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    @app.context_processor
    def inject():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        u = current_user()
        return {"me": u, "csrf_token": session["csrf"], "is_admin": is_admin(), "S": settings(),
                "base_url": gp["PUBLIC_BASE_URL"], "contact_email": gp["CONTACT_EMAIL"],
                "admin_route": gp["ADMIN_ROUTE"]}

    @app.template_filter("local")
    def _local(dt, fmt="%d %b %Y, %H:%M"):
        d = to_local(dt)
        return d.strftime(fmt) if d else "—"

    @app.template_filter("dtinput")
    def _dtinput(dt):
        d = to_local(dt)
        return d.strftime("%Y-%m-%dT%H:%M") if d else ""

    @app.template_filter("phone")
    def _phone(p):
        p = (p or "").strip()
        if re.fullmatch(r"254\d{9}", p):
            p = "0" + p[3:]
        return f"{p[:4]} {p[4:7]} {p[7:]}" if re.fullmatch(r"0\d{9}", p) else p

    @app.template_filter("money")
    def _money(v):
        return money(v)

    @app.template_filter("mmss")
    def _mmss(sec):
        if sec is None:
            return "—"
        sec = int(sec)
        h, rem = divmod(sec, 3600)
        return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"

    for code, title, text in ((403, "Not allowed", "You do not have access to this page."),
                              (404, "Not found", "This page does not exist."),
                              (413, "File too large", f"Files must be {gp['MAX_UPLOAD_MB']:g} MB or smaller.")):
        app.register_error_handler(code, lambda e, c=code, t=title, x=text: (
            render_template("message.html", title=t, text=x), c))

    @app.errorhandler(400)
    def e400(e):
        return render_template("message.html", title="Please try again", text=str(e.description)), 400

    @app.errorhandler(500)
    def e500(e):
        return render_template("message.html", title="Something went wrong",
                               text="We could not complete that. Please try again in a moment."), 500

    @app.route("/")
    def home():
        u = current_user()
        if u:
            return redirect("/tutor" if u["role"] == "tutor" else "/learn")
        return render_template("landing.html")

    @app.route("/pricing")
    def pricing():
        return render_template("pricing.html")

    @app.route("/api/cron/backup")
    def cron_backup():
        """Called once a day by Vercel Cron with 'Authorization: Bearer <CRON_SECRET>'."""
        import hmac
        from backup import run
        secret = gp["CRON_SECRET"]
        sent = request.headers.get("Authorization", "")
        if not secret or not hmac.compare_digest(sent, f"Bearer {secret}"):
            return {"ok": False}, 401
        rec = run(reason="schedule")
        return {"ok": rec["status"] != "failed", "status": rec["status"]}, (500 if rec["status"] == "failed" else 200)

    @app.route("/healthz")
    def healthz():
        get_db().command("ping")
        return {"ok": True}

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
