"""Evrika Public API. All request targets come from this fixed operation table."""
import http.client
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

from jsonschema import Draft7Validator, FormatChecker

ID = {"type": "string", "format": "uuid"}
TEXT = {"type": "string", "minLength": 1, "maxLength": 300}
MODELS = json.loads((Path(__file__).parent / "schemas.json").read_bytes())


class DocumentError(ValueError):
    pass


class HttpError(DocumentError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Контур ответил HTTP {status}. Проверьте доступ и состояние операции.")


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


def model(name):
    def expand(node):
        if isinstance(node, list):
            return [expand(v) for v in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return expand(MODELS[node["$ref"].split("/")[-1]])
        result = {k: expand(v) for k, v in node.items() if k != "nullable"}
        return {"anyOf": [result, {"type": "null"}]} if node.get("nullable") else result
    return expand(MODELS[name])


def validate(schema, value):
    issue = next(Draft7Validator(schema, format_checker=FormatChecker()).iter_errors(value), None)
    if issue:
        field = ".".join(str(k) for k in issue.absolute_path) or "аргументы"
        raise DocumentError(f"Проверьте поле «{field}» ({issue.validator}).")


ORG = "/v1/organizations/{org}"
BILL = "/v2/organizations/{org}/documents/out-bills"
ROUTES = {
    "organizations": ("GET", "/v1/organizations"),
    "organization": ("GET", ORG),
    "contractors": ("GET", ORG + "/contractors"),
    "contractor": ("GET", ORG + "/contractors/{item}"),
    "search_contractors": ("POST", ORG + "/contractors/search"),
    "add_contractor": ("POST", ORG + "/contractors"),
    "products": ("GET", ORG + "/products"),
    "product": ("GET", ORG + "/products/{item}"),
    "search_products": ("POST", ORG + "/products/search"),
    "add_product": ("POST", ORG + "/products"),
    "bills": ("GET", BILL),
    "bill": ("GET", BILL + "/{item}"),
    "search_bills": ("POST", BILL + "/search"),
    "add_bill": ("POST", BILL),
    "payments": ("GET", ORG + "/documents/out-bills/{item}/payments"),
    "shipments": ("GET", ORG + "/documents/out-bills/{item}/shipments"),
}


class Client:
    def __init__(self, token=None):
        if token is None:
            from pairing import stored_token
            token = stored_token() or os.environ.get("EVRIKA_API_TOKEN", "").strip()
        if not token or not token.isascii() or not token.isprintable() or any(ch.isspace() for ch in token):
            raise DocumentError("Попросите агента подключить Экстерн через setup_extern.")
        self.key = token

    def call(self, op, org=None, item=None, *, body=None, **query):
        method, template = ROUTES[op]
        path = "/evrika/api" + template.format(org=str(UUID(org)) if org else "", item=str(UUID(item)) if item else "")
        if query:
            if query.keys() - {"limit", "offset"}:
                raise DocumentError("Недопустимые параметры страницы.")
            path += "?" + urlencode(query)
        payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
        conn = http.client.HTTPSConnection("evrika.kontur.ru", timeout=30)
        try:
            conn.request(method, path, body=payload, headers={"X-Kontur-Apikey": self.key,
                         "Content-Type": "application/json", "Accept": "application/json"})
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise HttpError(response.status)
            raw = response.read(16 * 1024**2 + 1)
            if len(raw) > 16 * 1024**2:
                raise DocumentError("Ответ слишком велик. Сузьте поиск.")
            return json.loads(raw)
        finally:
            conn.close()


def complete(page):
    if page.get("count") != len(page["items"]):
        raise DocumentError("Неполный ответ Контура. Сузьте запрос перед выбором или записью.")
    return page["items"]
