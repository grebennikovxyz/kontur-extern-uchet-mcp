"""Private per-connection receipts, numbering and invoice index."""
import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from api import DocumentError, HttpError


def state_dir():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "state")
    root = base / "ExternDocuments"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def connect():
    db = sqlite3.connect(state_dir() / "ledger.sqlite3", timeout=15)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS policy(owner PRIMARY KEY, org);
        CREATE TABLE IF NOT EXISTS bank_labels(owner,org,bank,label,tags,PRIMARY KEY(owner,org,bank));
        CREATE TABLE IF NOT EXISTS profiles(owner,org,bank,details,PRIMARY KEY(owner,org,bank));
        CREATE TABLE IF NOT EXISTS receipts(owner,op,key,hash,result,PRIMARY KEY(owner,op,key));
        CREATE TABLE IF NOT EXISTS bindings(owner,op,key,org,PRIMARY KEY(owner,op,key));
        CREATE TABLE IF NOT EXISTS numbers(owner,org,year,number,key,PRIMARY KEY(owner,org,year,number),UNIQUE(owner,org,key));
        CREATE TABLE IF NOT EXISTS bills(owner,org,id,number,seller,buyer,day,project,note,PRIMARY KEY(owner,org,id));
        CREATE INDEX IF NOT EXISTS by_number ON bills(owner,number);
    """)
    return db


def local_owner(client):
    return hmac.digest(client.key.encode(), b"extern-documents/local-registry", "sha256").hex()


def setting(query, args, default=None):
    with closing(connect()) as db:
        row = db.execute(query, args).fetchone()
        return row[0] if row else default


def store(query, args):
    with closing(connect()) as db, db:
        db.execute(query, args)


def binding(owner, op, key, org=None):
    with closing(connect()) as db, db:
        if org:
            db.execute("INSERT OR IGNORE INTO bindings VALUES (?,?,?,?)", (owner,op,key,org))
        row = db.execute("SELECT org FROM bindings WHERE owner=? AND op=? AND key=?", (owner,op,key)).fetchone()
        if row and org and row[0] != org:
            raise DocumentError("Поручение уже закреплено за другим поставщиком.")
        return row[0] if row else None


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def unpack(row, digest):
    saved, result = row
    if saved != digest:
        raise DocumentError("UUID уже относится к другому содержимому поручения.")
    if result is None:
        raise DocumentError("Результат записи пока неизвестен. Проверьте реестр Экстерна перед повтором.")
    return json.loads(result)


def recall(owner, op, key, data):
    with closing(connect()) as db:
        row = db.execute("SELECT hash,result FROM receipts WHERE owner=? AND op=? AND key=?",(owner,op,key)).fetchone()
        return unpack(row,fingerprint(data)) if row else None


def once(owner, op, key, data, action):
    digest = fingerprint(data)
    args = (owner, op, key)
    with closing(connect()) as db:
        with db:
            fresh = db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,NULL)", (*args,digest)).rowcount
            if not fresh:
                row = db.execute("SELECT hash,result FROM receipts WHERE owner=? AND op=? AND key=?", args).fetchone()
                return unpack(row,digest)
        try:
            result = action()
        except HttpError as exc:
            if exc.status in (400, 401, 402, 403, 404, 409, 422, 429):
                with db:
                    db.execute("DELETE FROM receipts WHERE owner=? AND op=? AND key=?", args)
            raise
        with db:
            db.execute("UPDATE receipts SET result=? WHERE owner=? AND op=? AND key=?", (json.dumps(result), *args))
        return result


def reserve_number(owner, org, year, key, seen):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT year,number FROM numbers WHERE owner=? AND org=? AND key=?", (owner,org,key)).fetchone()
        if row:
            if row[0] != year:
                raise DocumentError("Дата поручения изменилась.")
            return str(row[1])
        local = db.execute("SELECT MAX(number) FROM numbers WHERE owner=? AND org=? AND year=?", (owner,org,year)).fetchone()[0] or 0
        number = max(local, seen) + 1
        db.execute("INSERT INTO numbers VALUES (?,?,?,?,?)", (owner,org,year,number,key))
        return str(number)


def remember(owner, org, bill, seller, buyer, project=None, note=None):
    store("""INSERT INTO bills VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(owner,org,id) DO UPDATE SET
          number=excluded.number,seller=excluded.seller,buyer=excluded.buyer,day=excluded.day,
          project=COALESCE(excluded.project,bills.project),note=COALESCE(excluded.note,bills.note)""",
          (owner,org,bill["id"],bill["number"],seller,buyer,bill["dateTime"][:10],project,note))


def find(owner, number=None, project=None):
    with closing(connect()) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT org,id,number,seller,buyer,day,project,note FROM bills
            WHERE owner=? AND (? IS NULL OR number=?) AND (? IS NULL OR project=?) ORDER BY day DESC,org,id""",
            (owner,number,number,project,project))
        return [dict(r) for r in rows]
