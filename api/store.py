"""
In-memory state, with the configuration (agents, rules, settings) saved to a JSON file so it
survives restarts. Presence and calls are live data and are not saved.
"""
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from config import get_settings

PRESENCE_TTL = 30  # seconds without a heartbeat before an agent counts as offline
MAX_CALLS = 100


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_number(raw: str | None) -> str:
    """
    Any way a person writes a number → E.164 digits without '+', as Vonage sends them.
      '+81 90-1234-5678' → '819012345678'
      '090 1234 5678'    → '819012345678' (national: leading 0 → default country code)
      '0081 90…'         → '8190…'        (international prefix)
    """
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    if digits.startswith("0"):
        return get_settings().default_country_code + digits[1:]
    return digits


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "agent"


class Store:
    def __init__(self, path: str | None = None):
        self.path = Path(path or get_settings().data_file)
        self.center_number: str = ""
        self.default_agent_id: str | None = None
        self.agents: dict[str, dict] = {}
        self.rules: dict[str, dict] = {}
        self.presence: dict[str, dict] = {}  # agent_id -> {"last_seen": float, "status": "available"|"busy"}
        self.calls: dict[str, dict] = {}     # conversation_uuid -> call record
        self.load()

    # ── persistence ─────────────────────────────────────────────────

    def _read(self) -> str | None:
        bucket = get_settings().data_bucket
        if bucket:
            from google.cloud import storage
            blob = storage.Client().bucket(bucket).blob(self.path.name)
            return blob.download_as_text() if blob.exists() else None
        return self.path.read_text() if self.path.exists() else None

    def _write(self, text: str):
        bucket = get_settings().data_bucket
        if bucket:
            from google.cloud import storage
            storage.Client().bucket(bucket).blob(self.path.name).upload_from_string(text, content_type="application/json")
        else:
            self.path.write_text(text)

    def load(self):
        text = self._read()
        if not text:
            return
        data = json.loads(text)
        self.center_number = data.get("center_number", "")
        self.default_agent_id = data.get("default_agent_id")
        self.agents = {a["id"]: a for a in data.get("agents", [])}
        self.rules = {r["id"]: r for r in data.get("rules", [])}

    def save(self):
        self._write(json.dumps({
            "center_number": self.center_number,
            "default_agent_id": self.default_agent_id,
            "agents": list(self.agents.values()),
            "rules": list(self.rules.values()),
        }, indent=2))

    # ── agents ──────────────────────────────────────────────────────

    def add_agent(self, name: str, phone: str) -> dict:
        base = slugify(name)
        username, n = base, 2
        while any(a["username"] == username for a in self.agents.values()):
            username, n = f"{base}-{n}", n + 1
        agent = {"id": uuid.uuid4().hex[:8], "name": name.strip(), "username": username, "phone": normalize_number(phone)}
        self.agents[agent["id"]] = agent
        self.save()
        return agent

    def update_agent(self, agent_id: str, name: str, phone: str) -> dict:
        """Name and phone only: the username is the agent's Client SDK user and stays."""
        agent = self.agents[agent_id]
        agent.update(name=name.strip(), phone=normalize_number(phone))
        self.save()
        return agent

    def delete_agent(self, agent_id: str):
        self.agents.pop(agent_id, None)
        self.presence.pop(agent_id, None)
        self.rules = {k: r for k, r in self.rules.items() if r["agent_id"] != agent_id}
        if self.default_agent_id == agent_id:
            self.default_agent_id = None
        self.save()

    def agent_by_username(self, username: str | None) -> dict | None:
        return next((a for a in self.agents.values() if a["username"] == username), None)

    def agent_by_phone(self, number: str | None) -> dict | None:
        number = normalize_number(number)
        return next((a for a in self.agents.values() if number and a["phone"] == number), None)

    def heartbeat(self, agent_id: str, status: str = "available"):
        self.presence[agent_id] = {"last_seen": time.time(), "status": status}

    def offline(self, agent_id: str):
        self.presence.pop(agent_id, None)

    def presence_of(self, agent_id: str) -> str:
        """'available', 'busy' or 'offline'."""
        p = self.presence.get(agent_id)
        if not p or time.time() - p["last_seen"] > PRESENCE_TTL:
            return "offline"
        return p["status"]

    # ── rules ───────────────────────────────────────────────────────

    def add_rule(self, caller: str, agent_id: str) -> dict:
        caller = normalize_number(caller)
        # One rule per caller: a new mapping replaces the old one
        self.rules = {k: r for k, r in self.rules.items() if r["caller"] != caller}
        rule = {"id": uuid.uuid4().hex[:8], "caller": caller, "agent_id": agent_id}
        self.rules[rule["id"]] = rule
        self.save()
        return rule

    def delete_rule(self, rule_id: str):
        self.rules.pop(rule_id, None)
        self.save()

    def rule_for(self, caller: str) -> dict | None:
        caller = normalize_number(caller)
        return next((r for r in self.rules.values() if r["caller"] == caller), None)

    # ── calls ───────────────────────────────────────────────────────

    def new_call(self, conversation_uuid: str, **fields) -> dict:
        call = {
            "id": conversation_uuid,
            "started_at": now_iso(),
            "status": "started",
            "agent_id": None,
            "events": [],
            **fields,
        }
        self.calls[conversation_uuid] = call
        if len(self.calls) > MAX_CALLS:
            oldest = sorted(self.calls.values(), key=lambda c: c["started_at"])[0]
            self.calls.pop(oldest["id"], None)
        return call

    def log(self, conversation_uuid: str | None, text: str, data: dict | None = None):
        call = self.calls.get(conversation_uuid or "")
        if call is not None:
            call["events"].append({"at": now_iso(), "text": text, **({"data": data} if data else {})})


_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store
