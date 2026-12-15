"""Download the public catalog from the Kaggle API and normalize it."""
import argparse
import base64
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

DATASET = "shudhanshusingh/az-medicine-dataset-of-india"
URL = f"https://www.kaggle.com/datasets/{DATASET}"
FIELDS = ("id", "name", "price(₹)", "Is_discontinued", "manufacturer_name", "type",
          "pack_size_label", "short_composition1", "short_composition2")
DATA = Path(__file__).resolve().parent / "data"
MAX_ARCHIVE = 64 * 1024**2
MAX_CSV = 150 * 1024**2


def authorization():
    username, key = os.getenv("KAGGLE_USERNAME"), os.getenv("KAGGLE_KEY")
    if not (username and key):
        path = Path.home() / ".kaggle" / "kaggle.json"
        if path.is_file():
            credentials = json.loads(path.read_text(encoding="utf-8"))
            username, key = credentials.get("username"), credentials.get("key")
    if not (username and key):
        raise SystemExit("Configure Kaggle credentials in ~/.kaggle/kaggle.json or KAGGLE_USERNAME and KAGGLE_KEY.")
    return "Basic " + base64.b64encode(f"{username}:{key}".encode()).decode("ascii")


def normalize(archive: Path, target: Path):
    with ZipFile(archive) as bundle:
        csv_files = [member for member in bundle.infolist() if member.filename.lower().endswith(".csv")]
        for member in csv_files:
            if member.file_size > MAX_CSV:
                continue
            with io.TextIOWrapper(bundle.open(member), encoding="utf-8-sig", newline="") as source:
                rows = csv.DictReader(source)
                if not set(FIELDS).issubset(rows.fieldnames or []):
                    continue
                with sqlite3.connect(target) as db:
                    db.executescript("""
                        CREATE TABLE medicines (
                            id INTEGER PRIMARY KEY, name TEXT NOT NULL, price_inr REAL,
                            discontinued INTEGER, manufacturer TEXT, category TEXT,
                            pack TEXT, composition_1 TEXT, composition_2 TEXT
                        );
                        CREATE TABLE provenance (url TEXT, sha256 TEXT, archive_member TEXT, records INTEGER);
                    """)
                    db.executemany("INSERT INTO medicines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (record(row) for row in rows))
                    db.execute("CREATE INDEX medicine_name ON medicines(name COLLATE NOCASE)")
                    count = db.execute("SELECT COUNT(*) FROM medicines").fetchone()[0]
                    if not count:
                        raise ValueError("Kaggle CSV contains zero catalog records")
                    with archive.open("rb") as file:
                        digest = hashlib.file_digest(file, "sha256").hexdigest()
                    db.execute("INSERT INTO provenance VALUES (?, ?, ?, ?)", (URL, digest, member.filename, count))
                    return count, digest
    raise ValueError("Kaggle archive contains no CSV with the expected catalog columns")


def record(row):
    source_id, name, price, discontinued, *text = (row[key].strip() for key in FIELDS)
    try:
        amount = Decimal(price)
        price_inr = float(amount) if amount.is_finite() and amount >= 0 else None
    except InvalidOperation:
        price_inr = None
    return (int(source_id), name, price_inr, {"true": 1, "false": 0}.get(discontinued.lower()), *text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", action="store_true", help="Use Kaggle's public API for this dataset.")
    args = parser.parse_args()
    credential = None if args.public else authorization()
    DATA.mkdir(exist_ok=True)
    path = f"https://www.kaggle.com/api/v1/datasets/download/{DATASET}"
    # urllib strips unredirected headers on the artifact CDN redirect.
    request = Request(path)
    if credential:
        request.add_unredirected_header("Authorization", credential)
    with tempfile.TemporaryDirectory(dir=DATA) as directory:
        archive, catalog = (Path(directory) / name for name in ("source.zip", "catalog.sqlite"))
        with urlopen(request, timeout=60) as response, archive.open("wb") as output:
            remaining = MAX_ARCHIVE
            for chunk in iter(lambda: response.read(2**20), b""):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Kaggle response exceeds the archive size limit")
                output.write(chunk)
        count, digest = normalize(archive, catalog)
        catalog.replace(DATA / "catalog.sqlite")
        print(f"Imported {count} records from {URL}\nArchive SHA-256 {digest}")


if __name__ == "__main__":
    main()
