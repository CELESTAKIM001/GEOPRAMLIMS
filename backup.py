"""GEOPRAM LIMS - automatic data backups by email.

Every collection (users, institutions, assessments, attempts, invoices, payments, courses,
uploads log, settings, counters) is exported in TWO formats inside one zip:
  json/<collection>.json   MongoDB Extended JSON, one document per line (restorable:
                           scripts/restore_backup.py or `mongoimport`)
  csv/<collection>.csv     spreadsheet view (opens in Excel); password hashes left out
plus manifest.json (counts + SHA-256 of every file) and RESTORE.txt.

A daily Vercel Cron call (/api/cron/backup) decides whether a backup is due (daily, weekly
or monthly, as the admin set) and, if "only when data changed" is on, skips it when nothing
changed since the last backup that was sent. The zip can be AES-encrypted with
BACKUP_ZIP_PASSWORD, and is split into parts when it is bigger than BACKUP_MAX_MB.
"""
import csv
import hashlib
import io
import json
import zipfile
from datetime import timedelta

from bson import json_util
from bson.json_util import JSONOptions, JSONMode

from core import cfg, get_db, now, settings, to_local
from mailer import send_email

EXCLUDE = {"otps", "backups"}           # one-time codes are temporary; the log changes every run
CSV_HIDE = {"password", "hash"}         # never put hashes in the spreadsheet copy
FREQ_DAYS = {"daily": 0.8, "weekly": 6.8, "monthly": 27.8}   # Vercel Hobby crons can drift ±59 min
EJSON = JSONOptions(json_mode=JSONMode.RELAXED)


def backup_email():
    s = settings()
    return s.get("backup_email") or (cfg("ADMIN_EMAILS")[0] if cfg("ADMIN_EMAILS") else cfg("DOCS_EMAIL"))


def _flat(doc, prefix=""):
    out = {}
    for k, v in doc.items():
        if k in CSV_HIDE:
            continue
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        elif isinstance(v, list):
            out[key] = json_util.dumps(v, json_options=EJSON)
        else:
            out[key] = "" if v is None else str(v)
    return out


def collections():
    db = get_db()
    return sorted(c for c in db.list_collection_names() if c not in EXCLUDE and not c.startswith("system."))


def build():
    """Returns (zip_bytes, manifest). Never touches the database except to read it."""
    db = get_db()
    files, counts, digest = {}, {}, hashlib.sha256()
    for name in collections():
        docs = list(db[name].find().sort("_id", 1))
        counts[name] = len(docs)
        lines = [json_util.dumps(d, json_options=EJSON, sort_keys=True) for d in docs]
        jtxt = "\n".join(lines) + ("\n" if lines else "")
        digest.update(name.encode() + b"\0" + jtxt.encode())
        files[f"json/{name}.json"] = jtxt.encode()
        rows = [_flat(d) for d in docs]
        cols = sorted({k for r in rows for k in r}, key=lambda k: (k != "_id", k))
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols or ["_id"], extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        files[f"csv/{name}.csv"] = ("﻿" + buf.getvalue()).encode()  # BOM so Excel reads UTF-8
    created = now()
    manifest = {
        "app": "GEOPRAM LIMS", "database": cfg("MONGODB_DB"), "created_utc": created.isoformat() + "Z",
        "created_local": to_local(created).strftime("%Y-%m-%d %H:%M"), "fingerprint": digest.hexdigest(),
        "counts": counts, "formats": ["MongoDB Extended JSON (json/)", "CSV (csv/)"],
        "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
        "encrypted": bool(cfg("BACKUP_ZIP_PASSWORD")),
    }
    files["manifest.json"] = json.dumps(manifest, indent=2).encode()
    files["RESTORE.txt"] = RESTORE_TXT.format(db=cfg("MONGODB_DB")).encode()
    return _zip(files), manifest


