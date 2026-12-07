"""Unposted reconciliation copy of an outgoing shipment on an existing bill."""
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from invoice import font, money
from upd import render_upd


def draft_pdf(data):
    if data["kind"] == "upd":
        return render_upd(data)
    kind = {"upd":"УПД","act":"акта","delivery_note":"накладной"}[data["kind"]]
    heading = "Проект " + kind + " по счёту № " + data["bill_number"]
    out = BytesIO()
    face = font()
    doc = SimpleDocTemplate(out,pagesize=landscape(A4),leftMargin=32,rightMargin=32,
                            topMargin=28,bottomMargin=28,title=heading)
    def p(value, size=10, bold=False):
        return Paragraph(escape(str(value)),ParagraphStyle("p",fontName="ExternBold" if bold else face,
                         fontSize=size,leading=size*1.3,splitLongWords=True))
    buyer = data["buyer"]
    body = [p(heading,17,True),Spacer(1,7),p("Рабочий проект для сверки. Документ ожидает оформления в Экстерне."),
            Spacer(1,12),p("Поставщик — "+data["seller"]+" · ИНН "+data["seller_inn"]),
            p("Покупатель — "+buyer["name"]+" · ИНН "+str(buyer.get("inn") or "—")),
            p("Счёт-основание — № "+data["bill_number"]+" от "+data["bill_date"]),
            p("Номер отгрузки — "+str(data["requested_number"] or "присваивается при оформлении")+
              " · Дата отгрузки — "+str(data["shipment_date"] or "уточнить при оформлении")),Spacer(1,12)]
    rows = [[p(label,9,True) for label in ("№","Наименование","Ед.","Кол-во","Цена без НДС","Сумма без НДС","Ставка","НДС","Всего")]]
    taxes = Decimal(0)
    for index,line in enumerate(data["lines"],1):
        gross, tax = Decimal(str(line["sum"])), Decimal(str(line["vatSum"]))
        taxes += tax
        row = (index,line["productName"],line["unitName"],line["quantity"],str(line["price"]).replace(".",","),
               money(gross-tax),line["tax_label"],money(tax),money(gross))
        rows.append([p(v,9) for v in row])
    table = LongTable(rows,colWidths=[26,193,36,59,80,98,65,87,94],repeatRows=1,splitInRow=1)
    table.setStyle(TableStyle([("GRID",(0,0),(-1,-1),.4,colors.grey),("VALIGN",(0,0),(-1,-1),"TOP"),
                               ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#EDF1F5"))]))
    body.extend([table,Spacer(1,10),p("Итого с НДС — "+money(Decimal(data["total"]))+" руб.    НДС — "+money(taxes)+" руб.",11,True)])
    doc.build(body)
    return out.getvalue()
