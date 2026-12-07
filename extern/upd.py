"""Printable transfer document. Measure complete rows and the signature block before pagination."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from unicodedata import normalize
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Group, String
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import getAscentDescent, stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from api import DocumentError
from invoice import font, money
from payment import NUMBER_SIGN

PAGE = landscape(A4)
LEFT, TOP, BOTTOM = 14, 16, 23
WIDTH = PAGE[0] - 2 * LEFT
# А, 1, 1а, 1б, 2, 2а, 3, 4, 5, 6, 7, 8, 9, 10, 10а. The remaining width belongs to 11.
COLUMNS = (56, 16, 134, 31, 18, 44, 43, 40, 57, 31, 32, 55, 57, 35, 52)
WIDTHS = (*COLUMNS, WIDTH - sum(COLUMNS))
GRID_FONT_SIZE = 6.5
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
OKEI = {"шт":"796", "кг":"166", "г":"163", "т":"168", "м":"006", "м2":"055",
        "м3":"113", "л":"112", "компл":"839", "упак":"778", "ч":"356"}
def lines(*labels):
    return "\n".join(labels)


# Sizes are in PDF points. All text is wrapped inside the measured cell.
def cell(value="", size=7.15, align=TA_LEFT, bold=False):
    style = ParagraphStyle("upd",fontName="ExternBold" if bold else "ExternSans",fontSize=size,
                           leading=size*1.17,alignment=align,splitLongWords=True)
    return Paragraph(escape(str(value if value is not None else "")).replace("\n","<br/>"),style)


def table(rows, widths, commands=(), *, xpad=1.5, ypad=.65, heights=None, valign="MIDDLE"):
    t = Table(rows,colWidths=widths,rowHeights=heights,hAlign="LEFT")
    t.setStyle(TableStyle([
        ("VALIGN",(0,0),(-1,-1),valign),("LEFTPADDING",(0,0),(-1,-1),xpad),
        ("RIGHTPADDING",(0,0),(-1,-1),xpad),("TOPPADDING",(0,0),(-1,-1),ypad),
        ("BOTTOMPADDING",(0,0),(-1,-1),ypad),*commands]))
    return t


def russian_date(day):
    if not day:
        return "__________"
    d = date.fromisoformat(day)
    return f"{d.day:02d} {MONTHS[d.month-1]} {d.year} г."


def tax_id(inn, kpp):
    return "/".join(filter(None,(inn,kpp)))


def main_header(data, fields):
    left = WIDTHS[0]
    right = WIDTH - left - 4
    status = table([[cell("Статус:"),cell(fields.get("status",""),7.8,TA_CENTER)]],[29,21],
                   [("BOX",(1,0),(1,0),1,"black")],ypad=.8)
    legend = table([[cell(lines("Универсальный","передаточный","документ"))],[status],
                    [cell(lines("1 – счет-фактура и передаточный документ (акт)","2 – передаточный документ (акт)"))]],
                   [left-3],ypad=2.7,xpad=0)
    title = f"Счет-фактура {NUMBER_SIGN} " + (data["requested_number"] or "______") + " от " + russian_date(data["shipment_date"])
    legal = (f"Приложение {NUMBER_SIGN} 1 к постановлению Правительства Российской Федерации от 26.12.2011 {NUMBER_SIGN} 1137\n"
             f"(в ред. постановления Правительства РФ от 23.01.2026 {NUMBER_SIGN} 26)")
    top = table([[cell(title,9.4,bold=True),cell(legal,6.75,TA_RIGHT)]], [right*.55,right*.45],xpad=0,ypad=0,valign="TOP")
    correction = cell(f"Исправление {NUMBER_SIGN} " + fields.get("correction","--- от ---"))
    buyer = data["buyer"]
    day = date.fromisoformat(data["shipment_date"]).strftime("%d.%m.%Y") if data["shipment_date"] else ""
    self_ref = f"Передаточный документ, {NUMBER_SIGN} {data['requested_number']} от {day}" if day and data["requested_number"] else ""
    records = [
        ("Продавец",data["seller"],"(2)"),("Адрес",fields.get("seller_address"),"(2а)"),
        ("ИНН/КПП продавца",tax_id(data["seller_inn"],data.get("seller_kpp")),"(2б)"),
        ("Грузоотправитель и его адрес:",fields.get("shipper"),"(3)"),
        ("Грузополучатель и его адрес:",fields.get("consignee"),"(4)"),
        ("К платежно-расчетному документу",fields.get("payment_document"),"(5)"),
        ("Документ об отгрузке:",fields.get("shipment_document",self_ref),"(5а)"),
        ("Покупатель",buyer["name"],"(6)"),("Адрес",buyer.get("address"),"(6а)"),
        ("ИНН/КПП покупателя",tax_id(buyer.get("inn"),buyer.get("kpp")),"(6б)"),
        ("Валюта: наименование, код","Российский рубль, код – 643","(7)")]
    rows = [[cell(label,bold=idx in (0,7)),cell(value,bold=idx in (0,7)),cell(num,align=TA_RIGHT)]
            for idx,(label,value,num) in enumerate(records)]
    under = [("LINEBELOW",(1,i),(2,i),.36,"black") for i in range(len(rows))]
    requisites = table(rows,[146,right-146-25,25],under,ypad=.6)
    label = "Идентификатор государственного контракта, договора (соглашения) (при наличии)"
    label_width = stringWidth(label,"ExternSans",7.15) + 4
    value_width = right - label_width - 25
    value = " ".join((fields.get("contract_id") or "").split())
    value_size = min(7.15,(value_width-4)/stringWidth(value,"ExternSans",1)) if value else 7.15
    contract = table([[cell(label),cell(value,value_size),cell("(8)",align=TA_RIGHT)]],[label_width,value_width,25],
                 [("LINEBELOW",(1,0),(2,0),.36,"black")])
    block = table([[top],[correction],[requisites],[contract]],[right],xpad=0,ypad=.65)
    return table([[legend,block]],[left,WIDTH-left],[("LINEAFTER",(0,0),(0,0),1.35,"black"),
                 ("LEFTPADDING",(1,0),(1,0),4),("BOTTOMPADDING",(1,0),(1,0),8)],
                 xpad=0,ypad=0,valign="TOP")


def quantity_heading(size):
    words = ("Количество","(объем)")
    box_height = max(stringWidth(word,"ExternSans",size) for word in words) + 1
    ascent, descent = getAscentDescent("ExternSans",size)
    leading = size*1.12
    box_width = ascent-descent+leading
    drawing = Drawing(box_width,box_height)
    group = Group()
    group.translate(ascent,box_height/2)
    group.rotate(90)
    for index,word in enumerate(words):
        group.add(String(0,-index*leading,word,fontName="ExternSans",fontSize=size,textAnchor="middle"))
    drawing.add(group)
    drawing.hAlign = "CENTER"
    return drawing


def grid_head():
    heads = ("Код товара/работ, услуг",lines(NUMBER_SIGN,"п/п"),"Наименование товара (описание выполненных работ, оказанных услуг), имущественного права",
             "Код вида товара","Единица измерения","","","Цена (тариф) за единицу измерения",
             "Стоимость товаров (работ, услуг), имущественных прав без налога – всего","В том числе сумма акциза",
             lines("Налого-","вая ставка"),"Сумма налога, предъявляемая покупателю",
             "Стоимость товаров (работ, услуг), имущественных прав с налогом – всего","Страна происхождения товара","",
             "Регистрационный номер декларации на товары или регистрационный номер партии товара, подлежащего прослеживаемости")
    sub = [""]*16
    sub[4:6] = ["код",lines("условное обозначе-","ние (нацио-","нальное)")]
    sub[13:15] = ["Цифровой код","Краткое наименование"]
    labels = ("А","1","1а","1б","2","2а","3","4","5","6","7","8","9","10","10а","11")
    merges = [("SPAN",(i,0),(i,1)) for i in range(16) if i not in (4,5,13,14)]
    merges.extend([("SPAN",(4,0),(5,0)),("SPAN",(13,0),(14,0))])
    rows = [[cell(v,GRID_FONT_SIZE,TA_CENTER) for v in row] for row in (heads,sub,labels)]
    rows[0][6] = quantity_heading(GRID_FONT_SIZE)
    return table(rows,WIDTHS,
                 [*merges,("GRID",(0,0),(-1,-1),.42,"black"),("LINEAFTER",(0,0),(0,-1),1.15,"black"),
                  ("VALIGN",(6,0),(6,1),"MIDDLE"),("ALIGN",(6,0),(6,1),"CENTER"),
                  ("LINEABOVE",(0,2),(-1,2),.8,"black")],ypad=.8,valign="TOP")


def quantity(value):
    s = format(Decimal(str(value)),"f")
    return (s.rstrip("0").rstrip(".") if "." in s else s).replace(".",",")


def item_row(index, item):
    tax = Decimal(str(item["vatSum"]))
    gross = Decimal(str(item["sum"]))
    no_vat = item["tax_label"]=="без НДС"
    unit = item["unitName"]
    price = Decimal(str(item["price"]))
    unit_key = normalize("NFKC",unit).lower().strip().rstrip(".")
    values = (item.get("article") or "—",index,item["productName"],"—",OKEI.get(unit_key,"—"),
              unit or "—",quantity(item["quantity"]),money(price) if price==price.quantize(Decimal(".01")) else quantity(price),
              money(gross-tax),"—",item["tax_label"],"без НДС" if no_vat else money(tax),money(gross),
              item.get("origin_code") or "—",item.get("origin_name") or "—",item.get("declaration") or "—")
    align = [TA_CENTER,TA_CENTER,TA_LEFT,TA_CENTER,TA_CENTER,TA_CENTER,TA_RIGHT,TA_RIGHT,TA_RIGHT,TA_CENTER,
             TA_CENTER,TA_RIGHT,TA_RIGHT,TA_CENTER,TA_CENTER,TA_CENTER]
    return table([[cell(v,7.05,a) for v,a in zip(values,align)]],WIDTHS,
                 [("GRID",(0,0),(-1,-1),.4,"black"),("LINEAFTER",(0,0),(0,0),1.15,"black")],ypad=.65)


def totals(data):
    gross = Decimal(data["total"])
    tax = sum(Decimal(str(r["vatSum"])) for r in data["lines"])
    tax_text = money(tax) if any(r["tax_label"]!="без НДС" for r in data["lines"]) else "без НДС"
    widths = [WIDTHS[0],sum(WIDTHS[1:8]),WIDTHS[8],sum(WIDTHS[9:11]),WIDTHS[11],WIDTHS[12]]
    values = [cell(),cell("Всего к оплате",8,bold=True),cell(money(gross-tax),align=TA_RIGHT),
              cell("Х",align=TA_CENTER),cell(tax_text,align=TA_RIGHT),cell(money(gross),align=TA_RIGHT)]
    return table([values],widths,[("GRID",(0,0),(-1,-1),.45,"black"),("LINEAFTER",(0,0),(0,0),1.15,"black")])


def signature(width, role="", name=""):
    widths = [width*.40,width*.05,width*.20,width*.05,width*.30]
    captions = ("(должность)","","(подпись)","","(ф.и.о.)")
    return table([[cell(v or "\u00a0",7,TA_CENTER) for v in (role,"","","",name)],[cell(v,5.8,TA_CENTER) for v in captions]],widths,
                 [("LINEBELOW",(i,0),(i,0),.45,"black") for i in (0,2,4)],ypad=.9)


def officer(label, width, name=""):
    row = table([[cell(label),cell(),"",cell(name,align=TA_CENTER)],
                 [cell(),cell("(подпись)",5.8,TA_CENTER),"",cell("(ф.и.о.)",5.8,TA_CENTER)]],
                [width*.42,width*.21,width*.06,width*.31],[("LINEBELOW",(1,0),(1,0),.42,"black"),
                 ("LINEBELOW",(3,0),(3,0),.42,"black"),
                 ("VALIGN",(0,0),(0,0),"TOP")],ypad=.9)
    return row


def form_line(label, value, caption, width, label_width):
    cols = [label_width,width-label_width]
    return table([[cell(label,7),cell(value,7)],["",cell(caption,5.9,TA_CENTER)]],cols,
                 [("LINEBELOW",(1,0),(1,0),.45,"black")],ypad=.75)


def side(data, fields, receiving, width):
    who = "buyer" if receiving else "seller"
    name = fields.get(who+"_representative","")
    role = fields.get(who+"_role","")
    title = ("Товар (груз) получил/услуги, результаты работ, права принял" if receiving else
             "Товар (груз) передал/услуги, результаты работ, права сдал")
    day = fields.get("receipt_date") if receiving else data["shipment_date"]
    date_label = "Дата получения (приемки)" if receiving else "Дата отгрузки, передачи (сдачи)"
    other = "Иные сведения о получении, приемке" if receiving else "Иные сведения об отгрузке, передаче"
    account = fields.get(who+"_bank","")
    organization = data["buyer"]["name"] if receiving else data["seller"]
    parts = [[cell(title)],[signature(width,role,name)],[cell(date_label+"                 "+russian_date(day))],
             [cell(other)],[cell(fields.get(who+"_note",""))],
             [cell("(информация о наличии/отсутствии претензии; ссылки на неотъемлемые приложения и другие документы и т. п.)" if receiving else
                   "(ссылки на неотъемлемые приложения, сопутствующие документы, иные документы и т. п.)",5.8,TA_CENTER)],
             [cell(account)],[cell("(банковские реквизиты "+("покупателя" if receiving else "продавца")+")",5.8,TA_CENTER)],
             [cell("Ответственный за правильность оформления факта хозяйственной жизни")],
             [signature(width,fields.get(who+"_responsible_role",""),fields.get(who+"_responsible",""))],
             [cell("Наименование экономического субъекта — составителя документа"+("" if receiving else " (в т. ч. комиссионера/агента)"))],[cell(organization)],
             [cell("(может не заполняться при проставлении печати в М. П., может быть указан ИНН/КПП)",5.8,TA_CENTER)],
             [cell("М.П.",7.2,TA_LEFT)]]
    rules = [("LINEBELOW",(0,i),(0,i),.45,"black") for i in (4,6,11)]
    heights = [None]*len(parts)
    # Leave handwriting space even when an optional value is absent.
    for i in (4,6):
        if not parts[i][0].getPlainText():
            heights[i] = 10
    return table(parts,[width],rules,ypad=1.05,xpad=0,heights=heights)


def closing(data, fields, page_count):
    left = WIDTHS[0]
    officer_width = (WIDTH-left)/2
    doc_pages = cell(f"Документ составлен на {page_count} л.",7.1)
    ip = table([[cell(lines("Индивидуальный предприниматель","или иное уполномоченное лицо")),cell(),cell(fields.get("entrepreneur","")),
                 cell(fields.get("entrepreneur_registration",""),6.8)],
                ["",cell("(подпись)",5.8,TA_CENTER),cell("(ф.и.о.)",5.8,TA_CENTER),
                 cell("(основной государственный регистрационный номер индивидуального предпринимателя и дата присвоения такого номера)",5.7,TA_CENTER)]],
               [officer_width*.82,officer_width*.20,officer_width*.27,officer_width*.71],
               [("LINEBELOW",(1,0),(3,0),.4,"black")],ypad=1.2)
    officers = table([[doc_pages,officer(lines("Руководитель организации","или иное уполномоченное лицо"),officer_width,fields.get("director","")),
                       officer(lines("Главный бухгалтер","или иное уполномоченное лицо"),officer_width,fields.get("accountant",""))],
                      ["",ip,""]],[left,officer_width,officer_width],
                     [("SPAN",(0,0),(0,1)),("SPAN",(1,1),(2,1)),("LINEAFTER",(0,0),(0,1),1.15,"black"),
                      ("LINEBELOW",(1,1),(2,1),1.4,"black")],xpad=1.3,ypad=1.7,valign="TOP")
    basis = fields.get("basis") or f"Счёт на оплату {NUMBER_SIGN} {data['bill_number']} от {date.fromisoformat(data['bill_date']):%d.%m.%Y}"
    half = WIDTH/2
    twins = table([[side(data,fields,False,half-9),side(data,fields,True,half-9)]],[half,half],
                  [("LINEAFTER",(0,0),(0,0),.52,"black"),("LEFTPADDING",(1,0),(1,0),7)],
                  xpad=1,ypad=0,valign="TOP")
    return table([[totals(data)],[officers],[form_line("Основание передачи (сдачи)/получения приемки",basis,
                  "(договор; доверенность и др.)",WIDTH,171)],
                  [form_line("Данные о транспортировке и грузе",fields.get("transport",""),
                  "(транспортная накладная, поручение экспедитору, масса нетто/брутто и другие сведения)",WIDTH,126)],[twins]],
                 [WIDTH],xpad=0,ypad=0)


def height(flow):
    return flow.wrap(WIDTH,PAGE[1])[1]


def paginate(row_heights, first_room, later_room, footer_height):
    """Room excludes repeating headings. The complete last row travels with the footer."""
    if not row_heights:
        raise DocumentError("Для УПД нужна хотя бы одна строка фактуры.")
    pages = []
    start = 0
    room = first_room
    for index, row_height in enumerate(row_heights):
        needed = row_height + (footer_height if index == len(row_heights)-1 else 0)
        if needed > room + 1e-6:
            if index == start or needed > later_room + 1e-6:
                raise DocumentError("Сведения одной строки или блока подписей превышают размер печатного листа.")
            pages.append((start,index))
            start = index
            room = later_room
        room -= row_height
    pages.append((start,len(row_heights)))
    return pages


def render_upd(data):
    font()
    fields = data.get("upd_fields") or {}
    primary = main_header(data,fields)
    continued = table([[cell(f"Универсальный передаточный документ {NUMBER_SIGN} "+(data["requested_number"] or "______")
                      +" от "+russian_date(data["shipment_date"])+" · Продолжение",8,bold=True)]],[WIDTH],xpad=0,ypad=3.5)
    head = grid_head()
    rows = [item_row(i,r) for i,r in enumerate(data["lines"],1)]
    row_heights = [height(row) for row in rows]
    first_height, later_height, grid_height = height(primary), height(continued), height(head)
    # The printed sheet count is part of the footer, so measure the final wording too.
    count = 1
    while True:
        footer = closing(data,fields,count)
        # A long single position can need the full header and the entire footer on one sheet.
        # Prefer the reference size; reduce it only when an indivisible group cannot fit.
        for scale in (1.0,.95,.9,.85):
            room = (PAGE[1]-TOP-BOTTOM)/scale-grid_height
            try:
                pages = paginate(row_heights,room-first_height,room-later_height,height(footer))
                break
            except DocumentError:
                if scale == .85:
                    raise
        if len(pages)==count:
            break
        count = len(pages)
    out = BytesIO()
    canvas = Canvas(out,pagesize=PAGE,pageCompression=1)
    canvas.setTitle("Проект УПД "+(data["requested_number"] or "")+" по счёту "+data["bill_number"])
    for page,(start,end) in enumerate(pages,1):
        canvas.saveState()
        canvas.translate(LEFT+(WIDTH*(1-scale)/2),PAGE[1]-TOP)
        canvas.scale(scale,scale)
        y = 0
        blocks = [primary if page==1 else continued,head,*rows[start:end]]
        if page == count:
            blocks.append(footer)
        for block in blocks:
            y -= height(block)
            block.drawOn(canvas,0,y)
        canvas.restoreState()
        canvas.setFont("ExternSans",6.5)
        canvas.drawString(LEFT,10,"Проект УПД")
        if count>1:
            canvas.drawRightString(PAGE[0]-LEFT,10,f"Страница {page} из {count}")
        canvas.showPage()
    canvas.save()
    return out.getvalue()
