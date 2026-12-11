"""GEOPRAM LIMS - shared services: config, MongoDB, time, auth, OTP, settings."""
import hashlib
import hmac
import os
import re
import secrets
import string
from datetime import datetime, timedelta, timezone
from functools import wraps

from bson import ObjectId
from flask import abort, current_app, g, redirect, request, session, url_for


# ======================================================================= config
def env(name, default=""):
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else default


def load_config():
    base = env("PUBLIC_BASE_URL", "http://127.0.0.1:5000").rstrip("/")
    cb_secret = env("MPESA_CALLBACK_SECRET", "")
    return {
        "APP_ENV": env("APP_ENV", "development"),
        "SECRET_KEY": env("SECRET_KEY") or ("dev-" + secrets.token_hex(16)),
        "TOKEN_SECRET": env("TOKEN_SECRET") or env("SECRET_KEY") or "dev-token-secret",
        "PUBLIC_BASE_URL": base,
        "TIMEZONE_OFFSET": env("TIMEZONE_OFFSET", "+03:00"),
        "MONGODB_URI": env("MONGODB_URI", "mongomock://localhost"),
        "MONGODB_DB": env("MONGODB_DB", "GEOPRAMLIMS"),
        "ADMIN_ROUTE": "/" + env("ADMIN_ROUTE", "/gp-admin").strip("/"),
        "ADMIN_EMAILS": [e.strip().lower() for e in env("ADMIN_EMAILS").split(",") if e.strip()],
        "ADMIN_SESSION_HOURS": int(env("ADMIN_SESSION_HOURS", "8") or 8),
        "MPESA_BASE_URL": env("MPESA_BASE_URL", "https://sandbox.safaricom.co.ke").rstrip("/"),
        "DARAJA_CONSUMER_KEY": env("DARAJA_CONSUMER_KEY") or env("MPESA_CONSUMER_KEY"),
        "DARAJA_CONSUMER_SECRET": env("DARAJA_CONSUMER_SECRET") or env("MPESA_CONSUMER_SECRET"),
        "MPESA_SHORTCODE": env("MPESA_SHORTCODE"),
        "MPESA_TILL_NUMBER": env("MPESA_TILL_NUMBER"),
        "MPESA_PASSKEY": env("MPESA_PASSKEY"),
        "MPESA_CALLBACK_SECRET": cb_secret,
        "MPESA_CALLBACK_URL": env("MPESA_CALLBACK_URL") or f"{base}/api/mpesa/callback/{cb_secret}",
        "DARAJA_TRANSACTION_TYPE": env("DARAJA_TRANSACTION_TYPE", "CustomerBuyGoodsOnline"),
        "DARAJA_ACCOUNT_REFERENCE": env("DARAJA_ACCOUNT_REFERENCE", "GEOPRAMLIMS")[:12],
        "MPESA_SIMULATE": env("MPESA_SIMULATE", "0") == "1",
        "SMTP_HOST": env("SMTP_HOST"),
        "SMTP_PORT": int(env("SMTP_PORT", "587") or 587),
        "SMTP_USERNAME": env("SMTP_USERNAME"),
        "SMTP_PASSWORD": env("SMTP_PASSWORD"),
        "SMTP_FROM": env("SMTP_FROM") or env("SMTP_USERNAME"),
        "OTP_TTL_MINUTES": int(env("OTP_TTL_MINUTES", "10") or 10),
        "DOCS_EMAIL": env("DOCS_EMAIL") or env("SMTP_FROM"),
        "CONTACT_EMAIL": env("CONTACT_EMAIL"),
        "MAX_UPLOAD_MB": float(env("MAX_UPLOAD_MB", "4") or 4),
        "CRON_SECRET": env("CRON_SECRET"),
        "BACKUP_ZIP_PASSWORD": env("BACKUP_ZIP_PASSWORD"),
        "BACKUP_MAX_MB": float(env("BACKUP_MAX_MB", "20") or 20),
    }


def cfg(key):
    return current_app.config["GP"][key]


def is_prod():
    return cfg("APP_ENV") == "production"


# ======================================================================= database
_client = None


