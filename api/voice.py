"""
Voice webhooks: every call into the application starts at /answer, which decides what it is.

  Customer dials the call center number (PSTN)
    → the first reachable of: the agent in the routing rule for the caller's number, the default
      agent, the agents online (an agent offline with no phone is skipped)
    → the agent's browser rings (connect → app user). Not answered or rejected within
      AGENT_RING_SECONDS, or agent offline → the agent's own phone (connect → phone)
    → nobody reachable → apology message.

  Agent calls the call center (from their registered phone, or from the browser with no
  destination): "call-through"
    → IVR asks for the customer's number over DTMF, ending with #           (input → /dial)
    → connect to the customer, showing the call center number as caller ID.

  Agent dials a customer from the browser (in-app, destination given)
    → connect straight to the customer, showing the call center number.

The connect actions to agents are synchronous (eventType), so Vonage asks /agent-fallback what to
do when the agent doesn't pick up, and plays the NCCO it returns.
"""
import json
import logging

from fastapi import APIRouter, Request, Response

from config import get_settings
from store import get_store, normalize_number

router = APIRouter(prefix="/api/voice", tags=["Voice webhooks"])
log = logging.getLogger("uvicorn.error")

FAILED = {"timeout", "unanswered", "failed", "rejected", "busy"}
MAX_DIAL_ATTEMPTS = 3


def webhook_base(request: Request) -> str:
    return get_settings().webhook_base_url.rstrip("/") or str(request.base_url).rstrip("/")


def talk(text: str, barge_in: bool = False) -> dict:
    action = {"action": "talk", "text": text, "language": get_settings().voice_language}
    if barge_in:
        action["bargeIn"] = True
    return action


def spell(number: str) -> str:
    """'8190…' → '8 1 9 0 …' so text-to-speech reads it digit by digit."""
    return " ".join(number)


def destination_allowed(number: str) -> bool:
    prefixes = [p.strip() for p in get_settings().allowed_destination_prefixes.split(",") if p.strip()]
    return len(number) >= 8 and (not prefixes or any(number.startswith(p) for p in prefixes))


# ── NCCO builders ───────────────────────────────────────────────────

def ivr_ncco(agent: dict, base: str, attempt: int = 1, prefix: str = "") -> list[dict]:
    """Ask the agent for the customer's number, typed on the keypad and ended with #."""
    greeting = f"Hello {agent['name']}. " if attempt == 1 else ""
    return [
        talk(f"{prefix}{greeting}Enter the customer's phone number, then press the hash key.", barge_in=True),
        {
            "action": "input",
            "type": ["dtmf"],
            "dtmf": {"maxDigits": 20, "submitOnHash": True, "timeOut": 10},
            "eventUrl": [f"{base}/api/voice/dial?agent={agent['id']}&attempt={attempt}"],
        },
    ]


def customer_ncco(number: str, announce: str = "") -> list[dict]:
    """Connect to the customer; they see the call center number. `announce`: digits to read back first."""
    ncco = [talk(f"Calling {spell(announce)}.")] if announce else []
    ncco.append({
        "action": "connect",
        "from": get_store().center_number,
        "endpoint": [{"type": "phone", "number": number}],
    })
    return ncco


def agent_app_ncco(agent: dict, caller: str, base: str) -> list[dict]:
    """Ring the agent's browser. `from` is the customer, so the agent sees who is calling."""
    return [
        talk(f"Thank you for calling. Connecting you to {agent['name']}."),
        {
            "action": "connect",
            "from": caller,
            "timeout": get_settings().agent_ring_seconds,
            "eventType": "synchronous",
            "eventUrl": [f"{base}/api/voice/agent-fallback?agent={agent['id']}&stage=app"],
            "endpoint": [{"type": "app", "user": agent["username"]}],
        },
    ]


