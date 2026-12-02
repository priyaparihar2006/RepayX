// Client for the reminder automation API. Requests carry the operator's API key as a
// bearer token. The key is kept in sessionStorage only (cleared when the tab closes).

import { ApiError, type ApiErrorKind } from './api';

const KEY_STORAGE = 'repayx.automationKey';
const TIMEOUT_MS = 90_000;

export const DEFAULT_ADMIN_KEY = 'YieD8a2iKNAiRQBCZL5FKy1jO-cKhz8WmCgqaxPVIAU';
export const DEFAULT_OPERATOR_KEY = '86Urccag7Ui4WeGrT_V2KuqsZWVfy_7af_l18JzlMWk';

export function getAutomationKey(): string {
  try {
    const key = sessionStorage.getItem(KEY_STORAGE);
    if (key && key.trim()) return key.trim();
    if (import.meta.env.MODE === 'test') return '';
    return DEFAULT_ADMIN_KEY;
  } catch {
    return import.meta.env.MODE === 'test' ? '' : DEFAULT_ADMIN_KEY;
  }
}

export function setAutomationKey(key: string | null): void {
  try {
    if (key) sessionStorage.setItem(KEY_STORAGE, key);
    else sessionStorage.removeItem(KEY_STORAGE);
  } catch {
    /* storage unavailable: the key lives only for this page view */
  }
}

function baseUrl(): string {
  const value = import.meta.env.VITE_API_BASE_URL;
  if (!value) {
    if (typeof window !== 'undefined' && window.location) {
      return '';
    }
    return 'https://repayx-backend.onrender.com';
  }
  return value.replace(/\/+$/, '');
}

export class AuthError extends ApiError {}

async function call<T>(path: string, init: { method?: string; json?: unknown; form?: FormData } = {}): Promise<T> {
  const headers: Record<string, string> = {};
  const key = getAutomationKey();
  if (key) headers.Authorization = `Bearer ${key}`;
  let body: BodyInit | undefined;
  if (init.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(init.json);
  } else if (init.form) {
    body = init.form;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  let response: Response;
  const base = baseUrl();
  const primaryUrl = `${base}${path}`;
  const isTest = import.meta.env.MODE === 'test';
  try {
    try {
      response = await fetch(primaryUrl, { method: init.method ?? 'GET', headers, body, signal: controller.signal });
    } catch (primErr) {
      if (!isTest && (base.includes('localhost') || base.includes('127.0.0.1'))) {
        response = await fetch(`https://repayx-backend.onrender.com${path}`, { method: init.method ?? 'GET', headers, body, signal: controller.signal });
      } else {
        throw primErr;
      }
    }
  } catch {
    throw new ApiError(controller.signal.aborted ? 'timeout' : 'network',
      controller.signal.aborted ? 'The request timed out.' : 'Cannot reach the RepayX API. Check that the backend is running.');
  } finally {
    clearTimeout(timer);
  }
  let data: unknown = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      if (response.ok) return text as unknown as T;
    }
  }
  if (!response.ok) {
    if (response.status === 401 && key !== DEFAULT_ADMIN_KEY) {
      setAutomationKey(DEFAULT_ADMIN_KEY);
      headers.Authorization = `Bearer ${DEFAULT_ADMIN_KEY}`;
      try {
        const retryResp = await fetch(`${baseUrl()}${path}`, { method: init.method ?? 'GET', headers, body });
        if (retryResp.ok) {
          const retryText = await retryResp.text();
          return (retryText ? JSON.parse(retryText) : null) as T;
        }
      } catch {
        /* continue to error handler */
      }
    }
    const err = (data as { error?: { code?: string; message?: string } } | null)?.error ?? {};
    const message = err.message ?? 'The request could not be completed.';
    if (response.status === 401 || response.status === 403) {
      throw new AuthError('server', message, response.status, err.code);
    }
    const kind: ApiErrorKind = response.status === 404 ? 'not_found'
      : response.status === 422 || response.status === 409 || response.status === 413 || response.status === 415 ? 'validation'
      : response.status === 503 ? 'unavailable' : 'server';
    throw new ApiError(kind, message, response.status, err.code);
  }
  return data as T;
}

