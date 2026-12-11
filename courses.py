"""Courses as learning paths: lessons (with an optional quiz), CATs in between, a final exam.

Rules
* Items open strictly in order: an item opens only when every item before it is passed.
* Lesson: the student opens it, studies (videos are optional Google Drive links, a zip of
  videos, notes), then confirms "I have finished". If the tutor set a minimum study time,
  that button opens only after that many minutes. If the lesson has questions, the quiz
  then opens; passing it completes the lesson.
* Failing a lesson quiz locks the quiz again: the student must go back through the lesson
  (same minimum time) before the next try. Correct answers are never shown.
* CAT / exam: questions only. After a fail the student waits the minimum study time before
  retrying; a maximum number of attempts can be set (the tutor can reset a student).
* Passing the last item completes the course; student and tutor get an email.
Quiz attempts use the same secure exam engine as shared assessments (routes_exam).
"""
import csv
import io
import random
import re
import secrets
from datetime import timedelta

from flask import (Blueprint, Response, abort, flash, redirect, render_template, request, session,
                   url_for)
from werkzeug.security import generate_password_hash

from core import (cfg, current_user, gen_id, gen_password, get_db, login_required, now, oid, valid_email)
from mailer import read_upload, send_email

bp = Blueprint("courses", __name__)
KINDS = {"lesson": "Lesson", "cat": "CAT", "exam": "Final exam"}
ENROL_MODES = {
    "code": "Students join with the course code",
    "school": "Any approved student of my school can join",
    "tutor": "Only students I add",
}


# ======================================================================= logic
def get_course(cid):
    c = get_db().courses.find_one({"_id": oid(cid)})
    if not c:
        abort(404)
    return c


def find_item(c, iid):
    for i, it in enumerate(c.get("items", [])):
        if it["id"] == iid:
            return i, it
    abort(404)


def item_source(cid, iid):
    c = get_db().courses.find_one({"_id": cid})
    _, it = find_item(c, iid)
    return {"_id": None, "title": f"{c['title']}: {it['title']}", "kind": KINDS[it["kind"]].upper(),
            "questions": it.get("questions", []), "max_violations": int(c.get("max_violations", 3)),
            "require_fullscreen": it["kind"] in ("cat", "exam"), "show_score": True, "show_answers": False,
            "close_at": None, "pass_mark": float(it.get("pass_mark") or 50), "time_limit": int(it.get("time_limit") or 0),
            "institution_id": c.get("institution_id"), "tutor_id": c["tutor_id"]}


def get_progress(user_id, c):
    db = get_db()
    p = db.course_progress.find_one({"user_id": user_id, "course_id": c["_id"]})
    if not p:
        p = {"user_id": user_id, "course_id": c["_id"], "items": {}, "started": now(), "completed_at": None,
             "institution_id": c.get("institution_id")}
        p["_id"] = db.course_progress.insert_one(p).inserted_id
    return p


def item_states(c, p):
    """List of (item, state dict) in order, applying the strict-order rule."""
    out, open_ = [], True
    for it in c.get("items", []):
        st = dict((p or {}).get("items", {}).get(it["id"], {}))
        passed = st.get("status") == "passed"
        st["locked"] = not open_
        st.setdefault("status", "new")
        st.setdefault("attempts", 0)
        out.append((it, st))
        open_ = open_ and passed
    return out


def percent(c, p):
    items = c.get("items", [])
    if not items or not p:
        return 0
    done = sum(1 for it in items if p.get("items", {}).get(it["id"], {}).get("status") == "passed")
    return round(100 * done / len(items))


def wait_left(it, st):
    """Seconds before the student may confirm the lesson / retry the CAT or exam."""
    mins = int(it.get("min_minutes") or 0)
    if not mins:
        return 0
    if it["kind"] == "lesson":
        start = st.get("opened_at")
        if not start:
            return mins * 60
    else:
        start = st.get("failed_at")
        if not start or st.get("status") != "failed":
            return 0
    return max(0, int((start + timedelta(minutes=mins) - now()).total_seconds()))


def attempts_left(it, st):
    m = int(it.get("max_attempts") or 0)
    return None if not m else max(0, m - int(st.get("attempts") or 0))


