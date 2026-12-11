"""Tutor workspace: institution, assessments (quiz/CAT/RAT/exam), billing, results, courses."""
import csv
import io
import re
import secrets

import qrcode
import qrcode.image.svg
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from analysis import a_total, analyse
from billing import can_pay, can_view, mark_paid, open_invoice, quote
from core import (cfg, current_user, gen_id, gen_password, get_db, institution_of, institution_ok,
                  login_required, norm, now, oid, parse_local, settings, valid_email)
from mailer import read_upload, send_email

bp = Blueprint("tutor", __name__, url_prefix="/tutor")
KINDS = ("QUIZ", "CAT", "RAT", "EXAM")
ACCESS_MODES = {
    "code": "Access code + name + reg. no.",
    "email_domain": "Any email from one domain (e.g. @students.dkut.ac.ke)",
    "email_list": "Only the emails I list",
    "name_list": "Only the names / reg. numbers I list",
    "open": "Anyone with the link (name + reg. no.)",
}


@bp.context_processor
def _ctx():
    return {"KINDS": KINDS, "ACCESS_MODES": ACCESS_MODES}


def my_assessment(aid):
    a = get_db().assessments.find_one({"_id": oid(aid)})
    if not a or a["tutor_id"] != current_user()["_id"]:
        abort(404)
    return a


def status_of(a):
    if a.get("published"):
        return "live"
    if not a.get("paid_base"):
        return "unpaid"
    return "ready"


# ------------------------------------------------------------------ dashboard & institution
@bp.route("")
@login_required("tutor")
def home():
    me = current_user()
    db = get_db()
    items = list(db.assessments.find({"tutor_id": me["_id"]}).sort("created", -1))
    for a in items:
        a["n_attempts"] = db.attempts.count_documents({"assessment_id": a["_id"]})
        a["state"] = status_of(a)
    return render_template("tutor/home.html", items=items, inst=institution_of(me), ok=institution_ok(me), D=tutor_stats(me),
                           pending_member=me.get("membership") == "pending",
                           courses=list(db.courses.find({"tutor_id": me["_id"]}).sort("created", -1)),
                           unpaid=list(db.invoices.find({"payer_id": me["_id"], "status": "unpaid", "total": {"$gt": 0}})),
                           waiting=list(db.invoices.find({"tutor_id": me["_id"], "payer": "institution", "status": "unpaid",
                                                          "total": {"$gt": 0}})))