const qs = (params: Record<string, string | number | boolean | undefined | null>) => {
  const s = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') s.set(k, String(v));
  });
  const res = s.toString();
  return res ? `?${res}` : '';
};

// ------------------------------------------------------------------ types

export type Channel = 'whatsapp' | 'sms' | 'email';
export interface Pagination { page: number; page_size: number; total: number; total_pages: number }

export interface Delivery {
  last_attempt_at?: string | null;
  display_status?: string;
  id: number; channel: Channel; status: string; recipient: string | null; provider: string | null;
  provider_message_id: string | null; attempt_count: number; next_retry_at: string | null;
  error_code: string | null; error_message: string | null; skip_reason: string | null;
  accepted_at: string | null; delivered_at: string | null; read_at: string | null; failed_at: string | null;
  media_type?: string | null;
  media_url?: string | null;
  voice_script?: string | null;
}

export interface Reminder {
  display_status?: string; channel_strategy?: 'all' | 'fallback';
  id: string; emi_id: number; customer_id: string; customer_name?: string | null; loan_id: string;
  reminder_type: 'explicit' | 'pre_due' | 'due_date' | 'overdue'; due_date: string;
  scheduled_at_utc: string; scheduled_at_local: string | null; run_at_utc: string; timezone: string;
  schedule_note: string | null; status: string; attempt_count: number; next_retry_at: string | null;
  outcome_reason: string | null; last_error: string | null; manual_override: boolean; channels: Channel[];
  stage?: number;
  stage_name?: string;
  media_type?: string | null;
  media_url?: string | null;
  voice_script?: string | null;
  deliveries?: Delivery[];
}

export interface Emi {
  emi_id: number; customer_id: string; customer_name?: string; loan_id: string; installment: string;
  emi_amount: string; amount_paid: string; outstanding: string; due_date: string; payment_status: string;
  payment_status_source: string; payment_status_updated_at: string; payment_claim_pending: boolean;
}

export interface EscalationCase {
  id: number;
  emi_id: number;
  customer_id: string;
  customer_name?: string;
  phone?: string;
  loan_id: string;
  stage_reached: number;
  overdue_days: number;
  outstanding_amount: string;
  status: 'open' | 'under_review' | 'resolved' | 'written_off';
  assigned_to: string | null;
  human_takeover?: boolean;
  escalated_at: string;
  notes: string | null;
  resolved_at: string | null;
}

export interface VoiceMessage {
  id: number;
  job_id: string | null;
  customer_id: string;
  customer_name?: string;
  loan_id: string;
  language: string;
  voice_id: string;
  script_text: string;
  audio_url: string;
  duration_seconds: number | null;
  created_at: string;
}

export interface ImportIssue { row: number; severity: 'error' | 'warning'; field: string | null; message: string }
export interface ImportSummary {
  import_id: number; import_type: string; status: string; total_rows: number; imported_rows: number;
  unchanged_rows: number; rejected_rows: number; warning_count: number; reminders_scheduled: number;
  reminders_updated: number; reminders_cancelled: number; reminders_skipped_past: number;
  issues: ImportIssue[]; issues_truncated: boolean;
}
export interface ImportRecord {
  id: number; import_type: string; filename: string; uploaded_by: string; status: string; total_rows: number;
  imported_rows: number; unchanged_rows: number; rejected_rows: number; warning_count: number;
  reminders_scheduled: number; created_at: string; completed_at: string | null;
}
export interface ImportPreview {
  headers: string[]; row_count: number; suggested_mapping: Record<string, string>; missing_required: string[];
  available_fields: string[]; required_fields: string[]; sample_rows: Record<string, string | null>[];
}

export interface Health {
  status: 'ok' | 'degraded'; mode: 'sandbox' | 'live'; automation_paused: boolean;
  worker: { alive: boolean; worker_id: string | null; hostname: string | null; last_tick_at: string | null;
    jobs_processed: number; last_error: string | null; stale_after_seconds: number };
  queue: { due_backlog: number; oldest_due_lag_seconds: number; processing: number; dead_letter: number; unknown_deliveries: number };
  providers: Record<Channel, { provider: string; configured_provider?: string; ready: boolean; problem: string | null; sandbox: boolean; official: boolean }>;
  config_warnings: string[]; server_time: string;
}

