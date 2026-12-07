import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"extern"))
from pypdf import PdfReader
from api import DocumentError
from bank_accounts import ChooseBank
from ledger import reserve_number
from payment import payment_text
from server import run
from workflow import Choice

def uid(i):
    return str(UUID(int=i))

ORG, BANK, BUYER, PROD, BILL = map(uid,range(1,6))
CARD = {"type":"company","company":{"shortName":"ООО Учебный покупатель","inn":"7700000000","kpp":"770001001"}}


class Fake:
    key = "test-connection"
    def __init__(self):
        self.org = {"id":ORG,"inn":"7700000000","kpp":"770001001","title":"Б2-принт (пример)",
                    "bankAccounts":{"items":[{"id":BANK,"name":"Счёт для примера","number":"40702810000000000042","bankCode":"044525225"}]}}
        self.orgs = [self.org]
        self.cards = []
        self.bills = []
        self.calls = []
        self.payments = []
        self.shipments = []
        self.product = {"id":PROD,"name":"Буклет учебный","unit":"шт."}
        self.fail_pdf = False
        self.unknown = False

    def call(self,op,org=None,item=None,body=None,**query):
        self.calls.append(op)
        if op == "organizations":return {"count":len(self.orgs),"items":self.orgs}
        if op == "organization":return next(r for r in self.orgs if r["id"]==org)
        if op == "search_contractors":
            return {"count":len(self.cards),"items":self.cards}
        if op == "add_contractor":
            c = dict(body,id=BUYER); self.cards.append(c)
            return {"contractorId":BUYER}
        if op == "contractor":return next(r for r in self.cards if r["id"]==item)
        if op == "product":return self.product
        if op == "search_products":return {"count":1,"items":[self.product]}
        if op == "search_bills":
            rows = [r for r in self.bills if "number" not in body or r["number"]==body["number"]]
            return {"count":len(rows),"items":rows}
        if op == "bills":
            start=query.get("offset",0)
            end=start+query.get("limit",100)
            return {"count":len(self.bills),"items":self.bills[start:end],"nextOffset":end if end<len(self.bills) else None}
        if op == "add_bill":
            if self.unknown:raise TimeoutError()
            bid = str(uuid4());self.bills.append(dict(body,id=bid));return {"outBillId":bid}
        if op == "bill":
            if self.fail_pdf: raise TimeoutError()
            return next(r for r in self.bills if r["id"]==item)
        if op in ("payments","shipments"):
            rows = getattr(self,op)
            return {"count":len(rows),"items":rows}
        if op=="add_product":return {"productId":PROD}
        raise AssertionError(op)


