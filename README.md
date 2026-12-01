# Vonage Call Center demo

A small call center on the Vonage Voice API and Client SDK, on a Vonage application with the Voice capability.

- **One call center number.** Customers dial it, and agents' outbound calls show it as caller ID.
- **Inbound routing.** A caller is routed to the first agent who can be reached, in this order:
  1. the agent in the routing rule for the caller's number
  2. the default agent
  3. any agent online
  4. if nobody can be reached, the caller hears "no agent available".

  The agent's **browser** rings first (in-app, WebRTC). If the agent is offline or busy, or doesn't
  answer within `AGENT_RING_SECONDS`, the call moves to the agent's **own phone**.
- **In-app outbound.** An agent dials a customer from the browser, and the customer sees the call
  center number.
- **Call-through with DTMF.** An agent calls the call center, either from their registered phone or
  from the browser. The IVR recognises them, asks for the customer's number (keyed in, ending with
  `#`), then connects them to the customer, showing the call center number.

```
customer ──PSTN──▶ call center number ──answer webhook──▶ rule / default / online agent
                                                            ├─ connect → app user (browser)   ┐ synchronous
                                                            └─ connect → agent's phone        ┘ fallback
agent phone / browser ──▶ call center ──▶ IVR (input dtmf, submitOnHash) ──▶ connect → customer
browser (serverCall {mode: direct, to}) ─────────────────────────────────────▶ connect → customer
```

## Layout

| Path | What |
|---|---|
| `api/voice.py` | Voice webhooks: `/answer` decides the call type, `/dial` (IVR keys), `/agent-fallback` (synchronous connect: browser → phone → apology), `/event` |
| `api/console.py` | Console API for the page: agents, rules, default agent, number setup, Client SDK JWTs, presence |
| `api/store.py` | In-memory state. Agents, rules and settings are saved to `data.json` |
| `api/vonage_api.py` | JWTs, Users API, Numbers API, Applications API |
| `web/` | Vite + TypeScript page with Vivid components and `@vonage/client-sdk` |

## Run it

```sh
# API
cd api
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # already filled in on this machine
.venv/bin/uvicorn main:app --port 8000 --reload

# Web: build once and FastAPI serves it on :8000 ...
cd web && npm install && npm run build
# ... or run the dev server on :5173 (it proxies /api to :8000)
npm run dev

# Public URL for the Vonage webhooks
cloudflared tunnel --url http://localhost:8000     # or: ngrok http 8000
```

Put the tunnel URL in `api/.env` as `WEBHOOK_BASE_URL` and restart the API. Then open the page
through the tunnel (the browser needs https for the microphone) and enter `DEMO_PASSWORD` from `api/.env`.

### First-time setup (in the page)

1. **Routing → Call center number.** Pick a number and click **Use as call center number**. This links the
   number to the application and points the application's answer and event URLs at `WEBHOOK_BASE_URL`.
   A dialog shows what changes first. Run it again whenever the tunnel URL changes.
2. **Routing → Agents.** Add agents. The phone number is optional: it's used for the phone fallback,
   and calling the call center from it opens the call-through IVR. Each agent becomes a Client SDK user.
3. **Routing → Rules.** Map caller numbers to agents, and pick a default agent with the radio button.
4. **Agent desk.** Go online as an agent. Calls routed to that agent now ring in the browser.

## Notes

- Numbers can be typed in any format: `+81 90-1234-5678`, `090 1234 5678` and `0081…` all become
  `819012345678`. A leading `0` takes `DEFAULT_COUNTRY_CODE`.
- Outbound calls (in-app and call-through) only go to `ALLOWED_DESTINATION_PREFIXES` (default `81`),
  against toll fraud. The call-through IVR trusts the caller ID of an agent's phone, so keep that list tight.
- Presence comes from a heartbeat every 10 s. An agent counts as offline 30 s after the last one, and
  while on a call they show as busy. A busy browser declines new invites, so those calls go to the phone.
- On a phone fallback, the agent's phone shows the call center number, not the customer's: in Japan,
  caller ID must be a number you own.
- Tests: `cd api && .venv/bin/python -m pytest -q`

## Deployment (Cloud Run)

One container runs the built page plus the API and webhooks (see `Dockerfile`). Set
`WEBHOOK_BASE_URL` to the service URL once it's deployed.

- Agents, rules and the call center number: `gs://<DATA_BUCKET>/data.json`
- Secrets (Secret Manager): `call-center-private-key` (mounted at `/secrets/private.key`),
  `call-center-api-secret`, `call-center-demo-password`
- `--max-instances=1`: presence and live calls are in memory

First deployment (the secrets must exist in Secret Manager; the service account needs access to
them and to the bucket):

```sh
gcloud run deploy call-center --source . --project=<PROJECT_ID> --region=<REGION> \
  --allow-unauthenticated --max-instances=1 \
  --set-env-vars=VONAGE_API_KEY=<KEY>,VONAGE_APPLICATION_ID=<APP_ID>,VONAGE_PRIVATE_KEY_PATH=/secrets/private.key,DATA_BUCKET=<DATA_BUCKET>,WEBHOOK_BASE_URL=<SERVICE_URL> \
  --set-secrets=/secrets/private.key=call-center-private-key:latest,VONAGE_API_SECRET=call-center-api-secret:latest,DEMO_PASSWORD=call-center-demo-password:latest
```

`WEBHOOK_BASE_URL` is only known after the first deploy: update it with
`gcloud run services update call-center --update-env-vars=WEBHOOK_BASE_URL=<SERVICE_URL>`.

Redeploy after a change:

```sh
gcloud run deploy call-center --source . --project=<PROJECT_ID> --region=<REGION>
```

Environment variables and secrets carry over from the previous revision. The application's voice
webhooks point at the Cloud Run URL. To develop locally again, run the tunnel and use
**Use as call center number** in the local page; it points them back at the tunnel.