def set_item(p, iid, **fields):
    get_db().course_progress.update_one({"_id": p["_id"]}, {"$set": {f"items.{iid}.{k}": v for k, v in fields.items()}})


def on_attempt_finished(t):
    """Called once when a course quiz/CAT/exam attempt is marked."""
    db = get_db()
    c = db.courses.find_one({"_id": t["course_id"]})
    if not c:
        return
    _, it = find_item(c, t["item_id"])
    p = get_progress(t["user_id"], c)
    st = p.get("items", {}).get(it["id"], {})
    pct = float(t.get("pct") or 0)
    passed = pct >= float(it.get("pass_mark") or 50)
    upd = {"attempts": int(st.get("attempts") or 0) + 1, "last_pct": pct, "best": max(pct, float(st.get("best") or 0)),
           "last_token": t["token"]}
    if passed:
        upd.update(status="passed", passed_at=now())
    else:
        upd.update(status="failed", failed_at=now(), ack=False, opened_at=None)
    set_item(p, it["id"], **upd)
    p = db.course_progress.find_one({"_id": p["_id"]})
    if passed and all(p["items"].get(x["id"], {}).get("status") == "passed" for x in c.get("items", [])) and not p.get("completed_at"):
        db.course_progress.update_one({"_id": p["_id"]}, {"$set": {"completed_at": now()}})
        u = db.users.find_one({"_id": t["user_id"]})
        if u:
            send_email(u["email"], f"Course completed: {c['title']}", "course_done", name=u["name"], course=c, student=True)
            send_email(c.get("tutor_email"), f"{u['name']} completed {c['title']}", "course_done", name=u["name"], course=c, student=False)


def start_quiz(c, it, user):
    src = item_source(c["_id"], it["id"])
    qs = list(src["questions"])
    random.shuffle(qs)
    order = {"q": [q["id"] for q in qs], "c": {}}
    for q in qs:
        cs = [x["id"] for x in q["choices"]]
        random.shuffle(cs)
        order["c"][q["id"]] = cs
    start = now()
    t = {"token": secrets.token_urlsafe(24), "assessment_id": None, "course_id": c["_id"], "item_id": it["id"],
         "user_id": user["_id"], "name": user["name"], "email": user["email"], "reg": user.get("reg_no") or None,
         "identity": user["email"], "institution_id": c.get("institution_id"), "tutor_id": c["tutor_id"],
         "kind": src["kind"], "title": src["title"], "started": start,
         "deadline": start + timedelta(minutes=src["time_limit"]) if src["time_limit"] else None, "submitted": None,
         "order": order, "answers": {}, "violations": 0, "logs": [], "takeover": False,
         "ip": request.headers.get("X-Forwarded-For", request.remote_addr), "ua": request.headers.get("User-Agent", "")[:300]}
    get_db().attempts.insert_one(t)
    session["attempts"] = session.get("attempts", [])[-20:] + [t["token"]]
    return t


def parse_bulk(text):
    from routes_tutor import parse_bulk as pb
    return pb(text)


# ======================================================================= tutor
def my_course(cid):
    c = get_course(cid)
    if c["tutor_id"] != current_user()["_id"]:
        abort(404)
    return c


@bp.post("/tutor/courses/new")
@login_required("tutor")
def course_new():
    me = current_user()
    title = request.form.get("title", "").strip()
    if not title:
        flash("Give the course a title.", "error")
        return redirect("/tutor")
    cid = get_db().courses.insert_one({
        "title": title, "code": request.form.get("code", "").strip(), "description": "", "links": [], "items": [],
        "students": [], "published": False, "max_violations": 3, "enrol_mode": "code", "enrol_code": gen_id(6).upper(), "tutor_id": me["_id"], "tutor_name": me["name"],
        "tutor_email": me["email"], "institution_id": me.get("institution_id"),
        "institution_name": me.get("institution_name", ""), "created": now()}).inserted_id
    flash("Course created. Add lessons, CATs and a final exam.", "ok")
    return redirect(url_for("courses.manage", cid=cid))


