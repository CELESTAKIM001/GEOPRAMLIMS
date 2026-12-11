"""Institution owner: full student performance analytics across all tutors, courses and assessments."""
import csv
from datetime import datetime
import io
import statistics
from collections import defaultdict

from flask import Blueprint, Response, abort, render_template, request

from core import current_user, get_db, login_required, to_local

bp = Blueprint("inst", __name__, url_prefix="/institution")


def owner_only():
    me = current_user()
    if me.get("inst_role") != "owner" or not me.get("institution_id"):
        abort(403)
    return me, get_db().institutions.find_one({"_id": me["institution_id"]})


def inst_attempts(iid):
    db = get_db()
    a_ids = [a["_id"] for a in db.assessments.find({"institution_id": iid}, {"_id": 1})]
    q = {"submitted": {"$ne": None}, "$or": [{"institution_id": iid}, {"assessment_id": {"$in": a_ids}}]}
    return list(db.attempts.find(q).sort("submitted", 1))


def pct(t):
    return float(t.get("pct") if t.get("pct") is not None else (100 * t["score"] / t["max_score"] if t.get("max_score") else 0))


def passed(t):
    return t.get("passed") if t.get("passed") is not None else pct(t) >= float(t.get("pass_mark") or 50)


def summarise(ts):
    if not ts:
        return {"n": 0, "avg": None, "pass_rate": None, "best": None}
    ps = [pct(t) for t in ts]
    return {"n": len(ts), "avg": statistics.mean(ps), "pass_rate": 100 * sum(1 for t in ts if passed(t)) / len(ts),
            "best": max(ps)}


