"""Accounting workflows over the public Evrika operation set."""
import json
import re
from decimal import Decimal, ROUND_HALF_UP

from api import DocumentError, complete, model, validate
from bank_accounts import select_account
from banks import accounts, print_bank
from choices import menu, party_options
from invoice import attachment, render
from ledger import binding, local_owner, once, recall, remember, reserve_number, setting, store
from payment import payment_text

TYPES = ("company", "individual", "selfEmployed", "lawyer", "notary", "farmer", "foreign")
PRODUCTS = ("goods", "inService", "outService", "material", "producedGoods", "nonCurrentAssets")
BILL_FIELDS = ("bankAccountId", "contractorId", "dateTime", "consignment", "number")
MONEY = Decimal(".01")
HELP = "https://support.kontur.ru/extern/48282-upd"
CABINET = "https://evrika.kontur.ru/"


class Choice(DocumentError):
    def __init__(self, choice):
        super().__init__(choice["question"])
        self.choice = choice


def seller(client, args, operation=None):
    owner = local_owner(client)
    selected = args.get("organization_id")
    key = args.get("request_id")
    if operation and key:
        bound = binding(owner, operation, key)
        if bound and selected and bound != selected:
            raise DocumentError("У поручения уже есть поставщик.")
        selected = bound or selected
    orgs = complete(client.call("organizations"))
    if not orgs:
        raise DocumentError("У ключа нет доступных организаций.")
    preferred = setting("SELECT org FROM policy WHERE owner=?", (owner,), "")
    selected = selected or preferred
    matches = [r for r in orgs if r["id"] == selected]
    if not matches and (selected or preferred is None or len(orgs) != 1):
        options = party_options([dict(r, name=r["title"]) for r in orgs])
        raise Choice(menu("organization_id", "От какой организации оформить документ?", options))
    org = (matches or orgs)[0]
    if operation and key:
        binding(owner, operation, key, org["id"])
    return org


def title(card):
    kind = card["type"]
    party = card[kind]
    if kind == "company":
        return party.get("shortName") or party.get("fullName") or ""
    if kind == "foreign":
        return party["name"]
    return " ".join(filter(None, (party.get("surname"),party.get("name"),party.get("patronymic"))))


def normalize(s):
    return " ".join((s or "").split()).casefold().replace("ё", "е")


def party_info(card):
    part = card[card["type"]]
    return {"id":card.get("id"), "name":title(card), "inn":part.get("inn"), "kpp":part.get("kpp"),
            "address":card.get("address")}


def contractor(client, org, args):
    selected = args.get("contractor_id")
    card = args.get("card")
    if not card:
        if not selected:
            raise DocumentError("Нужны реквизиты покупателя или идентификатор его карточки.")
        return client.call("contractor", org, selected)
    kind = card["type"]
    body = {**dict.fromkeys(TYPES), **card}
    if any(body[t] is not None for t in TYPES if t != kind) or not body[kind]:
        raise DocumentError("Заполните только реквизиты указанного вида контрагента.")
    validate(model("PostContractorRequest"), body)
    info = party_info(body)
    if info["inn"] and not re.fullmatch(r"[0-9]{10}" if kind=="company" else r"[0-9]{12}",info["inn"]):
        raise DocumentError("Проверьте количество цифр ИНН и вид покупателя.")
    if info["kpp"] and not re.fullmatch(r"[0-9]{4}[0-9A-Z]{2}[0-9]{3}",info["kpp"]):
        raise DocumentError("Проверьте КПП покупателя.")
    query = {"inn": info["inn"]} if info["inn"] else {"name": info["name"]}
    rows = complete(client.call("search_contractors", org, body=query))
    candidates = []
    for row in rows:
        other = party_info(row)
        if info["inn"] and info["inn"] != other["inn"]:
            continue
        if not info["inn"] and normalize(info["name"]) != normalize(other["name"]):
            continue
        if info["kpp"] and other["kpp"] and info["kpp"] != other["kpp"]:
            continue
        candidates.append(row)
    if selected:
        for row in candidates:
            if row["id"] == selected:
                return row
        raise DocumentError("Выбранная карточка не совпадает с предоставленными реквизитами.")
    if len(candidates) == 1:
        row = candidates[0]
        if (row["type"] == kind and normalize(title(row)) == normalize(info["name"]) and
                (not info["kpp"] or row[kind].get("kpp") == info["kpp"])):
            return row
    if candidates:
        raise Choice(dict(menu("contractor_id", "Выберите карточку покупателя.", party_options(
            [party_info(r) for r in candidates])), organization_id=org))
    # Concurrent requests for the same previously unseen buyer share a receipt.
    identity = (info["inn"] or normalize(info["name"]), info["kpp"] or "", kind)
    created = once(local_owner(client), "contractor:"+org, json.dumps(identity), body,
                   lambda: client.call("add_contractor", org, body=body))
    return client.call("contractor", org, created["contractorId"])


