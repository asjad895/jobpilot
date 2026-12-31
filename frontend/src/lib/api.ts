/**
 * Centralized API client for Jobpilot backend.
 *
 * All endpoint paths, auth headers, and response types live here so page
 * components never hard-code URLs or tokens.  Import individual functions
 * rather than the raw fetch() primitive.
 *
 * Auth
 * ----
 * Attaches the signed-in user's HS256 JWT (`jobpilot_access_token`) to API
 * and WebSocket calls, falling back to `VITE_API_TOKEN` for service/dev use.
 *
 * WebSocket helper
 * ----------------
 * Use `makeWsUrl(candidateId)` to get the correct progress stream URL; it
 * handles ws:// vs wss:// based on the current page protocol.
 */

const API_TOKEN = import.meta.env.VITE_API_TOKEN ?? '';

// ── Session identity ──────────────────────────────────────────────────────────
// Browser session: UUID in sessionStorage (LangGraph thread_id for this tab).
// Account identity: HS256 JWT + auth user in localStorage (via /login, /signup).
const SESSION_KEY = 'current_candidate_id';
const PERSISTED_EMAIL_KEY = 'rta_user_email';
const ACCESS_TOKEN_KEY = 'jobpilot_access_token';
const AUTH_USER_KEY = 'jobpilot_auth_user';

export interface AuthUser {
  id: string;
  email: string;
  name: string | null;
  tone_preference?: string;
  remote_only?: boolean;
}

export function getAccessToken(): string | null {
  return localStorage.getItem(ACCESS_TOKEN_KEY);
}

export function setAccessToken(token: string, user?: AuthUser): void {
  localStorage.setItem(ACCESS_TOKEN_KEY, token);
  if (user) {
    localStorage.setItem(AUTH_USER_KEY, JSON.stringify(user));
    if (user.email) savePersistedEmail(user.email);
  }
  window.dispatchEvent(new Event('auth_changed'));
}

export function clearAccessToken(): void {
  localStorage.removeItem(ACCESS_TOKEN_KEY);
  localStorage.removeItem(AUTH_USER_KEY);
  window.dispatchEvent(new Event('auth_changed'));
}

export function getStoredAuthUser(): AuthUser | null {
  const raw = localStorage.getItem(AUTH_USER_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as AuthUser;
  } catch {
    return null;
  }
}

/** Reject legacy dev IDs (test_*, demo_*) and non-UUID values. */
export function isValidCandidateId(id: string): boolean {
  if (!id || id.startsWith('test_') || id.startsWith('demo_')) return false;
  const dashed = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  const hex = /^[0-9a-f]{32}$/i;
  return dashed.test(id) || hex.test(id);
}

function generateUUID(): string {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
  });
}

/** Return the session UUID, replacing any stale legacy ID in sessionStorage. */
export function getOrCreateSessionId(): string {
  const existing = sessionStorage.getItem(SESSION_KEY);
  if (existing && isValidCandidateId(existing)) return existing;

  // Purge session data tied to a legacy dev id (test_*, demo_*, etc.)
  if (existing) {
    sessionStorage.removeItem('resume_uploaded');
    sessionStorage.removeItem('approved_jobs');
  }

  const id = generateUUID();
  sessionStorage.setItem(SESSION_KEY, id);
  return id;
}

/** Update session candidate id and notify UserContext listeners. */
export function setSessionCandidateId(id: string): void {
  if (!isValidCandidateId(id)) return;
  sessionStorage.setItem(SESSION_KEY, id);
  window.dispatchEvent(new Event('candidate_id_changed'));
}

/** Normalize email for persistence and restore lookups. */
export function normalizeEmail(email: string): string {
  return email.trim().toLowerCase();
}

const EMAIL_PATTERN = /^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$/;

/** Client-side format check — must match backend ``storage/email_validation.py``. */
export function isValidEmail(email: string): boolean {
  const normalized = normalizeEmail(email);
  return normalized.length > 0 && normalized.length <= 254 && EMAIL_PATTERN.test(normalized);
}

/** Account email cached in localStorage for session restore fallback. */
export function getPersistedEmail(): string | null {
  const raw = localStorage.getItem(PERSISTED_EMAIL_KEY);
  if (!raw) return null;
  const normalized = normalizeEmail(raw);
  return isValidEmail(normalized) ? normalized : null;
}

export function savePersistedEmail(email: string): void {
  const normalized = normalizeEmail(email);
  if (!isValidEmail(normalized)) return;
  localStorage.setItem(PERSISTED_EMAIL_KEY, normalized);
}

