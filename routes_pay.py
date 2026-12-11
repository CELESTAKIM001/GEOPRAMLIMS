"""M-Pesa STK payments for invoices: start, live status for the pop-up, Daraja callback, receipts."""
import hmac

from flask import Blueprint, abort, current_app, jsonify, render_template, request, url_for

import mpesa
from billing import can_pay, can_view, mark_paid
from core import admin_copy_email, cfg, current_user, get_db, login_required, norm_phone, now, oid, settings
from mailer import send_email

bp = Blueprint("pay", __name__)
TIMEOUT_S = 120


def send_receipt(inv):
    cc = [admin_copy_email()] if settings().get("copy_receipts_to_admin") else []
    req = (inv.get("requested_by") or {}).get("email")
    if req and req != inv["bill_to"]["email"]:
        cc.append(req)
    return send_email(inv["bill_to"]["email"], f"Receipt {inv['receipt_number']}: payment received", "receipt",
                      inv=inv, cc=cc, url=cfg("PUBLIC_BASE_URL") + url_for("pay.receipt", iid=inv["_id"]))


def resolve(p, status, message, mpesa_receipt=None):
    """Settle a payment once. Success marks the invoice paid and emails the receipt."""
    db = get_db()
    p = db.payments.find_one({"_id": p["_id"]})
    if p["status"] == "success":
        if mpesa_receipt and not p.get("mpesa_receipt"):
            db.payments.update_one({"_id": p["_id"]}, {"$set": {"mpesa_receipt": mpesa_receipt}})
            inv = db.invoices.find_one({"_id": p["invoice_id"]})
            mark_paid(inv, "M-Pesa", mpesa_receipt=mpesa_receipt, payment_id=p["_id"])
        return db.payments.find_one({"_id": p["_id"]})
    upd = {"status": status, "message": message, "settled": now()}
    if mpesa_receipt:
        upd["mpesa_receipt"] = mpesa_receipt
    db.payments.update_one({"_id": p["_id"]}, {"$set": upd})
    if status == "success":
        inv = db.invoices.find_one({"_id": p["invoice_id"]})
        inv, newly = mark_paid(inv, "M-Pesa", mpesa_receipt=mpesa_receipt, payment_id=p["_id"])
        if newly:
            ok, _ = send_receipt(inv)
            db.payments.update_one({"_id": p["_id"]}, {"$set": {"receipt_emailed": ok}})
    return db.payments.find_one({"_id": p["_id"]})


def view(p):
    inv = get_db().invoices.find_one({"_id": p["invoice_id"]})
    out = {"id": str(p["_id"]), "status": p["status"], "message": p.get("message", ""),
           "amount": p["amount"], "phone": p["phone"][:6] + "***" + p["phone"][-3:],
           "elapsed": int((now() - p["created"]).total_seconds()), "timeout": TIMEOUT_S}
    if p["status"] == "success" and inv:
        out.update({"receipt_number": inv.get("receipt_number"), "mpesa_receipt": p.get("mpesa_receipt") or inv.get("mpesa_receipt"),
                    "email": inv["bill_to"]["email"], "receipt_emailed": p.get("receipt_emailed", True),
                    "receipt_url": url_for("pay.receipt", iid=inv["_id"]),
                    "next_url": url_for("tutor.share", aid=inv["assessment_id"]) if inv.get("payer") != "institution"
                    else url_for("tutor.invoices"),
                    "next_label": "Publish & share the assessment" if inv.get("payer") != "institution" else "Back to invoices"})
    return out


