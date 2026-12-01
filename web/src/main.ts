import './vivid';
import './styles.css';
import { html, nothing, render } from 'lit-html';
import {
  api, formatNumber, password, Unauthorized,
  type Agent, type CallRecord, type NumbersInfo, type Presence, type State,
} from './api';
import { Phone, type DialMode } from './phone';

type Tab = 'desk' | 'routing' | 'calls';

const ui = {
  tab: (localStorage.getItem('cc-tab') as Tab) || 'desk',
  state: null as State | null,
  calls: [] as CallRecord[],
  numbers: null as NumbersInfo | null,
  needPassword: false,
  passwordInput: '',
  error: null as string | null,
  notice: null as string | null,

  // Agent desk
  me: null as Agent | null,
  pickAgentId: localStorage.getItem('cc-agent') ?? '',
  goingOnline: false,
  dialMode: 'direct' as DialMode,
  dialValue: '',

  // Routing
  newAgentName: '',
  newAgentPhone: '',
  editing: null as { id: string; name: string; phone: string } | null,
  newRuleCaller: '',
  newRuleAgent: '',
  setupPick: '',
  confirmSetup: false,
  setupLink: true,
  settingUp: false,

  expandedCall: null as string | null,
};

const phone = new Phone(
  () => {
    if (phone.call) ui.dialValue = phone.call.keys;
    sendHeartbeat();
    draw();
  },
  (message) => flash(message, true),
);

// ── helpers ──────────────────────────────────────────────────────────

let flashTimer = 0;
function flash(message: string, isError = false) {
  ui.error = isError ? message : null;
  ui.notice = isError ? null : message;
  clearTimeout(flashTimer);
  flashTimer = window.setTimeout(() => { ui.error = ui.notice = null; draw(); }, isError ? 8000 : 4000);
  draw();
}

async function run<T>(action: () => Promise<T>, success?: string): Promise<T | undefined> {
  try {
    const result = await action();
    if (success) flash(success);
    return result;
  } catch (e) {
    if (e instanceof Unauthorized) { ui.needPassword = true; draw(); return; }
    flash((e as Error).message, true);
  }
}

const value = (e: Event) => (e.target as HTMLInputElement).value;
const agentName = (id: string | null | undefined) => ui.state?.agents.find((a) => a.id === id)?.name ?? '—';

const PRESENCE: Record<Presence, { text: string; connotation: string }> = {
  available: { text: 'Available', connotation: 'success' },
  busy: { text: 'On a call', connotation: 'warning' },
  offline: { text: 'Offline', connotation: 'neutral' },
};

function presenceBadge(p: Presence) {
  return html`<vwc-badge text=${PRESENCE[p].text} connotation=${PRESENCE[p].connotation} appearance="subtle" shape="pill"></vwc-badge>`;
}

