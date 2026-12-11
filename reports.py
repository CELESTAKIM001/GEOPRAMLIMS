"""Shared reporting: one student's attempts, grades, class averages, courses, time left and certificates.

Used by the student dashboard, the tutor's student pages and the school (institution owner) pages, so the
three always show the same numbers. Students only ever see their own records plus class averages.
"""
import statistics
from collections import defaultdict
from datetime import timedelta

from analysis import DEFAULT_BANDS, grade_of
from core import get_db, now, to_local


# ----------------------------------------------------------------- attempts
def pct(t):
    if t.get("pct") is not None:
        return float(t["pct"])
    return 100 * t["score"] / t["max_score"] if t.get("max_score") else 0.0


def passed(t):
    return t["passed"] if t.get("passed") is not None else pct(t) >= float(t.get("pass_mark") or 50)


def grade(p):
    return grade_of(p, DEFAULT_BANDS) if p is not None else "—"


def test_key(t):
    return t.get("assessment_id") or (t.get("course_id"), t.get("item_id"))


def identity_query(user):
    """Attempts that belong to this person: signed-in course attempts, plus shared assessments
    taken with the same email, or the same registration number at the same school."""
    ors = [{"user_id": user["_id"]}] if user.get("_id") is not None else []
    if user.get("identity"):
        ors.append({"identity": user["identity"]})
    if user.get("email"):
        ors.append({"email": user["email"]})
        ors.append({"identity": user["email"]})
    if user.get("reg_no") and user.get("institution_id"):
        ors.append({"reg": user["reg_no"], "institution_id": user["institution_id"]})
    return {"$or": ors} if ors else {"_id": None}


def attempts_of(user, scope=None):
    q = {"$and": [{"submitted": {"$ne": None}}, identity_query(user)] + ([scope] if scope else [])}
    return list(get_db().attempts.find(q).sort("submitted", 1))


def class_stats(keys):
    """Average and number of candidates for each test (assessment or course item)."""
    db = get_db()
    a_ids = [k for k in keys if not isinstance(k, tuple)]
    c_ids = list({k[0] for k in keys if isinstance(k, tuple)})
    ors = []
    if a_ids:
        ors.append({"assessment_id": {"$in": a_ids}})
    if c_ids:
        ors.append({"course_id": {"$in": c_ids}})
    if not ors:
        return {}
    groups = defaultdict(dict)
    for t in db.attempts.find({"submitted": {"$ne": None}, "$or": ors}):
        who = t.get("user_id") or t.get("identity") or t.get("email") or t.get("name")
        g = groups[test_key(t)]
        g[who] = max(g.get(who, 0.0), pct(t))  # each candidate counts once, with their best score
    out = {}
    for k, g in groups.items():
        vals = list(g.values())
        ranked = sorted(vals, reverse=True)
        out[k] = {"avg": statistics.mean(vals), "n": len(vals), "top": ranked[0], "ranked": ranked}
    return out


def summarise(ts):
    if not ts:
        return {"n": 0, "avg": None, "pass_rate": None, "best": None, "grade": "—", "passed": 0}
    ps = [pct(t) for t in ts]
    avg = statistics.mean(ps)
    np_ = sum(1 for t in ts if passed(t))
    return {"n": len(ts), "avg": avg, "pass_rate": 100 * np_ / len(ts), "best": max(ps), "grade": grade(avg), "passed": np_}


def results_rows(user, scope=None):
    """One row per attempt with class average, rank and grade. Oldest first."""
    ts = attempts_of(user, scope)
    cls = class_stats({test_key(t) for t in ts})
    rows = []
    for t in ts:
        p = pct(t)
        c = cls.get(test_key(t)) or {}
        rank = (1 + sum(1 for v in c.get("ranked", []) if v > p)) if c else None
        title = t.get("title") or "Assessment"
        rows.append({"t": t, "title": title, "short": title.split(": ", 1)[-1] if t.get("course_id") else title,
                     "course": title.split(": ", 1)[0] if t.get("course_id") and ": " in title else "",
                     "kind": t.get("kind") or "", "pct": p,
                     "passed": passed(t), "grade": grade(p), "class_avg": c.get("avg"), "class_n": c.get("n", 0),
                     "rank": rank, "diff": (p - c["avg"]) if c.get("avg") is not None else None,
                     "when": t["submitted"], "violations": t.get("violations") or 0})
    return rows


