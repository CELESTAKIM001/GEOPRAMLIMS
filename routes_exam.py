"""Public assessment module: entry by code / email / list, optional email code, timed attempt."""
import random
import re
import secrets
from datetime import timedelta

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

from analysis import a_total
from core import check_otp, get_db, norm, now
from routes_auth import send_code

bp = Blueprint("exam", __name__)


def is_open(a):
    t = now()
    return bool(a.get("published") and (not a.get("open_at") or t >= a["open_at"])
                and (not a.get("close_at") or t <= a["close_at"]))


def source(t):
    """The question set behind an attempt: a shared assessment, or a quiz/CAT/exam inside a course."""
    if t.get("course_id"):
        from courses import item_source
        return item_source(t["course_id"], t["item_id"])
    return get_db().assessments.find_one({"_id": t["assessment_id"]})


def finalize(t, reason="submitted"):
    if t.get("submitted"):
        return t
    db = get_db()
    a = source(t)
    answers = t.get("answers") or {}
    score = 0.0
    for q in a.get("questions", []):
        right = next((c["id"] for c in q["choices"] if c.get("correct")), None)
        if right and answers.get(q["id"]) == right:
            score += float(q.get("marks") or 0)
    upd = {"score": score, "max_score": a_total(a), "submitted": now(), "reason": reason}
    upd["pct"] = round(100 * score / upd["max_score"], 1) if upd["max_score"] else 0.0
    upd["pass_mark"] = float(a.get("pass_mark") or 50)
    upd["passed"] = upd["pct"] >= upd["pass_mark"]
    res = db.attempts.update_one({"_id": t["_id"], "submitted": None}, {"$set": upd})
    t = db.attempts.find_one({"_id": t["_id"]})
    if res.modified_count and t.get("course_id"):
        from courses import on_attempt_finished
        on_attempt_finished(t)
    return t


def expire_if_due(t):
    if not t.get("submitted") and t.get("deadline") and now() > t["deadline"] + timedelta(seconds=5):
        return finalize(t, "time up")
    return t


def owned(token):
    t = get_db().attempts.find_one({"token": token})
    if not t:
        abort(404)
    if token not in session.get("attempts", []):
        abort(403)
    return expire_if_due(t)


def seats_left(a, ident):
    db = get_db()
    ids = set(db.attempts.distinct("identity", {"assessment_id": a["_id"]}))
    if ident in ids:
        return True
    return len(ids) < int(a.get("paid_seats") or 0)


def start_attempt(a, name, email, reg, ident):
    qs = list(a.get("questions", []))
    if a.get("shuffle_questions"):
        random.shuffle(qs)
    order = {"q": [q["id"] for q in qs], "c": {}}
    for q in qs:
        cs = [c["id"] for c in q["choices"]]
        if a.get("shuffle_choices"):
            random.shuffle(cs)
        order["c"][q["id"]] = cs
    start = now()
    from makeups import use_makeup
    m = use_makeup(a, ident)
    close = m["close_at"] if m else a.get("close_at")
    deadline = start + timedelta(minutes=a["time_limit"]) if a.get("time_limit") else None
    if close and (deadline is None or close < deadline):
        deadline = close
    t = {"token": secrets.token_urlsafe(24), "assessment_id": a["_id"], "name": name or email, "email": email or None,
         "institution_id": a.get("institution_id"), "tutor_id": a.get("tutor_id"), "kind": a.get("kind"),
         "title": a.get("title"),
         "reg": reg or None, "identity": ident, "started": start, "deadline": deadline, "submitted": None,
         "makeup_id": m["_id"] if m else None, "makeup": bool(m),
         "order": order, "answers": {}, "violations": 0, "logs": [], "takeover": False,
         "ip": request.headers.get("X-Forwarded-For", request.remote_addr), "ua": request.headers.get("User-Agent", "")[:300]}
    get_db().attempts.insert_one(t)
    session["attempts"] = session.get("attempts", [])[-20:] + [t["token"]]
    return redirect(url_for("exam.take", token=t["token"]))


