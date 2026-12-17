export interface RealmLink {
  name: string;
  url: string;
}

export interface RealmInfo {
  realm: string;
  label: string;
  color: string;
  links: RealmLink[];
  notice: string;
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
  state: "open" | "running" | "waiting_approval" | "complete" | "failed" | "canceled" | "needs_attention" | string;
  session_id?: string | null;
  created_at: string;
  updated_at: string;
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

export interface PaimonState {
  active_session: string | null;
  sessions: SessionSummary[];
  tasks: TaskItem[];
  approvals: ApprovalItem[];
  proposals: FactProposal[];
  facts: string[];
  messages: ChatMessage[];
}
