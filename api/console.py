"""Console API used by the web page: configuration, agent sessions, live calls."""
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

import vonage_api
from config import get_settings
from store import get_store, normalize_number
from voice import webhook_base


def require_password(x_demo_password: str | None = Header(default=None)):
    expected = get_settings().demo_password
    if expected and not secrets.compare_digest(x_demo_password or "", expected):
        raise HTTPException(status_code=401, detail="Wrong or missing demo password")


router = APIRouter(prefix="/api", tags=["Console"], dependencies=[Depends(require_password)])


class AgentIn(BaseModel):
    name: str
    phone: str = ""


class RuleIn(BaseModel):
    caller: str
    agent_id: str


class SettingsIn(BaseModel):
    default_agent_id: str | None = None


class SetupIn(BaseModel):
    msisdn: str
    country: str
    # False: keep the number on its current application. Outbound and in-app calls still show it as
    # caller ID, but inbound calls to it don't reach the call center.
    link: bool = True


class HeartbeatIn(BaseModel):
    status: str = "available"


def _agent_view(agent: dict) -> dict:
    return {**agent, "presence": get_store().presence_of(agent["id"])}


@router.get("/state")
async def state():
    store = get_store()
    s = get_settings()
    return {
        "center_number": store.center_number,
        "default_agent_id": store.default_agent_id,
        "agents": [_agent_view(a) for a in store.agents.values()],
        "rules": list(store.rules.values()),
        "application_id": s.vonage_application_id,
        "client_region": s.client_region,
        "webhook_base_url": s.webhook_base_url,
        "allowed_destination_prefixes": s.allowed_destination_prefixes,
    }


@router.get("/calls")
async def calls():
    return sorted(get_store().calls.values(), key=lambda c: c["started_at"], reverse=True)


# ── Call center number and application webhooks ─────────────────────

@router.get("/numbers")
async def numbers():
    """Voice numbers on the account, with the application each one is linked to."""
    names = await vonage_api.application_names()
    app = await vonage_api.get_application()
    return {
        "numbers": [{**n, "app_name": names.get(n["app_id"])} for n in await vonage_api.owned_voice_numbers()],
        "application": {
            "id": app["id"],
            "name": app["name"],
            "answer_url": app.get("capabilities", {}).get("voice", {}).get("webhooks", {}).get("answer_url", {}).get("address"),
        },
    }


@router.post("/setup")
async def setup(body: SetupIn, request: Request):
    """
    Make a number the call center number: link it to the application (inbound calls) and point the
    application's voice webhooks at this server (inbound and in-app calls both start there).
    """
    base = webhook_base(request)
    if not base.startswith("https://"):
        raise HTTPException(status_code=400, detail="Set WEBHOOK_BASE_URL to this server's public https URL first")
    msisdn = normalize_number("+" + body.msisdn)
    if body.link:
        await vonage_api.link_number(msisdn, body.country)
    result = await vonage_api.point_voice_webhooks(base)
    store = get_store()
    store.center_number = msisdn
    store.save()
    return {"center_number": msisdn, "linked": body.link, "answer_url": f"{base}/api/voice/answer", **result}


@router.put("/settings")
async def update_settings(body: SettingsIn):
    store = get_store()
    if body.default_agent_id and body.default_agent_id not in store.agents:
        raise HTTPException(status_code=404, detail="Unknown agent")
    store.default_agent_id = body.default_agent_id or None
    store.save()
    return {"default_agent_id": store.default_agent_id}


# ── Agents ──────────────────────────────────────────────────────────

@router.post("/agents")
async def add_agent(body: AgentIn):
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="The agent needs a name")
    store = get_store()
    phone = normalize_number(body.phone)
    if phone and store.agent_by_phone(phone):
        raise HTTPException(status_code=400, detail="Another agent already has this phone number")
    agent = store.add_agent(body.name, phone)
    try:
        await vonage_api.ensure_user(agent["username"], agent["name"])
    except HTTPException:
        store.delete_agent(agent["id"])  # no half-made agent without a Client SDK user
        raise
    return _agent_view(agent)


@router.put("/agents/{agent_id}")
async def update_agent(agent_id: str, body: AgentIn):
    store = get_store()
    if agent_id not in store.agents:
        raise HTTPException(status_code=404, detail="Unknown agent")
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="The agent needs a name")
    phone = normalize_number(body.phone)
    other = store.agent_by_phone(phone) if phone else None
    if other and other["id"] != agent_id:
        raise HTTPException(status_code=400, detail=f"{other['name']} already has this phone number")
    return _agent_view(store.update_agent(agent_id, body.name, phone))


@router.delete("/agents/{agent_id}")
async def delete_agent(agent_id: str):
    get_store().delete_agent(agent_id)
    return {"status": "deleted"}


@router.post("/agents/{agent_id}/session")
async def agent_session(agent_id: str):
    """Sign an agent's browser in: a Client SDK JWT for their user, and mark them online."""
    store = get_store()
    agent = store.agents.get(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Unknown agent")
    await vonage_api.ensure_user(agent["username"], agent["name"])
    store.heartbeat(agent_id)
    return {"token": vonage_api.client_jwt(agent["username"]), "agent": _agent_view(agent), "region": get_settings().client_region}


@router.post("/agents/{agent_id}/heartbeat")
async def heartbeat(agent_id: str, body: HeartbeatIn):
    store = get_store()
    if agent_id not in store.agents:
        raise HTTPException(status_code=404, detail="Unknown agent")
    store.heartbeat(agent_id, "busy" if body.status == "busy" else "available")
    return {"presence": store.presence_of(agent_id)}


@router.post("/agents/{agent_id}/offline")
async def offline(agent_id: str):
    get_store().offline(agent_id)
    return {"presence": "offline"}


# ── Routing rules ───────────────────────────────────────────────────

@router.post("/rules")
async def add_rule(body: RuleIn):
    store = get_store()
    if body.agent_id not in store.agents:
        raise HTTPException(status_code=404, detail="Unknown agent")
    if len(normalize_number(body.caller)) < 8:
        raise HTTPException(status_code=400, detail="Enter the caller's full phone number")
    return store.add_rule(body.caller, body.agent_id)


@router.delete("/rules/{rule_id}")
async def delete_rule(rule_id: str):
    get_store().delete_rule(rule_id)
    return {"status": "deleted"}