export function clearPersistedEmail(): void {
  localStorage.removeItem(PERSISTED_EMAIL_KEY);
}

/** Wipe browser session keys and assign a new candidate_id (on logout / data delete). */
export function resetLocalSession(): string {
  clearPersistedEmail();
  sessionStorage.removeItem('resume_uploaded');
  sessionStorage.removeItem('approved_jobs');
  const id = generateUUID();
  sessionStorage.setItem(SESSION_KEY, id);
  window.dispatchEvent(new Event('candidate_id_changed'));
  window.dispatchEvent(new Event('resume_uploaded'));
  return id;
}

function authHeaders(): Record<string, string> {
  const token = getAccessToken() || API_TOKEN;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
  return data as T;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path, { headers: authHeaders() });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
  return data as T;
}

async function put<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
  return data as T;
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface Opportunity {
  id: string;
  company: string;
  title: string;
  location: string;
  salary_range: string;
  matchScore: number;
  description: string;
  whyItsAMatch: string;
  url: string;
  searchJobId?: string;
}

export interface UserSettings {
  tone_preference: string;
  schedule_mode: string;
}

export interface EmailTemplate {
  id: string;
  name: string;
  description: string;
  prompt_injection: string;
  example_output: string;
}

export interface UploadResponse {
  message: string;
  candidate_id: string;
}

export interface WorkflowStartResponse {
  status: string;
  candidate_id: string;
}

export interface WsProgressMessage {
  type: 'workflow_progress';
  candidate_id: string;
  status: string;
  next: string[];
  error: string;
  drafted_email?: string;
  extracted_profile?: CandidateProfile;
  search_plan?: {
    user_friendly_outline: string;
    queries?: any[];
  };
}

// ---------------------------------------------------------------------------
// Candidate Profile (extracted from resume by the AI pipeline)
// ---------------------------------------------------------------------------

export interface WorkExperience {
  company: string;
  role: string;
  duration: string;
  responsibilities: string[];
}

export interface Education {
  institution: string;
  degree: string;
  year: string;
  gpa?: string | null;
}

export interface Project {
  name: string;
  description: string;
  tech_stack: string[];
  url?: string | null;
  duration?: string | null;
}

export interface Certification {
  name: string;
  issuer?: string | null;
  year?: string | null;
}

export interface CandidateProfile {
  name: string;
  email?: string | null;
  phone?: string | null;
  location?: string | null;
  linkedin_url?: string | null;
  github_url?: string | null;
  portfolio_url?: string | null;
  summary?: string | null;
  seniority_level?: string | null;
  total_years_experience?: number | null;
  target_roles: string[];
  industries: string[];
  skills: string[];
  experience: WorkExperience[];
  education: Education[];
  projects: Project[];
  certifications: Certification[];
  languages: string[];
}

// ---------------------------------------------------------------------------
// Upload
// ---------------------------------------------------------------------------

/** Upload a PDF resume file directly to the API server (no R2 required).
 *  Uses the browser session UUID so the same id flows through upload → pipeline → DB. */
export async function uploadResume(file: File, candidateId: string): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append('file', file);
  const res = await fetch(
    `/api/upload/local?candidate_id=${encodeURIComponent(candidateId)}`,
    {
    method: 'POST',
      headers: { ...authHeaders() },
      body: formData,
    },
  );
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
  return data as UploadResponse;
}

// ---------------------------------------------------------------------------
// Agentic Workflow
// ---------------------------------------------------------------------------

/** Enqueue a pipeline run for an uploaded resume. */
export async function startWorkflow(candidateId: string): Promise<WorkflowStartResponse> {
  return post(`/api/agentic_workflow/start?candidate_id=${encodeURIComponent(candidateId)}`);
}

/** Enqueue a pipeline run using the built-in demo resume (dev / demo).
 *  Passes the browser-generated session UUID so every user gets their own campaign. */
export async function startDemoWorkflow(): Promise<WorkflowStartResponse> {
  const sessionId = getOrCreateSessionId();
  return post(`/api/agentic_workflow/start_demo?candidate_id=${encodeURIComponent(sessionId)}`);
}

export interface FeedbackPayload {
  candidate_id: string;
  feedback?: string;
  corrected_email?: string | null;
  outreach_approved?: boolean | null;
}

/** Submit HITL feedback to resume a paused workflow (email correction only). */
export async function submitFeedback(payload: FeedbackPayload): Promise<{ status: string }> {
  return post('/api/agentic_workflow/feedback', payload);
}

export interface RefineSearchPayload {
  candidate_id: string;
  message: string;
  opportunity_id?: string | null;
}

