"""Local MCP tools for accounting in Kontur.Extern."""
import asyncio
from plugin_catalog import catalog
import json

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import (BlobResourceContents, CallToolResult, EmbeddedResource, ListToolsResult,
                       TextContent, Tool, ToolAnnotations)

import card_file
import pairing
from registry import lookup
import mcp_skills
import workflow as wf
from shipment import draft_pdf
from invoice import attachment
from api import Client, DocumentError, HttpError, ID, TEXT, complete, model, obj, validate
from bank_accounts import ChooseBank, change_labels, select_account
from banks import PROFILE_FIELDS, accounts
from ledger import find, local_owner, once, remember, setting, store
from payment import bank_fields

ORG = {"organization_id":ID}
REQUEST = {**ORG, "request_id":ID}
REF = {**ORG,"bill_id":ID}
BANK = {"bank_id":ID, "bank":TEXT}
CARD = model("PostContractorRequest")
CARD["required"] = ["type"]
PRODUCT = model("PostProductRequest")
PRODUCT["required"] = ["type","name"]
PARTY = {"card":CARD,"contractor_id":ID}
CONTEXT = {"project":TEXT,"note":{"type":"string","maxLength":1200}}
LINE = obj({"product_id":ID,"name":TEXT,"quantity":{"type":"number","exclusiveMinimum":0,"maximum":1000000000},
            "price":{"type":"number","minimum":0,"maximum":10000000000}, "vat_rate":model("VatRate"),
            "price_includes_vat":{"type":"boolean"},"comment":TEXT}, ["quantity","price","vat_rate","price_includes_vat"])
ISSUE = obj({**REQUEST, **BANK, **PARTY, **CONTEXT, "date_time":{"type":"string","format":"date-time"},
             "number":{"type":"string","minLength":1,"maxLength":120},"comment":TEXT,"payment_terms":TEXT,
             "lines":{"type":"array","minItems":1,"maxItems":250,"items":LINE}},["request_id","date_time","lines"])
PAGE = obj({**ORG,"offset":{"type":"integer","minimum":0},"limit":{"type":"integer","minimum":1,"maximum":100}},
           ["organization_id"])
DOC_KIND = {"enum":["upd","act","delivery_note"]}
UPD_FIELDS = obj({"status":{"type":"integer","enum":[1,2],"description":"1 — счет-фактура и передаточный документ, 2 — передаточный документ."},
                  "receipt_date":{"type":"string","format":"date"},
                  **{k:TEXT for k in ("correction","seller_address","shipper","consignee","payment_document","shipment_document",
                                      "contract_id","basis","transport","director","accountant","entrepreneur","entrepreneur_registration")},
                  **{party+"_"+k:TEXT for party in ("seller","buyer")
                     for k in ("representative","role","bank","note","responsible","responsible_role")}})
SHIP = obj({**REF,"number":TEXT,"shipment_date":{"type":"string","format":"date"},"kind":DOC_KIND,"draft_pdf":{"type":"boolean"},
            "upd_fields":UPD_FIELDS},
           ["organization_id","bill_id"])
TAGS = {"type":"array","items":TEXT,"maxItems":40,"uniqueItems":True}

