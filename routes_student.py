"""Students: their courses (Google Drive materials) and document submission by email."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from core import current_user, get_db, login_required, oid
from mailer import read_upload

bp = Blueprint("student", __name__, url_prefix="/learn")


@bp.route("")
@login_required()
def home():
    me = current_user()
    courses = list(get_db().courses.find({"students": me["_id"], "published": True}).sort("created", -1))
    return render_template("student/home.html", courses=courses)


@bp.route("/course/<cid>", methods=["GET", "POST"])
@login_required()
def course(cid):
    me = current_user()
    c = get_db().courses.find_one({"_id": oid(cid)})
    if not c or (me["_id"] not in c.get("students", []) and c["tutor_id"] != me["_id"]):
        abort(404)
    if c["tutor_id"] != me["_id"] and not c.get("published"):
        abort(404)
    if request.method == "POST":
        try:
            doc = read_upload(request.files.get("document"))
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("student.course", cid=cid))
        from routes_auth import forward_document
        tutor = get_db().users.find_one({"_id": c["tutor_id"]})
        ok, err = forward_document(doc, f"Submission for {c['title']}", me, (tutor or {}).get("email") or c.get("tutor_email"),
                                   course=c, note=request.form.get("note", "").strip())
        flash("Sent to your tutor's email. Keep your own copy: files are not stored on GEOPRAM LIMS."
              if ok else (err or "Could not send."), "ok" if ok else "error")
        return redirect(url_for("student.course", cid=cid))
    mine = list(get_db().uploads.find({"course_id": c["_id"], "from_email": me["email"]}).sort("created", -1).limit(20))
    return render_template("student/course.html", c=c, mine=mine, preview=c["tutor_id"] == me["_id"])
