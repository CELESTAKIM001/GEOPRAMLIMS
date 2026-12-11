"""GEOPRAM admin console (signed in with an emailed code on ADMIN_ROUTE)."""
from flask import Blueprint, flash, redirect, render_template, request, session

from billing import mark_paid
from core import admin_required, cfg, get_db, gen_password, now, oid, settings
from mailer import send_email

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _num(v):
    try:
        return max(0.0, round(float(v), 2))
    except (TypeError, ValueError):
        return 0.0


@bp.route("")
@admin_required
def home():
    db = get_db()
    paid = list(db.invoices.find({"status": "paid"}))
    s = settings()
    rates_set = any(float(r.get("base") or 0) or float(r.get("per_candidate") or 0) for r in s["rates"].values())
    return render_template("admin/home.html",
                           stats={"institutions": db.institutions.count_documents({}),
                                  "pending": db.institutions.count_documents({"status": "pending"}),
                                  "tutors": db.users.count_documents({"role": "tutor"}),
                                  "students": db.users.count_documents({"role": "student"}),
                                  "assessments": db.assessments.count_documents({}),
                                  "attempts": db.attempts.count_documents({}),
                                  "revenue": sum(float(i.get("total") or 0) for i in paid),
                                  "reviews": db.uploads.count_documents({"status": "pending"})},
                           rates_set=rates_set, backup_warn=_backup_warning(),
                           payments=list(db.payments.find().sort("created", -1).limit(8)),
                           admin_email=session["admin"]["email"])


def _backup_warning():
    import backup as bk
    from datetime import timedelta
    s = settings()
    if s.get("backup_frequency") == "off":
        return "Automatic backups are OFF."
    if not cfg("CRON_SECRET"):
        return "CRON_SECRET is not set, so the daily backup check cannot run."
    lastrec = get_db().backups.find_one({"status": {"$in": ["sent", "failed"]}}, sort=[("at", -1)])
    if lastrec and lastrec["status"] == "failed":
        return "The last backup FAILED: " + lastrec.get("error", "")
    last = bk.last_sent()
    if last and now() - last["at"] > timedelta(days=bk.FREQ_DAYS.get(s.get("backup_frequency"), 1) + 2) \
            and s.get("backup_only_changes") is False:
        return "No backup has been sent for longer than planned."
    if not last and get_db().users.count_documents({}):
        return "No backup has been emailed yet."
    return None


@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings_page():
    if request.method == "POST":
        f = request.form
        rates = {k: {"base": _num(f.get(f"{k}_base")), "per_candidate": _num(f.get(f"{k}_per"))}
                 for k in ("QUIZ", "CAT", "RAT", "EXAM")}
        get_db().settings.update_one({"_id": "global"}, {"$set": {
            "rates": rates,
            "analysis": {"base": _num(f.get("an_base")), "per_candidate": _num(f.get("an_per"))},
            "vat_percent": _num(f.get("vat_percent")),
            "currency": (f.get("currency") or "KES").strip().upper()[:3],
            "require_verification": bool(f.get("require_verification")),
            "copy_uploads_to_admin": bool(f.get("copy_uploads_to_admin")),
            "copy_receipts_to_admin": bool(f.get("copy_receipts_to_admin")),
            "admin_copy_email": f.get("admin_copy_email", "").strip().lower(),
        }}, upsert=True)
        flash("GEOPRAM settings saved. New invoices use these rates.", "ok")
        return redirect("/admin/settings")
    return render_template("admin/settings.html", docs_email=cfg("DOCS_EMAIL"))


@bp.route("/institutions")
@admin_required
def institutions():
    db = get_db()
    status = request.args.get("status", "")
    q = {"status": status} if status else {}
    items = list(db.institutions.find(q).sort("created", -1))
    for i in items:
        i["owner"] = db.users.find_one({"_id": i.get("owner_id")}) if i.get("owner_id") else None
        i["tutors"] = db.users.count_documents({"institution_id": i["_id"], "role": "tutor"})
        i["docs"] = list(db.uploads.find({"institution_id": i["_id"]}).sort("created", -1).limit(5))
    return render_template("admin/institutions.html", items=items, status=status)


@bp.post("/institutions/<iid>/<action>")
@admin_required
def institution_action(iid, action):
    db = get_db()
    inst = db.institutions.find_one({"_id": oid(iid)})
    if not inst or action not in ("verify", "reject", "pending"):
        return redirect("/admin/institutions")
    status = {"verify": "verified", "reject": "rejected", "pending": "pending"}[action]
    note = request.form.get("note", "").strip()
    db.institutions.update_one({"_id": inst["_id"]}, {"$set": {"status": status, "review_note": note,
                                                               "reviewed_at": now(), "reviewed_by": session["admin"]["email"]}})
    if action != "pending":
        emails = [u["email"] for u in db.users.find({"institution_id": inst["_id"], "role": "tutor"})]
        if emails:
            send_email(emails, f"{inst['name']} is {'verified' if status == 'verified' else 'not verified'} on GEOPRAM LIMS",
                       "verification", institution=inst, approved=status == "verified", note=note)
    flash(f"{inst['name']} marked {status}.", "ok")
    return redirect(request.referrer or "/admin/institutions")


@bp.route("/uploads")
@admin_required
def uploads():
    items = list(get_db().uploads.find().sort("created", -1).limit(300))
    return render_template("admin/uploads.html", items=items)


@bp.post("/uploads/<uid>/<action>")
@admin_required
def upload_action(uid, action):
    if action in ("approved", "rejected"):
        get_db().uploads.update_one({"_id": oid(uid)}, {"$set": {"status": action, "reviewed_at": now(),
                                                                 "review_note": request.form.get("note", "")}})
        flash(f"Document marked {action}.", "ok")
    return redirect("/admin/uploads")