def tutor_stats(me):
    """Numbers for the tutor dashboard: students, scores, course progress, who needs attention."""
    import statistics
    from collections import defaultdict
    from courses import deadline_info, item_states, percent
    from core import to_local
    from reports import behind, grade, passed as t_passed, pct as t_pct
    db = get_db()
    ts = list(db.attempts.find({"tutor_id": me["_id"], "submitted": {"$ne": None}}).sort("submitted", 1))
    courses = list(db.courses.find({"tutor_id": me["_id"]}))
    users = {u["_id"]: u for u in db.users.find({"_id": {"$in": list({x for c in courses for x in c.get("students", [])})}})}
    course_rows, attention = [], []
    for c in courses:
        progs, done, late = [], 0, 0
        for uid in c.get("students", []):
            p = db.course_progress.find_one({"user_id": uid, "course_id": c["_id"]})
            pc = percent(c, p)
            fin = bool(p and p.get("completed_at"))
            t = deadline_info(c, p)
            progs.append(pc)
            done += fin
            is_late = behind({"done": fin, "time": t, "pct": pc})
            late += is_late
            u = users.get(uid)
            if not u or fin:
                continue
            stuck = [it["title"] for it, st in item_states(c, p) if st.get("status") == "failed"
                     and it.get("max_attempts") and int(st.get("attempts") or 0) >= int(it["max_attempts"])]
            failing = [it["title"] for it, st in item_states(c, p) if st.get("status") == "failed"]
            if is_late or stuck:
                attention.append({"u": u, "c": c, "pct": pc, "why": "No attempts left: " + ", ".join(stuck) if stuck
                                  else ("Time over" if t["state"] == "over" else f"Behind: {t['label']}, {pc}% done")})
            elif failing:
                attention.append({"u": u, "c": c, "pct": pc, "why": "Not passed yet: " + ", ".join(failing), "soft": True})
        course_rows.append({"c": c, "enrolled": len(c.get("students", [])), "progress": statistics.mean(progs) if progs else None,
                            "completed": done, "late": late,
                            "certs": db.certificates.count_documents({"course_id": c["_id"], "revoked": {"$ne": True}})})
    attention.sort(key=lambda a: a.get("soft", False))
    months = defaultdict(list)
    for t in ts:
        months[to_local(t["submitted"]).strftime("%Y-%m")].append(t)
    by_month = [{"label": to_local(g[0]["submitted"]).strftime("%b %y"), "n": len(g),
                 "avg": statistics.mean([t_pct(t) for t in g])} for _, g in sorted(months.items())][-8:]
    ps = [t_pct(t) for t in ts]
    avg = statistics.mean(ps) if ps else None
    regs = {u["reg_no"]: u["_id"] for u in db.users.find({"institution_id": me.get("institution_id"), "role": "student",
                                                         "reg_no": {"$nin": [None, ""]}})} if me.get("institution_id") else {}
    emails = {u["email"]: u["_id"] for u in users.values()}
    people = {t.get("user_id") or emails.get(t.get("email")) or regs.get(t.get("reg")) or t.get("identity") for t in ts}
    return {"students": len(users), "candidates": len(people),
            "attempts": len(ts), "avg": avg, "grade": grade(avg),
            "pass_rate": 100 * sum(1 for t in ts if t_passed(t)) / len(ts) if ts else None,
            "certs": db.certificates.count_documents({"tutor_id": me["_id"], "revoked": {"$ne": True}}),
            "completed": sum(r["completed"] for r in course_rows), "late": sum(r["late"] for r in course_rows),
            "courses": course_rows, "attention": attention[:10], "by_month": by_month,
            "recent": [{"t": t, "pct": t_pct(t), "passed": t_passed(t), "grade": grade(t_pct(t))} for t in reversed(ts[-8:])]}


@bp.route("/institution", methods=["GET", "POST"])
@login_required("tutor")
def institution():
    me = current_user()
    db = get_db()
    inst = institution_of(me)
    if not inst:
        abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "document":
            try:
                doc = read_upload(request.files.get("document"))
            except ValueError as e:
                flash(str(e), "error")
                return redirect(url_for("tutor.institution"))
            from routes_auth import forward_document
            ok, err = forward_document(doc, "Institution verification", me, cfg("DOCS_EMAIL"), institution=inst,
                                       needs_review=True, note=request.form.get("note", "").strip())
            flash("Document emailed to GEOPRAM for review. It is not stored on the website."
                  if ok else (err or "Could not send the document."), "ok" if ok else "error")
        elif action == "invite" and me.get("inst_role") == "owner":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            if not name or not valid_email(email):
                flash("Enter the tutor's name and email.", "error")
            elif db.users.find_one({"email": email}):
                flash("That email already has an account.", "error")
            else:
                pw = gen_password()
                db.users.insert_one({"name": name, "email": email, "role": "tutor", "password": generate_password_hash(pw),
                                     "must_change_password": True, "email_verified": False, "status": "active",
                                     "institution_id": inst["_id"], "institution_name": inst["name"],
                                     "inst_role": "member", "billing": "institution", "created": now()})
                ok, err = send_email(email, f"{me['name']} invited you to GEOPRAM LIMS", "welcome", name=name,
                                     temp_password=pw, institution=inst, pending=inst["status"] != "verified",
                                     inviter=me["name"])
                flash(f"Invitation emailed to {email}." if ok else (err or "Email failed."), "ok" if ok else "error")
        elif action in ("approve", "decline", "remove", "billing") and me.get("inst_role") == "owner":
            u = db.users.find_one({"_id": oid(request.form.get("uid")), "institution_id": inst["_id"]})
            if u and u["_id"] != me["_id"]:
                if action == "approve":
                    db.users.update_one({"_id": u["_id"]}, {"$set": {"membership": "active"}})
                    send_email(u["email"], f"You're in: {inst['name']} on GEOPRAM LIMS", "admin_notice",
                               heading=f"{inst['name']} approved your request",
                               lines=[("Account", u["email"]), ("Role", u["role"])],
                               action_url=cfg("PUBLIC_BASE_URL") + "/login", action="Log in")
                    flash(f"{u['name']} approved.", "ok")
                elif action in ("decline", "remove"):
                    db.users.update_one({"_id": u["_id"]}, {"$set": {"membership": "rejected"}})
                    db.courses.update_many({"institution_id": inst["_id"]}, {"$pull": {"students": u["_id"]}})
                    if action == "decline":
                        send_email(u["email"], f"Your request to join {inst['name']}", "admin_notice",
                                   heading=f"{inst['name']} did not approve your request",
                                   lines=[("Account", u["email"]), ("What to do", "Check with your school, or join with the school code.")])
                    flash(f"{u['name']} {'declined' if action == 'decline' else 'removed'}.", "ok")
                elif action == "billing" and u["role"] == "tutor":
                    new = "self" if u.get("billing") == "institution" else "institution"
                    db.users.update_one({"_id": u["_id"]}, {"$set": {"billing": new}})
                    flash(f"{'The institution' if new == 'institution' else u['name']} now pays for {u['name']}'s assessments.", "ok")
        return redirect(url_for("tutor.institution"))
    members = list(db.users.find({"institution_id": inst["_id"], "role": "tutor", "membership": {"$ne": "rejected"}}))
    docs = list(db.uploads.find({"institution_id": inst["_id"]}).sort("created", -1).limit(20))
    requests_ = list(db.users.find({"institution_id": inst["_id"], "membership": "pending"}).sort("created", 1))
    students = list(db.users.find({"institution_id": inst["_id"], "role": "student", "membership": {"$ne": "rejected"}}).sort("name", 1))
    return render_template("tutor/institution.html", inst=inst, members=members, docs=docs, requests=requests_,
                           students=students)


