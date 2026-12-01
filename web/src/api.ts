// The console API (same origin: Vite proxies /api in development, FastAPI serves the page in production)

export type Presence = 'available' | 'busy' | 'offline';
export type Agent = { id: string; name: string; username: string; phone: string; presence: Presence };
export type Rule = { id: string; caller: string; agent_id: string };
export type State = {
  center_number: string;
  default_agent_id: string | null;
  agents: Agent[];
  rules: Rule[];
  application_id: string;
  client_region: 'AP' | 'EU' | 'US';
  webhook_base_url: string;
  allowed_destination_prefixes: string;
};
export type OwnedNumber = { msisdn: string; country: string; type: string; app_id: string | null; app_name: string | null };
export type NumbersInfo = { numbers: OwnedNumber[]; application: { id: string; name: string; answer_url: string | null } };
export type CallRecord = {
  id: string;
  kind: 'inbound' | 'call-through' | 'direct';
  channel: 'phone' | 'app';
  from: string;
  to: string | null;
  agent_id: string | null;
  route?: string;
  target?: 'app' | 'phone';
  status: string;
  started_at: string;
  duration?: number;
  events: { at: string; text: string }[];
};

const PASSWORD_KEY = 'call-center-demo-password';

export class Unauthorized extends Error {}

export const password = {
  get: () => localStorage.getItem(PASSWORD_KEY) ?? '',
  set: (value: string) => localStorage.setItem(PASSWORD_KEY, value),
};

async function request<T>(method: string, path: string, body?: unknown, keepalive = false): Promise<T> {
  const resp = await fetch(`/api${path}`, {
    method,
    keepalive,
    headers: { 'Content-Type': 'application/json', 'X-Demo-Password': password.get() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (resp.status === 401) throw new Unauthorized('Enter the demo password');
  if (!resp.ok) {
    const detail = await resp.json().then((j) => j.detail, () => resp.statusText);
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return resp.json();
}

export const api = {
  state: () => request<State>('GET', '/state'),
  calls: () => request<CallRecord[]>('GET', '/calls'),
  numbers: () => request<NumbersInfo>('GET', '/numbers'),
  setup: (msisdn: string, country: string, link: boolean) =>
    request<{ center_number: string; answer_url: string; changed_capabilities: string[] }>('POST', '/setup', { msisdn, country, link }),
  setDefaultAgent: (agentId: string | null) => request('PUT', '/settings', { default_agent_id: agentId }),
  addAgent: (name: string, phone: string) => request<Agent>('POST', '/agents', { name, phone }),
  updateAgent: (id: string, name: string, phone: string) => request<Agent>('PUT', `/agents/${id}`, { name, phone }),
  deleteAgent: (id: string) => request('DELETE', `/agents/${id}`),
  addRule: (caller: string, agentId: string) => request<Rule>('POST', '/rules', { caller, agent_id: agentId }),
  deleteRule: (id: string) => request('DELETE', `/rules/${id}`),
  session: (agentId: string) =>
    request<{ token: string; agent: Agent; region: State['client_region'] }>('POST', `/agents/${agentId}/session`),
  heartbeat: (agentId: string, status: 'available' | 'busy') =>
    request('POST', `/agents/${agentId}/heartbeat`, { status }),
  offline: (agentId: string) => request('POST', `/agents/${agentId}/offline`, undefined, true),
};

/** '819012345678' → '+81 90 1234 5678' (rough grouping, enough to read at a glance). */
export function formatNumber(msisdn: string | null | undefined): string {
  if (!msisdn) return '';
  if (!/^\d+$/.test(msisdn)) return msisdn; // an app username
  if (msisdn.startsWith('81') && msisdn.length >= 11) {
    const rest = msisdn.slice(2);
    const area = /^[36]/.test(rest) ? 1 : 2; // Tokyo 3, Osaka 6; mobiles 70/80/90 and most areas 2+
    return `+81 ${rest.slice(0, area)} ${rest.slice(area, rest.length - 4)} ${rest.slice(-4)}`;
  }
  if (msisdn.startsWith('1') && msisdn.length === 11) {
    return `+1 ${msisdn.slice(1, 4)} ${msisdn.slice(4, 7)} ${msisdn.slice(7)}`;
  }
  return `+${msisdn}`;
}
