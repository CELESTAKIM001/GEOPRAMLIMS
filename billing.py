"""GEOPRAM LIMS - invoice calculation from the admin's GEOPRAM settings.

An assessment carries what the tutor plans (plan_seats, plan_analysis) and what is
already paid for (paid_base, paid_seats, paid_analysis). An invoice charges only the
difference, so a tutor can top up candidates or add analysis later.
"""
import math

from core import get_db, next_number, now, settings


def quote(a):
    s = settings()
    kind = a.get("kind", "CAT")
    rate = s["rates"].get(kind, {"base": 0, "per_candidate": 0})
    an = s.get("analysis", {"base": 0, "per_candidate": 0})
    seats = max(0, int(a.get("plan_seats") or 0))
    paid_seats = int(a.get("paid_seats") or 0)
    new_seats = max(0, seats - paid_seats)
    lines = []

    def add(desc, qty, unit):
        unit = float(unit or 0)
        lines.append({"desc": desc, "qty": qty, "unit": unit, "amount": round(qty * unit, 2)})

    if not a.get("paid_base"):
        add(f"{kind} setup fee", 1, rate.get("base"))
    if new_seats:
        add(f"{kind} candidates", new_seats, rate.get("per_candidate"))
    if a.get("plan_analysis"):
        if not a.get("paid_analysis"):
            add("Results analysis & report", 1, an.get("base"))
            if seats:
                add("Analysis per candidate", seats, an.get("per_candidate"))
        elif new_seats:
            add("Analysis per extra candidate", new_seats, an.get("per_candidate"))
    subtotal = round(sum(l["amount"] for l in lines), 2)
    vat_pct = float(s.get("vat_percent") or 0)
    vat = round(subtotal * vat_pct / 100, 2)
    total = math.ceil(subtotal + vat)  # M-Pesa takes whole shillings
    return {"lines": lines, "subtotal": subtotal, "vat_percent": vat_pct, "vat": vat, "total": total,
            "currency": s.get("currency", "KES"), "seats": seats, "new_seats": new_seats,
            "analysis": bool(a.get("plan_analysis"))}


def needs_invoice(a):
    q = quote(a)
    return bool(q["lines"]), q


def open_invoice(a, user):
    """Create (or refresh) the unpaid invoice for an assessment. Returns the invoice."""
    db = get_db()
    has, q = needs_invoice(a)
    if not has:
        return None
    existing = db.invoices.find_one({"assessment_id": a["_id"], "status": "unpaid"})
    payer, payer_id, bill_to = payer_for(user)
    doc = {
        "assessment_id": a["_id"], "assessment_title": a["title"], "kind": a["kind"],
        "tutor_id": a["tutor_id"], "institution_id": a.get("institution_id"),
        "payer": payer, "payer_id": payer_id, "bill_to": bill_to,
        "requested_by": {"name": user["name"], "email": user["email"]},
        "lines": q["lines"], "subtotal": q["subtotal"], "vat_percent": q["vat_percent"], "vat": q["vat"],
        "total": q["total"], "currency": q["currency"],
        "grants": {"seats": q["seats"], "analysis": q["analysis"]},
        "updated": now(),
    }
    if existing:
        db.invoices.update_one({"_id": existing["_id"]}, {"$set": doc})
        return db.invoices.find_one({"_id": existing["_id"]})
    doc.update({"number": next_number("INV"), "status": "unpaid", "created": now()})
    doc["_id"] = db.invoices.insert_one(doc).inserted_id
    return doc


def payer_for(tutor):
    """Tutors added by their institution (invited) are billed to the institution owner;
    tutors who registered themselves pay their own invoices."""
    db = get_db()
    inst = db.institutions.find_one({"_id": tutor.get("institution_id")}) if tutor.get("institution_id") else None
    owner = db.users.find_one({"_id": inst.get("owner_id")}) if inst and inst.get("owner_id") else None
    if tutor.get("billing") == "institution" and owner and owner["_id"] != tutor["_id"]:
        return "institution", owner["_id"], {"name": inst["name"], "email": owner["email"], "phone": owner.get("phone", ""),
                                             "institution": inst["name"], "attention": owner["name"]}
    return "tutor", tutor["_id"], {"name": tutor["name"], "email": tutor["email"], "phone": tutor.get("phone", ""),
                                   "institution": tutor.get("institution_name", "")}


def can_view(user, inv):
    if not user or not inv:
        return False
    if inv.get("tutor_id") == user["_id"] or inv.get("payer_id") == user["_id"]:
        return True
    return user.get("inst_role") == "owner" and inv.get("institution_id") == user.get("institution_id")


def can_pay(user, inv):
    return bool(user and inv and inv.get("payer_id", inv.get("tutor_id")) == user["_id"])


def mark_paid(invoice, method, mpesa_receipt=None, payment_id=None):
    """Apply what the invoice buys to the assessment. Idempotent."""
    db = get_db()
    inv = db.invoices.find_one({"_id": invoice["_id"]})
    if inv["status"] == "paid":
        if mpesa_receipt and not inv.get("mpesa_receipt"):
            db.invoices.update_one({"_id": inv["_id"]}, {"$set": {"mpesa_receipt": mpesa_receipt}})
        return inv, False
    receipt_no = next_number("RCPT")
    db.invoices.update_one({"_id": inv["_id"]}, {"$set": {
        "status": "paid", "paid_at": now(), "method": method, "receipt_number": receipt_no,
        "mpesa_receipt": mpesa_receipt, "payment_id": payment_id}})
    a = db.assessments.find_one({"_id": inv["assessment_id"]})
    if a:
        grants = inv.get("grants", {})
        upd = {"paid_base": True, "paid_seats": max(int(a.get("paid_seats") or 0), int(grants.get("seats") or 0))}
        if grants.get("analysis"):
            upd["paid_analysis"] = True
        db.assessments.update_one({"_id": a["_id"]}, {"$set": upd})
    return db.invoices.find_one({"_id": inv["_id"]}), True
