import re
import sys
import unittest
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"extern"))
from upd import LEFT, PAGE, paginate, render_upd


def example(count):
    lines = []
    for i in range(count):
        product,qty,price,vat = (("Буклет А4, два сгиба",25,"100.00","22") if i%2==0 else
                                 ("Комплект цветопроб",1,"270.00","0"))
        base = Decimal(price)*qty
        tax = base*Decimal(vat)/100
        lines.append({"productName":f"{product} · Тираж-{i+1:03}","article":f"П-{i+1:04}",
                      "quantity":qty,"price":price,"unitName":"шт.","tax_label":"22%" if vat=="22" else "без НДС",
                      "sum":str(base+tax),"vatSum":str(tax)})
    return {"kind":"upd","requested_number":"У/001","shipment_date":"2026-12-03","bill_number":"А/007",
            "bill_date":"2026-12-02","seller":"ООО «Б2-принт» (учебный пример)","seller_inn":"7700000000",
            "seller_kpp":"770001001","buyer":{"name":"ООО «Учебный покупатель»","address":"г. Владивосток, Учебная ул., д. 2",
            "inn":"2500000000","kpp":"250001001"},"lines":lines,"total":str(sum(Decimal(r["sum"]) for r in lines)),
            "upd_fields":{"status":1,"seller_address":"г. Владивосток, Учебная ул., д. 1",
            "shipper":"ООО «Б2-принт» (учебный пример), г. Владивосток, Учебная ул., д. 1",
            "consignee":"ООО «Учебный покупатель», г. Владивосток, Учебная ул., д. 2","director":"И. И. Примеров",
            "seller_role":"Директор","seller_representative":"И. И. Примеров","seller_responsible_role":"Директор",
            "seller_responsible":"И. И. Примеров","seller_bank":"Р/с 40702810000000000042, Учебный банк, БИК 044525225",
            "basis":"Договор поставки № У-12 от 01.12.2026, счёт на оплату № А/007 от 02.12.2026"}}


class PrintedUPD(unittest.TestCase):
    def test_contract_field_and_quantity_heading(self):
        label = "Идентификатор государственного контракта, договора (соглашения) (при наличии)"
        for identifier in ("", "2612345678901234567890123", "8"*300):
            with self.subTest(length=len(identifier)):
                data = example(2)
                data["upd_fields"]["contract_id"] = identifier
                page = PdfReader(BytesIO(render_upd(data))).pages[0]
                fragments = {}
                def positions(text,cm,tm,font,size):
                    if text.strip():
                        fragments[text.strip()] = (cm[:4],tm[5]*cm[3]+tm[4]*cm[1]+cm[5])
                page.extract_text(visitor_text=positions)
                label_y = fragments[label][1]
                self.assertAlmostEqual(label_y,fragments["(8)"][1],places=2)
                if identifier:
                    self.assertLess(abs(label_y-fragments[identifier][1]),3)
                self.assertEqual(fragments["Количество"][0],[0,1,-1,0])
                self.assertEqual(fragments["(объем)"][0],[0,1,-1,0])
                self.assertEqual(fragments["3"][0],[1,0,0,1])

    def test_boundary(self):
        self.assertEqual(paginate([10,10,10],55,75,25),[(0,3)])
        self.assertEqual(paginate([10,10,10],54.9,75,25),[(0,2),(2,3)])
        self.assertEqual(paginate([10]*8,30,40,30),[(0,3),(3,7),(7,8)])

    def test_multipage_pdf(self):
        count=120
        pages=PdfReader(BytesIO(render_upd(example(count)))).pages
        self.assertGreaterEqual(len(pages),3)
        all_lines=[]
        for n,page in enumerate(pages,1):
            positioned=[]
            def inspect(text,cm,tm,font,size):
                if text.strip():
                    # The page number is emitted directly on the canvas.
                    positioned.append((text.strip(),tm[4]+cm[4],tm[5]+cm[5]))
            text=page.extract_text(visitor_text=inspect)
            rows=re.findall(r"Тираж-(\d{3})",text)
            self.assertTrue(rows)
            all_lines.extend(map(int,rows))
            self.assertIn("Наименование товара",text)
            self.assertIn("11",text)
            label=f"Страница {n} из {len(pages)}"
            matches=[(x,y) for s,x,y in positioned if s==label]
            self.assertEqual(len(matches),1)
            x,y=matches[0]
            self.assertGreater(x,PAGE[0]*.85)
            self.assertLess(y,20)
            for field in ("Всего к оплате","Главный бухгалтер","Данные о транспортировке","М.П."):
                self.assertEqual(field in text,n==len(pages))
            self.assertEqual(text.count("М.П."),2 if n==len(pages) else 0)
        self.assertEqual(all_lines,list(range(1,count+1)))

    def test_one_page(self):
        data=example(2)
        data["upd_fields"]["status"]=2
        pdf=PdfReader(BytesIO(render_upd(data)))
        self.assertEqual(len(pdf.pages),1)
        text=pdf.pages[0].extract_text()
        self.assertNotIn("Страница 1 из",text)
        for v in ("Счет-фактура № У/001", "Универсальный","передаточный", "Статус:", "7700000000/770001001",
                  "2500000000/250001001","П-0001","2 770,00","550,00","3 320,00","М.П."):
            self.assertIn(v,text)
        self.assertNotIn("Иванов Иван Иванович",text)
        self.assertNotIn("10062",text)

    def test_long_rows(self):
        data=example(45)
        for i,line in enumerate(data["lines"]):
            if i%3==0:
                line["productName"] += " · "+("Описание печатной работы " * 16)
        pages=PdfReader(BytesIO(render_upd(data))).pages
        self.assertGreater(len(pages),2)
        texts=[p.extract_text() for p in pages]
        self.assertEqual(sum(t.count("Тираж-") for t in texts),45)
        self.assertIn("Тираж-045",texts[-1])
        self.assertIn("Всего к оплате",texts[-1])
        self.assertTrue(all("Наименование товара" in t for t in texts))
