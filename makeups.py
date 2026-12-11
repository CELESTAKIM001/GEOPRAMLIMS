"""Makeups: the tutor reopens a test for chosen students only.

Shared assessments (link / QR / code)
* The tutor picks students who failed or were absent, a window (opens, closes), extra attempts and a reason.
* Inside that window those students can start the assessment even if it has closed or they used all their attempts.
  Everyone else stays locked out. The attempt is marked "makeup" in the results.
* Students with a known email get a notice with the window, the link and how to sign in.
* Paid seats still apply: a student who never sat the test needs a free seat.

Course steps: see courses.give_makeup (reopens a failed step, adds days if the course time is over, emails the student).
"""
import re
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from core import cfg, current_user, get_db, login_required, norm, now, oid, parse_local, valid_email
from mailer import send_email

bp = Blueprint("makeups", __name__)


# ----------------------------------------------------------------- rules used at the exam door
def active_makeup(a, ident):
    if not ident:
        return None
    t = now()
    return get_db().makeups.find_one({"assessment_id": a["_id"], "identity": ident, "cancelled": {"$ne": True},
                                      "open_at": {"$lte": t}, "close_at": {"$gte": t}})


def use_makeup(a, ident, tries=None):
    """The makeup this candidate's next attempt should use, or None (normal rules apply)."""
    m = active_makeup(a, ident)
    if not m or not a.get("paid_base"):
        return None
    if tries is None:
        tries = list(get_db().attempts.find({"assessment_id": a["_id"], "identity": ident}))
    used = sum(1 for x in tries if x.get("makeup_id") == m["_id"])
    if used >= int(m.get("attempts") or 1):
        return None
    regular = sum(1 for x in tries if not x.get("makeup_id"))
    from routes_exam import is_open
    if not is_open(a) or regular >= int(a.get("max_attempts") or 1):
        return m
    return None


def has_open_makeups(a):
    t = now()
    return bool(get_db().makeups.find_one({"assessment_id": a["_id"], "cancelled": {"$ne": True},
                                           "open_at": {"$lte": t}, "close_at": {"$gte": t}}))


# ----------------------------------------------------------------- tutor page
def identity_of(raw):
    raw = raw.strip()
    return raw.lower() if "@" in raw else norm(raw)


def candidates(a):
    """Everyone who sat it (best score) plus, for list-only assessments, those on the list who never came."""
    db = get_db()
    by = {}
    for t in db.attempts.find({"assessment_id": a["_id"]}).sort("started", 1):
        r = by.setdefault(t["identity"], {"ident": t["identity"], "name": t.get("name"), "reg": t.get("reg"),
                                           "email": t.get("email"), "best": None, "n": 0, "absent": False})
        r["n"] += 1
        r["email"] = t.get("email") or r["email"]
        if t.get("submitted") and t.get("max_score"):
            p = t["pct"] if t.get("pct") is not None else 100 * t["score"] / t["max_score"]
            r["best"] = p if r["best"] is None else max(r["best"], p)
    pm = float(a.get("pass_mark") or 50)
    for r in by.values():
        r["failed"] = r["best"] is not None and r["best"] < pm
    if a.get("access_mode") in ("email_list", "name_list"):
        for x in a.get("allowed", []):
            if x not in by:
                by[x] = {"ident": x, "name": x, "reg": None if "@" in x else x, "email": x if "@" in x else None,
                         "best": None, "n": 0, "absent": True, "failed": False}
    rows = list(by.values())
    rows.sort(key=lambda r: (not r["failed"], not r["absent"], (r["name"] or "").lower()))
    return rows


def email_for(a, ident, hint=None):
    if hint and valid_email(hint):
        return hint
    if "@" in ident:
        return ident
    db = get_db()
    if a.get("institution_id"):
        for u in db.users.find({"institution_id": a["institution_id"], "role": "student", "reg_no": {"$nin": [None, ""]}}):
            if norm(u["reg_no"]) == ident:
                return u["email"]
    return None