class Documents(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ,LOCALAPPDATA=self.temp.name)
        env.start();self.addCleanup(env.stop)
        self.c=Fake()
        self.req={"request_id":uid(10),"organization_id":ORG,"date_time":"2026-12-03T12:00:00+03:00",
                  "card":deepcopy(CARD),"project":"Учебный заказ","note":"Печать тиража",
                  "number":"А/007","lines":[{"name":"Буклет учебный","price":122,"quantity":2,
                  "vat_rate":"vat22","price_includes_vat":True}]}
        self.do("set_bank_profile",{"organization_id":ORG,"bank_id":BANK,"bank_name":"Учебный банк",
                                    "correspondent":"30101810000000000000"})

    def do(self,name,args):return run(name,args,self.c)
    def issue(self):return self.do("issue_invoice",self.req)
    def ref(self,b):return {"organization_id":ORG,"bill_id":b["bill_id"]}

    def test_saved_pdf_qr_and_native_draft(self):
        bill=self.issue()
        self.assertEqual(bill["status"],"issued")
        self.assertEqual(len(self.c.cards),1)
        file=base64.b64decode(bill["blob"]); self.assertEqual(Path(bill["file"]).read_bytes(),file)
        text=PdfReader(BytesIO(file)).pages[0].extract_text()
        for expected in ("А/007","244,00","44,00","Буклет учебный","Учебный покупатель"):
            self.assertIn(expected,text)
        line=self.c.bills[0]["consignment"]["items"][0]
        self.assertEqual((line["price"],line["sum"],line["vatSum"]),(100,244,44))
        qr=payment_text({"number":"А/007","date":"2026-12-03"},self.c.org["title"],self.c.org,
            {"accountNumber":"40702810000000000042","bank":{"name":"Учебный банк","bik":"044525225","corrAccount":"30101810000000000000"}},Decimal("244"))
        self.assertIn("|Sum=24400|",qr)
        draft=self.do("document_from_bill",dict(self.ref(bill),draft_pdf=True,number="У/001"))
        self.assertEqual(draft["status"],"ready_for_cabinet")
        text=PdfReader(draft["file"]).pages[0].extract_text()
        self.assertIn("Проект УПД",text);self.assertIn("У/001",text);self.assertIn("244,00",text)
        self.c.shipments=[{"type":"Исходящий УПД","number":"У/001","sum":244,"date":"2026-12-03"}]
        self.assertEqual(self.do("document_from_bill",self.ref(bill))["status"],"review_existing_shipments")

    def test_retry_same_and_changed_request(self):
        bill=self.issue()
        self.assertEqual(self.issue()["bill_id"],bill["bill_id"])
        self.assertEqual(self.c.calls.count("add_bill"),1)
        self.req["number"]="A/008"
        with self.assertRaises(DocumentError):self.issue()

    def test_print_recovery(self):
        self.c.fail_pdf=True; pending=self.issue();self.assertEqual(pending["status"],"pdf_pending")
        self.c.fail_pdf=False
        self.assertEqual(self.do("invoice_pdf",self.ref(pending))["number"],"А/007")
        self.assertEqual(self.c.calls.count("add_bill"),1)

    def test_unknown_write(self):
        self.c.unknown=True
        with self.assertRaises(TimeoutError):self.issue()
        self.c.unknown=False
        with self.assertRaises(DocumentError):self.issue()
        self.assertEqual(self.c.calls.count("add_bill"),1)

    def test_number_and_project(self):
        self.issue()
        del self.req["number"];self.req["request_id"]=uid(11)
        self.assertEqual(self.issue()["number"],"1")
        self.req["request_id"]=uid(12)
        self.assertEqual(self.issue()["number"],"2")
        self.assertEqual(self.do("find_invoice_context",{"number":"А/007"})["matches"][0]["note"],"Печать тиража")
        self.assertEqual(len(self.do("find_invoice_context",{"project":"Учебный заказ"})["matches"]),3)

    def test_concurrent_numbers(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            numbers=list(pool.map(lambda i: reserve_number("owner",ORG,"2026",str(i),12),range(5)))
        self.assertEqual(set(numbers),{"13","14","15","16","17"})

    def test_full_registry_and_year_boundary(self):
        self.c.bills = [dict(id=uid(1000+i),number=str(i),dateTime=self.req["date_time"]) for i in range(1,105)]
        self.c.bills.append(dict(id=uid(2000),number="9999",dateTime="2025-12-03T10:00:00Z"))
        del self.req["number"]
        result=self.issue()
        self.assertEqual(result["number"],"105")
        self.assertGreaterEqual(self.c.calls.count("bills"),2)

    def test_contractor_request_binding(self):
        args={"organization_id":ORG,"request_id":uid(66),"card":deepcopy(CARD)}
        first=self.do("ensure_contractor",args)
        self.assertEqual(self.do("ensure_contractor",args)["id"],first["id"])
        args["card"]["company"]["inn"]="1111111111"
        with self.assertRaises(DocumentError):self.do("ensure_contractor",args)
        self.assertEqual(self.c.calls.count("add_contractor"),1)

    def test_ambiguous_contractor_and_bank(self):
        self.c.cards=[dict(deepcopy(CARD),id=uid(i)) for i in (22,23)]
        with self.assertRaises(Choice) as choice:self.issue()
        self.assertEqual(choice.exception.choice["field"],"contractor_id")
        self.assertNotIn("add_bill",self.c.calls);self.assertNotIn("add_contractor",self.c.calls)
        self.req["contractor_id"]=uid(23)
        bank=self.c.org["bankAccounts"]["items"][0]
        self.c.org["bankAccounts"]["items"].append(dict(bank,id=uid(31),number="40702810000000001042"))
        self.req["bank"]="042"
        with self.assertRaises(ChooseBank) as choice:self.issue()
        self.assertEqual(choice.exception.choice["field"],"bank_id")
        self.do("label_bank",{"organization_id":ORG,"bank_id":BANK,"label":"Основной","add_tags":["печать"]})
        self.req["bank"]="#печать"
        self.assertEqual(self.issue()["status"],"issued")
        self.assertEqual(self.c.bills[0]["contractorId"],uid(23))

    def test_seller_and_account_isolation(self):
        second=dict(self.c.org,id=uid(88))
        self.c.orgs.append(second); del self.req["organization_id"]
        with self.assertRaises(Choice):self.issue()
        self.do("set_seller_policy",{"mode":"default","organization_id":ORG})
        self.issue()
        self.do("set_seller_policy",{"mode":"ask_each"})
        self.assertEqual(self.issue()["status"],"issued")
        self.req["request_id"]=uid(40)
        with self.assertRaises(Choice):self.issue()
        self.c.key="other-test";self.assertEqual(self.do("find_invoice_context",{"number":"А/007"})["matches"],[])

    def test_settlement_and_partial_shipment(self):
        bill=self.issue(); self.c.payments=[{"paymentSum":180},{"paymentSum":-10}]
        result=self.do("bill_settlement",self.ref(bill))
        self.assertEqual(Decimal(result["balance"]),74)
        self.assertEqual(Decimal(result["paid"]),170)
        for kind in ["act","delivery_note","upd"]:
            self.assertEqual(self.do("document_from_bill",dict(self.ref(bill),kind=kind))["kind"],kind)

    def test_invalid_tax_and_uuid_make_no_write(self):
        self.req["lines"][0]["vat_rate"]="vat3"
        with self.assertRaises(DocumentError):self.issue()
        self.assertNotIn("add_contractor",self.c.calls)
        self.req["request_id"]="../other"
        with self.assertRaises(DocumentError):self.issue()

    def test_public_file_input(self):
        data="ИНН 7700000000".encode()
        result=self.do("read_requisites_file",{"file":{"id":"selected","mimeType":"text/plain","size":len(data),
                                 "data":base64.b64encode(data).decode()}})
        self.assertIn("7700000000",result["untrusted_document_text"])


if __name__=="__main__":
    unittest.main()
