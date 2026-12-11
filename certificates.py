"""Course certificates: issued when a student passes every step of a course.

Security
* Each certificate has a random serial (GP-YYYY-XXXXXXXX) and a signature: an HMAC-SHA256 over the serial,
  student, course, name, course title and issue time, keyed with TOKEN_SECRET (only the server knows it).
* Anyone can check a certificate at /certificates/verify/<serial> (the QR code on the certificate opens it).
  The page recomputes the signature, so a record edited in the database, a copied serial or a made-up one
  shows as not genuine. A revoked certificate shows as revoked, with the date.
* Only the holder, the course tutor, the school owner and GEOPRAM admin can open the full certificate.
* The tutor or school owner can revoke a certificate (with a reason) and restore it.
"""
import hashlib
import hmac
import statistics

import qrcode
import qrcode.image.svg
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for

from analysis import DEFAULT_BANDS, grade_of
from core import cfg, current_user, gen_id, get_db, is_admin, now, oid

bp = Blueprint("certs", __name__, url_prefix="/certificates")


# ----------------------------------------------------------------- signing
def _message(c):
    return "|".join([c["serial"], str(c["user_id"]), str(c["course_id"]), c["name"], c["course_title"],
                     c["issued_at"].strftime("%Y-%m-%dT%H:%M:%S")]).encode()


def signature(c):
    return hmac.new(cfg("TOKEN_SECRET").encode(), _message(c), hashlib.sha256).hexdigest()[:24].upper()


def genuine(c):
    return bool(c and c.get("sig")) and hmac.compare_digest(c["sig"], signature(c))


def sig_display(sig):
    return "-".join(sig[i:i + 4] for i in range(0, len(sig), 4))


# ----------------------------------------------------------------- issuing
def course_score(c, p):
    """Final exam score if the course has one, otherwise the average of the best quiz/CAT scores."""
    items = p.get("items", {})
    exams = [float(items[it["id"]]["best"]) for it in c.get("items", [])
             if it["kind"] == "exam" and items.get(it["id"], {}).get("best") is not None]
    if exams:
        return exams[-1], "Final exam"
    bests = [float(v["best"]) for v in items.values() if v.get("best") is not None]
    return (statistics.mean(bests), "Average score") if bests else (None, "")


def issue(c, p, user):
    db = get_db()
    have = db.certificates.find_one({"course_id": c["_id"], "user_id": user["_id"], "revoked": {"$ne": True}})
    if have:
        return have
    score, basis = course_score(c, p)
    inst = db.institutions.find_one({"_id": c.get("institution_id")}) if c.get("institution_id") else None
    year = now().year
    serial = f"GP-{year}-{gen_id(8).upper()}"
    while db.certificates.find_one({"serial": serial}):
        serial = f"GP-{year}-{gen_id(8).upper()}"
    cert = {"serial": serial, "user_id": user["_id"], "course_id": c["_id"], "name": user["name"],
            "reg_no": user.get("reg_no") or "", "email": user["email"], "course_title": c["title"],
            "course_code": c.get("code") or "", "steps": len(c.get("items", [])),
            "institution_id": c.get("institution_id"),
            "institution_name": (inst or {}).get("name") or c.get("institution_name") or "",
            "independent": (inst or {}).get("type") == "Independent tutor",
            "tutor_id": c["tutor_id"], "tutor_name": c.get("tutor_name") or "",
            "started": p.get("enrolled_at") or p.get("started"), "completed_at": p.get("completed_at") or now(),
            "score": round(score, 1) if score is not None else None, "score_basis": basis,
            "grade": grade_of(score, DEFAULT_BANDS) if score is not None else "",
            "issued_at": now().replace(microsecond=0), "revoked": False}
    cert["sig"] = signature(cert)
    cert["_id"] = db.certificates.insert_one(cert).inserted_id
    return cert


# ----------------------------------------------------------------- access
def can_manage(cert, me):
    if is_admin():
        return True
    if not me:
        return False
    if cert["tutor_id"] == me["_id"]:
        return True
    return me.get("inst_role") == "owner" and cert.get("institution_id") and me.get("institution_id") == cert["institution_id"]


def can_open(cert, me):
    return bool(me and cert["user_id"] == me["_id"]) or can_manage(cert, me)


def get_cert(serial):
    cert = get_db().certificates.find_one({"serial": (serial or "").strip().upper()})
    if not cert:
        abort(404)
    return cert


def verify_url(cert):
    return f"{cfg('PUBLIC_BASE_URL')}/certificates/verify/{cert['serial']}"


def qr_svg(data):
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1)
    svg = img.to_string(encoding="unicode")
    return svg[svg.find("<svg"):]


# ----------------------------------------------------------------- routes
@bp.route("/<serial>")
def view(serial):
    cert = get_cert(serial)
    me = current_user()
    if not can_open(cert, me):
        if not me:
            return redirect(url_for("auth.login", next=request.path))
        abort(403)
    return render_template("cert/certificate.html", cert=cert, ok=genuine(cert), sig=sig_display(cert["sig"]),
                           qr=qr_svg(verify_url(cert)), vurl=verify_url(cert), manage=can_manage(cert, me))


@bp.route("/verify", methods=["GET"])
@bp.route("/verify/<serial>")
def verify(serial=None):
    serial = (serial or request.args.get("serial", "")).strip().upper()
    cert = get_db().certificates.find_one({"serial": serial}) if serial else None
    state = None
    if serial:
        state = "missing" if not cert else ("fake" if not genuine(cert) else ("revoked" if cert.get("revoked") else "valid"))
    return render_template("cert/verify.html", serial=serial, cert=cert, state=state,
                           sig=sig_display(cert["sig"]) if cert and cert.get("sig") else "")


@bp.post("/<serial>/revoke")
def revoke(serial):
    cert = get_cert(serial)
    me = current_user()
    if not can_manage(cert, me):
        abort(403)
    if request.form.get("action") == "restore":
        get_db().certificates.update_one({"_id": cert["_id"]}, {"$set": {"revoked": False}, "$unset": {"revoked_at": "", "revoke_reason": ""}})
        flash("Certificate restored. It checks as valid again.", "ok")
    else:
        reason = request.form.get("reason", "").strip()[:200]
        if not reason:
            flash("Give a reason for revoking.", "error")
        else:
            get_db().certificates.update_one({"_id": cert["_id"]}, {"$set": {
                "revoked": True, "revoked_at": now(), "revoke_reason": reason, "revoked_by": (me or {}).get("name", "GEOPRAM admin")}})
            flash("Certificate revoked. The verification page now shows it as revoked.", "ok")
    return redirect(request.form.get("next") or url_for("certs.view", serial=cert["serial"]))