@bp.post("/pay/invoice/<iid>/stk")
@login_required("tutor")
def stk(iid):
    me = current_user()
    db = get_db()
    inv = db.invoices.find_one({"_id": oid(iid)})
    if not can_pay(me, inv):
        abort(404)
    if inv["status"] == "paid":
        return jsonify(status="success", message="Already paid.", receipt_url=url_for("pay.receipt", iid=inv["_id"]))
    if not mpesa.configured():
        return jsonify(status="failed", message="M-Pesa is not set up on the server yet. Contact GEOPRAM."), 503
    phone = norm_phone((request.get_json(silent=True) or {}).get("phone"))
    if not phone:
        return jsonify(status="failed", message="Enter a valid M-Pesa number, e.g. 0712 345 678."), 400
    recent = db.payments.find_one({"invoice_id": inv["_id"], "status": "pending"}, sort=[("created", -1)])
    if recent and (now() - recent["created"]).total_seconds() < TIMEOUT_S:
        return jsonify(view(recent))
    p = {"invoice_id": inv["_id"], "invoice_number": inv["number"], "payer_id": me["_id"], "phone": phone,
         "amount": int(inv["total"]), "status": "pending", "message": "Sending the request to your phone…",
         "created": now(), "simulated": mpesa.simulate()}
    p["_id"] = db.payments.insert_one(p).inserted_id
    ok, res = mpesa.stk_push(phone, inv["total"], f"INV {inv['number'][-5:]}")
    if not ok:
        p = resolve(p, "failed", res["message"])
        return jsonify(view(p))
    db.payments.update_one({"_id": p["_id"]}, {"$set": {"checkout_id": res["checkout_id"], "merchant_id": res["merchant_id"],
                                                        "message": "Check your phone and enter your M-Pesa PIN."}})
    return jsonify(view(db.payments.find_one({"_id": p["_id"]})))


@bp.route("/pay/status/<pid>")
@login_required("tutor")
def status(pid):
    db = get_db()
    p = db.payments.find_one({"_id": oid(pid), "payer_id": current_user()["_id"]})
    if not p:
        abort(404)
    if p["status"] == "pending":
        age = (now() - p["created"]).total_seconds()
        if p.get("simulated") and mpesa.simulate():
            if age >= 6:
                last = p["phone"][-1]
                if last == "0":
                    p = resolve(p, "cancelled", "Request cancelled by user. (simulated)")
                elif last == "9":
                    p = resolve(p, "failed", "The balance is insufficient for the transaction. (simulated)")
                else:
                    p = resolve(p, "success", "Payment received. (simulated)", mpesa_receipt="SIM" + p["checkout_id"][-7:].upper())
        else:
            last_q = p.get("last_query")
            if p.get("checkout_id") and age > 15 and (not last_q or (now() - last_q).total_seconds() > 8):
                db.payments.update_one({"_id": p["_id"]}, {"$set": {"last_query": now()}})
                st, msg = mpesa.stk_query(p["checkout_id"])
                if st != "pending":
                    p = resolve(p, st, msg)
            if p["status"] == "pending" and age > TIMEOUT_S:
                p = resolve(p, "timeout", "No answer from your phone. If money left your M-Pesa, it will still be "
                                          "matched automatically; otherwise try again.")
    return jsonify(view(p))


@bp.post("/api/mpesa/callback/<secret>")
def callback(secret):
    """Daraja posts here (MPESA_CALLBACK_URL). The secret in the path guards it."""
    want = cfg("MPESA_CALLBACK_SECRET")
    if not want or not hmac.compare_digest(secret, want):
        abort(404)
    body = (request.get_json(silent=True) or {}).get("Body", {}).get("stkCallback", {})
    checkout = body.get("CheckoutRequestID")
    db = get_db()
    p = db.payments.find_one({"checkout_id": checkout}) if checkout else None
    if p:
        db.payments.update_one({"_id": p["_id"]}, {"$set": {"callback": body, "callback_at": now()}})
        st, msg = mpesa.classify(body.get("ResultCode"), body.get("ResultDesc", ""))
        items = {i.get("Name"): i.get("Value") for i in body.get("CallbackMetadata", {}).get("Item", []) if isinstance(i, dict)}
        if st == "success" and items.get("Amount") is not None and float(items["Amount"]) < float(p["amount"]):
            st, msg = "failed", f"Amount received ({items['Amount']}) is less than the invoice."
        resolve(p, st, msg, mpesa_receipt=items.get("MpesaReceiptNumber"))
    else:
        current_app.logger.warning("M-Pesa callback for unknown checkout %s", checkout)
    return jsonify(ResultCode=0, ResultDesc="Accepted")


@bp.route("/pay/receipt/<iid>")
@login_required("tutor")
def receipt(iid):
    inv = get_db().invoices.find_one({"_id": oid(iid), "status": "paid"})
    if not can_view(current_user(), inv):
        abort(404)
    return render_template("tutor/receipt.html", inv=inv)