@bp.route("/tutor/courses/<cid>", methods=["GET", "POST"])
@login_required("tutor")
def manage(cid):
    c = my_course(cid)
    db = get_db()
    created = []
    if request.method == "POST":
        f = request.form
        act = f.get("action")
        if act == "details":
            db.courses.update_one({"_id": c["_id"]}, {"$set": {
                "title": f.get("title", c["title"]).strip() or c["title"], "code": f.get("code", "").strip(),
                "description": f.get("description", ""), "max_violations": max(0, int(f.get("max_violations") or 0))}})
            flash("Course saved.", "ok")
        elif act == "publish":
            if not c.get("published") and not c.get("items"):
                flash("Add at least one lesson first.", "error")
            else:
                bad = [it["title"] for it in c.get("items", []) if it["kind"] in ("cat", "exam") and not it.get("questions")]
                if bad and not c.get("published"):
                    flash("Add questions to: " + ", ".join(bad), "error")
                else:
                    db.courses.update_one({"_id": c["_id"]}, {"$set": {"published": not c.get("published")}})
        elif act == "link":
            url = f.get("url", "").strip()
            if not re.match(r"^https://", url):
                flash("Paste a full https:// link (Google Drive folder, zip of videos, notes).", "error")
            else:
                db.courses.update_one({"_id": c["_id"]}, {"$push": {"links": {
                    "id": gen_id(6), "title": f.get("title", "").strip() or "Course materials", "url": url,
                    "note": f.get("note", "").strip()}}})
        elif act == "unlink":
            db.courses.update_one({"_id": c["_id"]}, {"$pull": {"links": {"id": f.get("id")}}})
        elif act == "add_item":
            kind = f.get("kind") if f.get("kind") in KINDS else "lesson"
            title = f.get("title", "").strip() or KINDS[kind]
            it = {"id": gen_id(6), "kind": kind, "title": title, "notes": "", "links": [], "questions": [],
                  "pass_mark": 50.0, "min_minutes": 0, "time_limit": 0 if kind == "lesson" else 30,
                  "max_attempts": 0 if kind == "lesson" else 2}
            db.courses.update_one({"_id": c["_id"]}, {"$push": {"items": it}})
            return redirect(url_for("courses.item_edit", cid=cid, iid=it["id"]))
        elif act in ("up", "down", "delete"):
            items = list(c.get("items", []))
            i, _ = find_item(c, f.get("iid"))
            if act == "delete":
                items.pop(i)
            else:
                j = i - 1 if act == "up" else i + 1
                if 0 <= j < len(items):
                    items[i], items[j] = items[j], items[i]
            db.courses.update_one({"_id": c["_id"]}, {"$set": {"items": items}})
        elif act == "enrol":
            me = current_user()
            for raw in f.get("lines", "").splitlines():
                parts = [x.strip() for x in raw.split(",")]
                if len(parts) < 2 or not valid_email(parts[1].lower()):
                    continue
                email = parts[1].lower()
                u = db.users.find_one({"email": email})
                if not u:
                    pw = gen_password()
                    uid = db.users.insert_one({"name": parts[0], "email": email, "reg_no": parts[2] if len(parts) > 2 else "",
                                               "role": "student", "password": generate_password_hash(pw),
                                               "must_change_password": True, "email_verified": True, "status": "active",
                                               "institution_id": me.get("institution_id"),
                                               "institution_name": me.get("institution_name", ""), "created": now()}).inserted_id
                    ok, _ = send_email(email, f"You're enrolled in {c['title']}", "welcome", name=parts[0],
                                       temp_password=pw, course=c, institution=None, pending=False)
                    created.append({"name": parts[0], "email": email, "emailed": ok})
                    u = {"_id": uid, "role": "student"}
                if u["role"] == "student":
                    db.courses.update_one({"_id": c["_id"]}, {"$addToSet": {"students": u["_id"]}})
            flash(f"Students enrolled. {len(created)} new account(s); login details were emailed.", "ok")
        elif act == "remove":
            db.courses.update_one({"_id": c["_id"]}, {"$pull": {"students": oid(f.get("uid"))}})
        elif act == "enrolment":
            mode = f.get("enrol_mode") if f.get("enrol_mode") in ENROL_MODES else "code"
            upd = {"enrol_mode": mode}
            if f.get("new_code") or not c.get("enrol_code"):
                upd["enrol_code"] = gen_id(6).upper()
            db.courses.update_one({"_id": c["_id"]}, {"$set": upd})
            flash("Enrolment settings saved.", "ok")
        if not created:
            return redirect(url_for("courses.manage", cid=cid))
        c = my_course(cid)
    students = list(db.users.find({"_id": {"$in": c.get("students", [])}}).sort("name", 1))
    subs = list(db.uploads.find({"course_id": c["_id"]}).sort("created", -1).limit(50))
    progs = {p["user_id"]: p for p in db.course_progress.find({"course_id": c["_id"]})}
    done = sum(1 for p in progs.values() if p.get("completed_at"))
    return render_template("tutor/course.html", c=c, students=students, subs=subs, created=created, KINDS=KINDS,
                           ENROL_MODES=ENROL_MODES,
                           progs=progs, pct=lambda p: percent(c, p), done=done)