def check_entry(a, f):
    """Validate the entry form. Returns (error, name, email, reg, identity)."""
    name, reg, email = f.get("name", "").strip(), f.get("reg_no", "").strip(), f.get("email", "").strip().lower()
    allowed = set(a.get("allowed") or [])
    mode = a.get("access_mode", "code")
    if mode == "code":
        if norm(f.get("code")) != norm(a.get("access_code")):
            return "Wrong access code.", name, email, reg, None
        if not (name and reg):
            return "Enter your full name and registration number.", name, email, reg, None
        return None, name, email, reg, norm(reg)
    if mode == "email_domain":
        if not re.fullmatch(r"[^@\s]+@" + re.escape(a.get("email_domain") or "") , email):
            return f"Use your @{a.get('email_domain')} email address.", name, email, reg, None
        if not name:
            return "Enter your full name.", name, email, reg, None
        return None, name, email, reg, email
    if mode == "email_list":
        if email not in allowed:
            return "This email is not on the list for this assessment.", name, email, reg, None
        if not name:
            return "Enter your full name.", name, email, reg, None
        return None, name, email, reg, email
    if mode == "name_list":
        if norm(reg) not in allowed and norm(name) not in allowed:
            return "Your name / registration number is not on the list for this assessment.", name, email, reg, None
        return None, name, email, reg, norm(reg) or norm(name)
    if not (name and reg):
        return "Enter your full name and registration number.", name, email, reg, None
    return None, name, email, reg, norm(reg)


def gatekeep(a, ident):
    """Attempt limits, device lock and paid seats. Returns (error, redirect_response)."""
    db = get_db()
    tries = [expire_if_due(x) for x in db.attempts.find({"assessment_id": a["_id"], "identity": ident})]
    running = [x for x in tries if not x.get("submitted")]
    if running:
        t = running[0]
        if t["token"] in session.get("attempts", []):
            return None, redirect(url_for("exam.take", token=t["token"]))
        if t.get("takeover"):
            db.attempts.update_one({"_id": t["_id"]}, {"$set": {"takeover": False}})
            session["attempts"] = session.get("attempts", []) + [t["token"]]
            return None, redirect(url_for("exam.take", token=t["token"]))
        return ("An attempt is already running for this candidate on another device. "
                "If your device failed, ask your tutor to allow you to continue here."), None
    from makeups import use_makeup
    m = use_makeup(a, ident, tries)
    if not m:
        if not is_open(a):
            return "This assessment is not open right now.", None
        if sum(1 for x in tries if not x.get("makeup_id")) >= int(a.get("max_attempts") or 1):
            return "You have used all your attempts.", None
    if not seats_left(a, ident):
        return "This assessment has reached the number of candidates it was set up for. Tell your tutor.", None
    return None, None


@bp.route("/a/<slug>", methods=["GET", "POST"])
def entry(slug):
    a = get_db().assessments.find_one({"slug": slug})
    if not a:
        abort(404)
    seb_ok = (not a.get("require_seb")) or "SEB" in request.headers.get("User-Agent", "")
    error = None
    if request.method == "POST" and seb_ok:
        error, name, email, reg, ident = check_entry(a, request.form)
        if not error:
            error, resp = gatekeep(a, ident)
            if resp:
                return resp
        if not error:
            if a.get("verify_email") and email:
                err = send_code(email, "candidate", name)
                session["cand_email"] = email
                session["cand_pending"] = {"slug": slug, "name": name, "email": email, "reg": reg, "ident": ident}
                flash(err or f"We sent a 6-digit code to {email}.", "warn" if err else "ok")
                return redirect(url_for("exam.verify", slug=slug))
            return start_attempt(a, name, email, reg, ident)
    from makeups import has_open_makeups
    open_ = is_open(a)
    makeup_only = not open_ and has_open_makeups(a)
    return render_template("exam/entry.html", a=a, error=error, seb_ok=seb_ok, open=open_ or makeup_only,
                           makeup_only=makeup_only, total=a_total(a))