def status_of(m, used):
    t = now()
    if m.get("cancelled"):
        return "cancelled"
    if used >= int(m.get("attempts") or 1):
        return "used"
    if t > m["close_at"]:
        return "expired"
    if t < m["open_at"]:
        return "waiting"
    return "open"


@bp.route("/tutor/assessments/<aid>/makeup", methods=["GET", "POST"])
@login_required("tutor")
def assessment_makeup(aid):
    from routes_tutor import my_assessment
    a = my_assessment(aid)
    db = get_db()
    if request.method == "POST":
        f = request.form
        if f.get("action") == "cancel":
            db.makeups.update_one({"_id": oid(f.get("mid")), "assessment_id": a["_id"]}, {"$set": {"cancelled": True}})
            flash("Makeup cancelled.", "ok")
            return redirect(url_for("makeups.assessment_makeup", aid=aid))
        idents = [x for x in f.getlist("ident") if x]
        idents += [identity_of(x) for line in f.get("extra", "").splitlines() for x in line.split(",") if x.strip()]
        idents = list(dict.fromkeys(i for i in idents if i))
        op = parse_local(f.get("open_at")) or now()
        cl = parse_local(f.get("close_at"))
        tries = max(1, min(5, int(f.get("attempts") or 1)))
        reason = f.get("reason", "").strip()[:200]
        error = None
        if not a.get("paid_base"):
            error = "Pay for this assessment first."
        elif not idents:
            error = "Tick at least one student, or type their reg. no. / email."
        elif not cl or cl <= op or cl <= now():
            error = "Set when the makeup closes. It must be later than when it opens, and in the future."
        elif not a.get("questions"):
            error = "This assessment has no questions."
        if error:
            flash(error, "error")
            return redirect(url_for("makeups.assessment_makeup", aid=aid))
        known = {r["ident"]: r for r in candidates(a)}
        link = cfg("PUBLIC_BASE_URL") + url_for("exam.entry", slug=a["slug"])
        sent = 0
        me = current_user()
        for ident in idents:
            r = known.get(ident, {})
            doc = {"assessment_id": a["_id"], "identity": ident, "name": r.get("name") or ident, "reg": r.get("reg"),
                   "attempts": tries, "open_at": op, "close_at": cl, "reason": reason, "created": now(),
                   "created_by": me["name"], "tutor_id": me["_id"], "cancelled": False}
            old = db.makeups.find_one({"assessment_id": a["_id"], "identity": ident, "cancelled": {"$ne": True},
                                       "close_at": {"$gte": now()}})
            if old:
                db.makeups.update_one({"_id": old["_id"]}, {"$set": {k: doc[k] for k in ("attempts", "open_at", "close_at", "reason")}})
            else:
                db.makeups.insert_one(doc)
            to = email_for(a, ident, r.get("email"))
            if f.get("notify") and to:
                ok, _ = send_email(to, f"Makeup: {a['title']}", "makeup", name=doc["name"], a=a, m=doc, link=link)
                sent += bool(ok)
        flash(f"Makeup given to {len(idents)} student(s)." + (f" {sent} emailed." if f.get("notify") else ""), "ok")
        return redirect(url_for("makeups.assessment_makeup", aid=aid))
    rows = candidates(a)
    ms = []
    for m in db.makeups.find({"assessment_id": a["_id"]}).sort("created", -1):
        ts = list(db.attempts.find({"makeup_id": m["_id"]}))
        done = [t for t in ts if t.get("submitted") and t.get("max_score")]
        best = max((t.get("pct") if t.get("pct") is not None else 100 * t["score"] / t["max_score"]) for t in done) if done else None
        ms.append({"m": m, "used": len(ts), "best": best, "status": status_of(m, len(ts))})
    return render_template("tutor/makeup.html", a=a, rows=rows, ms=ms, pass_mark=float(a.get("pass_mark") or 50),
                           default_open=now(), default_close=now() + timedelta(days=3),
                           seats_free=max(0, int(a.get("paid_seats") or 0) - len(db.attempts.distinct("identity", {"assessment_id": a["_id"]}))))