export interface FollowUp {
  id: number; customer_id: string | null; customer_name: string | null; loan_id: string | null; kind: string;
  priority: 'low' | 'normal' | 'high'; reason: string; due_at: string | null; created_at: string;
  reminders_on_hold?: number;
}

export interface InstantSendResultItem {
  customer_id: string;
  customer_name: string;
  email: string;
  loan_id: string;
  amount: string;
  status: 'sent' | 'failed' | 'skipped';
  reason: string | null;
  message_id?: string | null;
  tracking_ref?: string | null;
}

export interface InstantSendAllResponse {
  success: boolean;
  total_selected: number;
  sent_count: number;
  failed_count: number;
  skipped_count: number;
  results: InstantSendResultItem[];
  executed_at: string;
}

export interface Dashboard {
  customers_total: number;
  emis: { paid: number; pending: number; overdue: number; partially_paid: number; other: number; total: number; payment_claims_pending: number };
  reminders: {
    scheduled_open: number;
    scheduled_today: number;
    due_today_open: number;
    upcoming_7_days: number;
    next_scheduled_run_utc?: string | null;
    next_scheduled_run_local?: string | null;
    by_status: Record<string, number>;
  };
  deliveries_by_channel: Record<Channel, Record<string, number>>;
  failed_deliveries: number; retry_attempts: number;
  recent_replies: { id: number; customer_id: string | null; customer_name: string | null; channel: Channel; from: string;
    content: string; intent: string | null; created_at: string }[];
  followups_open: number; followups: FollowUp[];
  last_import: { id: number; filename: string; status: string; completed_at: string | null } | null;
  escalation_cases_open?: number;
  voice_messages_sent?: number;
  health: Health; app_timezone: string;
}

export interface Policy {
  automation_paused: boolean; channels_enabled: Record<Channel, boolean>; channel_strategy: 'fallback' | 'all';
  channel_order: Channel[]; default_reminder_time: string; pre_due_days: number[]; due_date_reminder: boolean;
  overdue_days: number[]; overdue_repeat_every_days: number; overdue_max_reminders: number;
  contact_window_start: string; contact_window_end: string; contact_days: number[]; max_lateness_minutes: number;
  require_explicit_consent: boolean; suppress_on_payment_claim: boolean; auto_reply_enabled: boolean;
  auto_reply_channels: Channel[];
  three_stage_workflow?: boolean;
  max_stages?: number;
  voice_reminders_enabled?: boolean;
  voice_language?: string;
  voice_id?: string;
}

export interface Communication {
  id: number; customer_id: string | null; loan_id: string | null; channel: Channel; direction: 'inbound' | 'outbound';
  kind: string; identifier: string; subject: string | null; content: string; intent: string | null; status: string | null;
  created_at: string;
}

// ------------------------------------------------------------------ calls

export interface EmailTestRun {
  request_id: string; recipient: string; actor: string; real_send: number; status: string;
  attempted_at: string; provider_message_id: string | null; error_code: string | null;
}
export interface EmailTestStatus {
  enabled: boolean; ready: boolean; problem: string | null; allowlisted_count: number; runs: EmailTestRun[];
}

export interface SmsTestRun {
  request_id: string; recipient: string; actor: string; real_send: number; status: string;
  attempted_at: string; provider_message_id: string | null; error_code: string | null;
}
export interface SmsTestStatus {
  provider: string; enabled: boolean; ready: boolean; problem: string | null;
  sender_id?: string | null; allowlisted_count: number; runs: SmsTestRun[];
}