@bp.route("/a/<slug>/verify", methods=["GET", "POST"])
def verify(slug):
    a = get_db().assessments.find_one({"slug": slug})
    p = session.get("cand_pending")
    if not a or not p or p["slug"] != slug:
        return redirect(url_for("exam.entry", slug=slug))
    if request.method == "POST":
        err = check_otp(p["email"], "candidate", request.form.get("code", ""))
        if err:
            flash(err, "error")
        else:
            session.pop("cand_pending", None)
            error, resp = gatekeep(a, p["ident"])
            if resp:
                return resp
            if error:
                flash(error, "error")
                return redirect(url_for("exam.entry", slug=slug))
            return start_attempt(a, p["name"], p["email"], p["reg"], p["ident"])
    return render_template("auth/otp.html", email=p["email"], heading=f"Confirm your email for {a['title']}",
                           action=url_for("exam.verify", slug=slug), resend=url_for("auth.resend", purpose="candidate"),
                           protected=True)


@bp.route("/a/t/<token>")
def take(token):
    t = owned(token)
    if t.get("submitted"):
        return redirect(url_for("exam.result", token=token))
    a = source(t)
    qmap = {q["id"]: q for q in a.get("questions", [])}
    questions = []
    for qid in t["order"]["q"]:
        q = qmap.get(qid)
        if not q:
            continue
        cmap = {c["id"]: c for c in q["choices"]}
        # Only id + text reach the browser; correct answers stay on the server.
        questions.append({"id": qid, "text": q["text"], "marks": q.get("marks", 1),
                          "choices": [{"id": cid, "text": cmap[cid]["text"]} for cid in t["order"]["c"].get(qid, []) if cid in cmap]})
    remaining = int((t["deadline"] - now()).total_seconds()) if t.get("deadline") else None
    return render_template("exam/take.html", a=a, t=t, questions=questions, remaining=remaining, answers=t.get("answers") or {})


@bp.post("/api/attempt/<token>/answer")
def api_answer(token):
    t = owned(token)
    if t.get("submitted"):
        return jsonify(ok=False, submitted=True), 409
    d = request.get_json(silent=True) or {}
    qid, cid = str(d.get("q")), d.get("c")
    if qid not in t["order"]["c"] or (cid is not None and str(cid) not in t["order"]["c"][qid]):
        abort(400)
    key = f"answers.{qid}"
    if cid is None:
        get_db().attempts.update_one({"_id": t["_id"]}, {"$unset": {key: ""}})
    else:
        get_db().attempts.update_one({"_id": t["_id"]}, {"$set": {key: str(cid)}})
    n = len((get_db().attempts.find_one({"_id": t["_id"]}).get("answers") or {}))
    return jsonify(ok=True, answered=n)


@bp.post("/api/attempt/<token>/violation")
def api_violation(token):
    t = owned(token)
    if t.get("submitted"):
        return jsonify(submitted=True)
    kind = str((request.get_json(silent=True) or {}).get("kind", "unknown"))[:60]
    get_db().attempts.update_one({"_id": t["_id"]}, {"$inc": {"violations": 1}, "$push": {"logs": {"kind": kind, "at": now()}}})
    t = get_db().attempts.find_one({"_id": t["_id"]})
    a = source(t)
    limit = int(a.get("max_violations") or 0)
    if limit and t["violations"] >= limit:
        finalize(t, "violations")
        return jsonify(submitted=True, violations=t["violations"], limit=limit)
    return jsonify(submitted=False, violations=t["violations"], limit=limit)


@bp.post("/a/t/<token>/submit")
def submit(token):
    finalize(owned(token), "submitted")
    return redirect(url_for("exam.result", token=token))


@bp.route("/a/t/<token>/result")
def result(token):
    t = owned(token)
    if not t.get("submitted"):
        return redirect(url_for("exam.take", token=token))
    if t.get("course_id"):
        return redirect(url_for("courses.item", cid=t["course_id"], iid=t["item_id"], r=token))
    a = source(t)
    closed = bool(a.get("close_at") and now() > a["close_at"])
    review = []
    if a.get("show_answers") and closed:
        for q in a.get("questions", []):
            chosen = (t.get("answers") or {}).get(q["id"])
            review.append({"q": q, "chosen": chosen, "right": next((c for c in q["choices"] if c.get("correct")), None)})
    return render_template("exam/result.html", a=a, t=t, review=review, closed=closed)
