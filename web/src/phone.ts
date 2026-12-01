// The agent's in-browser phone: a Vonage Client SDK session for the agent's user.
import VonageClient, { ConfigRegion } from '@vonage/client-sdk';

export type DialMode = 'direct' | 'ivr';

export type ActiveCall = {
  id: string;
  direction: 'in' | 'out';
  /** Who is on the other end: the customer's number, or the call center IVR */
  peer: string;
  mode?: DialMode;
  status: 'connecting' | 'ringing' | 'active';
  muted: boolean;
  startedAt: number;
  /** DTMF keys sent during this call */
  keys: string;
};

export type Invite = { id: string; from: string };

const REGIONS = { AP: ConfigRegion.AP, EU: ConfigRegion.EU, US: ConfigRegion.US };

export class Phone {
  invite: Invite | null = null;
  call: ActiveCall | null = null;
  private client: VonageClient | null = null;

  constructor(
    private onChange: () => void,
    private onError: (message: string) => void,
  ) {}

  get busy(): boolean {
    return this.call !== null;
  }

  async start(token: string, region: keyof typeof REGIONS) {
    const client = new VonageClient({ region: REGIONS[region] });
    await client.createSession(token);
    this.client = client;

    // A customer routed to this agent: the answer webhook connected the call to our user
    client.on('callInvite', (callId, from) => {
      if (this.call || this.invite) {
        // Already on a call: decline, so the call center falls back to the agent's phone
        client.reject(callId).catch(() => {});
        return;
      }
      this.invite = { id: callId, from };
      this.onChange();
    });

    client.on('callInviteCancel', (callId) => {
      if (this.invite?.id === callId) {
        this.invite = null;
        this.onChange();
      }
    });

    client.on('legStatusUpdate', (callId, _legId, status) => {
      if (this.call?.id === callId && status === 'ANSWERED' && this.call.status !== 'active') {
        this.call = { ...this.call, status: 'active', startedAt: Date.now() };
        this.onChange();
      }
    });

    client.on('callHangup', (callId) => {
      if (this.call?.id === callId) {
        this.call = null;
        this.onChange();
      }
    });

    client.on('sessionError', (reason) => {
      this.onError(`Voice session ended (${reason}). Go online again.`);
      this.client = null;
      this.call = null;
      this.invite = null;
      this.onChange();
    });
  }

  async stop() {
    const client = this.client;
    this.client = null;
    if (!client) return;
    if (this.call) await client.hangup(this.call.id).catch(() => {});
    if (this.invite) await client.reject(this.invite.id).catch(() => {});
    this.call = null;
    this.invite = null;
    await client.deleteSession().catch(() => {});
  }

  /**
   * In-app call through the call center. The context goes to the answer webhook as custom_data:
   *  direct → connect straight to `number`, with the call center number as caller ID
   *  ivr    → the call center IVR answers; the agent keys in the customer's number (DTMF)
   */
  async dial(mode: DialMode, number = '') {
    if (!this.client || this.call) return;
    this.call = {
      id: '',
      direction: 'out',
      peer: mode === 'direct' ? number : 'Call center IVR',
      mode,
      status: 'connecting',
      muted: false,
      startedAt: Date.now(),
      keys: '',
    };
    this.onChange();
    try {
      const id = await this.client.serverCall(mode === 'direct' ? { mode, to: number } : { mode });
      // The IVR answers at once; a direct call rings the customer until legStatusUpdate says otherwise
      if (this.call) {
        this.call = { ...this.call, id, status: mode === 'ivr' ? 'active' : 'ringing', startedAt: Date.now() };
      } else {
        await this.client?.hangup(id).catch(() => {}); // hung up while it was still connecting
      }
    } catch (e: any) {
      this.call = null;
      this.onError(e?.message ?? 'The call could not start');
    }
    this.onChange();
  }

  async answer() {
    if (!this.client || !this.invite) return;
    const { id, from } = this.invite;
    this.invite = null;
    try {
      await this.client.answer(id);
      this.call = { id, direction: 'in', peer: from, status: 'active', muted: false, startedAt: Date.now(), keys: '' };
    } catch (e: any) {
      this.onError(e?.message ?? 'Could not answer');
    }
    this.onChange();
  }

  async reject() {
    if (!this.client || !this.invite) return;
    const id = this.invite.id;
    this.invite = null;
    this.onChange();
    await this.client.reject(id).catch(() => {});
  }

  async hangup() {
    if (!this.client || !this.call) return;
    const id = this.call.id;
    this.call = null;
    this.onChange();
    if (id) await this.client.hangup(id).catch(() => {});
  }

  async toggleMute() {
    if (!this.client || !this.call?.id) return;
    const muted = !this.call.muted;
    await (muted ? this.client.mute(this.call.id) : this.client.unmute(this.call.id));
    this.call = { ...this.call, muted };
    this.onChange();
  }

  async sendDtmf(digits: string) {
    if (!this.client || !this.call?.id) return;
    await this.client.sendDTMF(this.call.id, digits);
    this.call = { ...this.call, keys: this.call.keys + digits };
    this.onChange();
  }
}