def product_body(card):
    kind = card["type"]
    body = {**dict.fromkeys(PRODUCTS), **card}
    if not body[kind] or any(body[k] is not None for k in PRODUCTS if k != kind):
        raise DocumentError("Заполните параметры одного вида номенклатуры.")
    validate(model("PostProductRequest"), body)
    return body


def line_values(line):
    qty, price = (Decimal(str(line[k])) for k in ("quantity","price"))
    rate = line["vat_rate"]
    pct = Decimal(0 if rate == "none" else rate[3:])
    base = (qty * price).quantize(MONEY, rounding=ROUND_HALF_UP)
    included = line["price_includes_vat"]
    tax = (base * pct / (100+pct if included else 100)).quantize(MONEY, rounding=ROUND_HALF_UP)
    net_price = price / (1+pct/100) if included else price
    return {"quantity":float(qty), "price":float(net_price.quantize(Decimal(".000001"), rounding=ROUND_HALF_UP)),
            "sum":float(base if included else base+tax), "vatSum":float(tax), "vatRate":rate}


def resolve_lines(client, org, lines):
    result = []
    for i, line in enumerate(lines):
        if line.get("product_id"):
            item = client.call("product", org, line["product_id"])
            if line.get("name") and normalize(item["name"]) != normalize(line["name"]):
                raise DocumentError("Название позиции расходится с выбранной номенклатурой.")
        else:
            if not line.get("name"):
                raise DocumentError("Укажите позицию по названию или идентификатору.")
            rows = complete(client.call("search_products", org, body={"name":line["name"]}))
            rows = [r for r in rows if normalize(r["name"]) == normalize(line["name"])]
            if not rows:
                raise DocumentError("Позиции нет в справочнике. Уточните тип, единицу и ставку для create_product.")
            if len(rows) > 1:
                options = [(r["id"],r["name"],f"{r['name']} · {r.get('articleNumber') or r['id']}") for r in rows]
                raise Choice(dict(menu("product_id","Выберите номенклатуру.",options), line_index=i,organization_id=org))
            item = rows[0]
        row = dict(line_values(line), productId=item["id"])
        if line.get("comment"):
            row["comment"] = line["comment"]
        result.append(row)
    return result


def num_for(client, org, args):
    if "number" in args:
        return args["number"]
    owner = local_owner(client)
    year = args["date_time"][:4]
    existing = setting("SELECT number FROM numbers WHERE owner=? AND org=? AND key=?",
                       (owner,org,args["request_id"]))
    if existing is not None:
        return str(existing)
    # Read pages instead of downloading line items for an entire year in a single response.
    offset, highest = 0, 0
    while True:
        page = client.call("bills",org,offset=offset,limit=100)
        for row in page["items"]:
            if row["dateTime"][:4] == year and re.fullmatch("[0-9]+",row["number"]):
                if len(row["number"].lstrip("0")) > 18:
                    raise DocumentError("Серия выходит за пределы 18 цифр. Задайте номер явно.")
                highest = max(highest,int(row["number"].lstrip("0") or "0"))
        following = page.get("nextOffset")
        if following is None:
            if page["count"] > offset + len(page["items"]):
                raise DocumentError("Экстерн вернул неполный список счетов. Повторите выбор номера.")
            break
        if not page["items"] or following <= offset:
            raise DocumentError("Экстерн вернул некорректную страницу списка счетов.")
        offset = following
    return reserve_number(owner,org,year,args["request_id"],highest)