# ------------------------------------------------------------------ assessments
def save_form(a, f):
    a["title"] = f.get("title", "").strip() or "Untitled"
    a["kind"] = f.get("kind") if f.get("kind") in KINDS else "CAT"
    a["unit"] = f.get("unit", "").strip()
    a["instructions"] = f.get("instructions", "")
    a["open_at"] = parse_local(f.get("open_at"))
    a["close_at"] = parse_local(f.get("close_at"))
    a["time_limit"] = max(0, int(f.get("time_limit") or 0))
    a["max_attempts"] = max(1, int(f.get("max_attempts") or 1))
    a["max_violations"] = max(0, int(f.get("max_violations") or 0))
    a["pass_mark"] = min(100.0, max(0.0, float(f.get("pass_mark") or 50)))
    for b in ("shuffle_questions", "shuffle_choices", "show_score", "show_answers", "require_fullscreen",
              "require_seb", "verify_email"):
        a[b] = bool(f.get(b))
    a["access_mode"] = f.get("access_mode") if f.get("access_mode") in ACCESS_MODES else "code"
    a["access_code"] = f.get("access_code", "").strip() or a.get("access_code") or gen_password(6).upper()
    a["email_domain"] = f.get("email_domain", "").strip().lower().lstrip("@") or None
    a["allowed"] = sorted({norm(p) for line in f.get("allowed", "").splitlines() for p in line.split(",") if norm(p)})
    seats = max(1, int(f.get("plan_seats") or 1))
    a["plan_seats"] = max(seats, int(a.get("paid_seats") or 0))
    a["plan_analysis"] = bool(f.get("plan_analysis")) or bool(a.get("paid_analysis"))
    return a


@bp.route("/assessments/new", methods=["GET", "POST"])
@login_required("tutor")
def assessment_new():
    me = current_user()
    if request.method == "POST":
        a = {"tutor_id": me["_id"], "institution_id": me.get("institution_id"), "tutor_name": me["name"],
             "institution_name": me.get("institution_name", ""), "questions": [], "published": False,
             "slug": secrets.token_urlsafe(8), "paid_base": False, "paid_seats": 0, "paid_analysis": False,
             "created": now()}
        save_form(a, request.form)
        a["_id"] = get_db().assessments.insert_one(a).inserted_id
        flash("Saved. Now add your questions.", "ok")
        return redirect(url_for("tutor.questions", aid=a["_id"]))
    return render_template("tutor/assessment_form.html", a=None)


