import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extern"))
import pairing
from api import Client, DocumentError, HttpError
from server import run


def encrypt(url, token):
    info = json.loads(pairing.decode(url.split("#")[1]))
    label = ("Extern/1:" + info["id"]).encode()
    public = serialization.load_der_public_key(pairing.decode(info["key"]))
    key = AESGCM.generate_key(bit_length=256)
    iv = os.urandom(12)
    data = iv + AESGCM(key).encrypt(iv, (b"L" if os.name == "posix" else b"S") + token.encode(), label)
    wrapped = public.encrypt(key, padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), label))
    return ".".join(("EX1", info["id"], pairing.encode(wrapped), pairing.encode(data)))


class BrowserConnection(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": tmp, "EVRIKA_API_TOKEN": ""}))

    def test_round_trip_restart_and_replay(self):
        for token in ("test-only!", '"' * 4000):
            link = run("setup_extern", {"reconnect": True})
            self.assertTrue(link["url"].startswith(pairing.FORM + "#"))
            code = encrypt(link["url"], token)
            with patch.object(Client, "call", autospec=True, return_value={"items": [], "count": 0}) as read:
                reply = run("finish_extern_connection", {"code": code})
                self.assertEqual(read.call_args.args[1:], ("organizations",))
                self.assertEqual(reply, {"status": "connected", "next_tool": "setup_extern"})
            self.assertEqual(Client().key, token)
            with self.assertRaises(DocumentError):
                pairing.finish(code)
            dbfile = pairing.state_dir() / "connection.sqlite3"
            self.assertNotIn(token.encode(), dbfile.read_bytes())

    def test_tamper_expiry_and_rejected_replacement(self):
        first = encrypt(pairing.begin()["url"], "old-fixture")
        with patch.object(Client, "call", return_value={}):
            pairing.finish(first)
        code = encrypt(pairing.begin()["url"], "rejected-fixture")
        parts = code.split(".")
        body = bytearray(pairing.decode(parts[3]))
        body[-1] ^= 1
        with self.assertRaises(DocumentError):
            pairing.finish(".".join(parts[:3] + [pairing.encode(body)]))
        with patch.object(Client, "call", side_effect=HttpError(401)), self.assertRaises(HttpError):
            pairing.finish(code)
        self.assertEqual(Client().key, "old-fixture")
        code = encrypt(pairing.begin()["url"], "expired-fixture")
        with patch.object(pairing.time, "time", return_value=10**12), self.assertRaises(DocumentError):
            pairing.finish(code)

    def test_legacy_and_revoked_key_setup(self):
        with patch.dict(os.environ, {"EVRIKA_API_TOKEN": "legacy-fixture"}):
            self.assertEqual(Client().key, "legacy-fixture")
            with patch.object(Client, "call", side_effect=HttpError(403)):
                self.assertTrue(run("setup_extern", {})["url"].startswith(pairing.FORM))

    def test_retry_after_network_failure(self):
        code = encrypt(pairing.begin()["url"], "temporary-network-fixture")
        with patch.object(Client, "call", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            pairing.finish(code)
        with patch.object(Client, "call", return_value={}):
            self.assertEqual(pairing.finish(code)["status"], "connected")
        with self.assertRaises(DocumentError):
            pairing.finish(code)
