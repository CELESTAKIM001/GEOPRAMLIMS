"""Profiles and people pages: /account (everyone), tutor's students, school's student comparison."""
import statistics
from collections import defaultdict

from flask import Blueprint, abort, flash, redirect, render_template, request

from core import current_user, get_db, login_required, norm_phone, oid
from reports import behind, class_stats, passed, pct, student_report, summarise, test_key

bp = Blueprint("dash", __name__)


# ----------------------------------------------------------------- profile
@bp.route("/account", methods=["GET", "POST"])
@login_required()
def account():
    me = current_user()
    db = get_db()
    if request.method == "POST":
        f = request.form
        name = " ".join(f.get("name", "").split())
        upd = {}
        if len(name) < 3:
            flash("Enter your full name.", "error")
            return redirect("/account")
        upd["name"] = name
        if f.get("phone", "").strip():
            ph = norm_phone(f.get("phone"))
            if not ph:
                flash("Enter a valid Safaricom / Airtel number, e.g. 0712 345 678.", "error")
                return redirect("/account")
            upd["phone"] = ph
        elif me["role"] == "student":
            upd["phone"] = ""
        if me["role"] == "student":
            reg = f.get("reg_no", "").strip()
            if not reg:
                flash("Enter your registration / admission number.", "error")
                return redirect("/account")
            upd["reg_no"] = reg
        db.users.update_one({"_id": me["_id"]}, {"$set": upd})
        if me["role"] == "tutor":
            db.courses.update_many({"tutor_id": me["_id"]}, {"$set": {"tutor_name": name}})
        flash("Profile saved. Certificates already issued keep the name they were issued with.", "ok")
        return redirect("/account")
    inst = db.institutions.find_one({"_id": me.get("institution_id")}) if me.get("institution_id") else None
    return render_template("account.html", inst=inst)


# ----------------------------------------------------------------- tutor: my students
def tutor_scope(me):
    return {"tutor_id": me["_id"]}


@bp.route("/tutor/students")
@login_required("tutor")
def tutor_students():
    me = current_user()
    db = get_db()
    courses = list(db.courses.find({"tutor_id": me["_id"]}))
    by_user = defaultdict(list)
    for c in courses:
        for uid in c.get("students", []):
            by_user[uid].append(c)
    users = {u["_id"]: u for u in db.users.find({"_id": {"$in": list(by_user)}})}
    from courses import deadline_info, percent
    ts = list(db.attempts.find({"tutor_id": me["_id"], "submitted": {"$ne": None}}))
    by_uid, by_ident = defaultdict(list), defaultdict(list)
    for t in ts:
        if t.get("user_id"):
            by_uid[t["user_id"]].append(t)
        else:
            by_ident[t.get("identity") or t.get("email") or t.get("name")].append(t)
    rows = []
    for uid, cs in by_user.items():
        u = users.get(uid)
        if not u:
            continue
        mine = by_uid.get(uid, []) + by_ident.pop(u["email"], []) + (by_ident.pop(u.get("reg_no"), []) if u.get("reg_no") else [])
        progs, late = [], 0
        for c in cs:
            p = db.course_progress.find_one({"user_id": uid, "course_id": c["_id"]})
            pc = percent(c, p)
            progs.append(pc)
            late += behind({"done": bool(p and p.get("completed_at")), "time": deadline_info(c, p), "pct": pc})
        rows.append({"u": u, "courses": len(cs), "progress": statistics.mean(progs) if progs else 0, "late": late,
                     "certs": db.certificates.count_documents({"user_id": uid, "tutor_id": me["_id"], "revoked": {"$ne": True}}),
                     **summarise(mine)})
    q = request.args.get("q", "").strip().lower()
    if q:
        rows = [r for r in rows if q in " ".join([r["u"]["name"], r["u"]["email"], r["u"].get("reg_no") or ""]).lower()]
    rows.sort(key=lambda r: r["u"]["name"].lower())
    others = []
    for ident, g in by_ident.items():
        others.append({"ident": ident, "name": g[-1].get("name"), "reg": g[-1].get("reg"), **summarise(g)})
    others.sort(key=lambda r: (r["name"] or "").lower())
    return render_template("tutor/students.html", rows=rows, others=others, q=q)