def get_db():
    """One client per warm serverless instance (re-used between requests)."""
    global _client
    uri = cfg("MONGODB_URI")
    if _client is None:
        if uri.startswith("mongomock://") and is_prod():
            raise RuntimeError("MONGODB_URI is not set. Add it in Vercel > Settings > Environment Variables.")
        if uri.startswith("mongomock://"):
            import mongomock
            _client = mongomock.MongoClient()
        else:
            from pymongo import MongoClient
            _client = MongoClient(uri, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000,
                                  maxPoolSize=10, retryWrites=True, appname="geopram-lims")
    db = _client[cfg("MONGODB_DB")]
    if not current_app.config.get("_INDEXES"):
        ensure_indexes(db)
        current_app.config["_INDEXES"] = True
    return db


def ensure_indexes(db):
    db.users.create_index("email", unique=True)
    db.institutions.create_index("code", unique=True)
    db.otps.create_index([("email", 1), ("purpose", 1)])
    db.assessments.create_index("slug", unique=True)
    db.assessments.create_index("tutor_id")
    db.attempts.create_index("token", unique=True)
    db.attempts.create_index([("assessment_id", 1), ("identity", 1)])
    db.invoices.create_index("number", unique=True)
    db.payments.create_index("checkout_id")
    db.courses.create_index("tutor_id")
    db.certificates.create_index("serial", unique=True)
    db.certificates.create_index([("user_id", 1), ("course_id", 1)])
    db.course_progress.create_index([("user_id", 1), ("course_id", 1)])


def oid(v):
    try:
        return ObjectId(str(v))
    except Exception:
        abort(404)


def find_or_404(coll, q):
    doc = get_db()[coll].find_one(q)
    if not doc:
        abort(404)
    return doc


def next_number(prefix):
    """Human-readable running numbers: INV-2026-00001, RCPT-2026-00001."""
    year = now().year
    key = f"{prefix}-{year}"
    doc = get_db().counters.find_one_and_update({"_id": key}, {"$inc": {"n": 1}}, upsert=True,
                                                return_document=True)
    if doc is None:  # mongomock returns pre-update by default on some versions
        doc = get_db().counters.find_one({"_id": key})
    return f"{prefix}-{year}-{int(doc['n']):05d}"


# ======================================================================= time
def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def tz():
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", cfg("TIMEZONE_OFFSET"))
    if not m:
        return timezone(timedelta(hours=3))
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def parse_local(value):
    if not value:
        return None
    try:
        dt = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return dt.replace(tzinfo=tz()).astimezone(timezone.utc).replace(tzinfo=None)


def to_local(dt):
    if not dt:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(tz())


# ======================================================================= helpers
def gen_password(n=10):
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(n))


def gen_id(n=8):
    return "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def norm(s):
    return " ".join((s or "").strip().lower().split())


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_email(e):
    return bool(EMAIL_RE.match(e or ""))


def norm_phone(p):
    """07xx / 01xx / +2547xx / 2547xx -> 2547xxxxxxxx (None if not a Kenyan mobile)."""
    d = re.sub(r"\D", "", p or "")
    if d.startswith("0") and len(d) == 10:
        d = "254" + d[1:]
    elif len(d) == 9 and d[0] in "17":
        d = "254" + d
    return d if re.fullmatch(r"254[17]\d{8}", d) else None


def money(v):
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return "0.00"


# ======================================================================= settings
DEFAULT_SETTINGS = {
    "_id": "global",
    "currency": "KES",
    # All prices are set by the GEOPRAM admin in Settings. Zero = free.
    "rates": {k: {"base": 0.0, "per_candidate": 0.0} for k in ("QUIZ", "CAT", "RAT", "EXAM")},
    "analysis": {"base": 0.0, "per_candidate": 0.0},
    "vat_percent": 0.0,
    "require_verification": True,
    "copy_uploads_to_admin": False,
    "copy_receipts_to_admin": True,
    "admin_copy_email": "",
    # Backups (admin > Backups)
    "backup_email": "",              # blank = first ADMIN_EMAILS address
    "backup_frequency": "daily",     # daily | weekly | monthly | off
    "backup_only_changes": True,
}