# name -> (description, validated input, mutates local or remote state)
SPEC = {
    "lookup_inn_fns":("Получить официальное наименование по ИНН через публичный реестр ФНС. Передаётся только указанный ИНН.",obj({"inn":{"type":"string","pattern":"^([0-9]{10}|[0-9]{12})$"}},["inn"]),False),
    "setup_extern":("Проверить подключение. Для нового или повторного подключения выдать персональную ссылку на 10 минут.",obj({"reconnect":{"type":"boolean","description":"Запросить замену ключа по просьбе пользователя."}}),True),
    "finish_extern_connection":("Принять только зашифрованный одноразовый код EX1 из формы и проверить доступ к организациям.",obj({"code":{"type":"string","pattern":"^"+pairing.CODE+"$","maxLength":6052}},["code"]),True),
    "list_organizations":("Получить организации ключа и их банковские счета.",obj({}),False),
    "set_seller_policy":("Сохранить поставщика по умолчанию или выбор каждый раз.",obj({**ORG,"mode":{"enum":["default","ask_each"]}},["mode"]),True),
    "list_bank_accounts":("Показать счета поставщика, названия и теги.",obj(ORG,ORG),False),
    "label_bank":("Присвоить счёту название, добавить или убрать теги.",obj({**ORG,"bank_id":ID,"label":TEXT,"add_tags":TAGS,"remove_tags":TAGS},["organization_id","bank_id"]),True),
    "set_bank_profile":("Сохранить проверенные банковские реквизиты и данные подписи для печати.",obj({**ORG,"bank_id":ID,"bank_name":TEXT,"correspondent":{"type":"string","pattern":"^[0-9]{20}$"},**{k:TEXT for k in PROFILE_FIELDS}},["organization_id","bank_id","bank_name","correspondent"]),True),
    "read_requisites_file":("Извлечь реквизиты из выбранного вложения PDF или TXT.",obj({"file":card_file.FILE},["file"]),False),
    "ensure_contractor":("Найти покупателя или создать карточку из предоставленных реквизитов.",obj({**REQUEST,**PARTY},["request_id"]),True),
    "create_product":("Добавить согласованную карточку номенклатуры с защитой от повтора.",obj({**REQUEST,"product":PRODUCT},["request_id","product"]),True),
    "issue_invoice":("Выставить счёт в Экстерне, сохранить рабочий контекст и вернуть PDF с QR.",ISSUE,True),
    "invoice_pdf":("Прочитать сохранённый счёт и выдать PDF в текущем агенте.",obj({**REF,**CONTEXT},["organization_id","bill_id"]),True),
    "track_invoice":("Привязать выставленный счёт к проекту и рабочему контексту.",obj({**REF,**CONTEXT},["organization_id","bill_id"]),True),
    "find_invoice_context":("Найти все совпадения точного номера или проекта в локальном реестре подключения.",obj({"number":TEXT,"project":TEXT}),False),
    "bill_settlement":("Сверить счёт, оплаты с учётом возвратов, остаток и отгрузки в Экстерне.",obj(REF,REF),False),
    "document_from_bill":("Подготовить создание исходящего УПД, акта или накладной по сохранённому счёту в кабинете, при необходимости выдать PDF проекта.",SHIP,True),
}
PAGES = {"list_contractors":"contractors","list_products":"products","list_bills":"bills"}
READS = {"get_contractor":"contractor","get_product":"product","get_bill":"bill"}
SEARCH = {"search_contractors":"SearchContractorsRequest","search_products":"SearchProductsRequest","search_bills":"SearchOutBillsRequest"}
for name, op in PAGES.items():
    SPEC[name] = ({"contractors":"Страница контрагентов.","products":"Страница номенклатуры.","bills":"Страница исходящих счетов."}[op],PAGE,False)
for name, op in READS.items():
    SPEC[name] = ({"contractor":"Карточка покупателя.","product":"Карточка номенклатуры.","bill":"Сохранённый исходящий счёт."}[op],obj({**ORG,"id":ID},["organization_id","id"]),False)
for name, schema in SEARCH.items():
    SPEC[name] = ({"search_contractors":"Найти контрагента по ИНН, КПП или названию.","search_products":"Найти позицию по названию или артикулу.","search_bills":"Найти счета по номеру, датам, покупателю или позициям."}[name],
                  obj({**ORG,"filters":model(schema)},["organization_id","filters"]),False)
TOOLS = [Tool(name=k,description=d,input_schema=s,annotations=ToolAnnotations(read_only_hint=not writes,
         destructive_hint=False,open_world_hint=k not in ("read_requisites_file","find_invoice_context")))
         for k,(d,s,writes) in SPEC.items()]