@bp.route("/tutor/students/<uid>")
@login_required("tutor")
def tutor_student(uid):
    me = current_user()
    db = get_db()
    u = db.users.find_one({"_id": oid(uid), "role": "student"})
    if not u:
        abort(404)
    in_course = db.courses.find_one({"tutor_id": me["_id"], "students": u["_id"]})
    R = student_report(u, scope=tutor_scope(me), course_query={"tutor_id": me["_id"]})
    if not in_course and not R["rows"]:
        abort(404)
    inst = db.institutions.find_one({"_id": u.get("institution_id")}) if u.get("institution_id") else None
    return render_template("report/student_page.html", u=u, R=R, behind=behind, inst=inst, back=("/tutor/students", "My students"),
                           scope_note="Only your courses and assessments are shown.")


# ----------------------------------------------------------------- school: compare students
COLORS = ["#C8102E", "#111111", "#2F6FDE", "#1E9E6A"]


def inst_scope(iid):
    a_ids = [a["_id"] for a in get_db().assessments.find({"institution_id": iid}, {"_id": 1})]
    return {"$or": [{"institution_id": iid}, {"assessment_id": {"$in": a_ids}}]}


def person(ident, iid):
    """A student by identity (email, reg. no. or name): their account if they have one, else a stand-in."""
    db = get_db()
    u = None
    if "@" in ident:
        u = db.users.find_one({"email": ident})
    if not u:
        u = db.users.find_one({"institution_id": iid, "role": "student", "reg_no": ident})
    return u or {"_id": None, "name": ident, "email": ident if "@" in ident else None, "identity": ident}


@bp.route("/institution/compare")
@login_required("tutor")
def compare():
    from routes_inst import owner_only
    me, inst = owner_only()
    ids = [i for i in request.args.getlist("id") if i][:4]
    if len(ids) < 2:
        flash("Tick 2 to 4 students to compare.", "warn")
        return redirect("/institution/students")
    scope = inst_scope(inst["_id"])
    people = []
    for i, ident in enumerate(ids):
        u = person(ident, inst["_id"])
        R = student_report(u, scope=scope, course_query={"institution_id": inst["_id"]}) if u.get("_id") else \
            student_report(u, scope=scope)
        if u.get("_id") is None:
            R["courses"], R["certs"] = [], []
        people.append({"ident": ident, "u": u, "R": R, "color": COLORS[i]})
    # every test any of them sat, oldest first
    tests = {}
    for pp in people:
        for r in pp["R"]["rows"]:
            k = test_key(r["t"])
            if k not in tests or r["when"] < tests[k]["when"]:
                tests[k] = {"key": k, "title": r["title"], "kind": r["kind"], "when": r["when"]}
    tests = sorted(tests.values(), key=lambda x: x["when"])
    cls = class_stats([t["key"] for t in tests])
    for pp in people:
        best = {}
        for r in pp["R"]["rows"]:
            k = test_key(r["t"])
            best[k] = max(best.get(k, 0.0), r["pct"])
        pp["scores"] = [best.get(t["key"]) for t in tests]
    labels = [t["title"] for t in tests]
    series = [{"name": pp["u"]["name"], "color": pp["color"], "pts": pp["scores"]} for pp in people]
    series.append({"name": "Class average", "color": "#9A9A9A", "dash": True,
                   "pts": [(cls.get(t["key"]) or {}).get("avg") for t in tests]})
    # shared courses
    course_ids = {}
    for pp in people:
        for x in pp["R"]["courses"]:
            course_ids[x["c"]["_id"]] = x["c"]["title"]
    course_tbl = []
    for cid, title in course_ids.items():
        course_tbl.append({"title": title, "vals": [next((x for x in pp["R"]["courses"] if x["c"]["_id"] == cid), None) for pp in people]})
    return render_template("inst/compare.html", inst=inst, people=people, tests=tests, cls=cls, labels=labels,
                           series=series, course_tbl=course_tbl)
