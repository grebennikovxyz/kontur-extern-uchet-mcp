"""Protect only this installation's data, under the local service account."""
import os
import stat
from tempfile import NamedTemporaryFile
from pathlib import Path

from cryptography.fernet import Fernet
from api import DocumentError
from ledger import state_dir


def local_cipher(create):
    root = state_dir()
    path = root / "connection.key"
    # Credential database writers serialize creation. Install only complete keys.
    if create and not path.exists():
        with NamedTemporaryFile(dir=root, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(Fernet.generate_key())
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise DocumentError("Проверьте владельца ключа хранилища и права 0600.")
        return Fernet(stream.read(64))


def protect(data):
    if os.name == "nt":
        import win32crypt
        return win32crypt.CryptProtectData(data, "ExternDocuments", None, None, None, 1)
    return local_cipher(create=True).encrypt(data)


def unprotect(record):
    if os.name == "nt":
        import win32crypt
        return win32crypt.CryptUnprotectData(record, None, None, None, 1)[1]
    return local_cipher(create=False).decrypt(record)