def run(name, args, client=None):
    if name not in SPEC:
        raise DocumentError("Неизвестный инструмент.")
    validate(SPEC[name][1],args)
    if name == "lookup_inn_fns":
        return lookup(args["inn"])
    if name == "read_requisites_file":
        return card_file.read_card(args["file"])
    if name == "finish_extern_connection":
        return pairing.finish(args["code"])
    links = {"documentation":"https://developer.kontur.ru/doc/evrika.publicapi",
             "cabinet":wf.CABINET}
    if name == "setup_extern" and args.get("reconnect"):
        return pairing.begin()
    try:
        client = client or Client()
    except DocumentError:
        if name=="setup_extern":
            return pairing.begin()
        raise
    oid = args.get("organization_id")
    owner = local_owner(client)
    if name in PAGES:
        return client.call(PAGES[name],oid,offset=args.get("offset",0),limit=args.get("limit",50))
    if name in READS:
        return client.call(READS[name],oid,args["id"])
    if name in SEARCH:
        return client.call(name,oid,body=args["filters"])
    if name == "list_organizations":
        return client.call("organizations")
    if name == "setup_extern":
        try:
            orgs = complete(client.call("organizations"))
        except HttpError as error:
            if error.status not in (401,403):
                raise
            return dict(pairing.begin(), reason="Контур отклонил доступ. Проверьте права организации или подключите новый ключ.")
        default = setting("SELECT org FROM policy WHERE owner=?",(owner,), "")
        result = {"status":"ready" if orgs else "no_organizations","organizations":orgs,
                  "seller_policy":"ask_each" if default is None else default or "unconfigured","links":links}
        if orgs:
            result["policy_choice"] = wf.menu("policy","Кто будет выставлять счета?",[
                ("ask_each","Спрашивать каждый раз","Выбирать организацию для каждого поручения"),
                *((r["id"],r["title"],r["title"]+" · "+r["inn"]) for r in orgs)])
        return result
    if name == "set_seller_policy":
        if args["mode"]=="default":
            if not oid or client.call("organization",oid)["id"] != oid:
                raise DocumentError("Выберите доступную организацию.")
        elif oid:
            raise DocumentError("Для режима «спрашивать каждый раз» уберите поставщика.")
        store("INSERT OR REPLACE INTO policy VALUES (?,?)",(owner,oid))
        return {"mode":args["mode"],"organization_id":oid}
    if name == "find_invoice_context":
        if not args:
            raise DocumentError("Укажите точный номер или проект.")
        return {"matches":find(owner,**args)}
    if name == "bill_settlement":
        return wf.settlement(client,oid,args["bill_id"])
    if name in ("ensure_contractor","issue_invoice","create_product"):
        org = wf.seller(client,args,name)
    else:
        org = client.call("organization",oid)
    oid = org["id"]
    if name == "list_bank_accounts":
        return {"accounts":accounts(client,org)}
    if name in ("label_bank","set_bank_profile"):
        account = select_account(oid,accounts(client,org),bank_id=args["bank_id"])
        if name == "label_bank":
            return change_labels(client,oid,account["id"],args.get("label"),args.get("add_tags",()),args.get("remove_tags",()))
        details = {k:args[k] for k in ("bank_name","correspondent",*PROFILE_FIELDS) if k in args}
        details.update(bik=account["bank"]["bik"],account=account["accountNumber"])
        bank_fields(org["title"], dict(account,bank=dict(account["bank"],name=args["bank_name"],corrAccount=args["correspondent"])))
        store("INSERT OR REPLACE INTO profiles VALUES (?,?,?,?)",(owner,oid,account["id"],json.dumps(details)))
        return {"saved":True,"bank_id":account["id"]}
    if name == "ensure_contractor":
        identity = args["card"] if args.get("card") else args.get("contractor_id")
        once(owner,"contractor-input",args["request_id"],[oid,identity],lambda: {})
        return wf.contractor(client,oid,args)
    if name == "create_product":
        body = wf.product_body(args["product"])
        return once(owner,"product",args["request_id"],dict(org=oid,body=body),lambda:client.call("add_product",oid,body=body))
    if name == "issue_invoice":
        return wf.issue(client,org,args)
    if name == "document_from_bill":
        draft = wf.prepare_shipment(client,org,args)
        if args.get("draft_pdf"):
            draft.update(attachment(draft_pdf(draft),args["bill_id"],prefix="shipment-draft-"))
        return draft
    bill = client.call("bill",oid,args["bill_id"])
    if name == "track_invoice":
        buyer = wf.party_info(client.call("contractor",oid,bill["contractorId"])) if bill.get("contractorId") else {}
        remember(owner,oid,bill,org["title"],buyer.get("name"),args.get("project"),args.get("note"))
        return {"tracked":True,"number":bill["number"]}
    return wf.pdf(client,org,bill,args.get("project"),args.get("note"))


async def list_tools(ctx, params):
    return ListToolsResult(tools=catalog.lowlevel_tools() + TOOLS)


async def call_tool(ctx, params):
    if params.name in ("check_plugin_updates", "confirm_installation"):
        try:
            data = await asyncio.to_thread(catalog.dispatch, params.name, params.arguments or {})
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))])
        except Exception:
            return CallToolResult(is_error=True, content=[TextContent(type="text", text="Проверьте параметры и состояние каталога.")])
    try:
        result = await asyncio.to_thread(run,params.name,params.arguments or {})
    except (wf.Choice,ChooseBank) as error:
        result = error.choice
    except Exception as error:
        message = str(error) if isinstance(error,DocumentError) else "Ошибка связи или данных. Сверьте состояние операции в Экстерне."
        return CallToolResult(is_error=True,content=[TextContent(type="text",text=message)])
    if params.name == "setup_extern":
        result.update(catalog.notice_fields())
    blob = result.pop("blob",None)
    parts = [TextContent(type="text",text=json.dumps(result,ensure_ascii=False,allow_nan=False))]
    if blob:
        parts.append(EmbeddedResource(type="resource",resource=BlobResourceContents(uri=result["uri"],mime_type="application/pdf",blob=blob)))
    return CallToolResult(content=parts)


async def main():
    import os
    from ledger import state_dir
    catalog.record_launch((state_dir() / "ledger.sqlite3").exists() or (state_dir() / "connection.sqlite3").exists() or bool(os.getenv("EVRIKA_API_TOKEN")))
    catalog.background()
    server = Server("extern-documents",version="0.3.0",instructions="Для подключения вызовите setup_extern. Дайте персональную ссылку в личном чате. Принимайте только код EX1 через finish_extern_connection. При choice_required покажите варианты текущего шлюза. Возвращайте PDF в исходный чат.",
                    on_list_tools=list_tools,on_call_tool=call_tool,on_list_resources=mcp_skills.resources,on_read_resource=mcp_skills.read)
    mcp_skills.register(server)
    server.extensions[card_file.EXT] = {"maxInlineBytes":card_file.LIMIT}
    async with stdio_server() as (reader,writer):
        await server.run(reader,writer,server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
