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


def school_choices():
    """Schools people can pick when they register (verified ones, or all if verification is off)."""
    q = {"status": "verified"} if settings().get("require_verification", True) else {"status": {"$ne": "rejected"}}
    q["type"] = {"$ne": "Independent tutor"}
    return list(get_db().institutions.find(q, {"name": 1, "county": 1, "type": 1}).sort("name", 1))


def new_institution(name, kind, county, email, phone):
    code = re.sub(r"[^A-Z]", "", name.upper())[:4].ljust(3, "X") + gen_id(4).upper()
    inst = {"name": name, "name_key": norm(name), "code": code, "type": kind, "county": county,
            "status": "pending" if settings().get("require_verification", True) else "verified",
            "created": now(), "contact_email": email, "contact_phone": phone}
    inst["_id"] = get_db().institutions.insert_one(inst).inserted_id
    return inst


@bp.route("/register", methods=["GET", "POST"])
def register():
    """Three ways in: a school (owner), a tutor (joins a school or works independently), a student (joins a school).
    Joining with the school code is immediate; picking the school from the list sends a request the owner approves."""
    db = get_db()
    f = request.form
    if request.method == "POST":
        role = f.get("role") if f.get("role") in ("school", "tutor", "student") else "school"
        name = f.get("name", "").strip()
        email = f.get("email", "").strip().lower()
        phone = norm_phone(f.get("phone"))
        pw = f.get("password", "")
        join = f.get("join", "code")
        error, inst, doc = None, None, None
        if not name or not valid_email(email):
            error = "Enter your full name and a valid email."
        elif role != "student" and not phone:
            error = "Enter a valid Safaricom / Airtel number, e.g. 0712 345 678."
        elif role == "student" and not f.get("reg_no", "").strip():
            error = "Enter your registration / admission number."
        elif len(pw) < 8:
            error = "Password must have at least 8 characters."
        elif db.users.find_one({"email": email}):
            error = "An account with this email already exists. Log in or reset your password."
        if not error and role == "school":
            iname = f.get("inst_name", "").strip()
            if len(iname) < 3:
                error = "Enter your school or institution's name."
            elif db.institutions.find_one({"name_key": norm(iname)}):
                error = "That institution is already registered. Ask its owner for the school code."
        if not error and role in ("tutor", "student") and not (role == "tutor" and join == "independent"):
            if join == "code":
                inst = db.institutions.find_one({"code": f.get("inst_code", "").strip().upper()})
                if not inst or inst.get("type") == "Independent tutor":
                    error = "No school has that code. Check it with your school, or pick the school from the list."
            else:
                from core import oid
                inst = db.institutions.find_one({"_id": oid(f.get("inst_id"))}) if f.get("inst_id") else None
                if not inst or inst["_id"] not in {x["_id"] for x in school_choices()}:
                    error = "Pick your school from the list."
        if not error and role == "school" and request.files.get("document") and request.files["document"].filename:
            try:
                doc = read_upload(request.files["document"])
            except ValueError as e:
                error = str(e)
        if error:
            flash(error, "error")
            return render_template("auth/register.html", f=f, schools=school_choices())

        u = {"name": name, "email": email, "phone": phone or "", "role": "student" if role == "student" else "tutor",
             "password": generate_password_hash(pw), "email_verified": False, "status": "active",
             "billing": "self", "created": now()}
        if role == "student":
            u["reg_no"] = f.get("reg_no", "").strip()
        if role == "school":
            inst = new_institution(f["inst_name"].strip(), f.get("inst_type", ""), f.get("inst_county", "").strip(), email, phone)
            u.update(institution_id=inst["_id"], institution_name=inst["name"], inst_role="owner", membership="active")
        elif role == "tutor" and join == "independent":
            inst = new_institution(f"{name} (Independent)", "Independent tutor", "", email, phone)
            u.update(institution_id=inst["_id"], institution_name=inst["name"], inst_role="owner", membership="active")
        else:
            u.update(institution_id=inst["_id"], institution_name=inst["name"],
                     membership="active" if join == "code" else "pending")
            if role == "tutor":
                u["inst_role"] = "member"
        user_id = db.users.insert_one(u).inserted_id
        if u.get("inst_role") == "owner":
            db.institutions.update_one({"_id": inst["_id"]}, {"$set": {"owner_id": user_id}})
        if doc:
            forward_document(doc, purpose="Institution verification", sender=u, to=cfg("DOCS_EMAIL"),
                             institution=inst, needs_review=True)
        err = send_code(email, "register", name)
        session["verify_email"] = email
        flash(err or f"Account created. We sent a 6-digit code to {email}.", "warn" if err else "ok")
        return redirect(url_for("auth.verify"))
    want = request.args.get("as")
    return render_template("auth/register.html", f={"role": want if want in ("school", "tutor", "student") else "school"},
                           schools=school_choices())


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
                       pending=bool(inst and inst.get("status") == "pending" and u.get("inst_role") == "owner"),
                       membership=u.get("membership"), role=u["role"], temp_password=None)
            if inst and u.get("membership") == "pending" and inst.get("owner_id"):
                owner = db.users.find_one({"_id": inst["owner_id"]})
                if owner:
                    send_email(owner["email"], f"{u['name']} wants to join {inst['name']}", "admin_notice",
                               heading=f"New {u['role']} join request",
                               lines=[("Name", u["name"]), ("Email", u["email"]), ("Role", u["role"]),
                                      ("Reg. no.", u.get("reg_no") or "—")],
                               action_url=cfg("PUBLIC_BASE_URL") + "/tutor/institution#requests", action="Approve or decline")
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
