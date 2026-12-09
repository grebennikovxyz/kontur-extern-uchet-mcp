"""Single-use browser pairing for the local Evrika installation."""
import base64
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager

from cryptography.exceptions import InvalidTag
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from api import Client, DocumentError
from ledger import state_dir
from vault import protect, unprotect

FORM = "https://connect.plugins.grebennikov.xyz/kontur-extern-uchet-mcp/"
TTL = 600
CODE = r"EX1\.([0-9a-f]{32})\.([A-Za-z0-9_-]{512})\.([A-Za-z0-9_-]{39,5500})"


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@contextmanager
def database():
    root = state_dir()
    if os.name == "posix":
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise DocumentError("Для подключения нужен личный каталог ExternDocuments с правами 0700.")
    db = sqlite3.connect(root / "connection.sqlite3", timeout=15)
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY, expires INTEGER, private BLOB)")
        db.execute("CREATE TABLE IF NOT EXISTS credential(id INTEGER PRIMARY KEY CHECK(id=1), sealed BLOB, revision TEXT)")
        with db:
            yield db
    finally:
        db.close()


def stored_token():
    if not (state_dir() / "connection.sqlite3").exists():
        return None
    with database() as db:
        row = db.execute("SELECT sealed FROM credential WHERE id=1").fetchone()
    if not row:
        return None
    try:
        return unprotect(row[0]).decode("ascii")
    except (InvalidToken, ValueError, OSError):
        raise DocumentError("Не удалось открыть сохранённый ключ. Запросите повторное подключение.") from None


def begin():
    ticket = secrets.token_hex(16)
    now = int(time.time())
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM tickets WHERE expires<=?", (now,))
        if db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] >= 16:
            raise DocumentError("Открыто 16 форм. Используйте действующую ссылку или повторите через 10 минут.")
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        private = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        db.execute("INSERT INTO tickets VALUES (?,?,?)", (ticket, now + TTL, protect(private)))
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    fragment = encode(json.dumps({"id": ticket, "key": encode(public), "localStore": os.name == "posix"}).encode())
    return {"status": "key_required", "url": FORM + "#" + fragment, "expires_in_seconds": TTL,
            "next_tool": "finish_extern_connection",
            "next": "Откройте персональную ссылку из своего личного чата, введите ключ в форму и верните в этот чат только код EX1."}


def finish(code):
    match = re.fullmatch(CODE, code)
    if not match:
        raise DocumentError("Нужен полный одноразовый код EX1 из формы.")
    ticket, wrapped, body = match.groups()
    label = ("Extern/1:" + ticket).encode("ascii")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT private FROM tickets WHERE id=? AND expires>?", (ticket, int(time.time()))).fetchone()
        if not row:
            raise DocumentError("Ссылка истекла или код уже использован. Запросите новую ссылку.")
        try:
            private = serialization.load_der_private_key(unprotect(row[0]), password=None)
            key = private.decrypt(decode(wrapped), padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), label))
            data = decode(body)
            clear = AESGCM(key).decrypt(data[:12], data[12:], label)
            method = {b"S": "system", b"L": "local"}.get(clear[:1])
            token = clear[1:].decode("ascii")
            if method != ("local" if os.name == "posix" else "system") or not re.fullmatch(r"[!-~]{1,4000}", token):
                raise ValueError()
        except (InvalidTag, ValueError, TypeError):
            raise DocumentError("Код не соответствует ссылке. Откройте исходную форму.") from None
        previous = db.execute("SELECT revision FROM credential WHERE id=1").fetchone()
    # Test only a read. A rejected credential must never replace a working one.
    Client(token).call("organizations")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        active = db.execute("SELECT 1 FROM tickets WHERE id=? AND expires>?", (ticket, int(time.time()))).fetchone()
        if not active or previous != db.execute("SELECT revision FROM credential WHERE id=1").fetchone():
            raise DocumentError("Подключение уже обновилось. Проверьте его через setup_extern.")
        sealed = protect(token.encode("ascii"))
        db.execute("INSERT OR REPLACE INTO credential VALUES (1,?,?)", (sealed, ticket))
        db.execute("DELETE FROM tickets")
    return {"status": "connected", "next_tool": "setup_extern"}