@bp.route("/assessments/<aid>", methods=["GET", "POST"])
@login_required("tutor")
def assessment_edit(aid):
    a = my_assessment(aid)
    if request.method == "POST":
        save_form(a, request.form)
        get_db().assessments.replace_one({"_id": a["_id"]}, a)
        flash("Settings saved.", "ok")
        if quote(a)["lines"] and a.get("paid_base"):
            flash("You added candidates or analysis. Pay the top-up invoice under Billing to use them.", "warn")
        return redirect(url_for("tutor.assessment_edit", aid=aid))
    return render_template("tutor/assessment_form.html", a=a, q=quote(a))


def parse_bulk(text):
    out = []
    for b in re.split(r"\n\s*\n", text.strip()):
        lines = [l.strip() for l in b.strip().splitlines() if l.strip()]
        if len(lines) < 3:
            continue
        qline = re.sub(r"^\s*(q?\d+[\.\)]\s*)", "", lines[0], flags=re.I)
        marks = 1.0
        m = re.search(r"\[(\d+(?:\.\d+)?)\]\s*$", qline)
        if m:
            marks, qline = float(m.group(1)), qline[: m.start()].strip()
        choices = []
        for l in lines[1:]:
            ct = re.sub(r"^\s*[a-hA-H][\.\)]\s*", "", l)
            ok = ct.endswith("*")
            ct = ct.rstrip("*").strip()
            if ct:
                choices.append({"id": gen_id(6), "text": ct, "correct": ok})
        if qline and len(choices) >= 2 and sum(c["correct"] for c in choices) == 1:
            out.append({"id": gen_id(6), "text": qline, "marks": marks, "choices": choices})
    return out


@bp.route("/assessments/<aid>/questions", methods=["GET", "POST"])
@login_required("tutor")
def questions(aid):
    a = my_assessment(aid)
    db = get_db()
    if request.method == "POST":
        if a.get("published") and db.attempts.count_documents({"assessment_id": a["_id"]}):
            flash("Students have already started this assessment; questions are locked.", "error")
            return redirect(url_for("tutor.questions", aid=aid))
        f = request.form
        if f.get("mode") == "bulk":
            new = parse_bulk(f.get("bulk", ""))
            db.assessments.update_one({"_id": a["_id"]}, {"$push": {"questions": {"$each": new}}})
            flash(f"{len(new)} question(s) imported." + ("" if new else " Check the format: one '*' per question."),
                  "ok" if new else "warn")
        elif f.get("mode") == "delete":
            db.assessments.update_one({"_id": a["_id"]}, {"$pull": {"questions": {"id": f.get("qid")}}})
        else:
            texts = [f.get(f"c{i}", "").strip() for i in range(6)]
            correct = f.get("correct")
            if not f.get("text", "").strip() or sum(1 for t in texts if t) < 2 or correct is None or not texts[int(correct)]:
                flash("Write the question, at least two choices, and tick the correct one.", "error")
            else:
                q = {"id": gen_id(6), "text": f["text"].strip(), "marks": float(f.get("marks") or 1),
                     "choices": [{"id": gen_id(6), "text": t, "correct": i == int(correct)} for i, t in enumerate(texts) if t]}
                db.assessments.update_one({"_id": a["_id"]}, {"$push": {"questions": q}})
                flash("Question added.", "ok")
        return redirect(url_for("tutor.questions", aid=aid) + "#add")
    return render_template("tutor/questions.html", a=a, total=a_total(a))


