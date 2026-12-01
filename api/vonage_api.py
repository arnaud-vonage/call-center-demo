"""Thin wrappers over the Vonage REST APIs this demo uses."""
import time
import uuid
from pathlib import Path

import httpx
import jwt
from fastapi import HTTPException

from config import get_settings

# Everything a Client SDK user needs to make and receive in-app calls
CLIENT_ACL = {
    "paths": {
        "/*/users/**": {},
        "/*/conversations/**": {},
        "/*/sessions/**": {},
        "/*/devices/**": {},
        "/*/image/**": {},
        "/*/media/**": {},
        "/*/knocking/**": {},
        "/*/rtc/**": {},
        "/*/legs/**": {},
        "/*/calls/**": {},
        "/session/**": {},
    }
}


def _private_key() -> str:
    return Path(get_settings().vonage_private_key_path).read_text()


def app_jwt(ttl: int = 300) -> str:
    """Application JWT for server-side calls (Users API)."""
    now = int(time.time())
    return jwt.encode(
        {"iat": now, "exp": now + ttl, "jti": str(uuid.uuid4()), "application_id": get_settings().vonage_application_id},
        _private_key(),
        algorithm="RS256",
    )


def client_jwt(username: str, ttl: int = 4 * 3600) -> str:
    """JWT for an agent's browser: the Client SDK logs in as `username` (sub)."""
    now = int(time.time())
    return jwt.encode(
        {
            "iat": now,
            "exp": now + ttl,
            "jti": str(uuid.uuid4()),
            "application_id": get_settings().vonage_application_id,
            "sub": username,
            "acl": CLIENT_ACL,
        },
        _private_key(),
        algorithm="RS256",
    )


def _raise(resp: httpx.Response, what: str):
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"{what} failed ({resp.status_code}): {resp.text[:300]}")


def _basic() -> tuple[str, str]:
    s = get_settings()
    return (s.vonage_api_key, s.vonage_api_secret)


async def ensure_user(username: str, display_name: str):
    """Create the Client SDK user if it doesn't exist yet. Already there: 400 user:error:duplicate-name."""
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{get_settings().vonage_api_base_url}/v1/users",
            json={"name": username, "display_name": display_name},
            headers={"Authorization": f"Bearer {app_jwt()}"},
        )
    if resp.status_code == 409 or "duplicate-name" in resp.text:
        return
    _raise(resp, "Creating the Client SDK user")


async def owned_voice_numbers() -> list[dict]:
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            "https://rest.nexmo.com/account/numbers",
            params={"api_key": _basic()[0], "api_secret": _basic()[1], "size": 100},
        )
    _raise(resp, "Listing numbers")
    return [
        {"msisdn": n["msisdn"], "country": n.get("country"), "type": n.get("type"), "app_id": n.get("app_id")}
        for n in resp.json().get("numbers", [])
        if "VOICE" in n.get("features", [])
    ]


async def get_application(app_id: str | None = None) -> dict:
    app_id = app_id or get_settings().vonage_application_id
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"https://api.nexmo.com/v2/applications/{app_id}", auth=_basic())
    _raise(resp, "Reading the application")
    return resp.json()


async def application_names() -> dict[str, str]:
    async with httpx.AsyncClient() as client:
        resp = await client.get("https://api.nexmo.com/v2/applications", params={"page_size": 100}, auth=_basic())
    _raise(resp, "Listing applications")
    return {a["id"]: a["name"] for a in resp.json().get("_embedded", {}).get("applications", [])}


async def point_voice_webhooks(base_url: str) -> dict:
    """
    Set the application's answer and event URLs to this server, POST/JSON. Everything else on the
    application (other capabilities, keys, privacy) is sent back unchanged.
    """
    app = await get_application()
    capabilities = app.get("capabilities", {})
    voice = capabilities.get("voice", {})
    voice["webhooks"] = {
        "answer_url": {"address": f"{base_url}/api/voice/answer", "http_method": "POST"},
        "event_url": {"address": f"{base_url}/api/voice/event", "http_method": "POST"},
    }
    capabilities["voice"] = voice
    body = {"name": app["name"], "capabilities": capabilities}
    if "privacy" in app:
        body["privacy"] = app["privacy"]
    others_before = {k: v for k, v in capabilities.items() if k != "voice"}
    async with httpx.AsyncClient() as client:
        resp = await client.put(f"https://api.nexmo.com/v2/applications/{app['id']}", json=body, auth=_basic())
    _raise(resp, "Updating the application's voice webhooks")

    # The application is shared (Verify, Messages and other capabilities may be in use):
    # check the update left every other capability exactly as it was
    after = (await get_application()).get("capabilities", {})
    changed = sorted(k for k in (set(others_before) | set(after)) - {"voice"} if others_before.get(k) != after.get(k))
    return {"changed_capabilities": changed}


async def link_number(msisdn: str, country: str):
    """Route inbound calls on this number to the application."""
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://rest.nexmo.com/number/update",
            data={
                "api_key": _basic()[0],
                "api_secret": _basic()[1],
                "country": country,
                "msisdn": msisdn,
                "app_id": get_settings().vonage_application_id,
            },
        )
    _raise(resp, "Linking the number")
