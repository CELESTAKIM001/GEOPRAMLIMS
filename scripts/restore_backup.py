"""Restore a GEOPRAM LIMS backup zip into MongoDB.

    pip install pymongo pyzipper
    python scripts/restore_backup.py --zip GEOPRAM_LIMS_backup_2026-12-12_0300.zip \
        --uri "mongodb+srv://user:pass@cluster/..." --db GEOPRAMLIMS [--password ...] [--drop] [--dry-run]

Without --drop, documents whose _id already exists are skipped (nothing is overwritten).
"""
import argparse
import hashlib
import io
import json
import sys
import zipfile

from bson import json_util


def open_zip(path, password):
    data = open(path, "rb").read()
    try:
        import pyzipper
        z = pyzipper.AESZipFile(io.BytesIO(data))
    except ImportError:
        z = zipfile.ZipFile(io.BytesIO(data))
    if password:
        z.setpassword(password.encode())
    return z


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", required=True)
    ap.add_argument("--uri", required=True)
    ap.add_argument("--db", default="GEOPRAMLIMS")
    ap.add_argument("--password", default="")
    ap.add_argument("--drop", action="store_true", help="replace collections that already exist")
    ap.add_argument("--dry-run", action="store_true", help="check the zip only")
    a = ap.parse_args()

    z = open_zip(a.zip, a.password)
    man = json.loads(z.read("manifest.json"))
    for name, digest in man["files"].items():
        if hashlib.sha256(z.read(name)).hexdigest() != digest:
            sys.exit(f"Checksum mismatch in {name}: the backup is damaged.")
    print(f"Backup from {man['created_local']} ({man['database']}), checksums OK.")
    if a.dry_run:
        for c, n in man["counts"].items():
            print(f"  {c}: {n}")
        return

    from pymongo import MongoClient
    db = MongoClient(a.uri)[a.db]
    for coll in man["counts"]:
        lines = [l for l in z.read(f"json/{coll}.json").decode().splitlines() if l.strip()]
        docs = [json_util.loads(l) for l in lines]
        if a.drop:
            db[coll].drop()
        added = 0
        for d in docs:
            if a.drop or not db[coll].find_one({"_id": d["_id"]}, {"_id": 1}):
                db[coll].insert_one(d)
                added += 1
        print(f"  {coll}: {added} of {len(docs)} restored")
    print("Done. Open the app and check the data.")


if __name__ == "__main__":
    main()