@bp.route("/assessments/<aid>/billing", methods=["GET", "POST"])
@login_required("tutor")
def billing(aid):
    a = my_assessment(aid)
    me = current_user()
    db = get_db()
    if request.method == "POST":
        if not institution_ok(me):
            flash("Your institution must be verified by GEOPRAM before you can pay or publish.", "error")
            return redirect(url_for("tutor.billing", aid=aid))
        inv = open_invoice(a, me)
        if not inv:
            flash("Nothing to pay: everything planned is already paid for.", "ok")
            return redirect(url_for("tutor.billing", aid=aid))
        if inv["total"] <= 0:
            mark_paid(inv, method="no charge")
            flash("No charge at the current GEOPRAM rates. The assessment is ready to publish.", "ok")
            return redirect(url_for("tutor.share", aid=aid))
        pay_url = cfg("PUBLIC_BASE_URL") + url_for("tutor.invoice", iid=inv["_id"])
        if inv.get("payer") == "institution":
            send_email(inv["bill_to"]["email"], f"Please pay invoice {inv['number']}: {me['name']}'s {a['kind']}", "invoice",
                       inv=inv, pay_url=pay_url, cc=[me["email"]])
            flash(f"Invoice sent to {inv['bill_to']['attention']} ({inv['bill_to']['name']}) to pay. "
                  "You can publish as soon as it is paid.", "ok")
            return redirect(url_for("tutor.billing", aid=aid))
        send_email(me["email"], f"Invoice {inv['number']} for {a['title']}", "invoice", inv=inv, pay_url=pay_url)
        return redirect(url_for("tutor.invoice", iid=inv["_id"]))
    invoices = list(db.invoices.find({"assessment_id": a["_id"]}).sort("created", -1))
    from billing import payer_for
    return render_template("tutor/billing.html", a=a, q=quote(a), invoices=invoices, ok=institution_ok(me),
                           payer=payer_for(me))


@bp.route("/invoices")
@login_required("tutor")
def invoices():
    me = current_user()
    q = {"$or": [{"tutor_id": me["_id"]}, {"payer_id": me["_id"]}]}
    if me.get("inst_role") == "owner":
        q["$or"].append({"institution_id": me.get("institution_id")})
    items = list(get_db().invoices.find(q).sort("created", -1))
    return render_template("tutor/invoices.html", items=items)


@bp.route("/invoices/<iid>")
@login_required("tutor")
def invoice(iid):
    inv = get_db().invoices.find_one({"_id": oid(iid)})
    if not can_view(current_user(), inv):
        abort(404)
    pay = None
    if inv.get("payment_id"):
        pay = get_db().payments.find_one({"_id": inv["payment_id"]})
    return render_template("tutor/invoice.html", inv=inv, pay=pay, payable=can_pay(current_user(), inv))


@bp.post("/assessments/<aid>/publish")
@login_required("tutor")
def publish(aid):
    a = my_assessment(aid)
    me = current_user()
    if a.get("published"):
        get_db().assessments.update_one({"_id": a["_id"]}, {"$set": {"published": False}})
        flash("Unpublished. The link now shows that the assessment is closed.", "ok")
    elif not a.get("questions"):
        flash("Add at least one question first.", "error")
    elif not institution_ok(me):
        flash("Your institution must be verified by GEOPRAM before publishing.", "error")
    elif not a.get("paid_base"):
        flash("Pay the invoice first (Billing tab).", "error")
        return redirect(url_for("tutor.billing", aid=aid))
    else:
        get_db().assessments.update_one({"_id": a["_id"]}, {"$set": {"published": True, "published_at": now()}})
        flash("Published! Share the link or QR code with your students.", "ok")
    return redirect(request.referrer or url_for("tutor.share", aid=aid))


@bp.post("/assessments/<aid>/delete")
@login_required("tutor")
def delete(aid):
    a = my_assessment(aid)
    if a.get("paid_base") and get_db().attempts.count_documents({"assessment_id": a["_id"]}):
        flash("This assessment has paid attempts and results; it cannot be deleted. Unpublish it instead.", "error")
        return redirect(url_for("tutor.assessment_edit", aid=aid))
    get_db().assessments.delete_one({"_id": a["_id"]})
    get_db().invoices.delete_many({"assessment_id": a["_id"], "status": "unpaid"})
    flash("Assessment deleted.", "ok")
    return redirect(url_for("tutor.home"))


@bp.post("/assessments/<aid>/newlink")
@login_required("tutor")
def newlink(aid):
    a = my_assessment(aid)
    get_db().assessments.update_one({"_id": a["_id"]}, {"$set": {"slug": secrets.token_urlsafe(8)}})
    flash("New link made. The old link and QR code no longer work.", "ok")
    return redirect(url_for("tutor.share", aid=aid))


@bp.route("/assessments/<aid>/share")
@login_required("tutor")
def share(aid):
    a = my_assessment(aid)
    return render_template("tutor/share.html", a=a, link=cfg("PUBLIC_BASE_URL") + url_for("exam.entry", slug=a["slug"]),
                           used=len(get_db().attempts.distinct("identity", {"assessment_id": a["_id"]})))


