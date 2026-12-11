"""GEOPRAM LIMS - M-Pesa Daraja (STK push, STK query).

Uses the same variables as GEOPRAM Hire:
  BusinessShortCode = MPESA_SHORTCODE (also in the STK password)
  PartyB            = MPESA_TILL_NUMBER (Buy Goods till that receives the money)
  TransactionType   = DARAJA_TRANSACTION_TYPE (CustomerBuyGoodsOnline)
MPESA_SIMULATE=1 (never in production) fakes the phone prompt so the payment
pop-up can be tried locally: phone ending 0 = cancelled, 9 = failed, else success.
"""
import base64
import secrets
import time

import requests

from core import cfg, is_prod, now

_token = {"value": None, "exp": 0}


def simulate():
    return cfg("MPESA_SIMULATE") and not is_prod()


def configured():
    return simulate() or all(cfg(k) for k in ("DARAJA_CONSUMER_KEY", "DARAJA_CONSUMER_SECRET",
                                              "MPESA_SHORTCODE", "MPESA_PASSKEY", "MPESA_CALLBACK_SECRET"))


def _access_token():
    if _token["value"] and _token["exp"] > time.time() + 60:
        return _token["value"]
    r = requests.get(f"{cfg('MPESA_BASE_URL')}/oauth/v1/generate?grant_type=client_credentials",
                     auth=(cfg("DARAJA_CONSUMER_KEY"), cfg("DARAJA_CONSUMER_SECRET")), timeout=15)
    r.raise_for_status()
    j = r.json()
    _token["value"] = j["access_token"]
    _token["exp"] = time.time() + int(j.get("expires_in", 3599))
    return _token["value"]


def _password(ts):
    raw = f"{cfg('MPESA_SHORTCODE')}{cfg('MPESA_PASSKEY')}{ts}".encode()
    return base64.b64encode(raw).decode()


def _timestamp():
    # Daraja expects Kenyan local time, YYYYMMDDHHMMSS.
    from core import to_local
    return to_local(now()).strftime("%Y%m%d%H%M%S")


def stk_push(phone, amount, description):
    """Returns (ok, dict). On success dict has checkout_id, merchant_id, message."""
    amount = int(amount)
    if simulate():
        return True, {"checkout_id": "ws_SIM_" + secrets.token_hex(8), "merchant_id": "SIM",
                      "message": "Simulated request sent."}
    ts = _timestamp()
    party_b = cfg("MPESA_TILL_NUMBER") or cfg("MPESA_SHORTCODE")
    payload = {
        "BusinessShortCode": cfg("MPESA_SHORTCODE"),
        "Password": _password(ts),
        "Timestamp": ts,
        "TransactionType": cfg("DARAJA_TRANSACTION_TYPE"),
        "Amount": amount,
        "PartyA": phone,
        "PartyB": party_b,
        "PhoneNumber": phone,
        "CallBackURL": cfg("MPESA_CALLBACK_URL"),
        "AccountReference": cfg("DARAJA_ACCOUNT_REFERENCE")[:12],
        "TransactionDesc": description[:13] or "Payment",
    }
    try:
        r = requests.post(f"{cfg('MPESA_BASE_URL')}/mpesa/stkpush/v1/processrequest", json=payload,
                          headers={"Authorization": f"Bearer {_access_token()}"}, timeout=25)
        j = r.json() if r.content else {}
    except Exception as e:  # noqa: BLE001
        return False, {"message": f"Could not reach M-Pesa ({e.__class__.__name__}). Try again."}
    if str(j.get("ResponseCode")) == "0":
        return True, {"checkout_id": j.get("CheckoutRequestID"), "merchant_id": j.get("MerchantRequestID"),
                      "message": j.get("CustomerMessage") or "Request sent."}
    return False, {"message": j.get("errorMessage") or j.get("ResponseDescription") or "M-Pesa did not accept the request."}


def stk_query(checkout_id):
    """Returns ('pending'|'success'|'cancelled'|'failed', message)."""
    if simulate():
        return "pending", "Simulated"
    ts = _timestamp()
    payload = {"BusinessShortCode": cfg("MPESA_SHORTCODE"), "Password": _password(ts),
               "Timestamp": ts, "CheckoutRequestID": checkout_id}
    try:
        r = requests.post(f"{cfg('MPESA_BASE_URL')}/mpesa/stkpushquery/v1/query", json=payload,
                          headers={"Authorization": f"Bearer {_access_token()}"}, timeout=20)
        j = r.json() if r.content else {}
    except Exception:  # noqa: BLE001
        return "pending", ""
    if "ResultCode" not in j:
        return "pending", j.get("errorMessage", "")  # still being processed
    return classify(j.get("ResultCode"), j.get("ResultDesc", ""))


def classify(code, desc):
    code = str(code)
    if code == "0":
        return "success", desc or "Payment received."
    if code == "1032":
        return "cancelled", desc or "Request cancelled by user."
    return "failed", desc or "The payment did not go through."