@bp.route("")
@login_required("tutor")
def overview():
    me, inst = owner_only()
    db = get_db()
    iid = inst["_id"]
    ts = inst_attempts(iid)
    tutors = list(db.users.find({"institution_id": iid, "role": "tutor"}))
    courses = list(db.courses.find({"institution_id": iid}))
    assessments = {a["_id"]: a for a in db.assessments.find({"institution_id": iid})}

    # by assessment / course test (latest 12 with attempts)
    groups = defaultdict(list)
    for t in ts:
        key = t.get("assessment_id") or (t.get("course_id"), t.get("item_id"))
        groups[key].append(t)
    by_test = []
    for key, g in groups.items():
        title = g[-1].get("title") or (assessments.get(key) or {}).get("title") or "Assessment"
        kind = g[-1].get("kind") or (assessments.get(key) or {}).get("kind") or ""
        by_test.append({"title": title, "kind": kind, "last": g[-1]["submitted"], **summarise(g)})
    by_test.sort(key=lambda x: x["last"], reverse=True)
    by_test = by_test[:12]

    # attempts and average by month (last 12 months that have data)
    months = defaultdict(list)
    for t in ts:
        months[to_local(t["submitted"]).strftime("%Y-%m")].append(t)
    by_month = [{"label": to_local(g[0]["submitted"]).strftime("%b %y"), **summarise(g)} for _, g in sorted(months.items())][-12:]

    # score distribution
    hist = [0] * 10
    for t in ts:
        hist[min(9, int(pct(t) // 10))] += 1
    hist = [{"label": f"{i * 10}–{i * 10 + 9 if i < 9 else 100}", "n": n} for i, n in enumerate(hist)]

    # tutors
    by_tutor = []
    for tu in tutors:
        g = [t for t in ts if t.get("tutor_id") == tu["_id"] or (assessments.get(t.get("assessment_id")) or {}).get("tutor_id") == tu["_id"]]
        by_tutor.append({"name": tu["name"], "assessments": sum(1 for a in assessments.values() if a["tutor_id"] == tu["_id"]),
                         "courses": sum(1 for c in courses if c["tutor_id"] == tu["_id"]), **summarise(g)})
    by_tutor.sort(key=lambda x: x["n"], reverse=True)

    # courses
    from courses import percent
    by_course = []
    for c in courses:
        progs = list(db.course_progress.find({"course_id": c["_id"], "user_id": {"$in": c.get("students", [])}}))
        enrolled = len(c.get("students", []))
        from courses import deadline_info
        from reports import behind
        late = sum(behind({"done": bool(p.get("completed_at")), "time": deadline_info(c, p), "pct": percent(c, p)}) for p in progs)
        by_course.append({"title": c["title"], "tutor": c.get("tutor_name"), "enrolled": enrolled,
                          "completed": sum(1 for p in progs if p.get("completed_at")), "late": late,
                          "certs": db.certificates.count_documents({"course_id": c["_id"], "revoked": {"$ne": True}}),
                          "progress": statistics.mean([percent(c, p) for p in progs]) if progs else 0})
    s = summarise(ts)
    kpi = {"tutors": len(tutors), "assessments": len(assessments), "courses": len(courses),
           "candidates": len({t.get("identity") for t in ts}), "attempts": s["n"], "avg": s["avg"], "pass_rate": s["pass_rate"],
           "students": len({u for c in courses for u in c.get("students", [])}),
           "completed": sum(c["completed"] for c in by_course),
           "certs": db.certificates.count_documents({"institution_id": iid, "revoked": {"$ne": True}}),
           "late": sum(c["late"] for c in by_course)}
    return render_template("inst/overview.html", inst=inst, kpi=kpi, by_test=by_test, by_month=by_month, hist=hist,
                           by_tutor=by_tutor, by_course=by_course)


def student_rows(iid):
    """Every registered student of the school, plus anyone who sat the school's tests with a code/link."""
    db = get_db()
    from courses import deadline_info, percent
    from reports import behind, grade
    users = list(db.users.find({"institution_id": iid, "role": "student", "membership": {"$ne": "rejected"}}))
    by_id = {u["_id"]: u for u in users}
    by_reg = {u["reg_no"]: u for u in users if u.get("reg_no")}
    rows = {u["email"]: {"id": u["email"], "name": u["name"], "email": u["email"], "reg": u.get("reg_no"), "user": u,
                         "attempts": []} for u in users}
    for t in inst_attempts(iid):
        u = by_id.get(t.get("user_id")) or (rows.get(t.get("email")) or {}).get("user") or by_reg.get(t.get("reg"))
        key = u["email"] if u else (t.get("identity") or t.get("email") or t.get("reg") or t.get("name"))
        r = rows.setdefault(key, {"id": key, "name": t.get("name"), "email": t.get("email"), "reg": t.get("reg"),
                                  "user": None, "attempts": []})
        r["attempts"].append(t)
    courses = list(db.courses.find({"institution_id": iid, "published": True}))
    out = []
    for r in rows.values():
        s_ = summarise(r["attempts"])
        extra = {"courses": 0, "progress": None, "completed": 0, "certs": 0, "late": 0}
        u = r["user"]
        if u:
            mine = [c for c in courses if u["_id"] in c.get("students", [])]
            progs = []
            for c in mine:
                p = db.course_progress.find_one({"user_id": u["_id"], "course_id": c["_id"]})
                pc = percent(c, p)
                done = bool(p and p.get("completed_at"))
                progs.append(pc)
                extra["completed"] += done
                extra["late"] += behind({"done": done, "time": deadline_info(c, p), "pct": pc})
            extra.update(courses=len(mine), progress=sum(progs) / len(progs) if progs else None,
                         certs=db.certificates.count_documents({"user_id": u["_id"], "institution_id": iid, "revoked": {"$ne": True}}))
        last = r["attempts"][-1]["submitted"] if r["attempts"] else (u or {}).get("created")
        out.append({"id": r["id"], "name": r["name"], "email": r.get("email"), "reg": r.get("reg"), "account": bool(u),
                    "last": last, "passed": sum(1 for t in r["attempts"] if passed(t)),
                    "grade": grade(s_["avg"]), **s_, **extra})
    return out


@bp.route("/students")
@login_required("tutor")
def students():
    me, inst = owner_only()
    rows = student_rows(inst["_id"])
    q = request.args.get("q", "").strip().lower()
    if q:
        rows = [r for r in rows if q in " ".join(str(r.get(k) or "") for k in ("name", "email", "reg")).lower()]
    sort = request.args.get("sort", "avg")
    key = {"avg": lambda r: r["avg"] or 0, "name": lambda r: (r["name"] or "").lower(), "n": lambda r: r["n"],
           "last": lambda r: r["last"] or datetime.min, "progress": lambda r: r["progress"] or 0,
           "late": lambda r: r["late"]}.get(sort, lambda r: r["avg"] or 0)
    rows.sort(key=key, reverse=sort != "name")
    if request.args.get("csv"):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Name", "Reg no", "Email", "Courses", "Completed", "Course progress %", "Behind time", "Certificates",
                    "Attempts", "Passed", "Average %", "Grade", "Best %", "Last activity"])
        for r in rows:
            w.writerow([r["name"], r.get("reg") or "", r.get("email") or "", r["courses"], r["completed"],
                        round(r["progress"]) if r["progress"] is not None else "", r["late"], r["certs"], r["n"], r["passed"],
                        round(r["avg"], 1) if r["avg"] is not None else "", r["grade"],
                        round(r["best"], 1) if r["best"] is not None else "",
                        to_local(r["last"]).strftime("%Y-%m-%d %H:%M") if r["last"] else ""])
        return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=students.csv"})
    return render_template("inst/students.html", inst=inst, rows=rows, sort=sort)


@bp.route("/student")
@login_required("tutor")
def student():
    me, inst = owner_only()
    ident = request.args.get("id", "")
    from routes_dash import inst_scope, person
    from reports import behind, student_report
    u = person(ident, inst["_id"])
    if u.get("_id") and u.get("institution_id") != inst["_id"] and not get_db().courses.find_one(
            {"institution_id": inst["_id"], "students": u["_id"]}):
        u = {"_id": None, "name": ident, "email": ident if "@" in ident else None, "identity": ident}
    scope = inst_scope(inst["_id"])
    if u.get("_id"):
        R = student_report(u, scope=scope, course_query={"institution_id": inst["_id"]})
    else:
        R = student_report(u, scope=scope)
        R["courses"], R["certs"] = [], []
        if R["rows"]:
            last = R["rows"][-1]["t"]
            u = dict(u, name=last.get("name") or ident, reg_no=last.get("reg"))
    if not u.get("_id") and not R["rows"]:
        abort(404)
    return render_template("report/student_page.html", u=u, R=R, behind=behind, inst=inst if u.get("_id") else None,
                           back=("/institution/students", "Students"), subnav="inst/_nav.html",
                           compare_url="/institution/students?pick=" + ident)