def trend(rows):
    return [{"label": to_local(r["when"]).strftime("%d %b"), "v": r["pct"], "title": r["title"], "passed": r["passed"]}
            for r in rows]


def compare_bars(rows, limit=8):
    """Latest tests: my score next to the class average (only where someone else also sat it)."""
    out = []
    for r in reversed(rows):
        if r["class_n"] >= 2:
            out.append({"label": r["short"][:28], "a": r["pct"], "b": r["class_avg"]})
        if len(out) >= limit:
            break
    return list(reversed(out))


# ----------------------------------------------------------------- courses
def course_rows(user, course_query=None):
    from courses import deadline_info, item_states, percent, KINDS
    db = get_db()
    q = {"students": user["_id"], "published": True}
    if course_query:
        q.update(course_query)
    out = []
    for c in db.courses.find(q).sort("created", -1):
        p = db.course_progress.find_one({"user_id": user["_id"], "course_id": c["_id"]})
        states = item_states(c, p)
        done_n = sum(1 for _, st in states if st.get("status") == "passed")
        nxt = next(((it, st) for it, st in states if st.get("status") != "passed"), None)
        bests = [float(st["best"]) for _, st in states if st.get("best") is not None]
        cert = db.certificates.find_one({"course_id": c["_id"], "user_id": user["_id"], "revoked": {"$ne": True}})
        out.append({"c": c, "p": p, "pct": percent(c, p), "done": bool(p and p.get("completed_at")), "steps": len(states),
                    "done_n": done_n, "next": nxt[0] if nxt else None, "next_kind": KINDS.get(nxt[0]["kind"]) if nxt else "",
                    "failed": [it["title"] for it, st in states if st.get("status") == "failed"],
                    "avg": statistics.mean(bests) if bests else None, "time": deadline_info(c, p), "cert": cert,
                    "enrolled": (p or {}).get("enrolled_at") or (p or {}).get("started")})
    return out


def behind(row):
    """True when a timed course is running out: more time used than work done (or time over)."""
    t = row["time"]
    if row["done"] or t["mode"] == "self":
        return False
    if t["state"] == "over":
        return True
    return t["state"] == "running" and t.get("used_pct") is not None and t["used_pct"] - row["pct"] >= 25


# ----------------------------------------------------------------- whole report
def student_report(user, scope=None, course_query=None):
    rows = results_rows(user, scope)
    courses = course_rows(user, course_query)
    certs = list(get_db().certificates.find({"user_id": user["_id"], "revoked": {"$ne": True},
                                             **({"course_id": {"$in": [c["c"]["_id"] for c in courses]}} if course_query else {})}
                                            ).sort("issued_at", -1))
    s = summarise([r["t"] for r in rows])
    above = [r for r in rows if r["diff"] is not None]
    s.update(courses=len(courses), completed=sum(1 for c in courses if c["done"]), certificates=len(certs),
             avg_progress=statistics.mean([c["pct"] for c in courses]) if courses else None,
             vs_class=statistics.mean([r["diff"] for r in above]) if above else None,
             behind=sum(1 for c in courses if behind(c)))
    deadlines = sorted([c for c in courses if not c["done"] and c["time"]["mode"] != "self" and c["time"].get("end")],
                       key=lambda c: c["time"]["end"])
    return {"rows": rows, "recent": list(reversed(rows))[:12], "trend": trend(rows), "compare": compare_bars(rows),
            "courses": courses, "certs": certs, "s": s, "deadlines": deadlines,
            "grades": grade_counts(rows)}


def grade_counts(rows):
    counts = {b["grade"]: 0 for b in DEFAULT_BANDS}
    for r in rows:
        counts[r["grade"]] = counts.get(r["grade"], 0) + 1
    return [{"label": g, "n": n} for g, n in counts.items()]


def days_ago(dt):
    return (now() - dt).days if dt else None