def agent_phone_ncco(agent: dict, base: str, intro: str) -> list[dict]:
    """Ring the agent's own phone, from the call center number (a caller ID we own)."""
    return [
        talk(intro),
        {
            "action": "connect",
            "from": get_store().center_number,
            "timeout": 30,
            "eventType": "synchronous",
            "eventUrl": [f"{base}/api/voice/agent-fallback?agent={agent['id']}&stage=phone"],
            "endpoint": [{"type": "phone", "number": agent["phone"]}],
        },
    ]


NO_AGENT = "Sorry, no agent is available right now. Please call again later. Goodbye."


# ── Routing ─────────────────────────────────────────────────────────

def candidates(caller: str) -> list[tuple[dict, str]]:
    """Agents for this caller, in order, with why: rule, default agent, then everyone online."""
    store = get_store()
    found: list[tuple[dict, str]] = []
    rule = store.rule_for(caller)
    if rule and rule["agent_id"] in store.agents:
        found.append((store.agents[rule["agent_id"]], "routing rule"))
    if store.default_agent_id in store.agents:
        found.append((store.agents[store.default_agent_id], "default agent"))
    found += [(a, "first agent online") for a in store.agents.values() if store.presence_of(a["id"]) == "available"]
    seen: set[str] = set()
    return [(a, why) for a, why in found if not (a["id"] in seen or seen.add(a["id"]))]


def route_customer(conv: str, caller: str, base: str) -> list[dict]:
    """The first candidate who can be reached: in the browser if available, else on their phone."""
    store = get_store()
    call = store.calls[conv]
    for agent, reason in candidates(caller):
        presence = store.presence_of(agent["id"])
        if presence == "available":
            call.update(agent_id=agent["id"], route=reason, target="app")
            store.log(conv, f"Routed to {agent['name']} ({reason}): ringing the browser")
            return agent_app_ncco(agent, caller, base)
        if agent["phone"]:
            call.update(agent_id=agent["id"], route=reason, target="phone")
            store.log(conv, f"Routed to {agent['name']} ({reason}): {presence} in the app, ringing their phone")
            return agent_phone_ncco(agent, base, f"Thank you for calling. Connecting you to {agent['name']}.")
        store.log(conv, f"Skipped {agent['name']} ({reason}): {presence} and no phone")
    call["route"] = "no agent"
    store.log(conv, "No agent to route to")
    return [talk(NO_AGENT)]


# ── Webhooks ────────────────────────────────────────────────────────