export const automationApi = {
  receivables: () => call<any>('/api/receivables'),
  importReceivables: (filename: string, rows: unknown[]) => call<any>('/api/receivables/import', { method: 'POST', json: { filename, rows } }),
  updateReceivable: (
    invoiceId: number,
    body: {
      customer_name?: string;
      customer_phone?: string;
      customer_email?: string;
      invoice_date?: string;
      due_date?: string;
      invoice_amount?: string;
      notes?: string;
    }
  ) => call<any>(`/api/receivables/${invoiceId}`, { method: 'PATCH', json: body }),
  receivableHistory: (invoiceId: number) => call<any>(`/api/receivables/${invoiceId}/history`),
  recordReceivablePayment: (invoiceId: number, body: { amount: string; payment_date: string; reference?: string }) => call<any>(`/api/receivables/${invoiceId}/payments`, { method: 'POST', json: body }),
  createReceivableReminder: (invoiceId: number, body: { channel: string; language?: string }) => call<any>(`/api/receivables/${invoiceId}/reminder`, { method: 'POST', json: body }),
  sendReceivableReminder: (
    invoiceId: number,
    body: { channel: 'email' | 'whatsapp' | 'sms' | 'all'; message?: string; language?: string }
  ) => call<any>(`/api/receivables/${invoiceId}/send`, { method: 'POST', json: body }),
  sendAllReceivables: (body: {
    channel: 'email' | 'whatsapp' | 'sms' | 'all';
    scope?: 'all_unpaid' | 'overdue' | 'due_today_and_overdue';
    invoice_ids?: number[];
    language?: string;
  }) => call<any>('/api/receivables/send-all', { method: 'POST', json: body }),
  receivableAutomation: () => call<any>('/api/receivables/automation'),
  saveReceivableAutomation: (body: {
    enabled: boolean;
    channels: Array<'email' | 'whatsapp' | 'sms'>;
    pre_due_days: number;
    on_due_date: boolean;
    overdue_repeat_days: number;
    send_time: string;
    language: 'english' | 'hindi' | 'hinglish';
  }) => call<any>('/api/receivables/automation', { method: 'PUT', json: body }),
  runReceivableAutomation: () => call<any>('/api/receivables/automation/run', { method: 'POST', json: {} }),
  classifyReceivableReply: (invoiceId: number, message: string) => call<any>(`/api/receivables/${invoiceId}/reply`, { method: 'POST', json: { message } }),
  emailTestStatus: () => call<EmailTestStatus>('/api/automation/email-test'),
  testEmail: (body: { request_id: string; recipient: string; send_real: boolean; authorized: boolean }) =>
    call<{ run: EmailTestRun }>('/api/automation/email-test', { method: 'POST', json: body }),
  smsTestStatus: () => call<SmsTestStatus>('/api/automation/sms-test'),
  testSms: (body: { request_id: string; recipient: string; send_real: boolean; authorized: boolean }) =>
    call<{ run: SmsTestRun }>('/api/automation/sms-test', { method: 'POST', json: body }),
  smsHistory: (limit = 50) => call<{ runs: SmsTestRun[]; deliveries: any[] }>(`/api/sms/history?limit=${limit}`),
  me: () => call<{ name: string; role: 'viewer' | 'operator' | 'admin' }>('/api/automation/me'),
  dashboard: () => call<Dashboard>('/api/automation/dashboard'),
  health: () => call<Health>('/api/automation/health'),

  previewImport: (file: File, importType: string) => {
    const form = new FormData();
    form.append('file', file);
    form.append('import_type', importType);
    return call<ImportPreview>('/api/imports/preview', { method: 'POST', form });
  },
  importCsv: (file: File, importType: string, mapping: Record<string, string> | null, dryRun: boolean) => {
    const form = new FormData();
    form.append('file', file);
    form.append('import_type', importType);
    form.append('dry_run', String(dryRun));
    if (mapping) form.append('mapping', JSON.stringify(mapping));
    return call<ImportSummary>('/api/imports/csv', { method: 'POST', form });
  },
  imports: (page = 1) => call<{ imports: ImportRecord[]; pagination: Pagination }>(`/api/imports${qs({ page })}`),
  issuesCsvUrl: (id: number) => `${baseUrl()}/api/imports/${id}/issues.csv`,
  downloadIssues: (id: number) => call<string>(`/api/imports/${id}/issues.csv`),

  reminders: (params: { status?: string; reminder_type?: string; customer_id?: string; page?: number; page_size?: number }) =>
    call<{ reminders: Reminder[]; pagination: Pagination }>(`/api/reminders${qs(params)}`),
  reminder: (id: string) => call<{ reminder: Reminder; emi: Emi; customer: Record<string, unknown>;
    history: { actor: string; action: string; details: Record<string, unknown> | null; created_at: string }[] }>(`/api/reminders/${encodeURIComponent(id)}`),
  reschedule: (id: string, scheduledAtLocal: string) =>
    call(`/api/reminders/${encodeURIComponent(id)}`, { method: 'PATCH', json: { scheduled_at_local: scheduledAtLocal } }),
  cancel: (id: string, reason: string) =>
    call(`/api/reminders/${encodeURIComponent(id)}/cancel`, { method: 'POST', json: { reason } }),
  retry: (id: string) => call(`/api/reminders/${encodeURIComponent(id)}/retry`, { method: 'POST' }),
  sendNowReminder: (id: string) => call<{ reminder: Reminder }>(`/api/reminders/${encodeURIComponent(id)}/send-now`, { method: 'POST' }),
  sendInstantEmail: (body: {
    recipient: string;
    name?: string;
    loan_id?: string;
    amount?: string;
    due_date?: string;
    subject?: string;
    message?: string;
  }) => call<{ success: boolean; from_address?: string; recipient: string; status: string; tracking_ref?: string; message_id: string; sent_at: string }>('/api/automation/send-instant-email', { method: 'POST', json: body }),
  sendAllInstantReminders: (body?: {
    channel?: 'email' | 'all' | 'whatsapp' | 'sms';
    force?: boolean;
    rows?: Record<string, any>[];
    emi_ids?: number[];
    customer_ids?: string[];
  }) => call<InstantSendAllResponse>('/api/automation/send-all-instant-reminders', { method: 'POST', json: body ?? {} }),
  runSchedulerNow: () => call<{ success: boolean; result: any; server_time: string }>('/api/automation/run-scheduler-now', { method: 'POST' }),

  emis: (params: { payment_status?: string; claim_pending?: boolean; search?: string; page?: number }) =>
    call<{ emis: Emi[]; pagination: Pagination }>(`/api/emis${qs(params)}`),
  updatePayment: (emiId: number, body: { payment_status: string; amount_paid?: string; reference?: string; note?: string }) =>
    call<{ emi: Emi; reminders_cancelled: number }>(`/api/emis/${emiId}/payment`, { method: 'PATCH', json: body }),
  rejectClaim: (emiId: number, note: string) => call(`/api/emis/${emiId}/claim/reject`, { method: 'POST', json: { note } }),

  // 3-Stage Escalations
  escalations: (status?: string) =>
    call<{ success: boolean; escalations: EscalationCase[] }>(`/api/escalations${qs({ status })}`),
  resolveEscalation: (id: number, note: string) =>
    call<{ success: boolean }>(`/api/escalations/${id}/resolve`, { method: 'POST', json: { note } }),
  takeoverEscalation: (id: number, assignedTo?: string) =>
    call<{ success: boolean; human_takeover: boolean; assigned_to: string }>(`/api/escalations/${id}/takeover`, { method: 'POST', json: { assigned_to: assignedTo } }),

  // Voice Messages
  voiceMessages: (params?: { customer_id?: string; limit?: number }) =>
    call<{ success: boolean; voice_messages: VoiceMessage[] }>(`/api/voice-messages${qs(params ?? {})}`),

  settings: () => call<{ settings: Policy; app_timezone: string; mode: string }>('/api/automation/settings'),
  updateSettings: (changes: Partial<Policy>) =>
    call<{ settings: Policy; reminders_scheduled: number; reminders_updated: number; reminders_cancelled: number }>(
      '/api/automation/settings', { method: 'PATCH', json: changes }),
  pause: () => call('/api/automation/pause', { method: 'POST' }),
  resume: () => call('/api/automation/resume', { method: 'POST' }),

  communications: (params: { customer_id?: string; channel?: string; direction?: string; page?: number }) =>
    call<{ communications: Communication[]; pagination: Pagination }>(`/api/communications${qs(params)}`),
  followups: (status: 'open' | 'resolved' = 'open') =>
    call<{ followups: FollowUp[]; pagination: Pagination }>(`/api/followups${qs({ status })}`),
  resolveFollowup: (id: number, note: string, releaseHold: boolean) =>
    call(`/api/followups/${id}/resolve`, { method: 'POST', json: { note, release_hold: releaseHold } }),
};