def settings():
    if "gp_settings" in g:
        return g.gp_settings
    s = get_db().settings.find_one({"_id": "global"})
    if not s:
        s = dict(DEFAULT_SETTINGS)
        get_db().settings.insert_one(s)
    merged = {**DEFAULT_SETTINGS, **s}
    merged["rates"] = {**DEFAULT_SETTINGS["rates"], **(s.get("rates") or {})}
    g.gp_settings = merged
    return merged


def admin_copy_email():
    return settings().get("admin_copy_email") or cfg("DOCS_EMAIL")


# ======================================================================= auth
def current_user():
    if "user" in g:
        return g.user
    g.user = None
    uid = session.get("uid")
    if uid:
        u = get_db().users.find_one({"_id": oid(uid)})
        if u and u.get("status") != "disabled":
            g.user = u
    return g.user


def is_admin():
    a = session.get("admin")
    if not a:
        return False
    if a.get("exp", 0) < now().timestamp() or a.get("email") not in cfg("ADMIN_EMAILS"):
        session.pop("admin", None)
        return False
    return True


def login_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = current_user()
            if not u:
                return redirect(url_for("auth.login", next=request.path))
            if roles and u["role"] not in roles:
                abort(403)
            if u.get("must_change_password") and request.endpoint != "auth.change_password":
                return redirect(url_for("auth.change_password"))
            return fn(*a, **kw)
        return wrapper
    return deco


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not is_admin():
            return redirect(cfg("ADMIN_ROUTE"))
        return fn(*a, **kw)
    return wrapper


def institution_of(user):
    if not user or not user.get("institution_id"):
        return None
    return get_db().institutions.find_one({"_id": user["institution_id"]})


def institution_ok(user):
    """Tutors can only publish / pay once their institution is verified (if required)."""
    if user and user.get("membership") in ("pending", "rejected"):
        return False
    if not settings().get("require_verification", True):
        return True
    inst = institution_of(user)
    return bool(inst and inst.get("status") == "verified")


# ======================================================================= OTP
def _hash_code(email, purpose, code):
    msg = f"{email}|{purpose}|{code}".encode()
    return hmac.new(cfg("TOKEN_SECRET").encode(), msg, hashlib.sha256).hexdigest()


def create_otp(email, purpose):
    """Returns (code, None) or (None, error). Max one new code per 60 s."""
    db = get_db()
    email = email.lower()
    last = db.otps.find_one({"email": email, "purpose": purpose}, sort=[("created", -1)])
    if last and (now() - last["created"]).total_seconds() < 60:
        wait = 60 - int((now() - last["created"]).total_seconds())
        return None, f"Please wait {wait} s before asking for a new code."
    code = f"{secrets.randbelow(1000000):06d}"
    db.otps.delete_many({"email": email, "purpose": purpose})
    db.otps.insert_one({"email": email, "purpose": purpose, "hash": _hash_code(email, purpose, code),
                        "created": now(), "expires": now() + timedelta(minutes=cfg("OTP_TTL_MINUTES")),
                        "attempts": 0})
    return code, None


def check_otp(email, purpose, code):
    """Returns None if correct (and consumes it), else an error message."""
    db = get_db()
    email = email.lower()
    rec = db.otps.find_one({"email": email, "purpose": purpose}, sort=[("created", -1)])
    if not rec:
        return "No code found. Ask for a new one."
    if rec["expires"] < now():
        return "This code has expired. Ask for a new one."
    if rec["attempts"] >= 5:
        return "Too many wrong tries. Ask for a new code."
    code = re.sub(r"\D", "", code or "")
    if not hmac.compare_digest(rec["hash"], _hash_code(email, purpose, code)):
        db.otps.update_one({"_id": rec["_id"]}, {"$inc": {"attempts": 1}})
        left = 4 - rec["attempts"]
        return f"Wrong code. {left} tr{'y' if left == 1 else 'ies'} left." if left > 0 else "Too many wrong tries. Ask for a new code."
    db.otps.delete_many({"email": email, "purpose": purpose})
    return None