async def _json(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return dict(request.query_params)


@router.api_route("/answer", methods=["GET", "POST"])
async def answer(request: Request):
    p = await _json(request)
    log.info("answer webhook: %s", json.dumps(p))
    store = get_store()
    base = webhook_base(request)
    conv = p.get("conversation_uuid") or p.get("uuid") or ""
    leg = p.get("uuid")

    if not store.center_number:
        return [talk("This call center has no number configured yet. Goodbye.")]

    # ── In-app call from an agent's browser ──
    if p.get("from_user"):
        agent = store.agent_by_username(p["from_user"])
        custom = p.get("custom_data") or {}
        if isinstance(custom, str):  # Vonage sends the serverCall context as a JSON string
            try:
                custom = json.loads(custom)
            except ValueError:
                custom = {}
        if not isinstance(custom, dict):
            custom = {}
        if not agent:
            return [talk("This app user is not a registered agent. Goodbye.")]
        target = normalize_number(custom.get("to") or p.get("to"))
        if custom.get("mode") == "direct" and target:
            store.new_call(conv, kind="direct", channel="app", leg_uuid=leg, agent_id=agent["id"],
                           **{"from": agent["username"], "to": target})
            if not destination_allowed(target):
                store.log(conv, f"Blocked: +{target} is not an allowed destination")
                return [talk("This number can't be called from the call center. Goodbye.")]
            store.log(conv, f"{agent['name']} dials +{target} from the app, as +{store.center_number}")
            return customer_ncco(target)
        store.new_call(conv, kind="call-through", channel="app", leg_uuid=leg, agent_id=agent["id"],
                       **{"from": agent["username"], "to": None})
        store.log(conv, f"{agent['name']} calls the call center from the app: IVR")
        return ivr_ncco(agent, base)

    caller = normalize_number(p.get("from"))

    # ── An agent calls from their registered phone: call-through ──
    agent = store.agent_by_phone(caller)
    if agent:
        store.new_call(conv, kind="call-through", channel="phone", leg_uuid=leg, agent_id=agent["id"],
                       **{"from": caller, "to": None})
        store.log(conv, f"{agent['name']} calls the call center from their phone: IVR")
        return ivr_ncco(agent, base)

    # ── A customer calls the call center ──
    store.new_call(conv, kind="inbound", channel="phone", leg_uuid=leg, **{"from": caller, "to": normalize_number(p.get("to"))})
    store.log(conv, f"Incoming call from +{caller}")
    return route_customer(conv, caller, base)


@router.post("/dial")
async def dial(request: Request, agent: str, attempt: int = 1):
    """The agent's key presses from the IVR: connect to that number, or ask again."""
    p = await _json(request)
    store = get_store()
    conv = p.get("conversation_uuid") or ""
    the_agent = store.agents.get(agent)
    if not the_agent:
        return [talk("Goodbye.")]

    digits = ((p.get("dtmf") or {}).get("digits") or "").strip()
    number = normalize_number(digits)
    store.log(conv, f"Keys pressed: {digits or '(none)'}")

    if number and destination_allowed(number):
        call = store.calls.get(conv)
        if call:
            call["to"] = number
        store.log(conv, f"Connecting {the_agent['name']} to +{number}, as +{store.center_number}")
        return customer_ncco(number, announce=digits)

    problem = "That number can't be called. " if number else "No number received. "
    if attempt >= MAX_DIAL_ATTEMPTS:
        store.log(conv, "Gave up after too many attempts")
        return [talk(f"{problem}Goodbye.")]
    return ivr_ncco(the_agent, webhook_base(request), attempt + 1, prefix=problem)


@router.post("/agent-fallback")
async def agent_fallback(request: Request, agent: str, stage: str):
    """
    Events of a synchronous connect to an agent. On a failure we return the next NCCO:
    browser → agent's phone → apology. Any other status: no content, the call carries on.
    """
    p = await _json(request)
    store = get_store()
    conv = p.get("conversation_uuid") or ""
    status = p.get("status")
    the_agent = store.agents.get(agent)
    name = the_agent["name"] if the_agent else "agent"
    call = store.calls.get(conv)

    if status == "answered" and call:
        call["status"] = f"talking to {name}"
        call["target"] = stage
    store.log(conv, f"{name} ({'browser' if stage == 'app' else 'phone'}): {status}")

    if status not in FAILED:
        return Response(status_code=204)
    if stage == "app" and the_agent and the_agent["phone"]:
        store.log(conv, f"{name} didn't answer in the browser: ringing their phone")
        if call:
            call["target"] = "phone"
        return agent_phone_ncco(the_agent, webhook_base(request), "The agent is not answering. Trying another line.")
    store.log(conv, f"{name} unreachable")
    return [talk(NO_AGENT)]


@router.post("/event")
async def event(request: Request):
    """Status of every leg (callers, customers dialled out). Kept on the call they belong to."""
    p = await _json(request)
    store = get_store()
    conv = p.get("conversation_uuid")
    call = store.calls.get(conv or "")
    status = p.get("status")
    if not call or not status:
        return Response(status_code=204)

    if p.get("uuid") == call.get("leg_uuid"):
        if status in {"completed", "failed", "rejected", "busy", "timeout", "cancelled", "unanswered"}:
            call["status"] = status
            call["ended_at"] = p.get("timestamp")
            if p.get("duration"):
                call["duration"] = int(p["duration"])
        elif not call["status"].startswith("talking"):
            call["status"] = status
        store.log(conv, f"Caller leg: {status}")
    else:
        if status == "answered" and call["kind"] != "inbound":
            call["status"] = "talking to customer"
        store.log(conv, f"Leg to +{p.get('to', '?')}: {status}")
    return Response(status_code=204)