def print_data(client, org, bill):
    buyer = party_info(client.call("contractor", org["id"], bill["contractorId"])) if bill.get("contractorId") else {"name":"—"}
    cache = {}
    items = []
    for line in bill["consignment"]["items"]:
        pid = line.get("productId")
        if pid and pid not in cache:
            cache[pid] = client.call("product", org["id"], pid)
        product = cache.get(pid, {})
        rate = str(line["vatRate"]).lower()
        if rate not in ("none","vat5","vat7","vat10","vat18","vat20","vat22"):
            raise DocumentError("Проверьте ставку НДС в Экстерне.")
        name = product.get("name") or line.get("comment")
        if not name or any(line.get(k) is None for k in ("price","quantity","sum","vatSum")):
            raise DocumentError("Недостаточно данных позиции для печати. Проверьте исходный счёт.")
        if product.get("name") and line.get("comment"):
            name += " — " + line["comment"]
        goods = product.get(product.get("type")) or {}
        origin = goods.get("madeIn") or ""
        items.append(dict(line, productName=name, unitName=product.get("unit") or "",
                          article=product.get("articleNumber"), origin_code=origin if re.fullmatch(r"[0-9]{3}",origin) else "",
                          origin_name="" if re.fullmatch(r"[0-9]{3}",origin) else origin,
                          declaration=goods.get("batchRegistrationNumber") or goods.get("customsDeclarationNumber"),
                          tax_label="без НДС" if rate=="none" else rate[3:]+"%"))
    document = dict(bill, date=bill["dateTime"][:10], warehouseItems=items, withNDS=True,
                    sumsWithNds=False,discount_unit="руб." if bill["consignment"].get("units")=="rubles" else "%")
    return buyer, document


def pdf(client, org, bill, project=None, note=None):
    buyer, document = print_data(client,org,bill)
    remember(local_owner(client),org["id"],bill,org["title"],buyer["name"],project,note)
    account = select_account(org["id"],accounts(client,org),bank_id=bill["bankAccountId"])
    bank, details = print_bank(client, org, account)
    data = render(document,org["title"],org,bank,buyer,details)
    return dict(attachment(data,bill["id"]), status="issued", organization_id=org["id"],number=bill["number"])


def issue(client, org, args):
    oid, owner, key = org["id"], local_owner(client), args["request_id"]
    basis = {k:v for k,v in args.items() if k not in ("request_id","organization_id")}
    # An already committed invoice can be reprinted after a catalog or bank change.
    saved = recall(owner,"issue",key,dict(basis,org=oid))
    if saved is None:
        lines = resolve_lines(client,oid,args["lines"])
        account = select_account(oid,accounts(client,org),reference=args.get("bank"),bank_id=args.get("bank_id"))
        bank, _ = print_bank(client,org,account)
        number = num_for(client,oid,args)
        total = sum(Decimal(str(row["sum"])) for row in lines)
        payment_text({"number":number,"date":args["date_time"][:10]},org["title"],org,bank,total)
        for attempt in range(2):
            matches = complete(client.call("search_bills",oid,body={"number":number}))
            if not any(r["number"]==number and r["dateTime"][:4]==args["date_time"][:4] for r in matches):
                break
            if "number" in args or attempt:
                raise DocumentError("Такой номер уже есть в этом году. Проверьте сохранённый счёт через search_bills.")
            store("DELETE FROM numbers WHERE owner=? AND org=? AND key=? AND number=?",
                  (owner,oid,key,int(number)))
            number = num_for(client,oid,args)
        intent = {**basis, "organization_id":oid,"bank_id":account["id"]}
        intent.pop("bank",None)
        if args.get("card"):
            intent.pop("contractor_id",None)
        once(owner,"issue-input",key,intent,lambda: {})
        buyer = contractor(client,oid,args)
        body = {"number":number, "dateTime":args["date_time"], "bankAccountId":bank["id"],
                "contractorId":buyer["id"], "consignment":{"items":lines}}
        for key_in, key_api in (("payment_terms","paymentTerms"),("comment","comment")):
            if key_in in args:
                body[key_api] = args[key_in]
        validate(model("PostOutBillRequestV2"),body)
        saved = once(owner,"issue",key,dict(basis,org=oid),lambda:client.call("add_bill",oid,body=body))
    bill_id = saved["outBillId"]
    try:
        bill = client.call("bill",oid,bill_id)
        return pdf(client,org,bill,args.get("project"),args.get("note"))
    except Exception as exc:
        return {"status":"pdf_pending","organization_id":oid,"bill_id":bill_id,"next":"invoice_pdf",
                "reason":str(exc) if isinstance(exc,DocumentError) else "Повторите чтение и печать по ID."}