function elapsed(since: number) {
  const s = Math.max(0, Math.floor((Date.now() - since) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// ── data refresh ─────────────────────────────────────────────────────

async function refresh() {
  try {
    const [state, calls] = await Promise.all([api.state(), api.calls()]);
    ui.state = state;
    ui.calls = calls;
    ui.needPassword = false;
    if (ui.me) ui.me = state.agents.find((a) => a.id === ui.me!.id) ?? null;
    // Selections may point at an agent that was deleted (or remembered from an earlier session)
    const exists = (id: string) => state.agents.some((a) => a.id === id);
    if (!exists(ui.pickAgentId)) ui.pickAgentId = state.agents[0]?.id ?? '';
    if (!exists(ui.newRuleAgent)) ui.newRuleAgent = state.agents[0]?.id ?? '';
  } catch (e) {
    if (e instanceof Unauthorized) ui.needPassword = true;
  }
  draw();
}

async function loadNumbers() {
  const info = await run(() => api.numbers());
  if (info) {
    ui.numbers = info;
    ui.setupPick ||= ui.state?.center_number || info.numbers.find((n) => n.country === 'JP')?.msisdn || info.numbers[0]?.msisdn || '';
    draw();
  }
}

function sendHeartbeat() {
  if (ui.me) api.heartbeat(ui.me.id, phone.busy ? 'busy' : 'available').catch(() => {});
}

// ── agent desk actions ───────────────────────────────────────────────

async function goOnline() {
  if (!ui.pickAgentId) return;
  ui.goingOnline = true;
  draw();
  const session = await run(() => api.session(ui.pickAgentId));
  if (session) {
    try {
      await phone.start(session.token, session.region);
      ui.me = session.agent;
      localStorage.setItem('cc-agent', session.agent.id);
      flash(`You're online as ${session.agent.name}. Calls routed to you ring here.`);
    } catch (e: any) {
      api.offline(ui.pickAgentId).catch(() => {});
      flash(`Could not start the voice session: ${e?.message ?? e}`, true);
    }
  }
  ui.goingOnline = false;
  refresh();
}

async function goOffline() {
  const me = ui.me;
  ui.me = null;
  await phone.stop();
  if (me) await api.offline(me.id).catch(() => {});
  refresh();
}

function onDialInput(e: Event) {
  const next = value(e);
  if (phone.call?.status === 'active') {
    // Keys pressed during a call are DTMF tones: send only what was just added
    const added = next.startsWith(ui.dialValue) ? next.slice(ui.dialValue.length) : '';
    ui.dialValue = next;
    if (added) phone.sendDtmf(added);
    return;
  }
  ui.dialValue = next;
}

function onDial() {
  if (ui.dialMode === 'direct' && !ui.dialValue.trim()) {
    flash('Type the customer number first', true);
    return;
  }
  pendingIvrNumber = ui.dialMode === 'ivr' ? ui.dialValue.trim() : '';
  phone.dial(ui.dialMode, ui.dialValue.trim());
  ui.dialValue = '';
}

/** In IVR mode the agent may type the customer number before calling, then send it in one go. */
let pendingIvrNumber = '';
function sendPendingNumber() {
  const digits = pendingIvrNumber.replace(/[^\d*]/g, '');
  if (!digits) return;
  pendingIvrNumber = '';
  phone.sendDtmf(digits + '#');
}

// ── routing actions ──────────────────────────────────────────────────

async function addAgent() {
  const name = ui.newAgentName.trim();
  if (!name) return;
  if (await run(() => api.addAgent(name, ui.newAgentPhone), `Agent ${name} added`)) {
    ui.newAgentName = ui.newAgentPhone = '';
    refresh();
  }
}

async function saveAgent() {
  const e = ui.editing;
  if (!e || !e.name.trim()) return;
  if (await run(() => api.updateAgent(e.id, e.name, e.phone), `${e.name.trim()} saved`)) {
    ui.editing = null;
    if (ui.me?.id === e.id) ui.me = { ...ui.me, name: e.name.trim() };
    refresh();
  }
}

async function addRule() {
  if (!ui.newRuleCaller.trim() || !ui.newRuleAgent) return;
  if (await run(() => api.addRule(ui.newRuleCaller, ui.newRuleAgent), 'Rule saved')) {
    ui.newRuleCaller = '';
    refresh();
  }
}

async function applySetup() {
  const n = ui.numbers?.numbers.find((x) => x.msisdn === ui.setupPick);
  if (!n) return;
  ui.confirmSetup = false;
  ui.settingUp = true;
  draw();
  const result = await run(() => api.setup(n.msisdn, n.country, ui.setupLink));
  ui.settingUp = false;
  if (result) {
    if (result.changed_capabilities.length) {
      flash(`Webhooks updated, but these capabilities changed too: ${result.changed_capabilities.join(', ')}. Check the application in the dashboard.`, true);
    } else {
      flash(`${formatNumber(result.center_number)} is the call center number. Webhooks → ${result.answer_url}`);
    }
    await refresh();
    loadNumbers();
  }
  draw();
}

// ── views ────────────────────────────────────────────────────────────

function header() {
  const s = ui.state;
  return html`
    <header class="topbar">
      <div class="brand">
        <svg class="logo" viewBox="0 0 24 24" aria-hidden="true"><path fill-rule="evenodd" d="M0 1.7002H4.73983L9.27904 11.6842L7.03024 16.9287C6.98016 17.0456 6.81322 17.0467 6.76158 16.9303L0 1.7002ZM10.9389 19.7156C11.912 18.1945 19.1767 1.7002 19.1767 1.7002H24C24 1.7002 16.8585 17.9334 16.0044 19.496C15.2529 20.8707 13.8968 22.4274 12.0164 22.4274H7.6756C7.66096 22.4274 7.64904 22.4156 7.64904 22.4011C7.64904 22.3881 7.65856 22.3771 7.67142 22.3752C9.05842 22.1589 9.80795 21.4839 10.9389 19.7156Z" /></svg>
        <span class="wordmark"><b>VONAGE</b></span>
        <span class="product">Call Center</span>
        <span class="tag">Voice API demo</span>
      </div>
      <div class="topbar-right">
        ${s?.center_number
          ? html`<span class="center-number"><vwc-icon name="call-line"></vwc-icon>${formatNumber(s.center_number)}</span>`
          : html`<span class="center-number missing">No call center number</span>`}
        ${ui.me ? html`<span class="me">${ui.me.name} ${presenceBadge(phone.busy ? 'busy' : 'available')}</span>` : nothing}
      </div>
    </header>`;
}

function tabs() {
  const tab = (id: Tab, label: string, icon: string) => html`
    <button role="tab" class="tab" aria-selected=${ui.tab === id} @click=${() => {
      ui.tab = id;
      localStorage.setItem('cc-tab', id);
      if (id === 'routing' && !ui.numbers) loadNumbers();
      draw();
    }}><vwc-icon name=${icon}></vwc-icon>${label}</button>`;
  return html`
    <nav class="tabs" role="tablist">
      ${tab('desk', 'Agent desk', 'headset-line')}
      ${tab('routing', 'Routing', 'transfer-line')}
      ${tab('calls', 'Live calls', 'call-line')}
      ${ui.calls.length ? html`<span class="count">${ui.calls.length}</span>` : nothing}
    </nav>`;
}

function passwordGate() {
  return html`
    <section class="card narrow">
      <h2>Demo password</h2>
      <p class="muted">This console is protected by the server's <code>DEMO_PASSWORD</code>.</p>
      <form class="row" @submit=${(e: Event) => { e.preventDefault(); password.set(ui.passwordInput); refresh(); }}>
        <vwc-text-field type="password" label="Password" .value=${ui.passwordInput}
          @input=${(e: Event) => (ui.passwordInput = value(e))}></vwc-text-field>
        <vwc-button type="submit" label="Unlock" appearance="filled" connotation="cta"></vwc-button>
      </form>
    </section>`;
}

function desk() {
  const s = ui.state;
  if (!s) return nothing;
  if (!s.agents.length) {
    return html`<section class="card"><vwc-empty-state headline="No agents yet" icon="user-line">
      Add agents in the Routing tab, then come back here to go online as one of them.
      <vwc-button slot="action-items" label="Open Routing" appearance="filled" connotation="cta"
        @click=${() => { ui.tab = 'routing'; loadNumbers(); draw(); }}></vwc-button>
    </vwc-empty-state></section>`;
  }

  if (!ui.me) {
    return html`
      <section class="card narrow">
        <h2>Go online as an agent</h2>
        <p class="muted">Your browser becomes the agent's phone (Vonage Client SDK). Customers routed to this agent
          ring here first; if you don't answer within the ring time, the call moves to the agent's own phone.</p>
        <div class="row">
          <vwc-select label="Agent" .value=${ui.pickAgentId} @change=${(e: Event) => (ui.pickAgentId = value(e))}>
            ${s.agents.map((a) => html`<vwc-option value=${a.id} text=${a.name} ?selected=${a.id === ui.pickAgentId}></vwc-option>`)}
          </vwc-select>
          <vwc-button label="Go online" icon="headset-line" appearance="filled" connotation="cta"
            ?pending=${ui.goingOnline} @click=${goOnline}></vwc-button>
        </div>
        ${!s.center_number ? html`<vwc-note connotation="warning" icon="warning-line" headline="No call center number">
          Pick one in the Routing tab: in-app calls go out with it as caller ID.</vwc-note>` : nothing}
      </section>`;
  }

  const call = phone.call;
  const invite = phone.invite;
  return html`
    <div class="desk">
      <section class="card phone-card">
        <div class="phone-head">
          <div>
            <h2>${ui.me.name}</h2>
            <span class="muted">App user <code>${ui.me.username}</code>${ui.me.phone ? html` · phone ${formatNumber(ui.me.phone)}` : nothing}</span>
          </div>
          <vwc-button label="Go offline" icon="exit-line" appearance="outlined" size="condensed" @click=${goOffline}></vwc-button>
        </div>

        ${invite ? html`
          <div class="incoming">
            <div class="pulse"><vwc-icon name="call-line"></vwc-icon></div>
            <div class="incoming-text">
              <span class="eyebrow">Incoming call</span>
              <strong>${formatNumber(invite.from) || 'Unknown caller'}</strong>
            </div>
            <vwc-button label="Answer" icon="call-line" appearance="filled" connotation="success" @click=${() => phone.answer()}></vwc-button>
            <vwc-button label="Decline" icon="end-call-line" appearance="filled" connotation="alert" @click=${() => phone.reject()}></vwc-button>
          </div>` : nothing}

        ${call ? html`
          <div class="in-call">
            <span class="eyebrow">${call.direction === 'in' ? 'Customer call' : call.mode === 'ivr' ? 'Call-through (IVR)' : 'Outbound via call center'}</span>
            <strong class="peer">${formatNumber(call.peer)}</strong>
            <span class="muted">${call.status === 'active' ? elapsed(call.startedAt) : call.status === 'ringing' ? 'Ringing…' : 'Connecting…'}</span>
            <div class="row center">
              <vwc-button label=${call.muted ? 'Unmute' : 'Mute'} icon=${call.muted ? 'mic-mute-line' : 'microphone-line'}
                appearance="outlined" size="condensed" ?disabled=${call.status === 'connecting'} @click=${() => phone.toggleMute()}></vwc-button>
              ${call.mode === 'ivr' && pendingIvrNumber && call.status === 'active' ? html`
                <vwc-button label="Send ${pendingIvrNumber} #" icon="transfer-line" appearance="filled" connotation="cta"
                  size="condensed" @click=${sendPendingNumber}></vwc-button>` : nothing}
            </div>
            ${call.mode === 'ivr' ? html`<p class="hint">When the IVR asks, key in the customer's number and press <kbd>#</kbd>.
              Every key is sent as a DTMF tone.</p>` : nothing}
          </div>` : html`
          <div class="mode">
            <span class="eyebrow">Call a customer through ${formatNumber(ui.state?.center_number) || 'the call center'}</span>
            <vwc-radio-group .value=${ui.dialMode} @change=${(e: Event) => { ui.dialMode = value(e) as DialMode; draw(); }}>
              <vwc-radio value="direct" label="Direct, in-app" ?checked=${ui.dialMode === 'direct'}></vwc-radio>
              <vwc-radio value="ivr" label="Through the IVR (DTMF)" ?checked=${ui.dialMode === 'ivr'}></vwc-radio>
            </vwc-radio-group>
            <p class="hint">${ui.dialMode === 'direct'
              ? 'The number goes to the answer webhook, which connects the customer with the call center number as caller ID.'
              : 'You call the call center IVR, then key in the customer number as DTMF. Type it here first to send it in one go.'}</p>
          </div>`}

        <vwc-dial-pad class="pad"
          .value=${ui.dialValue}
          ?call-active=${!!call}
          ?pending=${call?.status === 'connecting'}
          placeholder=${call ? 'DTMF keys' : ui.dialMode === 'direct' ? 'Customer number' : 'Customer number (optional)'}
          call-button-label=${ui.dialMode === 'ivr' ? 'Call the IVR' : 'Call'}
          @input=${onDialInput}
          @dial=${onDial}
          @end-call=${() => phone.hangup()}></vwc-dial-pad>
      </section>

      <section class="card">
        <h3>My recent calls</h3>
        ${callList(ui.calls.filter((c) => c.agent_id === ui.me!.id).slice(0, 6))}
      </section>
    </div>`;
}

function routing() {
  const s = ui.state;
  if (!s) return nothing;
  const info = ui.numbers;
  const picked = info?.numbers.find((n) => n.msisdn === ui.setupPick);
  const appId = s.application_id;

  return html`
    <div class="grid">
      <section class="card span-2">
        <div class="card-head">
          <h3>Call center number</h3>
          <vwc-button label="Refresh" icon="refresh-line" appearance="ghost" size="condensed" @click=${loadNumbers}></vwc-button>
        </div>
        <p class="muted">Customers dial this number, and agents' outbound calls show it as caller ID. Linking it routes
          its inbound calls to <strong>${info?.application.name ?? 'the application'}</strong>, and points the application's
          voice webhooks at this server.</p>
        ${!info ? html`<vwc-progress-ring size="-4"></vwc-progress-ring>` : html`
          <table class="table">
            <thead><tr><th></th><th>Number</th><th>Country</th><th>Type</th><th>Linked application</th></tr></thead>
            <tbody>
              ${info.numbers.map((n) => html`
                <tr class=${n.msisdn === ui.setupPick ? 'picked' : ''} @click=${() => { ui.setupPick = n.msisdn; draw(); }}>
                  <td><input type="radio" name="number" .checked=${n.msisdn === ui.setupPick} /></td>
                  <td class="mono">${formatNumber(n.msisdn)}
                    ${n.msisdn === s.center_number ? html`<vwc-badge text="Call center" connotation="cta" appearance="subtle" shape="pill"></vwc-badge>` : nothing}</td>
                  <td>${n.country}</td>
                  <td>${n.type}</td>
                  <td>${n.app_id === appId ? html`<span class="ok">${n.app_name} (this app)</span>` : n.app_name ?? html`<span class="muted">none</span>`}</td>
                </tr>`)}
            </tbody>
          </table>
          <div class="row">
            <span class="muted small">Answer URL now: <code>${info.application.answer_url ?? 'none'}</code></span>
            <span class="spacer"></span>
            <vwc-button label="Use as call center number" icon="link-line" appearance="filled" connotation="cta"
              ?disabled=${!picked} ?pending=${ui.settingUp} @click=${() => { ui.confirmSetup = true; draw(); }}></vwc-button>
          </div>`}
      </section>

      <section class="card">
        <h3>Agents</h3>
        <table class="table">
          <thead><tr><th>Name</th><th>Phone (fallback)</th><th>Status</th><th title="Takes callers with no rule">Default</th><th></th></tr></thead>
          <tbody>
            ${s.agents.map((a) => ui.editing?.id === a.id ? html`
              <tr class="editing">
                <td colspan="5">
                  <form class="row edit" @submit=${(e: Event) => { e.preventDefault(); saveAgent(); }}
                    @keydown=${(e: KeyboardEvent) => { if (e.key === 'Escape') { ui.editing = null; draw(); } }}>
                    <vwc-text-field label="Name" .value=${ui.editing.name}
                      @input=${(e: Event) => (ui.editing!.name = value(e))}></vwc-text-field>
                    <vwc-text-field label="Phone" placeholder="070 1234 5678" .value=${ui.editing.phone}
                      @input=${(e: Event) => (ui.editing!.phone = value(e))}></vwc-text-field>
                    <vwc-button type="submit" label="Save" icon="check-line" appearance="filled" connotation="cta" size="condensed"></vwc-button>
                    <vwc-button label="Cancel" appearance="outlined" size="condensed"
                      @click=${() => { ui.editing = null; draw(); }}></vwc-button>
                  </form>
                  <p class="hint">App user <code>${a.username}</code> stays the same. Calling the call center from this phone opens the call-through IVR.</p>
                </td>
              </tr>` : html`
              <tr>
                <td><strong>${a.name}</strong><br /><span class="muted small mono">${a.username}</span></td>
                <td class="mono">${formatNumber(a.phone) || html`<span class="muted">—</span>`}</td>
                <td>${presenceBadge(a.presence)}</td>
                <td><input type="radio" name="default" .checked=${s.default_agent_id === a.id}
                  @change=${() => run(() => api.setDefaultAgent(a.id), `${a.name} takes unmapped callers`).then(refresh)} /></td>
                <td class="actions">
                  <vwc-button icon="edit-line" aria-label="Edit ${a.name}" appearance="ghost" size="condensed"
                    @click=${() => { ui.editing = { id: a.id, name: a.name, phone: a.phone ? `+${a.phone}` : '' }; draw(); }}></vwc-button>
                  <vwc-button icon="delete-line" aria-label="Delete ${a.name}" appearance="ghost" size="condensed"
                    @click=${() => confirm(`Delete ${a.name} and their rules?`) && run(() => api.deleteAgent(a.id)).then(refresh)}></vwc-button></td>
              </tr>`)}
            ${s.agents.length && s.default_agent_id ? html`<tr><td colspan="5">
              <vwc-button label="No default agent" appearance="ghost" size="condensed"
                @click=${() => run(() => api.setDefaultAgent(null)).then(refresh)}></vwc-button></td></tr>` : nothing}
          </tbody>
        </table>
        <form class="row add" @submit=${(e: Event) => { e.preventDefault(); addAgent(); }}>
          <vwc-text-field label="Name" placeholder="Aiko Tanaka" .value=${ui.newAgentName}
            @input=${(e: Event) => (ui.newAgentName = value(e))}></vwc-text-field>
          <vwc-text-field label="Phone (optional)" placeholder="090 1234 5678" .value=${ui.newAgentPhone}
            @input=${(e: Event) => (ui.newAgentPhone = value(e))}></vwc-text-field>
          <vwc-button type="submit" label="Add agent" icon="plus-line" appearance="filled" connotation="cta"></vwc-button>
        </form>
        <p class="hint">The phone is where calls go when the agent is offline or doesn't answer in the browser.
          Calling the call center <em>from</em> it opens the call-through IVR.</p>
      </section>

      <section class="card">
        <h3>Routing rules</h3>
        <table class="table">
          <thead><tr><th>Caller</th><th></th><th>Agent</th><th></th></tr></thead>
          <tbody>
            ${s.rules.map((r) => html`
              <tr>
                <td class="mono">${formatNumber(r.caller)}</td>
                <td><vwc-icon name="arrow-right-line"></vwc-icon></td>
                <td>${agentName(r.agent_id)}</td>
                <td><vwc-button icon="delete-line" aria-label="Delete rule" appearance="ghost" size="condensed"
                  @click=${() => run(() => api.deleteRule(r.id)).then(refresh)}></vwc-button></td>
              </tr>`)}
            ${!s.rules.length ? html`<tr><td colspan="4" class="muted">No rules yet: every caller goes to the default agent.</td></tr>` : nothing}
          </tbody>
        </table>
        <form class="row add" @submit=${(e: Event) => { e.preventDefault(); addRule(); }}>
          <vwc-text-field label="Caller number" placeholder="+81 90 1234 5678" .value=${ui.newRuleCaller}
            @input=${(e: Event) => (ui.newRuleCaller = value(e))}></vwc-text-field>
          <vwc-select label="Agent" .value=${ui.newRuleAgent} @change=${(e: Event) => (ui.newRuleAgent = value(e))}>
            ${s.agents.map((a) => html`<vwc-option value=${a.id} text=${a.name} ?selected=${a.id === ui.newRuleAgent}></vwc-option>`)}
          </vwc-select>
          <vwc-button type="submit" label="Add rule" icon="plus-line" appearance="filled" connotation="cta" ?disabled=${!s.agents.length}></vwc-button>
        </form>
        <ol class="order">
          <li>Rule for the caller's number</li>
          <li>Default agent${s.default_agent_id ? html` (<strong>${agentName(s.default_agent_id)}</strong>)` : ' (none)'}</li>
          <li>First agent online</li>
          <li>Otherwise: “no agent available” message</li>
        </ol>
        <p class="hint">The first agent who can be reached takes the call: an agent who is offline and has no phone is skipped.</p>
        <p class="hint">The chosen agent's browser rings first; if they're offline, busy or don't answer, their phone rings.
          Outbound calls only go to <code>+${s.allowed_destination_prefixes.split(',').join(', +')}</code>.</p>
      </section>
    </div>

    <vwc-dialog headline="Use ${formatNumber(picked?.msisdn)} as the call center number?" icon="link-line"
      .open=${ui.confirmSetup} @close=${() => { ui.confirmSetup = false; draw(); }}>
      <div slot="body" class="dialog-body">
        <p>This changes your Vonage account:</p>
        <label class="check">
          <input type="checkbox" .checked=${ui.setupLink} @change=${(e: Event) => { ui.setupLink = (e.target as HTMLInputElement).checked; draw(); }} />
          Link the number to ${info?.application.name}, so customers can call in
        </label>
        <ul>
          ${ui.setupLink ? html`<li>The number is linked to <strong>${info?.application.name}</strong>${picked?.app_id && picked.app_id !== appId
            ? html`. It is linked to <strong>${picked.app_name ?? picked.app_id}</strong> now, which stops receiving its calls.` : nothing}</li>`
            : html`<li>The number stays on <strong>${picked?.app_name ?? 'its current application'}</strong>: it is only the caller ID of
              agents' calls, and inbound calls to it don't reach the call center.</li>`}
          <li>The application's answer and event URLs become <code>${s.webhook_base_url || location.origin}/api/voice/…</code>
            (now <code>${info?.application.answer_url ?? 'none'}</code>).</li>
          <li>Only the voice webhooks change. The application's other capabilities (Verify, Messages, Network APIs,
            Video) are sent back as they are, and checked afterwards.</li>
        </ul>
      </div>
      <vwc-button slot="footer" label="Cancel" appearance="outlined" @click=${() => { ui.confirmSetup = false; draw(); }}></vwc-button>
      <vwc-button slot="footer" label=${ui.setupLink ? 'Link number' : 'Point webhooks'} appearance="filled" connotation="cta" @click=${applySetup}></vwc-button>
    </vwc-dialog>`;
}

const KIND: Record<CallRecord['kind'], { text: string; connotation: string; icon: string }> = {
  inbound: { text: 'Inbound', connotation: 'information', icon: 'call-line' },
  'call-through': { text: 'Call-through IVR', connotation: 'cta', icon: 'transfer-line' },
  direct: { text: 'In-app outbound', connotation: 'success', icon: 'headset-line' },
};

function callList(calls: CallRecord[]) {
  if (!calls.length) return html`<p class="muted">No calls yet.</p>`;
  return html`<ul class="calls">
    ${calls.map((c) => {
      const k = KIND[c.kind];
      const open = ui.expandedCall === c.id;
      const ended = ['completed', 'failed', 'rejected', 'busy', 'timeout', 'cancelled', 'unanswered'].includes(c.status);
      return html`
        <li class=${open ? 'open' : ''}>
          <button class="call-row" @click=${() => { ui.expandedCall = open ? null : c.id; draw(); }}>
            <vwc-badge text=${k.text} icon=${k.icon} connotation=${k.connotation} appearance="subtle"></vwc-badge>
            <span class="mono">${formatNumber(c.from)}</span>
            <vwc-icon name="arrow-right-line" class="muted"></vwc-icon>
            <span class="mono">${c.kind === 'inbound' ? agentName(c.agent_id) : formatNumber(c.to) || '…'}</span>
            <span class="spacer"></span>
            ${c.route ? html`<span class="muted small">${c.route}${c.target ? ` → ${c.target === 'app' ? 'browser' : 'phone'}` : ''}</span>` : nothing}
            <vwc-badge text=${c.status}${c.duration ? ` · ${c.duration}s` : ''} connotation=${ended ? 'neutral' : 'success'}
              appearance=${ended ? 'subtle' : 'filled'} shape="pill"></vwc-badge>
            <span class="muted small">${new Date(c.started_at).toLocaleTimeString()}</span>
          </button>
          ${open ? html`<ol class="timeline">
            ${c.events.map((e) => html`<li><span class="muted small mono">${new Date(e.at).toLocaleTimeString()}</span> ${e.text}</li>`)}
          </ol>` : nothing}
        </li>`;
    })}
  </ul>`;
}

function calls() {
  return html`
    <section class="card">
      <div class="card-head">
        <h3>Live calls</h3>
        <span class="muted small">Every call into the application, with the routing decision and the webhooks' story</span>
      </div>
      ${callList(ui.calls)}
    </section>`;
}

function draw() {
  render(html`
    ${header()}
    <main class="page">
      ${ui.error ? html`<vwc-alert open connotation="alert" text=${ui.error} removable @close=${() => (ui.error = null)}></vwc-alert>` : nothing}
      ${ui.notice ? html`<vwc-alert open connotation="success" text=${ui.notice}></vwc-alert>` : nothing}
      ${ui.needPassword ? passwordGate() : html`
        ${tabs()}
        <div class="tab-body">
          ${ui.tab === 'desk' ? desk() : ui.tab === 'routing' ? routing() : calls()}
        </div>`}
    </main>`, document.getElementById('app')!);
}

// ── start ────────────────────────────────────────────────────────────

draw();
refresh().then(() => { if (ui.tab === 'routing') loadNumbers(); });
setInterval(refresh, 2500);
setInterval(sendHeartbeat, 10000);
setInterval(() => { if (phone.call?.status === 'active') draw(); }, 1000); // call timer
window.addEventListener('pagehide', () => { if (ui.me) api.offline(ui.me.id); });
