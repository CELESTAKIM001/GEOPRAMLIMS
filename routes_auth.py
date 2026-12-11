"""Accounts: tutor self-registration with email code, login, password reset, admin code sign-in."""
import re

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from core import (cfg, check_otp, create_otp, current_user, gen_id, get_db, login_required, norm,
                  norm_phone, now, settings, valid_email)
from mailer import read_upload, send_email

bp = Blueprint("auth", __name__)


def send_code(email, purpose, name=""):
    code, err = create_otp(email, purpose)
    if err:
        return err
    titles = {"register": "Confirm your email", "reset": "Reset your password",
              "admin": "Admin sign-in code", "candidate": "Your assessment access code",
              "email_change": "Confirm your email"}
    ok, mail_err = send_email(email, f"{code} is your GEOPRAM LIMS code", "otp", code=code, name=name,
                              heading=titles.get(purpose, "Your code"), purpose=purpose,
                              minutes=cfg("OTP_TTL_MINUTES"))
    return None if ok else mail_err


def start_session(user):
    session.clear()
    session.permanent = True
    session["uid"] = str(user["_id"])


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        u = get_db().users.find_one({"email": email})
        if not u or not check_password_hash(u["password"], request.form.get("password", "")):
            flash("Wrong email or password.", "error")
        elif u.get("status") == "disabled":
            flash("This account is disabled. Contact GEOPRAM support.", "error")
        elif not u.get("email_verified"):
            err = send_code(email, "register", u["name"])
            session["verify_email"] = email
            flash(err or f"We sent a 6-digit code to {email}. Enter it to confirm your email.", "warn" if err else "ok")
            return redirect(url_for("auth.verify"))
        else:
            start_session(u)
            get_db().users.update_one({"_id": u["_id"]}, {"$set": {"last_login": now()}})
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect("/tutor" if u["role"] == "tutor" else "/learn")
    return render_template("auth/login.html")