def _zip(files):
    buf = io.BytesIO()
    pw = cfg("BACKUP_ZIP_PASSWORD")
    if pw:
        import pyzipper
        with pyzipper.AESZipFile(buf, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
            z.setpassword(pw.encode())
            for k, v in files.items():
                z.writestr(k, v)
    else:
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for k, v in files.items():
                z.writestr(k, v)
    return buf.getvalue()


def _split(data, max_mb):
    size = int(max_mb * 1024 * 1024)
    return [data[i:i + size] for i in range(0, len(data), size)] or [data]


def last_sent():
    return get_db().backups.find_one({"status": "sent"}, sort=[("at", -1)])


def is_due(freq):
    if freq == "off":
        return False
    last = last_sent()
    if not last:
        return True
    return (now() - last["at"]) >= timedelta(days=FREQ_DAYS.get(freq, 0.8))


def run(reason="schedule", force=False):
    """Make a backup and email it when due. Returns the log record."""
    s = settings()
    db = get_db()
    freq = s.get("backup_frequency", "daily")
    to = backup_email()
    rec = {"at": now(), "reason": reason, "frequency": freq, "to": to}
    if not force and not is_due(freq):
        rec.update(status="not_due")
        return rec  # not logged: this happens most days for weekly/monthly
    try:
        data, man = build()
    except Exception as e:  # noqa: BLE001
        rec.update(status="failed", error=f"Export failed: {e.__class__.__name__}: {e}")
        db.backups.insert_one(rec)
        return rec
    rec.update(fingerprint=man["fingerprint"], counts=man["counts"], size=len(data))
    last = last_sent()
    if not force and s.get("backup_only_changes", True) and last and last.get("fingerprint") == man["fingerprint"]:
        rec.update(status="skipped", note="No data changed since the last backup.")
        db.backups.insert_one(rec)
        return rec
    stamp = to_local(rec["at"]).strftime("%Y-%m-%d_%H%M")
    base = f"GEOPRAM_LIMS_backup_{stamp}.zip"
    parts = _split(data, cfg("BACKUP_MAX_MB"))
    errors = []
    for i, chunk in enumerate(parts, 1):
        fname = base if len(parts) == 1 else f"{base}.{i:03d}"
        subject = f"GEOPRAM LIMS backup {stamp}" + (f" (part {i} of {len(parts)})" if len(parts) > 1 else "")
        ok, err = send_email(to, subject, "backup", attachments=[(fname, chunk, "application/zip")],
                             man=man, part=i, parts=len(parts), fname=base, size_kb=round(len(data) / 1024),
                             reason=reason, freq=freq, last=last)
        if not ok:
            errors.append(err or "email failed")
    if errors:
        rec.update(status="failed", error="; ".join(errors), parts=len(parts))
    else:
        rec.update(status="sent", parts=len(parts), filename=base)
    db.backups.insert_one(rec)
    if errors:
        # Tell the admin addresses that a backup did not go out.
        send_email(cfg("ADMIN_EMAILS") or [to], "GEOPRAM LIMS backup FAILED", "admin_notice",
                   heading="Backup could not be emailed",
                   lines=[("When", to_local(rec["at"]).strftime("%d %b %Y %H:%M")), ("To", to), ("Error", rec["error"])],
                   action_url=cfg("PUBLIC_BASE_URL") + "/admin/backups", action="Open backups")
    return rec


RESTORE_TXT = """GEOPRAM LIMS backup
===================

What is inside
  json/<collection>.json  Full data, MongoDB Extended JSON, one document per line.
                          Use this to RESTORE (ids, dates and numbers are kept exactly).
  csv/<collection>.csv    The same data as spreadsheets for reading in Excel.
                          Password hashes are left out of the CSV copy.
  manifest.json           Document counts and a SHA-256 checksum of every file.

If the backup came in several emails (file.zip.001, .002, ...), save all parts in one folder and join them:
  Windows:  copy /b GEOPRAM_LIMS_backup_X.zip.001 + GEOPRAM_LIMS_backup_X.zip.002 GEOPRAM_LIMS_backup_X.zip
  Linux/macOS:  cat GEOPRAM_LIMS_backup_X.zip.* > GEOPRAM_LIMS_backup_X.zip
If the zip asks for a password, it is the BACKUP_ZIP_PASSWORD set on the server (open it with 7-Zip).

Restore into MongoDB (database "{db}")
  Option 1, with the GEOPRAM LIMS code:
    python scripts/restore_backup.py --zip GEOPRAM_LIMS_backup_X.zip --uri "mongodb+srv://..." --db {db}
    (add --password ... for an encrypted zip; add --drop to replace existing collections)
  Option 2, with MongoDB Database Tools, for each file in json/:
    mongoimport --uri "mongodb+srv://..." --db {db} --collection users --file json/users.json
"""
