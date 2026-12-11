"""Institution owner: full student performance analytics across all tutors, courses and assessments."""
import csv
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
        progs = list(db.course_progress.find({"course_id": c["_id"]}))
        enrolled = len(c.get("students", []))
        by_course.append({"title": c["title"], "tutor": c.get("tutor_name"), "enrolled": enrolled,
                          "completed": sum(1 for p in progs if p.get("completed_at")),
                          "progress": statistics.mean([percent(c, p) for p in progs]) if progs else 0})
    s = summarise(ts)
    kpi = {"tutors": len(tutors), "assessments": len(assessments), "courses": len(courses),
           "candidates": len({t.get("identity") for t in ts}), "attempts": s["n"], "avg": s["avg"], "pass_rate": s["pass_rate"],
           "students": len({u for c in courses for u in c.get("students", [])}),
           "completed": sum(c["completed"] for c in by_course)}
    return render_template("inst/overview.html", inst=inst, kpi=kpi, by_test=by_test, by_month=by_month, hist=hist,
                           by_tutor=by_tutor, by_course=by_course)


def student_rows(iid):
    rows = defaultdict(lambda: {"attempts": []})
    for t in inst_attempts(iid):
        r = rows[t.get("identity") or t.get("email") or t.get("reg") or t.get("name")]
        r["attempts"].append(t)
        r.update(name=t.get("name"), email=t.get("email") or r.get("email"), reg=t.get("reg") or r.get("reg"))
    out = []
    for ident, r in rows.items():
        s = summarise(r["attempts"])
        out.append({"id": ident, "name": r["name"], "email": r.get("email"), "reg": r.get("reg"),
                    "last": r["attempts"][-1]["submitted"], "passed": sum(1 for t in r["attempts"] if passed(t)), **s})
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
           "last": lambda r: r["last"]}.get(sort, lambda r: r["avg"] or 0)
    rows.sort(key=key, reverse=sort != "name")
    if request.args.get("csv"):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Name", "Reg no", "Email", "Attempts", "Passed", "Average %", "Best %", "Last activity"])
        for r in rows:
            w.writerow([r["name"], r.get("reg") or "", r.get("email") or "", r["n"], r["passed"],
                        round(r["avg"], 1) if r["avg"] is not None else "", round(r["best"], 1) if r["best"] is not None else "",
                        to_local(r["last"]).strftime("%Y-%m-%d %H:%M")])
        return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=students.csv"})
    return render_template("inst/students.html", inst=inst, rows=rows, sort=sort)


@bp.route("/student")
@login_required("tutor")
def student():
    me, inst = owner_only()
    ident = request.args.get("id", "")
    ts = [t for t in inst_attempts(inst["_id"]) if (t.get("identity") or t.get("email") or t.get("reg") or t.get("name")) == ident]
    if not ts:
        abort(404)
    db = get_db()
    user = db.users.find_one({"email": ident}) if "@" in ident else None
    from courses import percent
    courses = []
    if user:
        for c in db.courses.find({"institution_id": inst["_id"], "students": user["_id"]}):
            p = db.course_progress.find_one({"user_id": user["_id"], "course_id": c["_id"]})
            courses.append({"title": c["title"], "pct": percent(c, p), "done": bool(p and p.get("completed_at"))})
    trend = [{"label": to_local(t["submitted"]).strftime("%d %b"), "v": pct(t), "title": t.get("title") or "", "passed": passed(t)} for t in ts]
    return render_template("inst/student.html", inst=inst, ts=list(reversed(ts)), s=summarise(ts), name=ts[-1].get("name"),
                           reg=ts[-1].get("reg"), email=ts[-1].get("email"), trend=trend, courses=courses, pct=pct, passed=passed)
