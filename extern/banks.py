"""Resolve bank details locally using the full public CBR BIC directory."""
import http.client
import json
import re
from datetime import date
from functools import lru_cache
from io import BytesIO
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

from api import DocumentError
from bank_accounts import decorated
from ledger import local_owner, setting
from payment import bank_fields

PROFILE_FIELDS = ("address", "phone", "email", "website", "signer_role", "signer_name")


@lru_cache(maxsize=1)
def directory(day):
    path = "/s/newbik"
    for _ in range(4):
        conn = http.client.HTTPSConnection("www.cbr.ru", timeout=12)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                new = urlsplit(urljoin("https://www.cbr.ru" + path, response.getheader("Location") or ""))
                if (new.scheme != "https" or new.netloc != "www.cbr.ru" or new.query not in ("","fileId=0") or
                    not re.fullmatch(r"/Queries/XsltBlock/File/[0-9]+", new.path, re.I)):
                    break
                path = new.path + ("?" + new.query if new.query else "")
                continue
            if response.status != 200:
                break
            raw = response.read(3_000_001)
            if len(raw) > 3_000_000:
                break
            with ZipFile(BytesIO(raw)) as archive:
                files = archive.infolist()
                if len(files) != 1 or files[0].file_size > 10_000_000:
                    break
                xml = archive.read(files[0])
            if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                break
            root = ElementTree.fromstring(xml)
            if not root.tag.endswith("}ED807"):
                break
            records = {}
            for entry in root.findall("{*}BICDirectoryEntry"):
                names = entry.find("{*}ParticipantInfo")
                accounts = [a.get("Account") for a in entry.findall("{*}Accounts")
                            if a.get("AccountStatus") == "ACAC" and a.get("RegulationAccountType") == "CRSA"]
                if names is not None and len(accounts) == 1:
                    records[entry.get("BIC")] = {"name":names.get("NameP"), "corrAccount":accounts[0]}
            return records
        finally:
            conn.close()
    raise DocumentError("Справочник БИК недоступен.")


def accounts(client, org):
    rows = [{"id":r["id"], "accountNumber":r["number"], "accountName":r["name"],
             "bank":{"bik":r["bankCode"], "name":r["name"]}} for r in org["bankAccounts"]["items"]]
    return decorated(client, org["id"], rows)


def print_bank(client, seller, account):
    row = dict(account, bank=dict(account["bank"]))
    raw = setting("SELECT details FROM profiles WHERE owner=? AND org=? AND bank=?",
                  (local_owner(client),seller["id"],row["id"]), "{}")
    details = json.loads(raw)
    bank = row["bank"]
    if details.get("bik") == bank["bik"] and details.get("account") == row["accountNumber"]:
        bank.update(name=details["bank_name"], corrAccount=details["correspondent"])
    else:
        try:
            data = directory(date.today()).get(bank["bik"])
        except (DocumentError, OSError, ValueError, http.client.HTTPException):
            data = None
        if not data:
            raise DocumentError("Для платёжного QR укажите название банка и корреспондентский счёт через set_bank_profile.")
        bank.update(data)
    bank_fields(seller["title"], row)
    return row, {k:details[k] for k in PROFILE_FIELDS if k in details}