def settlement(client, org, bill_id):
    bill = client.call("bill",org,bill_id)
    payments = complete(client.call("payments",org,bill_id))
    shipments = complete(client.call("shipments",org,bill_id))
    total = sum(Decimal(str(r["sum"])) for r in bill["consignment"]["items"])
    paid = sum((Decimal(str(r["paymentSum"])) for r in payments), Decimal(0))
    return {"bill_id":bill_id, "number":bill["number"], "total":str(total), "paid":str(paid),
            "balance":str(total-paid), "payments":payments,"shipments":shipments}


def prepare_shipment(client, org, args):
    kind = args.get("kind","upd")
    labels = {"upd":"Исходящий УПД","act":"Исходящий акт","delivery_note":"Исходящая накладная"}
    help_url = HELP if kind == "upd" else "https://support.kontur.ru/extern/48110-kak_oformit_prodazhu"
    bill = client.call("bill",org["id"],args["bill_id"])
    buyer, document = print_data(client,org,bill)
    shipments = complete(client.call("shipments",org["id"],bill["id"]))
    fields = {}
    if kind == "upd":
        bank_id = bill.get("bankAccountId")
        bank_rows = org.get("bankAccounts",{}).get("items",[])
        bank = next((b for b in bank_rows if b["id"] == bank_id), None)
        if bank:
            raw = setting("SELECT details FROM profiles WHERE owner=? AND org=? AND bank=?",
                          (local_owner(client),org["id"],bank_id),"{}")
            profile = json.loads(raw)
            bank_line = "Р/с "+bank["number"]+", БИК "+bank["bankCode"]
            if profile.get("bik") == bank["bankCode"] and profile.get("account") == bank["number"]:
                fields["seller_address"] = profile.get("address","")
                bank_line += ", "+profile["bank_name"]+", к/с "+profile["correspondent"]
            fields["seller_bank"] = bank_line
        fields["seller_note"] = bill.get("paymentTerms") or ""
        fields.update(args.get("upd_fields",{}))
    return {"status":"review_existing_shipments" if shipments else "ready_for_cabinet",
            "organization_id":org["id"],"seller":org["title"],"seller_inn":org["inn"],"seller_kpp":org.get("kpp"),
            "upd_fields":fields,
            "bill_id":bill["id"],"bill_number":bill["number"],"bill_date":document["date"],"buyer":buyer,
            "lines":document["warehouseItems"],"total":str(sum(Decimal(str(r["sum"])) for r in document["warehouseItems"])),
            "existing_shipments":shipments, "kind":kind,"document_title":labels[kind],"requested_number":args.get("number"),"shipment_date":args.get("shipment_date"),
            "cabinet":CABINET,"help":help_url,
            "next":f"Откройте исходный счёт в выбранной организации. В меню «Создать отгрузку» выберите «{labels[kind]}». После сохранения сверьте номер, дату и сумму через bill_settlement."}
