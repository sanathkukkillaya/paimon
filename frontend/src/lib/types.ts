export interface RealmLink {
  name: string;
  url: string;
}

export interface RealmInfo {
  realm_id?: string;
  realm: string;
  label: string;
  color: string;
  links: RealmLink[];
  notice: string;
}

export interface PublicRealmInfo {
  realm_id: string;
  realm: string;
  label: string;
  color: string;
  notice: string;
  pairing_modes?: string[];
  version?: number;
}

export interface StoredRealmProfile {
  realmId: string;
  name: string;
  label: string;
  color: string;
  url: string;
  token: string;
  notice: string;
  deviceId?: string | null;
  addedAt: string;
  updatedAt: string;
}

export interface PairRealmResponse {
  ok: boolean;
  token: string;
  device: DeviceTokenInfo;
  realm_id: string;
  realm: string;
  label: string;
  color: string;
  notice: string;
}

export interface PairCodeResponse {
  code: string;
  pairing: {
    id: string;
    label: string;
    created_at: string;
    expires_at: string;
    expiry_days: number | null;
    used_at: string | null;
    expired: boolean;
    used: boolean;
    active: boolean;
  };
}

export interface SessionSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ChatMessage {
  role: "user" | "assistant" | "system";
  content: string;
  task_id?: string;
  created_at?: string;
}

export interface TaskItem {
  task_id: string;
  title: string;
  realm: string;
  executing_realm?: string;
  executing_label?: string;
  cross_realm?: boolean;
  remote_task_id?: string | null;
  state: "open" | "running" | "waiting_approval" | "complete" | "failed" | "canceled" | "needs_attention" | string;
  session_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PeerRealmStatus {
  name: string;
  label: string;
  color: string;
  url: string;
  notice?: string;
  has_token: boolean;
  require_transfer_approval: boolean;
  reachable?: boolean;
  status_detail?: string;
}

export interface CrossRealmTransferItem {
  id: string;
  approval_id: string;
  task_id: string;
  session_id?: string | null;
  source_realm: string;
  target_realm: string;
  remote_task_id: string;
  transfer_kind: string;
  summary: string;
  preview: string;
  status: string;
  created_at: string;
  decided_at?: string | null;
}

export interface CrossRealmState {
  home_realm: string;
  home_label: string;
  home_color: string;
  coordinator_enabled: boolean;
  peers: PeerRealmStatus[];
  pending_transfers: CrossRealmTransferItem[];
}

export interface TaskEvent {
  task_id: string;
  type: string;
  payload: Record<string, unknown>;
}

export interface ApprovalItem {
  approval_id: string;
  task_id: string | null;
  session_id?: string | null;
  tool: string;
  args: Record<string, unknown>;
  summary: string;
  risk: string;
  created_at: string;
  expires_at?: string | null;
  expired?: boolean;
}

export interface FactProposal {
  id: string;
  action: "remember" | "forget" | string;
  text: string;
  status: string;
  source: string;
  proposed_at?: string | null;
  decided_at?: string | null;
}

export interface SkillProposal {
  id: string;
  slug: string;
  name: string;
  description: string;
  instructions: string;
  rationale?: string;
  status: string;
  source: string;
  proposed_at?: string | null;
  decided_at?: string | null;
  installed_at?: string | null;
  installed_file?: string | null;
}

export interface SkillInfo {
  name: string;
  description: string;
  instructions: string;
  tools: string[];
  managed_proposal_id?: string | null;
  installed_file?: string | null;
}

export interface ReminderItem {
  id: string;
  title: string;
  message: string;
  due_at: string;
  recurrence: "none" | "daily" | "weekdays" | "weekly" | string;
  status: "pending" | "triggered" | "completed" | "dismissed" | string;
  realm: string;
  created_at: string;
  updated_at: string;
  last_triggered_at?: string | null;
  source?: string;
  due?: boolean;
}

export interface DeviceTokenInfo {
  id: string;
  label: string;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  expired: boolean;
  revoked: boolean;
  active: boolean;
}

export interface DeviceTokensResponse {
  tokens: DeviceTokenInfo[];
  auth_kind: "bootstrap" | "device" | string;
  current_token_id: string | null;
}

export interface IssuedDeviceTokenResponse {
  token: string;
  device: DeviceTokenInfo;
}

export interface RevokedDeviceTokenResponse {
  ok: boolean;
  message: string;
  device: DeviceTokenInfo;
}

export interface PaimonState {
  active_session: string | null;
  sessions: SessionSummary[];
  tasks: TaskItem[];
  approvals: ApprovalItem[];
  proposals: FactProposal[];
  skill_proposals: SkillProposal[];
  skills: SkillInfo[];
  reminders: ReminderItem[];
  facts: string[];
  messages: ChatMessage[];
  cross_realm?: CrossRealmState;
}
