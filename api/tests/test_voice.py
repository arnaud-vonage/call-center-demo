import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.update({
    "WEBHOOK_BASE_URL": "https://cc.example.com",
    "DEMO_PASSWORD": "",
    "DEFAULT_COUNTRY_CODE": "81",
    "ALLOWED_DESTINATION_PREFIXES": "81",
})

import pytest
from fastapi.testclient import TestClient

import store as store_module
from main import app
from store import Store, normalize_number

CENTER = "81355550100"
CUSTOMER = "819011112222"
client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_store(tmp_path):
    s = Store(str(tmp_path / "data.json"))
    s.center_number = CENTER
    store_module._store = s
    yield s


@pytest.fixture
def alice(fresh_store):
    return fresh_store.add_agent("Alice Smith", "090-3333-4444")


@pytest.fixture
def bob(fresh_store):
    return fresh_store.add_agent("Bob", "")


def answer(**payload):
    payload.setdefault("uuid", "leg-1")
    payload.setdefault("conversation_uuid", "CON-1")
    resp = client.post("/api/voice/answer", json=payload)
    assert resp.status_code == 200
    return resp.json()


def connect_of(ncco):
    return next(a for a in ncco if a["action"] == "connect")


def test_normalize_number():
    assert normalize_number("+81 90-1234-5678") == "819012345678"
    assert normalize_number("090 1234 5678") == "819012345678"
    assert normalize_number("0081 90 1234 5678") == "819012345678"
    assert normalize_number("819012345678") == "819012345678"


def test_agent_gets_slug_username(alice, fresh_store):
    assert alice["username"] == "alice-smith"
    assert alice["phone"] == "819033334444"
    assert fresh_store.add_agent("Alice Smith", "")["username"] == "alice-smith-2"


def test_rule_routes_to_online_agent_in_browser(fresh_store, alice, bob):
    fresh_store.add_rule("+81 90 1111 2222", bob["id"])
    fresh_store.heartbeat(bob["id"])
    ncco = answer(**{"from": CUSTOMER, "to": CENTER})
    c = connect_of(ncco)
    assert c["endpoint"] == [{"type": "app", "user": "bob"}]
    assert c["from"] == CUSTOMER  # the agent sees the customer's number
    assert c["eventType"] == "synchronous"
    assert fresh_store.calls["CON-1"]["route"] == "routing rule"


def test_offline_agent_gets_phone_from_center_number(fresh_store, alice):
    fresh_store.add_rule(CUSTOMER, alice["id"])
    c = connect_of(answer(**{"from": CUSTOMER, "to": CENTER}))
    assert c["endpoint"] == [{"type": "phone", "number": "819033334444"}]
    assert c["from"] == CENTER


def test_unmapped_caller_goes_to_default_agent(fresh_store, alice, bob):
    fresh_store.default_agent_id = alice["id"]
    fresh_store.heartbeat(alice["id"])
    c = connect_of(answer(**{"from": CUSTOMER, "to": CENTER}))
    assert c["endpoint"][0]["user"] == "alice-smith"
    assert fresh_store.calls["CON-1"]["route"] == "default agent"


def test_unmapped_caller_without_default_goes_to_first_online(fresh_store, alice, bob):
    fresh_store.heartbeat(bob["id"])
    c = connect_of(answer(**{"from": CUSTOMER, "to": CENTER}))
    assert c["endpoint"][0]["user"] == "bob"
    assert fresh_store.calls["CON-1"]["route"] == "first agent online"


def test_nobody_available(fresh_store, bob):
    ncco = answer(**{"from": CUSTOMER, "to": CENTER})
    assert [a["action"] for a in ncco] == ["talk"]


def test_unreachable_rule_agent_falls_through_to_default(fresh_store, alice, bob):
    fresh_store.add_rule(CUSTOMER, bob["id"])  # Bob: offline, no phone
    fresh_store.default_agent_id = alice["id"]
    c = connect_of(answer(**{"from": CUSTOMER}))
    assert c["endpoint"][0] == {"type": "phone", "number": "819033334444"}
    assert fresh_store.calls["CON-1"]["route"] == "default agent"


def test_busy_agent_falls_to_phone(fresh_store, alice):
    fresh_store.add_rule(CUSTOMER, alice["id"])
    fresh_store.heartbeat(alice["id"], "busy")
    assert connect_of(answer(**{"from": CUSTOMER}))["endpoint"][0]["type"] == "phone"


def test_browser_not_answering_falls_back_to_phone_then_apology(fresh_store, alice):
    fresh_store.add_rule(CUSTOMER, alice["id"])
    fresh_store.heartbeat(alice["id"])
    answer(**{"from": CUSTOMER})

    ringing = client.post(f"/api/voice/agent-fallback?agent={alice['id']}&stage=app",
                          json={"status": "ringing", "conversation_uuid": "CON-1"})
    assert ringing.status_code == 204

    to_phone = client.post(f"/api/voice/agent-fallback?agent={alice['id']}&stage=app",
                           json={"status": "timeout", "conversation_uuid": "CON-1"}).json()
    assert connect_of(to_phone)["endpoint"][0] == {"type": "phone", "number": "819033334444"}

    apology = client.post(f"/api/voice/agent-fallback?agent={alice['id']}&stage=phone",
                          json={"status": "unanswered", "conversation_uuid": "CON-1"}).json()
    assert [a["action"] for a in apology] == ["talk"]


