"""Microsoft 365 sign-in and Microsoft Graph reads (work Outlook mail, Teams chats). macOS.

Sign-in is Microsoft's own device-code flow: Recall shows a short code in a native macOS dialog
and opens microsoft.com/devicelogin; the owner signs in with the work account there. Recall never
sees the password. The client is Microsoft's public "Microsoft Graph Command Line Tools" app,
made for exactly this (a person's own scripts reading their own data), so no Azure app
registration is needed. Scopes are read-only: User.Read, Mail.Read, Chat.Read.

Tokens (MSAL cache, incl. the refresh token) live in the macOS Keychain, service
"recall-microsoft", never in .env or logs.

    .venv/bin/python -m app.services.ms_graph login     # one-time sign-in
    .venv/bin/python -m app.services.ms_graph check     # who am I, can I read mail / chats
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from typing import Any, Optional

import keyring
import msal
import requests

logger = logging.getLogger(__name__)

CLIENT_ID = "14d82eec-204b-4c2f-b7e8-296a70dab67e"   # Microsoft Graph Command Line Tools (public)
AUTHORITY = "https://login.microsoftonline.com/organizations"
SCOPES = ["User.Read", "Mail.Read", "Chat.Read"]
GRAPH = "https://graph.microsoft.com/v1.0"
KEYCHAIN_SERVICE = "recall-microsoft"
KEYCHAIN_ACCOUNT = "token-cache"


class GraphError(RuntimeError):
    def __init__(self, code: str, status: int = 0):
        super().__init__(code)
        self.code = code
        self.status = status


def _load_cache() -> msal.SerializableTokenCache:
    cache = msal.SerializableTokenCache()
    blob = keyring.get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
    if blob:
        cache.deserialize(blob)
    return cache


def _save_cache(cache: msal.SerializableTokenCache) -> None:
    if cache.has_state_changed:
        keyring.set_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, cache.serialize())


def _app(cache: msal.SerializableTokenCache) -> msal.PublicClientApplication:
    return msal.PublicClientApplication(CLIENT_ID, authority=AUTHORITY, token_cache=cache)


def signed_in_account() -> Optional[str]:
    accounts = _app(_load_cache()).get_accounts()
    return accounts[0].get("username") if accounts else None


def access_token() -> str:
    """A fresh access token from the cached refresh token. Raises GraphError('NOT_SIGNED_IN')."""
    cache = _load_cache()
    app = _app(cache)
    accounts = app.get_accounts()
    if not accounts:
        raise GraphError("NOT_SIGNED_IN")
    res = app.acquire_token_silent(SCOPES, account=accounts[0])
    _save_cache(cache)
    if not res or "access_token" not in res:
        raise GraphError("SIGN_IN_EXPIRED")
    return res["access_token"]


def _dialog(text: str) -> None:
    script = ('display dialog ' + json.dumps(text) +
              ' with title "Recall — вхід Microsoft" buttons {"OK"} default button 1 giving up after 900')
    subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def login() -> dict:
    """Device-code sign-in. The code goes only to a native dialog, never to stdout/logs."""
    cache = _load_cache()
    app = _app(cache)
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise GraphError("DEVICE_FLOW_FAILED")
    subprocess.run(["open", flow["verification_uri"]], check=False)
    _dialog("У браузері відкрилася сторінка Microsoft.\n\nВведіть там цей код:\n\n"
            f"        {flow['user_code']}\n\nі увійдіть своїм РОБОЧИМ акаунтом. "
            "Recall отримає лише читання пошти та чатів.")
    res = app.acquire_token_by_device_flow(flow)   # blocks until the owner finishes (≤15 min)
    _save_cache(cache)
    if "access_token" not in res:
        # error codes only — the description can contain tenant details but no secrets
        return {"ok": False, "error": res.get("error"), "codes": res.get("error_codes"),
                "description": (res.get("error_description") or "").split("\r\n")[0][:300]}
    claims = res.get("id_token_claims") or {}
    return {"ok": True, "account": claims.get("preferred_username"), "tenant": claims.get("tid")}


def get(path: str, params: Optional[dict] = None, *, raw: bool = False,
        timeout: int = 60) -> Any:
    url = path if path.startswith("http") else GRAPH + path
    r = requests.get(url, params=params, timeout=timeout,
                     headers={"Authorization": "Bearer " + access_token()})
    if r.status_code >= 400:
        try:
            code = r.json().get("error", {}).get("code") or "HTTP_%d" % r.status_code
        except ValueError:
            code = "HTTP_%d" % r.status_code
        raise GraphError(code, r.status_code)
    return r.content if raw else r.json()


def check() -> dict:
    out: dict = {"account": signed_in_account()}
    for name, path in (("me", "/me?$select=displayName,mail,userPrincipalName"),
                       ("mail", "/me/messages?$top=1&$select=receivedDateTime"),
                       ("folders", "/me/mailFolders?$top=50&$select=displayName,totalItemCount"),
                       ("chats", "/me/chats?$top=50&$select=topic,chatType")):
        try:
            d = get(path)
            if name == "me":
                out[name] = {"name": d.get("displayName"), "mail": d.get("mail")}
            elif name == "folders":
                out[name] = [(f["displayName"], f.get("totalItemCount")) for f in d.get("value", [])]
            elif name == "chats":
                out[name] = len(d.get("value", []))
            else:
                out[name] = "ok"
        except GraphError as e:
            out[name] = "error: %s (%s)" % (e.code, e.status)
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    print(json.dumps(login() if cmd == "login" else check(), ensure_ascii=False, indent=1))
