"""Small Zoho API client shared by the setup scripts (standard library only).

Settings come from environment variables, or from an env file such as .env.zoho.
With no settings at all it talks to the local mock on http://localhost:8080.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

MOCK_DEFAULTS = {
    "ZOHO_ACCOUNTS_URL": "http://localhost:8080",
    "ZOHO_API_URL": "http://localhost:8080",
    "ZOHO_CLIENT_ID": "kivi-local-client",
    "ZOHO_CLIENT_SECRET": "kivi-local-secret",
    "ZOHO_REFRESH_TOKEN": "kivi-local-refresh",
    "ZOHO_BOOKS_ORG_ID": "700000001",
}


def load_settings(env_file=None):
    """Mock defaults, then the env file (if given), then real environment variables."""
    settings = dict(MOCK_DEFAULTS)
    if env_file:
        with open(env_file) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.strip().strip('"').strip("'")
                if value:
                    settings[key.strip()] = value
    for key in MOCK_DEFAULTS:
        if os.environ.get(key):
            settings[key] = os.environ[key]
    return settings


def is_mock(settings):
    return "localhost" in settings["ZOHO_API_URL"] or "mock-apis" in settings["ZOHO_API_URL"]


class ZohoError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {json.dumps(body)[:400]}")
        self.status = status
        self.body = body


class Zoho:
    def __init__(self, settings):
        self.s = settings
        self.token = None
        self.calls = 0

    # --- auth -----------------------------------------------------------------------
    def refresh(self):
        qs = urllib.parse.urlencode({
            "grant_type": "refresh_token", "client_id": self.s["ZOHO_CLIENT_ID"],
            "client_secret": self.s["ZOHO_CLIENT_SECRET"], "refresh_token": self.s["ZOHO_REFRESH_TOKEN"]})
        status, body = self._raw("POST", f"{self.s['ZOHO_ACCOUNTS_URL']}/oauth/v2/token?{qs}", auth=False)
        # Zoho answers bad credentials with HTTP 200 and an "error" field
        if status != 200 or "access_token" not in body:
            raise ZohoError(status, body)
        self.token = body["access_token"]
        return body

    # --- transport ------------------------------------------------------------------
    def _raw(self, method, url, body=None, auth=True, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Accept": "application/json", **(headers or {})}
        if data is not None:
            h["Content-Type"] = "application/json"
        if auth:
            h["Authorization"] = f"Zoho-oauthtoken {self.token}"
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw) if raw else {}
            except ValueError:
                return e.code, {"raw": raw.decode(errors="replace")[:400]}

    def call(self, method, path, qs=None, body=None, ok=(200, 201, 204)):
        """Call {ZOHO_API_URL}{path}, refreshing the token on 401 and backing off on 429."""
        if self.token is None:
            self.refresh()
        url = f"{self.s['ZOHO_API_URL']}{path}"
        if qs:
            url += "?" + urllib.parse.urlencode(qs)
        refreshed = False
        for attempt in range(1, 6):
            status, data = self._raw(method, url, body)
            if status == 401 and not refreshed:
                self.refresh()
                refreshed = True
                continue
            if status == 429 and attempt < 5:
                time.sleep(2 ** attempt)
                continue
            if status not in ok:
                raise ZohoError(status, data)
            return status, data
        raise ZohoError(status, data)

    # --- CRM v8 ---------------------------------------------------------------------
    def crm_search(self, module, **params):
        status, data = self.call("GET", f"/crm/v8/{module}/search", params)
        return [] if status == 204 else data.get("data", [])

    def crm_insert(self, module, records):
        """Insert up to 100 records; returns the new ids in order. Raises on any failed row."""
        _, data = self.call("POST", f"/crm/v8/{module}", body={"data": records}, ok=(200, 201, 202, 207))
        ids = []
        for row, rec in zip(data.get("data", []), records):
            if row.get("status") != "success":
                raise ZohoError(400, {"record": rec, "result": row})
            ids.append(row["details"]["id"])
        return ids

    def crm_field_names(self, module):
        _, data = self.call("GET", "/crm/v8/settings/fields", {"module": module})
        return {f.get("api_name") for f in data.get("fields", [])}

    # --- Books v3 -------------------------------------------------------------------
    def books(self, method, path, qs=None, body=None):
        qs = {"organization_id": self.s["ZOHO_BOOKS_ORG_ID"], **(qs or {})}
        _, data = self.call(method, f"/books/v3{path}", qs, body)
        if data.get("code") not in (0, None):
            raise ZohoError(200, data)
        return data

    def books_all(self, path, key, qs=None):
        out, page = [], 1
        while True:
            data = self.books("GET", path, {**(qs or {}), "page": page, "per_page": 200})
            out.extend(data.get(key, []))
            if not data.get("page_context", {}).get("has_more_page"):
                return out
            page += 1