def test_agent_phone_gets_call_through_ivr(fresh_store, alice):
    ncco = answer(**{"from": "819033334444", "to": CENTER})
    assert ncco[-1]["action"] == "input"
    assert ncco[-1]["dtmf"]["submitOnHash"] is True
    assert fresh_store.calls["CON-1"]["kind"] == "call-through"


def test_ivr_dials_customer_as_center_number(fresh_store, alice):
    answer(**{"from": "819033334444"})
    ncco = client.post(f"/api/voice/dial?agent={alice['id']}&attempt=1",
                       json={"dtmf": {"digits": "09011112222"}, "conversation_uuid": "CON-1"}).json()
    c = connect_of(ncco)
    assert c["endpoint"] == [{"type": "phone", "number": CUSTOMER}]
    assert c["from"] == CENTER
    assert ncco[0]["text"] == "Calling 0 9 0 1 1 1 1 2 2 2 2."  # read back as typed
    assert fresh_store.calls["CON-1"]["to"] == CUSTOMER


def test_ivr_reprompts_then_gives_up(fresh_store, alice):
    url = f"/api/voice/dial?agent={alice['id']}"
    again = client.post(url + "&attempt=1", json={"dtmf": {"digits": ""}}).json()
    assert again[-1]["action"] == "input" and "attempt=2" in again[-1]["eventUrl"][0]
    blocked = client.post(url + "&attempt=2", json={"dtmf": {"digits": "14155550100"}}).json()
    assert "can't be called" in blocked[0]["text"]
    done = client.post(url + "&attempt=3", json={"dtmf": {"digits": ""}}).json()
    assert [a["action"] for a in done] == ["talk"]


def test_in_app_ivr_and_direct_dial(fresh_store, bob):
    ivr = answer(from_user="bob", custom_data={"mode": "ivr"})
    assert ivr[-1]["action"] == "input"

    direct = answer(from_user="bob", to=CUSTOMER, custom_data={"mode": "direct", "to": "+819011112222"},
                    conversation_uuid="CON-2")
    c = connect_of(direct)
    assert c["endpoint"][0]["number"] == CUSTOMER and c["from"] == CENTER


def test_in_app_direct_dial_blocks_other_countries(fresh_store, bob):
    ncco = answer(from_user="bob", custom_data={"mode": "direct", "to": "+14155550100"})
    assert [a["action"] for a in ncco] == ["talk"]


def test_events_update_call_status(fresh_store, alice):
    answer(**{"from": "819033334444"})
    client.post("/api/voice/event", json={"uuid": "leg-1", "conversation_uuid": "CON-1", "status": "answered"})
    client.post("/api/voice/event", json={"uuid": "leg-2", "conversation_uuid": "CON-1", "status": "answered", "to": CUSTOMER})
    assert fresh_store.calls["CON-1"]["status"] == "talking to customer"
    client.post("/api/voice/event", json={"uuid": "leg-1", "conversation_uuid": "CON-1", "status": "completed", "duration": "42"})
    assert fresh_store.calls["CON-1"]["status"] == "completed"
    assert fresh_store.calls["CON-1"]["duration"] == 42


def test_console_requires_password_when_set(monkeypatch):
    from config import get_settings
    monkeypatch.setattr(get_settings(), "demo_password", "s3cret")
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", headers={"X-Demo-Password": "s3cret"}).status_code == 200


def test_custom_data_as_json_string(fresh_store, bob):
    """What Vonage actually sends: the serverCall context as a JSON string."""
    ncco = answer(from_user="bob", to=CUSTOMER, custom_data='{"mode": "direct", "to": "09011112222"}')
    c = connect_of(ncco)
    assert c["endpoint"][0]["number"] == CUSTOMER and c["from"] == CENTER


def test_edit_agent_phone_enables_call_through(fresh_store, bob):
    resp = client.put(f"/api/agents/{bob['id']}", json={"name": "Bob B", "phone": "070 8412 0000"})
    assert resp.status_code == 200
    assert resp.json()["username"] == "bob" and resp.json()["phone"] == "817084120000"
    ncco = answer(**{"from": "817084120000"})
    assert ncco[-1]["action"] == "input"  # recognised as an agent: IVR


def test_edit_agent_rejects_someone_elses_phone(fresh_store, alice, bob):
    resp = client.put(f"/api/agents/{bob['id']}", json={"name": "Bob", "phone": "+81 90 3333 4444"})
    assert resp.status_code == 400