@bp.route("/tutor/courses/<cid>/items/<iid>", methods=["GET", "POST"])
@login_required("tutor")
def item_edit(cid, iid):
    c = my_course(cid)
    i, it = find_item(c, iid)
    db = get_db()
    if request.method == "POST":
        f = request.form
        mode = f.get("mode")
        if mode == "settings":
            links = []
            for line in f.get("links", "").splitlines():
                if "|" in line:
                    t, u = line.split("|", 1)
                else:
                    t, u = "", line
                u = u.strip()
                if re.match(r"^https://", u):
                    links.append({"title": t.strip() or "Open lesson video / file", "url": u})
            it.update(title=f.get("title", it["title"]).strip() or it["title"], notes=f.get("notes", ""), links=links,
                      pass_mark=min(100.0, max(0.0, float(f.get("pass_mark") or 50))),
                      min_minutes=max(0, int(f.get("min_minutes") or 0)), time_limit=max(0, int(f.get("time_limit") or 0)),
                      max_attempts=max(0, int(f.get("max_attempts") or 0)))
            flash("Saved.", "ok")
        elif mode == "bulk":
            new = parse_bulk(f.get("bulk", ""))
            it.setdefault("questions", []).extend(new)
            flash(f"{len(new)} question(s) added." + ("" if new else " Check the format: one '*' per question."), "ok" if new else "warn")
        elif mode == "single":
            texts = [f.get(f"c{k}", "").strip() for k in range(6)]
            correct = f.get("correct")
            if not f.get("text", "").strip() or sum(1 for t in texts if t) < 2 or correct is None or not texts[int(correct)]:
                flash("Write the question, at least two choices, and tick the correct one.", "error")
            else:
                it.setdefault("questions", []).append({"id": gen_id(6), "text": f["text"].strip(), "marks": float(f.get("marks") or 1),
                                                       "choices": [{"id": gen_id(6), "text": t, "correct": k == int(correct)}
                                                                   for k, t in enumerate(texts) if t]})
                flash("Question added.", "ok")
        elif mode == "delete":
            it["questions"] = [q for q in it.get("questions", []) if q["id"] != f.get("qid")]
        c["items"][i] = it
        db.courses.update_one({"_id": c["_id"]}, {"$set": {"items": c["items"]}})
        return redirect(url_for("courses.item_edit", cid=cid, iid=iid) + ("#q" if mode in ("bulk", "single", "delete") else ""))
    return render_template("tutor/course_item.html", c=c, it=it, n=i + 1, KINDS=KINDS)


@bp.route("/tutor/courses/<cid>/progress")
@login_required("tutor")
def progress(cid):
    c = my_course(cid)
    db = get_db()
    students = list(db.users.find({"_id": {"$in": c.get("students", [])}}).sort("name", 1))
    rows = []
    for s in students:
        p = db.course_progress.find_one({"user_id": s["_id"], "course_id": c["_id"]})
        rows.append({"s": s, "p": p, "pct": percent(c, p), "states": item_states(c, p)})
    if request.args.get("csv"):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Name", "Email", "Reg no", "Progress %", "Completed"] + [f"{KINDS[it['kind']]}: {it['title']}" for it in c["items"]])
        for r in rows:
            w.writerow([r["s"]["name"], r["s"]["email"], r["s"].get("reg_no", ""), r["pct"],
                        "yes" if r["p"] and r["p"].get("completed_at") else "no"] +
                       [f"{st['status']} ({st.get('best', '')}%)" if st.get("attempts") else st["status"] for _, st in r["states"]])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=course_progress.csv"})
    return render_template("tutor/course_progress.html", c=c, rows=rows, KINDS=KINDS)