@bp.route("/assessments/<aid>/qr.svg")
@login_required("tutor")
def qr(aid):
    a = my_assessment(aid)
    img = qrcode.make(cfg("PUBLIC_BASE_URL") + url_for("exam.entry", slug=a["slug"]),
                      image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2)
    svg = img.to_string(encoding="unicode")
    headers = {"Cache-Control": "private, max-age=60"}
    if request.args.get("dl"):
        headers["Content-Disposition"] = f'attachment; filename="{a["kind"]}_{re.sub(r"[^A-Za-z0-9]+", "_", a["title"])[:40]}_QR.svg"'
    return Response(svg, mimetype="image/svg+xml", headers=headers)


# ------------------------------------------------------------------ results
def attempts_for(a):
    from routes_exam import expire_if_due
    items = list(get_db().attempts.find({"assessment_id": a["_id"]}).sort("started", -1))
    return [expire_if_due(t) for t in items]


def results_csv(a, items):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Name", "Reg no", "Email", "Started", "Submitted", "How", "Score", "Out of", "Percent", "Violations", "Makeup"])
    from flask import current_app
    loc = current_app.jinja_env.filters["local"]
    for t in items:
        pct = round(100 * t["score"] / t["max_score"], 1) if t.get("max_score") else ""
        w.writerow([t.get("name"), t.get("reg") or "", t.get("email") or "", loc(t.get("started")), loc(t.get("submitted")),
                    t.get("reason") or "in progress", t.get("score", ""), t.get("max_score", ""), pct, t.get("violations", 0),
                    "yes" if t.get("makeup") else ""])
    return buf.getvalue()


@bp.route("/assessments/<aid>/results")
@login_required("tutor")
def results(aid):
    a = my_assessment(aid)
    items = attempts_for(a)
    if request.args.get("csv"):
        return Response(results_csv(a, items), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={a['kind']}_results.csv"})
    done = [t for t in items if t.get("submitted")]
    avg = (sum(t["score"] for t in done) / len(done)) if done else None
    return render_template("tutor/results.html", a=a, items=items, done=done, avg=avg, total=a_total(a))


@bp.route("/assessments/<aid>/analysis")
@login_required("tutor")
def analysis(aid):
    a = my_assessment(aid)
    if not a.get("paid_analysis"):
        flash("Results analysis is an add-on. Tick it in Settings and pay under Billing.", "warn")
        return redirect(url_for("tutor.billing", aid=aid))
    return render_template("tutor/analysis.html", a=a, r=analyse(a, attempts_for(a)))


@bp.post("/assessments/<aid>/email-report")
@login_required("tutor")
def email_report(aid):
    a = my_assessment(aid)
    me = current_user()
    items = attempts_for(a)
    r = analyse(a, items) if a.get("paid_analysis") else None
    done = [t for t in items if t.get("submitted")]
    ok, err = send_email(me["email"], f"Results: {a['title']}", "report", a=a, r=r, done=done,
                         attachments=[(f"{a['kind']}_results.csv", results_csv(a, items).encode(), "text/csv")],
                         url=cfg("PUBLIC_BASE_URL") + url_for("tutor.results", aid=aid))
    flash(f"Report emailed to {me['email']}." if ok else (err or "Email failed."), "ok" if ok else "error")
    return redirect(request.referrer or url_for("tutor.results", aid=aid))


@bp.route("/attempts/<tid>")
@login_required("tutor")
def attempt(tid):
    t = get_db().attempts.find_one({"_id": oid(tid)})
    if not t:
        abort(404)
    a = my_assessment(t["assessment_id"])
    return render_template("tutor/attempt.html", a=a, t=t)


@bp.post("/attempts/<tid>/takeover")
@login_required("tutor")
def takeover(tid):
    t = get_db().attempts.find_one({"_id": oid(tid)})
    if not t:
        abort(404)
    my_assessment(t["assessment_id"])
    if not t.get("submitted"):
        get_db().attempts.update_one({"_id": t["_id"]}, {"$set": {"takeover": True}})
        flash(f"{t['name']} can now continue on another device, with the same timer.", "ok")
    return redirect(request.referrer or "/tutor")