export interface ChatMessageItem {
  id: string;
  role: 'user' | 'agent' | 'system';
  content: string;
  kind?: 'text' | 'step' | 'thinking';
  created_at?: string | null;
}

/** Load persisted chat history for a research session. */
export async function getChatMessages(
  candidateId: string,
): Promise<{ messages: ChatMessageItem[]; count: number }> {
  return get(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/messages`);
}

/** Send a conversational message (auto-routed by Lead Agent between reply and start_research). */
export async function sendChatMessage(
  candidateId: string,
  message: string,
): Promise<{
  intent: string;
  action: 'reply' | 'start_research';
  agent_name?: string;
  reply: string;
  card?: Record<string, unknown> | null;
}> {
  return post(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/chat`, { message });
}

/** Enqueue campaign-level search refinement (Agent Radar chat). */
export async function refineSearch(payload: RefineSearchPayload): Promise<{ status: string; candidate_id: string }> {
  return post('/api/agentic_workflow/refine-search', payload);
}

/** Fetch AI-scored opportunities for a candidate. */
export async function getOpportunities(candidateId: string): Promise<{ opportunities: Opportunity[] }> {
  return get(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/opportunities`);
}

/** Query arq job status for a candidate's pipeline run. */
export async function getJobStatus(candidateId: string): Promise<{ candidate_id: string; job_status: string; result: string | null }> {
  return get(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/status`);
}

export interface CampaignStats {
  total_sourced: number;
  total_reviewed: number;
  total_approved: number;
  total_drafted: number;
  total_applied: number;
  pending_review_count: number;
  pending_draft_count: number;
  avg_match_score: number | null;
  campaign_status: string | null;
  campaign_created_at: string | null;
  recent_activity: {
    timestamp: string | null;
    action: string;
    status: string;
    url: string;
  }[];
}

export interface UserStatus {
  has_campaign: boolean;
  has_profile: boolean;
  campaign_status: string | null;
  user_name: string | null;
  user_email: string | null;
}

export interface RestoreSessionResponse extends UserStatus {
  found: boolean;
  candidate_id: string | null;
}

/** Lightweight status check — called once on app load to drive global UserContext. */
export async function getUserStatus(candidateId: string): Promise<UserStatus> {
  return get(`/api/user/status?candidate_id=${encodeURIComponent(candidateId)}`);
}

/** Reconnect a prior campaign using the resume email (cross-session/browser). */
export async function restoreSessionByEmail(email: string): Promise<RestoreSessionResponse> {
  return get(`/api/user/restore?email=${encodeURIComponent(normalizeEmail(email))}`);
}

export interface SessionSummary {
  candidate_id: string;
  title?: string | null;
  status: string;
  schedule_mode: string;
  created_at: string | null;
  prompt: string;
}

/** List all research sessions for an account email (newest first). */
export async function listSessions(email: string): Promise<{ sessions: SessionSummary[]; count: number }> {
  return get(`/api/user/sessions?email=${encodeURIComponent(normalizeEmail(email))}`);
}

/** Fetch real dashboard stats (sourced, approved, applied, activity). */
export async function getCampaignStats(candidateId: string): Promise<CampaignStats> {
  return get(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/stats`);
}

export interface CitationItem {
  source_id: string;
  url: string;
  canonical_url: string;
  title: string;
  company: string;
  source_tool: string;
  location?: string;
  salary_range?: string | null;
}

export interface PolicyDecision {
  action: 'ALLOW' | 'MODIFY' | 'DENY' | 'WARN';
  rule_id: string;
  target: string;
  reason: string;
  timestamp: string;
}

export interface EffectivePolicy {
  security_blocked_params: string[];
  budget: {
    max_cost_usd: number;
    max_total_tokens: number;
    max_tool_calls: number;
    max_wall_time_sec: number;
  };
  tools: {
    allowed_tools: string[];
    denied_tools: string[];
    priority_weights: Record<string, number>;
    force_params: Record<string, Record<string, unknown>>;
    blocked_domains: string[];
  };
  filters: {
    remote_only: boolean;
    excluded_companies: string[];
    min_salary_usd: number | null;
    max_age_days: number | null;
    preferred_stages: string[];
    preferred_industries: string[];
  };
  agent: {
    max_depth: number;
    max_retries: number;
    research_strategy?: 'static' | 'hybrid' | 'dynamic';
    max_history_messages?: number;
    hitl_plan_approval: 'always' | 'first_only' | 'off';
    citation_mode: 'strict' | 'inline';
    tone_preference: string;
  };
}

export interface PolicyRecommendation {
  rec_id: string;
  category: 'filter' | 'tool' | 'agent';
  field: string;
  suggested_value: unknown;
  reason: string;
  evidence_count: number;
}

/** Fetch the structured candidate profile extracted from the resume. */
export async function getCandidateProfile(candidateId: string): Promise<{
  candidate_id: string;
  pipeline_status: string;
  profile: CandidateProfile;
  market_analysis_report?: string;
  search_plan?: {
    user_friendly_outline?: string;
    queries?: unknown[];
  } | null;
  citations?: CitationItem[];
  market_stats?: Record<string, unknown> | null;
  policy_audit?: PolicyDecision[];
}> {
  return get(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/profile`);
}