@bp.route("/logout")
def logout():
    session.clear()
    flash("You have logged out.", "ok")
    return redirect(url_for("auth.login"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    db = get_db()
    form = request.form
    if request.method == "POST":
        name = form.get("name", "").strip()
        email = form.get("email", "").strip().lower()
        phone = norm_phone(form.get("phone"))
        pw = form.get("password", "")
        mode = form.get("inst_mode", "new")
        error = None
        if not name or not valid_email(email):
            error = "Enter your full name and a valid email."
        elif not phone:
            error = "Enter a valid Safaricom / Airtel number, e.g. 0712 345 678."
        elif len(pw) < 8:
            error = "Password must have at least 8 characters."
        elif db.users.find_one({"email": email}):
            error = "An account with this email already exists. Log in or reset your password."
        inst = None
        if not error:
            if mode == "join":
                inst = db.institutions.find_one({"code": form.get("inst_code", "").strip().upper()})
                if not inst:
                    error = "No institution has that code. Ask your institution's GEOPRAM owner for it."
            else:
                iname = form.get("inst_name", "").strip()
                if len(iname) < 3:
                    error = "Enter your institution's name."
                elif db.institutions.find_one({"name_key": norm(iname)}):
                    error = "That institution is already registered. Choose 'Join my institution' and use its code."
        doc = None
        if not error and request.files.get("document") and request.files["document"].filename:
            try:
                doc = read_upload(request.files["document"])
            except ValueError as e:
                error = str(e)
        if error:
            flash(error, "error")
            return render_template("auth/register.html", f=form)

        uid_doc = {"name": name, "email": email, "phone": phone, "role": "tutor",
                   "password": generate_password_hash(pw), "email_verified": False, "status": "active",
                   "billing": "self", "created": now()}
        if mode == "join":
            uid_doc.update({"institution_id": inst["_id"], "institution_name": inst["name"], "inst_role": "member"})
        else:
            code = re.sub(r"[^A-Z]", "", form.get("inst_name", "").upper())[:4].ljust(3, "X") + gen_id(4).upper()
            inst = {"name": form["inst_name"].strip(), "name_key": norm(form["inst_name"]), "code": code,
                    "type": form.get("inst_type", ""), "county": form.get("inst_county", "").strip(),
                    "status": "pending" if settings().get("require_verification", True) else "verified",
                    "created": now(), "contact_email": email, "contact_phone": phone}
            inst["_id"] = db.institutions.insert_one(inst).inserted_id
            uid_doc.update({"institution_id": inst["_id"], "institution_name": inst["name"], "inst_role": "owner"})
        user_id = db.users.insert_one(uid_doc).inserted_id
        if mode != "join":
            db.institutions.update_one({"_id": inst["_id"]}, {"$set": {"owner_id": user_id}})
        if doc:
            forward_document(doc, purpose="Institution verification", sender=uid_doc, to=cfg("DOCS_EMAIL"),
                             institution=inst, needs_review=True)
        err = send_code(email, "register", name)
        session["verify_email"] = email
        flash(err or f"Account created. We sent a 6-digit code to {email}.", "warn" if err else "ok")
        return redirect(url_for("auth.verify"))
    return render_template("auth/register.html", f={})


def forward_document(doc, purpose, sender, to, institution=None, course=None, needs_review=False, note=""):
    """Email an uploaded file (never stored). Keeps only a log line for the admin."""
    fname, data, mime = doc
    cc = []
    if settings().get("copy_uploads_to_admin"):
        from core import admin_copy_email
        cc.append(admin_copy_email())
    ok, err = send_email(to, f"{purpose}: {fname}", "document", attachments=[doc], cc=cc,
                         reply_to=sender.get("email"), purpose=purpose, sender=sender, fname=fname,
                         size_kb=round(len(data) / 1024), institution=institution, course=course,
                         needs_review=needs_review, note=note)
    get_db().uploads.insert_one({
        "purpose": purpose, "filename": fname, "size": len(data), "mime": mime,
        "from_name": sender.get("name"), "from_email": sender.get("email"), "to": to, "cc": cc,
        "institution_id": institution["_id"] if institution else None,
        "course_id": course["_id"] if course else None, "note": note,
        "status": "pending" if needs_review else "sent", "emailed": ok, "error": err, "created": now()})
    return ok, err


@bp.route("/verify", methods=["GET", "POST"])
def verify():
    email = session.get("verify_email")
    if not email:
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        err = check_otp(email, "register", request.form.get("code", ""))
        if err:
            flash(err, "error")
        else:
            db = get_db()
            db.users.update_one({"email": email}, {"$set": {"email_verified": True, "verified_at": now()}})
            u = db.users.find_one({"email": email})
            start_session(u)
            inst = db.institutions.find_one({"_id": u.get("institution_id")}) if u.get("institution_id") else None
            send_email(email, "Welcome to GEOPRAM LIMS", "welcome", name=u["name"], institution=inst,
                       pending=bool(inst and inst.get("status") == "pending"), temp_password=None)
            if inst and u.get("inst_role") == "owner":
                send_email(cfg("DOCS_EMAIL"), f"New institution to verify: {inst['name']}", "admin_notice",
                           heading="New institution registered", lines=[
                               ("Institution", inst["name"]), ("Type", inst.get("type") or "—"),
                               ("County", inst.get("county") or "—"), ("Contact", f"{u['name']} · {u['email']} · {u.get('phone','')}")],
                           action_url=cfg("PUBLIC_BASE_URL") + "/admin/institutions", action="Review in admin")
            flash("Email confirmed. Welcome to GEOPRAM LIMS!", "ok")
            return redirect("/tutor" if u["role"] == "tutor" else "/learn")
    return render_template("auth/otp.html", email=email, heading="Confirm your email",
                           action=url_for("auth.verify"), resend=url_for("auth.resend", purpose="register"))


@bp.post("/verify/resend/<purpose>")
def resend(purpose):
    key = {"register": "verify_email", "reset": "reset_email", "admin": "admin_email",
           "candidate": "cand_email"}.get(purpose)
    email = session.get(key) if key else None
    if not email:
        return {"ok": False, "error": "Start again."}, 400
    if purpose == "admin" and email not in cfg("ADMIN_EMAILS"):
        return {"ok": True}
    err = send_code(email, purpose)
    return ({"ok": False, "error": err}, 429) if err else {"ok": True}


@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        u = get_db().users.find_one({"email": email})
        session["reset_email"] = email
        if u:
            err = send_code(email, "reset", u["name"])
            if err:
                flash(err, "warn")
        flash(f"If {email} has an account, a 6-digit code is on its way.", "ok")
        return redirect(url_for("auth.reset"))
    return render_template("auth/forgot.html")


@bp.route("/reset", methods=["GET", "POST"])
def reset():
    email = session.get("reset_email")
    if not email:
        return redirect(url_for("auth.forgot"))
    if request.method == "POST":
        pw = request.form.get("password", "")
        if len(pw) < 8:
            flash("Password must have at least 8 characters.", "error")
        else:
            err = check_otp(email, "reset", request.form.get("code", ""))
            if err:
                flash(err, "error")
            else:
                db = get_db()
                db.users.update_one({"email": email}, {"$set": {"password": generate_password_hash(pw),
                                                                  "email_verified": True, "must_change_password": False}})
                start_session(db.users.find_one({"email": email}))
                flash("Password changed. You are logged in.", "ok")
                return redirect("/")
    return render_template("auth/otp.html", email=email, heading="Reset your password", with_password=True,
                           action=url_for("auth.reset"), resend=url_for("auth.resend", purpose="reset"))


@bp.route("/account/password", methods=["GET", "POST"])
@login_required()
def change_password():
    u = current_user()
    if request.method == "POST":
        if not check_password_hash(u["password"], request.form.get("current", "")):
            flash("Current password is wrong.", "error")
        elif len(request.form.get("new", "")) < 8:
            flash("New password must have at least 8 characters.", "error")
        else:
            get_db().users.update_one({"_id": u["_id"]}, {"$set": {
                "password": generate_password_hash(request.form["new"]), "must_change_password": False}})
            flash("Password changed.", "ok")
            return redirect("/")
    return render_template("auth/password.html", forced=u.get("must_change_password"))


# ------------------------------------------------------------------ admin sign-in (secret path)
def admin_login():
    step = "email"
    if request.method == "POST":
        if request.form.get("step") == "email":
            email = request.form.get("email", "").strip().lower()
            session["admin_email"] = email
            if email in cfg("ADMIN_EMAILS"):
                err = send_code(email, "admin")
                if err:
                    flash(err, "warn")
            flash("If that email is an admin, a sign-in code has been sent.", "ok")
            step = "code"
        else:
            email = session.get("admin_email", "")
            err = check_otp(email, "admin", request.form.get("code", ""))
            if err or email not in cfg("ADMIN_EMAILS"):
                flash(err or "Not allowed.", "error")
                step = "code"
            else:
                session["admin"] = {"email": email,
                                    "exp": now().timestamp() + cfg("ADMIN_SESSION_HOURS") * 3600}
                session.permanent = True
                flash("Signed in as admin.", "ok")
                return redirect("/admin")
    if step == "code":
        return render_template("auth/otp.html", email=session.get("admin_email"), heading="Admin sign-in",
                               action=cfg("ADMIN_ROUTE"), resend=url_for("auth.resend", purpose="admin"),
                               hidden={"step": "code"})
    return render_template("auth/admin_login.html")