@bp.post("/tutor/courses/<cid>/reset/<uid>/<iid>")
@login_required("tutor")
def reset_item(cid, uid, iid):
    c = my_course(cid)
    p = get_db().course_progress.find_one({"user_id": oid(uid), "course_id": c["_id"]})
    if p:
        set_item(p, iid, attempts=0, status="new", ack=False, opened_at=None, failed_at=None)
        flash("Reset. The student can take it again.", "ok")
    return redirect(url_for("courses.progress", cid=cid))


# ======================================================================= student
def course_for_student(cid):
    me = current_user()
    c = get_course(cid)
    preview = c["tutor_id"] == me["_id"]
    if not preview and (me["_id"] not in c.get("students", []) or not c.get("published")):
        abort(404)
    return me, c, preview


@bp.route("/learn")
@login_required()
def home():
    me = current_user()
    db = get_db()
    items = []
    for c in db.courses.find({"students": me["_id"], "published": True}).sort("created", -1):
        p = db.course_progress.find_one({"user_id": me["_id"], "course_id": c["_id"]})
        items.append({"c": c, "pct": percent(c, p), "done": bool(p and p.get("completed_at"))})
    catalogue = []
    if me.get("institution_id") and me.get("membership", "active") == "active":
        catalogue = list(db.courses.find({"institution_id": me["institution_id"], "published": True,
                                          "enrol_mode": "school", "students": {"$ne": me["_id"]}}).sort("title", 1))
    inst = db.institutions.find_one({"_id": me.get("institution_id")}) if me.get("institution_id") else None
    return render_template("student/home.html", items=items, catalogue=catalogue, inst=inst,
                           pending=me.get("membership") == "pending", rejected=me.get("membership") == "rejected")


def can_self_enrol(me):
    return me["role"] == "student" and me.get("membership", "active") == "active"


@bp.post("/learn/join")
@login_required("student")
def join_code():
    me = current_user()
    code = request.form.get("code", "").strip().upper()
    c = get_db().courses.find_one({"enrol_code": code, "published": True, "enrol_mode": {"$in": ["code", "school"]}}) if code else None
    if not can_self_enrol(me):
        flash("Your school has not approved your account yet.", "warn")
    elif not c:
        flash("No open course has that code. Check it with your tutor.", "error")
    else:
        get_db().courses.update_one({"_id": c["_id"]}, {"$addToSet": {"students": me["_id"]}})
        flash(f"You joined {c['title']}.", "ok")
        return redirect(url_for("courses.course", cid=c["_id"]))
    return redirect(url_for("courses.home"))


@bp.post("/learn/join/<cid>")
@login_required("student")
def join_school(cid):
    me = current_user()
    c = get_course(cid)
    if not can_self_enrol(me) or c.get("enrol_mode") != "school" or not c.get("published") \
            or c.get("institution_id") != me.get("institution_id"):
        abort(403)
    get_db().courses.update_one({"_id": c["_id"]}, {"$addToSet": {"students": me["_id"]}})
    flash(f"You joined {c['title']}.", "ok")
    return redirect(url_for("courses.course", cid=cid))


@bp.route("/learn/course/<cid>", methods=["GET", "POST"])
@login_required()
def course(cid):
    me, c, preview = course_for_student(cid)
    if request.method == "POST":
        try:
            doc = read_upload(request.files.get("document"))
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("courses.course", cid=cid))
        from routes_auth import forward_document
        ok, err = forward_document(doc, f"Submission for {c['title']}", me, c.get("tutor_email"), course=c,
                                   note=request.form.get("note", "").strip())
        flash("Sent to your tutor's email. Keep your own copy: files are not stored here." if ok else (err or "Could not send."),
              "ok" if ok else "error")
        return redirect(url_for("courses.course", cid=cid))
    p = None if preview else get_progress(me["_id"], c)
    mine = list(get_db().uploads.find({"course_id": c["_id"], "from_email": me["email"]}).sort("created", -1).limit(10))
    return render_template("student/course.html", c=c, p=p, states=item_states(c, p), pct=percent(c, p), preview=preview,
                           mine=mine, KINDS=KINDS)