// ---------------------------------------------------------------------------
// OutreachThread management
// ---------------------------------------------------------------------------

export interface OutreachThreadRecord {
  thread_id: string;
  opportunity_id: string;
  company: string;
  title: string;
  url: string;
  match_score: number | null;
  status: string; // SOURCED | HUMAN_APPROVED | DRAFTED | FINAL_APPROVED | APPLIED | REJECTED
  email_draft: string | null;
  corrected_email: string | null;
  user_feedback: string | null;
  created_at: string | null;
  updated_at: string | null;
}

/**
 * Create an OutreachThread (HUMAN_APPROVED) when the user swipes right on a job.
 * Idempotent — safe to call multiple times for the same opportunity.
 */
export async function approveOpportunity(
  candidateId: string,
  opportunityId: string,
): Promise<{ thread_id: string; status: string }> {
  return post('/api/agentic_workflow/threads', {
    candidate_id: candidateId,
    opportunity_id: opportunityId,
  });
}

/** Fetch all outreach threads for a candidate, with opportunity details joined. */
export async function getOutreachThreads(
  candidateId: string,
): Promise<{ threads: OutreachThreadRecord[] }> {
  return get(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/threads`);
}

/** Update an outreach thread (status, corrected email). */
export async function updateOutreachThread(
  threadId: string,
  updates: { status?: string; corrected_email?: string },
): Promise<{ thread_id: string; status: string }> {
  return put(`/api/agentic_workflow/threads/${encodeURIComponent(threadId)}`, updates);
}

/** Store job-specific feedback on an outreach thread; optionally enqueue LLM redraft. */
export async function submitThreadFeedback(
  threadId: string,
  feedback: string,
  options?: { regenerate?: boolean; candidate_id?: string },
): Promise<{ thread_id: string; status: string; user_feedback: string; regenerate?: string }> {
  return post(`/api/agentic_workflow/threads/${encodeURIComponent(threadId)}/feedback`, {
    feedback,
    regenerate: options?.regenerate ?? true,
    candidate_id: options?.candidate_id,
  });
}

// ---------------------------------------------------------------------------
// User settings
// ---------------------------------------------------------------------------

export async function getUserSettings(candidateId?: string): Promise<UserSettings> {
  const qs = candidateId ? `?candidate_id=${encodeURIComponent(candidateId)}` : '';
  return get(`/api/user/settings${qs}`);
}

export async function saveUserSettings(
  settings: UserSettings & { candidate_id?: string },
): Promise<{ status: string }> {
  return put('/api/user/settings', settings);
}

/** Delete all DB rows for this user; requires resume/login email confirmation. */
export async function clearUserData(
  candidateId: string,
  confirmEmail: string,
): Promise<{ deleted: boolean; reason?: string; thread_ids?: string[] }> {
  return post('/api/user/clear-data', {
    candidate_id: candidateId,
    confirm_email: normalizeEmail(confirmEmail),
  });
}

/** Request cooperative cancellation of an active Deep Research run. */
export async function cancelWorkflowRun(
  candidateId: string,
): Promise<{ status: string; candidate_id: string; cancelled: boolean }> {
  return post(`/api/agentic_workflow/${encodeURIComponent(candidateId)}/cancel`, {});
}

// ---------------------------------------------------------------------------
// Auth (Signup / Login / Me / Logout)
// ---------------------------------------------------------------------------

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: AuthUser;
}

export async function signupUser(
  email: string,
  password: string,
  name?: string,
): Promise<AuthResponse> {
  const data = await post<AuthResponse>('/api/auth/signup', {
    email: normalizeEmail(email),
    password,
    name: name?.trim() || undefined,
  });
  setAccessToken(data.access_token, data.user);
  return data;
}

export async function loginUser(
  email: string,
  password: string,
): Promise<AuthResponse> {
  const data = await post<AuthResponse>('/api/auth/login', {
    email: normalizeEmail(email),
    password,
  });
  setAccessToken(data.access_token, data.user);
  return data;
}

export async function getCurrentAuthUser(): Promise<AuthUser> {
  return get<AuthUser>('/api/auth/me');
}

export async function logoutUser(): Promise<void> {
  try {
    await post('/api/auth/logout', {});
  } catch {
    // Clear local token even if server is unreachable
  }
  clearAccessToken();
  resetLocalSession();
}

export interface JobInputResponse {
  kind: 'url' | 'image' | 'file' | 'text';
  items: Record<string, unknown>[];
}

/** Upload a job posting URL, screenshot image, or pasted text via the v2.6 input router. */
export async function uploadJobInput(payload: {
  urlOrText?: string;
  file?: File;
}): Promise<JobInputResponse> {
  const form = new FormData();
  if (payload.file) form.append('file', payload.file);
  const qs = payload.urlOrText
    ? `?url_or_text=${encodeURIComponent(payload.urlOrText)}`
    : '';
  const res = await fetch(`/api/upload/job-input${qs}`, {
    method: 'POST',
    headers: { ...authHeaders() },
    body: form,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
  return data as JobInputResponse;
}

/** Fetch effective Deep Research policy for this user/campaign. */
export async function getUserPolicy(
  candidateId?: string,
): Promise<{ policy: EffectivePolicy; scope: string }> {
  const qs = candidateId ? `?candidate_id=${encodeURIComponent(candidateId)}` : '';
  return get(`/api/user/policy${qs}`);
}

/** Save updated user policy (validated monotonically by backend PolicyEngine). */
export async function saveUserPolicy(payload: {
  candidate_id?: string;
  tools?: Partial<EffectivePolicy['tools']>;
  filters?: Partial<EffectivePolicy['filters']>;
  agent?: Partial<EffectivePolicy['agent']>;
  budget?: Partial<EffectivePolicy['budget']>;
}): Promise<{ status: string; policy: EffectivePolicy }> {
  return put('/api/user/policy', payload);
}

/** Fetch HITL policy recommendations promoted from swipe/outreach activity. */
export async function getPolicyRecommendations(
  candidateId?: string,
): Promise<{ recommendations: PolicyRecommendation[] }> {
  const qs = candidateId ? `?candidate_id=${encodeURIComponent(candidateId)}` : '';
  return get(`/api/user/policy/recommendations${qs}`);
}

// ---------------------------------------------------------------------------
// Per-User MCP Integrations
// ---------------------------------------------------------------------------

export interface MCPServerItem {
  id: string;
  name: string;
  url: string;
  transport: 'http' | 'sse';
  has_token: boolean;
  enabled: boolean;
  last_test_status: string | null;
  discovered_tools: string[];
  created_at: string | null;
}

export async function listMCPServers(): Promise<{ servers: MCPServerItem[] }> {
  return get('/api/integrations/mcp');
}

export async function createMCPServer(payload: {
  name: string;
  url: string;
  transport?: 'http' | 'sse';
  auth_token?: string;
}): Promise<{ server: MCPServerItem }> {
  return post('/api/integrations/mcp', payload);
}

export async function toggleMCPServer(
  id: string,
  enabled: boolean,
): Promise<{ server: MCPServerItem }> {
  return post(`/api/integrations/mcp/${encodeURIComponent(id)}/toggle`, { enabled });
}

export async function testMCPServer(
  id: string,
): Promise<{ ok: boolean; status: string; latency_ms: number; detail: string }> {
  return post(`/api/integrations/mcp/${encodeURIComponent(id)}/test`, {});
}

export async function deleteMCPServer(id: string): Promise<{ deleted: boolean }> {
  const res = await fetch(`/api/integrations/mcp/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    headers: { ...authHeaders() },
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
  return data;
}

// ---------------------------------------------------------------------------
// Templates
// ---------------------------------------------------------------------------

export async function getEmailTemplates(): Promise<{ templates: EmailTemplate[] }> {
  return get('/api/templates/email');
}

// ---------------------------------------------------------------------------
// WebSocket helper
// ---------------------------------------------------------------------------

/**
 * Return the wss:// or ws:// URL for the pipeline progress stream.
 * Usage: new WebSocket(makeWsUrl(candidateId))
 */
export function makeWsUrl(candidateId: string): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const base = `${protocol}//${window.location.host}/ws/agentic_workflow/${encodeURIComponent(candidateId)}/progress`;
  const token = getAccessToken() || API_TOKEN;
  return token ? `${base}?token=${encodeURIComponent(token)}` : base;
}