@bp.route("/users")
@admin_required
def users():
    db = get_db()
    q = {}
    if request.args.get("role") in ("tutor", "student"):
        q["role"] = request.args["role"]
    s = request.args.get("q", "").strip()
    if s:
        import re
        rx = {"$regex": re.escape(s), "$options": "i"}
        q["$or"] = [{"name": rx}, {"email": rx}, {"reg_no": rx}, {"institution_name": rx}]
    return render_template("admin/users.html", users=list(db.users.find(q).sort("created", -1).limit(400)))


@bp.post("/users/<uid>/<action>")
@admin_required
def user_action(uid, action):
    db = get_db()
    u = db.users.find_one({"_id": oid(uid)})
    if not u:
        return redirect("/admin/users")
    if action == "toggle":
        db.users.update_one({"_id": u["_id"]}, {"$set": {"status": "active" if u.get("status") == "disabled" else "disabled"}})
    elif action == "reset":
        from werkzeug.security import generate_password_hash
        pw = gen_password()
        db.users.update_one({"_id": u["_id"]}, {"$set": {"password": generate_password_hash(pw), "must_change_password": True}})
        ok, err = send_email(u["email"], "Your new GEOPRAM LIMS password", "welcome", name=u["name"],
                             temp_password=pw, institution=None, pending=False, reset=True)
        flash("A new temporary password was emailed." if ok else (err or "Email failed."), "ok" if ok else "error")
    return redirect(request.referrer or "/admin/users")


@bp.route("/invoices")
@admin_required
def invoices():
    db = get_db()
    st = request.args.get("status", "")
    q = {"status": st} if st else {}
    return render_template("admin/invoices.html", invoices=list(db.invoices.find(q).sort("created", -1).limit(300)),
                           payments=list(db.payments.find().sort("created", -1).limit(100)), status=st)


@bp.post("/invoices/<iid>/manual")
@admin_required
def invoice_manual(iid):
    """Record a payment received outside the STK prompt (bank, cash, Paybill)."""
    db = get_db()
    inv = db.invoices.find_one({"_id": oid(iid)})
    ref = request.form.get("reference", "").strip()
    if inv and inv["status"] == "unpaid" and ref:
        inv, new = mark_paid(inv, method="manual: " + ref, mpesa_receipt=None)
        from routes_pay import send_receipt
        send_receipt(inv)
        flash(f"Invoice {inv['number']} marked paid; receipt emailed.", "ok")
    else:
        flash("Enter the payment reference.", "error")
    return redirect("/admin/invoices")


@bp.route("/assessments")
@admin_required
def assessments():
    db = get_db()
    items = list(db.assessments.find().sort("created", -1).limit(300))
    for a in items:
        a["n_attempts"] = db.attempts.count_documents({"assessment_id": a["_id"]})
    return render_template("admin/assessments.html", items=items)


@bp.route("/backups", methods=["GET", "POST"])
@admin_required
def backups():
    import backup as bk
    db = get_db()
    if request.method == "POST":
        f = request.form
        freq = f.get("backup_frequency") if f.get("backup_frequency") in ("daily", "weekly", "monthly", "off") else "daily"
        email = f.get("backup_email", "").strip().lower()
        from core import valid_email
        if email and not valid_email(email):
            flash("Enter a valid backup email, or leave it blank to use the admin email.", "error")
            return redirect("/admin/backups")
        db.settings.update_one({"_id": "global"}, {"$set": {"backup_email": email, "backup_frequency": freq,
                                                            "backup_only_changes": bool(f.get("backup_only_changes"))}}, upsert=True)
        flash("Backup settings saved.", "ok")
        return redirect("/admin/backups")
    log = list(db.backups.find().sort("at", -1).limit(60))
    last = bk.last_sent()
    counts = {c: db[c].count_documents({}) for c in bk.collections()}
    return render_template("admin/backups.html", log=log, last=last, to=bk.backup_email(), counts=counts,
                           cron_ok=bool(cfg("CRON_SECRET")), encrypted=bool(cfg("BACKUP_ZIP_PASSWORD")),
                           max_mb=cfg("BACKUP_MAX_MB"))


@bp.post("/backups/run")
@admin_required
def backup_now():
    import backup as bk
    rec = bk.run(reason="manual (" + session["admin"]["email"] + ")", force=True)
    if rec["status"] == "sent":
        flash(f"Backup emailed to {rec['to']} ({rec['size'] // 1024} KB{', ' + str(rec['parts']) + ' parts' if rec.get('parts', 1) > 1 else ''}).", "ok")
    else:
        flash("Backup failed: " + rec.get("error", "unknown error"), "error")
    return redirect("/admin/backups")


@bp.route("/backups/download")
@admin_required
def backup_download():
    import backup as bk
    from flask import Response
    data, man = bk.build()
    # Vercel functions can return about 4.5 MB; bigger backups must go by email.
    if len(data) > 4.3 * 1024 * 1024:
        flash(f"The backup is {len(data) / 1048576:.1f} MB, too big to download here. Use 'Email a backup now'.", "warn")
        return redirect("/admin/backups")
    get_db().backups.insert_one({"at": now(), "reason": "download (" + session["admin"]["email"] + ")", "status": "downloaded",
                                 "fingerprint": man["fingerprint"], "counts": man["counts"], "size": len(data)})
    stamp = man["created_local"].replace(" ", "_").replace(":", "")
    return Response(data, mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="GEOPRAM_LIMS_backup_{stamp}.zip"'})


@bp.route("/logout")
def logout():
    session.pop("admin", None)
    flash("Admin signed out.", "ok")
    return redirect("/")
