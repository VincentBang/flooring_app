"""Authenticated Google Sheets data access for the private quoting app."""
import csv
import io
import json
import re

import pandas as pd
from google.oauth2.service_account import Credentials
from google.auth.transport.requests import AuthorizedSession

SCOPE = "https://www.googleapis.com/auth/spreadsheets"
PRICE_TABS = ("products", "install_only", "removal", "skirting", "addons")

class PrivateSheets:
    def __init__(self, spreadsheet_id, service_account):
        credentials = Credentials.from_service_account_info(dict(service_account), scopes=[SCOPE])
        self.session = AuthorizedSession(credentials)
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + spreadsheet_id

    def _request(self, method, path="", **kwargs):
        response = self.session.request(method, self.base + path, timeout=25, **kwargs)
        response.raise_for_status()
        return response.json()

    def values(self, tab):
        if tab not in PRICE_TABS + ("quotes_log", "quote_items"):
            raise ValueError("Unknown worksheet")
        return self._request("GET", "/values/" + tab, params={"valueRenderOption":"FORMATTED_VALUE"}).get("values", [])

    def pricing(self, tab):
        if tab not in PRICE_TABS:
            raise ValueError("Unknown pricing worksheet")
        rows = self.values(tab)
        if not rows or not rows[0]:
            raise ValueError("Missing pricing headers")
        buffer = io.StringIO()
        csv.writer(buffer).writerows(rows)
        buffer.seek(0)
        return pd.read_csv(buffer)

    @staticmethod
    def _records(rows):
        if not rows:
            raise ValueError("Missing quote headers")
        headers = rows[0]
        return [dict(zip(headers, row)) for row in rows[1:] if row and row[0]]

    def search(self, phone="", address="", name=""):
        phone = re.sub(r"\D+", "", str(phone))
        address, name = str(address).strip().casefold(), str(name).strip().casefold()
        if not (phone or address or name):
            return []
        def matches(record):
            if phone:
                return re.sub(r"\D+", "", str(record.get("client_phone_norm") or record.get("client_phone") or "")) == phone
            if address:
                return address in str(record.get("site_address","")).casefold()
            return name in str(record.get("client_name","")).casefold()
        return [record for record in reversed(self._records(self.values("quotes_log"))) if matches(record)]

    @staticmethod
    def _cell(value):
        if isinstance(value, bool):
            return {"userEnteredValue":{"boolValue":value}}
        if isinstance(value, (int,float)):
            return {"userEnteredValue":{"numberValue":value}}
        return {"userEnteredValue":{"stringValue":str(value if value is not None else "")}}

    def save(self, record):
        log = dict(record)
        log["payload_json"] = json.dumps(record["payload_json"], ensure_ascii=False)
        log["line_items_json"] = json.dumps(record["line_items"], ensure_ascii=False)
        metadata = self._request("GET", params={"fields":"sheets(properties(sheetId,title))"})
        ids = {s["properties"]["title"]:s["properties"]["sheetId"] for s in metadata["sheets"]}
        def append(tab, records):
            headers = self._request("GET", "/values/" + tab + "!1:1").get("values", [])[0]
            required = {
                "quotes_log":{"quote_id","created_at","payload_json","client_phone","line_items_json"},
                "quote_items":{"quote_id","created_at","label","qty_str","unit_price","line_total","total"},
            }[tab]
            if not required.issubset(headers):
                raise ValueError("Quote worksheet schema changed")
            return {"appendCells":{"sheetId":ids[tab],"rows":[{"values":[self._cell(row.get(h,"")) for h in headers]} for row in records],"fields":"userEnteredValue"}}
        items = [dict(item, quote_id=record["quote_id"],created_at=record["created_at"],line_total=item.get("total",0)) for item in record["line_items"]]
        changes = [append("quotes_log",[log])]
        if items:
            changes.append(append("quote_items",items))
        self._request("POST",":batchUpdate",json={"requests":changes})