@bp.route("/learn/course/<cid>/item/<iid>")
@login_required()
def item(cid, iid):
    me, c, preview = course_for_student(cid)
    i, it = find_item(c, iid)
    p = None if preview else get_progress(me["_id"], c)
    states = item_states(c, p)
    st = states[i][1]
    if st["locked"] and not preview:
        flash("Finish the items before this one first.", "warn")
        return redirect(url_for("courses.course", cid=cid))
    if p and it["kind"] == "lesson" and st.get("status") != "passed" and not st.get("ack") and not st.get("opened_at"):
        set_item(p, iid, opened_at=now(), status="studying" if st["status"] == "new" else st["status"])
        st["opened_at"] = now()
    result = None
    if request.args.get("r"):
        result = get_db().attempts.find_one({"token": request.args["r"], "user_id": me["_id"]})
    nxt = states[i + 1][0] if i + 1 < len(states) else None
    return render_template("student/item.html", c=c, it=it, st=st, n=i + 1, total=len(states), preview=preview,
                           wait=wait_left(it, st) if p else 0, left=attempts_left(it, st), result=result, nxt=nxt,
                           KINDS=KINDS, pct=percent(c, p))


@bp.post("/learn/course/<cid>/item/<iid>/done")
@login_required()
def done(cid, iid):
    me, c, preview = course_for_student(cid)
    if preview:
        abort(403)
    i, it = find_item(c, iid)
    p = get_progress(me["_id"], c)
    st = item_states(c, p)[i][1]
    if st["locked"] or it["kind"] != "lesson":
        abort(403)
    w = wait_left(it, st)
    if w > 0:
        flash(f"Keep studying: you can confirm in {w // 60 + 1} minute(s).", "warn")
    elif it.get("questions"):
        set_item(p, iid, ack=True, ack_at=now())
        flash("Great. Now take the lesson quiz.", "ok")
    else:
        set_item(p, iid, ack=True, ack_at=now(), status="passed", passed_at=now())
        on_lesson_without_quiz(c, p, me)
        flash("Lesson complete. The next item is open.", "ok")
    return redirect(url_for("courses.item", cid=cid, iid=iid))


def on_lesson_without_quiz(c, p, me):
    p = get_db().course_progress.find_one({"_id": p["_id"]})
    if all(p["items"].get(x["id"], {}).get("status") == "passed" for x in c.get("items", [])) and not p.get("completed_at"):
        get_db().course_progress.update_one({"_id": p["_id"]}, {"$set": {"completed_at": now()}})
        send_email(me["email"], f"Course completed: {c['title']}", "course_done", name=me["name"], course=c, student=True)
        send_email(c.get("tutor_email"), f"{me['name']} completed {c['title']}", "course_done", name=me["name"], course=c, student=False)


@bp.post("/learn/course/<cid>/item/<iid>/start")
@login_required()
def start(cid, iid):
    me, c, preview = course_for_student(cid)
    if preview:
        abort(403)
    i, it = find_item(c, iid)
    p = get_progress(me["_id"], c)
    st = item_states(c, p)[i][1]
    db = get_db()
    running = db.attempts.find_one({"course_id": c["_id"], "item_id": iid, "user_id": me["_id"], "submitted": None})
    if running:
        from routes_exam import expire_if_due
        running = expire_if_due(running)
        if not running.get("submitted"):
            session["attempts"] = session.get("attempts", [])[-20:] + [running["token"]]
            return redirect(url_for("exam.take", token=running["token"]))
    problem = None
    if st["locked"]:
        problem = "Finish the items before this one first."
    elif not it.get("questions"):
        problem = "This item has no questions yet."
    elif st.get("status") == "passed":
        problem = "You already passed this."
    elif it["kind"] == "lesson" and not st.get("ack"):
        problem = "Go through the lesson and confirm you finished it first."
    elif attempts_left(it, st) == 0:
        problem = "No attempts left. Ask your tutor to reset it."
    elif it["kind"] != "lesson" and wait_left(it, st) > 0:
        problem = f"Revise first: you can retry in {wait_left(it, st) // 60 + 1} minute(s)."
    if problem:
        flash(problem, "warn")
        return redirect(url_for("courses.item", cid=cid, iid=iid))
    t = start_quiz(c, it, me)
    return redirect(url_for("exam.take", token=t["token"]))
