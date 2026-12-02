import React, { useEffect, useMemo, useState } from 'react';
import {
  ArrowDownToLine,
  CalendarClock,
  CheckCircle2,
  Copy,
  FileUp,
  Mail,
  MessageSquare,
  Pencil,
  Play,
  Search,
  Send,
  Smartphone,
  Zap,
} from 'lucide-react';
import { automationApi } from '../../services/automation';
import { Modal } from '../common/Modal';
import { useToast } from '../common/Toast';

type Invoice = {
  id: number;
  customer_id: number;
  customer_name: string;
  customer_phone: string | null;
  customer_email: string | null;
  reference: string;
  source_type: string;
  invoice_date: string | null;
  due_date: string;
  original_paise: number;
  paid_paise: number;
  outstanding_paise: number;
  amount: string;
  paid: string;
  outstanding: string;
  notes: string;
  payment_status: string;
  is_overdue: boolean;
  days_overdue: number;
};

type ImportRecord = {
  [key: string]: string | number;
  row_number: number;
  customer_name: string;
  customer_phone: string;
  customer_email: string;
  invoice_number: string;
  invoice_date: string;
  due_date: string;
  invoice_amount: string;
  amount_paid: string;
  notes: string;
};

type AutomationSettings = {
  enabled: boolean;
  channels: Array<'email' | 'whatsapp' | 'sms'>;
  pre_due_days: number;
  on_due_date: boolean;
  overdue_repeat_days: number;
  send_time: string;
  language: 'english' | 'hindi' | 'hinglish';
  last_run_at?: string | null;
};

type ChannelOption = 'email' | 'whatsapp' | 'sms' | 'all';

const TEMPLATE =
  'customer_name,customer_phone,customer_email,invoice_number,invoice_date,due_date,invoice_amount,amount_paid,notes\nSharma Retail,9999999999,accounts@example.com,INV-1001,2026-11-01,2026-11-30,25000.00,5000.00,November stock order\n';
const FIELDS = [
  'customer_name',
  'customer_phone',
  'customer_email',
  'invoice_number',
  'invoice_date',
  'due_date',
  'invoice_amount',
  'amount_paid',
  'notes',
];
const SYNONYMS: Record<string, string[]> = {
  customer_name: ['customer_name', 'customer name', 'party name', 'party', 'client', 'name'],
  customer_phone: ['customer_phone', 'phone', 'mobile', 'mobile number', 'contact'],
  customer_email: ['customer_email', 'email', 'email address'],
  invoice_number: ['invoice_number', 'invoice number', 'invoice no', 'bill no', 'bill number', 'reference'],
  invoice_date: ['invoice_date', 'invoice date', 'bill date'],
  due_date: ['due_date', 'due date', 'payment due date'],
  invoice_amount: ['invoice_amount', 'invoice amount', 'bill amount', 'amount', 'total'],
  amount_paid: ['amount_paid', 'amount paid', 'paid amount', 'paid'],
  notes: ['notes', 'description', 'narration', 'remarks'],
};

const parseCsv = (source: string): string[][] => {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < source.length; i++) {
    const ch = source[i];
    if (ch === '"' && quoted && source[i + 1] === '"') {
      cell += '"';
      i++;
    } else if (ch === '"') quoted = !quoted;
    else if (ch === ',' && !quoted) {
      row.push(cell);
      cell = '';
    } else if ((ch === '\n' || ch === '\r') && !quoted) {
      if (ch === '\r' && source[i + 1] === '\n') i++;
      row.push(cell);
      if (row.some((x) => x.trim())) rows.push(row);
      row = [];
      cell = '';
    } else cell += ch;
  }
  row.push(cell);
  if (row.some((x) => x.trim())) rows.push(row);
  return rows;
};

const parseDate = (value: string): { iso: string | null; error: string | null } => {
  const v = value.trim();
  if (!v) return { iso: null, error: 'Due date is required.' };
  if (/^\d{4}-\d{2}-\d{2}$/.test(v)) {
    const d = new Date(`${v}T00:00:00Z`);
    return Number.isNaN(d.getTime()) ? { iso: null, error: 'Invalid calendar date.' } : { iso: v, error: null };
  }
  if (/^\d{1,2}[/-]\d{1,2}[/-]\d{4}$/.test(v)) {
    const [a, b] = v.split(/[/-]/).map(Number);
    if (a <= 12 && b <= 12) return { iso: null, error: 'Ambiguous date. Use YYYY-MM-DD.' };
    const day = a > 12 ? a : b;
    const month = a > 12 ? b : a;
    const d = new Date(Date.UTC(Number(v.slice(-4)), month - 1, day));
    return d.getUTCDate() === day && d.getUTCMonth() === month - 1
      ? { iso: d.toISOString().slice(0, 10), error: null }
      : { iso: null, error: 'Invalid calendar date.' };
  }
  return { iso: null, error: 'Use YYYY-MM-DD to avoid ambiguous dates.' };
};

const parseAmount = (value: string): number | null => {
  const cleaned = value.trim().replace(/[₹,\s]/g, '');
  if (!cleaned) return null;
  if (!/^\d+(\.\d{1,2})?$/.test(cleaned)) return null;
  const [whole, frac = ''] = cleaned.split('.');
  return Number(whole) * 100 + Number((frac + '00').slice(0, 2));
};

const format = (paise: number) =>
  new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(paise / 100);

const buildDefaultMessage = (inv: Invoice, language: string) => {
  if (language === 'hinglish') {
    return `Namaste ${inv.customer_name} ji, invoice ${inv.reference} ke liye ₹${inv.outstanding} pending hai (due date: ${inv.due_date}). Kripya payment clear karein ya invoice resend chahiye toh reply karein.`;
  }
  if (language === 'hindi') {
    return `नमस्ते ${inv.customer_name} जी, चालान ${inv.reference} के लिए ₹${inv.outstanding} बकाया है (देय तिथि: ${inv.due_date})। कृपया शीघ्र भुगतान करें या चालान पुनः भेजने के लिए उत्तर दें।`;
  }
  return `Hello ${inv.customer_name}, a polite reminder that invoice ${inv.reference} has ₹${inv.outstanding} outstanding and was due on ${inv.due_date}. Please reply if you have already paid or would like us to resend the invoice.`;
};

export const BusinessReceivablesPage: React.FC = () => {
  const { addToast } = useToast();
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [status, setStatus] = useState('all');
  const [customerFilter, setCustomerFilter] = useState('all');
  const [dueFilter, setDueFilter] = useState('all');

  // CSV Import state
  const [importOpen, setImportOpen] = useState(false);
  const [sourceName, setSourceName] = useState('');
  const [headers, setHeaders] = useState<string[]>([]);
  const [rawRows, setRawRows] = useState<string[][]>([]);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [mapped, setMapped] = useState<ImportRecord[]>([]);
  const [invalid, setInvalid] = useState<{ row_number: number; reason: string }[]>([]);
  const [previewLabels, setPreviewLabels] = useState<Record<number, string>>({});
  const [csvRawRows, setCsvRawRows] = useState<Record<number, string[]>>({});
  const [importResult, setImportResult] = useState<any>(null);
  const [dragOver, setDragOver] = useState(false);
  const [busy, setBusy] = useState(false);

  // Invoice detail modal state
  const [selected, setSelected] = useState<Invoice | null>(null);
  const [history, setHistory] = useState<any>(null);
  const [payment, setPayment] = useState('');
  const [paymentDate, setPaymentDate] = useState(new Date().toISOString().slice(0, 10));
  const [reminder, setReminder] = useState<any>(null);
  const [reply, setReply] = useState('');
  const [replyResult, setReplyResult] = useState<any>(null);

  // Edit modal state
  const [editing, setEditing] = useState<Invoice | null>(null);
  const [editForm, setEditForm] = useState({
    customer_name: '',
    customer_phone: '',
    customer_email: '',
    invoice_date: '',
    due_date: '',
    invoice_amount: '',
    notes: '',
  });
  const [editBusy, setEditBusy] = useState(false);

  // Send modal state (single invoice or bulk)
  const [sendTarget, setSendTarget] = useState<Invoice | 'bulk' | null>(null);
  const [sendChannel, setSendChannel] = useState<ChannelOption>('email');
  const [sendScope, setSendScope] = useState<'all_unpaid' | 'overdue' | 'due_today_and_overdue'>('all_unpaid');
  const [sendLanguage, setSendLanguage] = useState<'english' | 'hindi' | 'hinglish'>('english');
  const [sendMessage, setSendMessage] = useState('');
  const [sendBusy, setSendBusy] = useState(false);
  const [sendResult, setSendResult] = useState<any>(null);

  // Automate modal state
  const [automateOpen, setAutomateOpen] = useState(false);
  const [automation, setAutomation] = useState<AutomationSettings>({
    enabled: false,
    channels: ['email', 'whatsapp'],
    pre_due_days: 2,
    on_due_date: true,
    overdue_repeat_days: 3,
    send_time: '10:00',
    language: 'english',
  });
  const [automateBusy, setAutomateBusy] = useState(false);
  const [automateResult, setAutomateResult] = useState<any>(null);

  const load = async () => {
    setLoading(true);
    try {
      const [data, autoRes] = await Promise.all([
        automationApi.receivables(),
        automationApi.receivableAutomation().catch(() => null),
      ]);
      setInvoices(data.invoices ?? []);
      if (autoRes?.settings) setAutomation(autoRes.settings);
    } catch (e: any) {
      addToast({ type: 'error', title: 'Could not load receivables', message: e.message });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const summary = useMemo(() => {
    const todayIso = new Date().toISOString().slice(0, 10);
    return {
      total: invoices.reduce((n, x) => n + x.outstanding_paise, 0),
      overdue: invoices.filter((x) => x.is_overdue).reduce((n, x) => n + x.outstanding_paise, 0),
      today: invoices.filter((x) => x.due_date === todayIso).reduce((n, x) => n + x.outstanding_paise, 0),
      followups: invoices.filter((x) => x.outstanding_paise > 0 && x.due_date <= todayIso).length,
      unpaidCount: invoices.filter((x) => x.outstanding_paise > 0).length,
    };
  }, [invoices]);

  const customers = useMemo(() => Array.from(new Map(invoices.map((x) => [String(x.customer_id), x])).entries()), [invoices]);
  const focusedCustomer = invoices.filter((x) => String(x.customer_id) === customerFilter);
  const focusedOutstanding = focusedCustomer.reduce((sum, x) => sum + x.outstanding_paise, 0);

  const filtered = invoices.filter((x) => {
    const todayIso = new Date().toISOString().slice(0, 10);
    return (
      (status === 'all' || (status === 'overdue' ? x.is_overdue : x.payment_status === status)) &&
      (customerFilter === 'all' || String(x.customer_id) === customerFilter) &&
      (dueFilter === 'all' ||
        (dueFilter === 'today'
          ? x.due_date === todayIso
          : dueFilter === 'upcoming'
            ? x.due_date >= todayIso
            : x.due_date < todayIso)) &&
      `${x.customer_name} ${x.reference}`.toLowerCase().includes(search.toLowerCase())
    );
  });

  const runPreview = (h: string[], rows: string[][], activeMapping: Record<string, string>) => {
    const index = Object.fromEntries(h.map((col, i) => [col, i]));
    const good: ImportRecord[] = [];
    const bad: { row_number: number; reason: string }[] = [];
    const refs = new Set<string>();
    const labels: Record<number, string> = {};
    rows.forEach((cells, i) => {
      const row: ImportRecord = { row_number: i + 2 } as ImportRecord;
      FIELDS.forEach((field) => {
        row[field] = cells[index[activeMapping[field]] ?? -1] ?? '';
      });
      const errors: string[] = [];
      if (!row.customer_name.trim()) errors.push('Customer name is required.');
      if (!row.invoice_number.trim()) errors.push('Invoice number is required.');
      const date = parseDate(row.due_date);
      if (date.error) errors.push(date.error);
      else row.due_date = date.iso!;
      if (row.invoice_date) {
        const idate = parseDate(row.invoice_date);
        if (idate.error) errors.push(`Invoice date: ${idate.error}`);
        else row.invoice_date = idate.iso!;
      }
      if (parseAmount(row.invoice_amount) === null || parseAmount(row.invoice_amount) === 0)
        errors.push('Invoice amount must be greater than zero.');
      if (row.amount_paid.trim() && parseAmount(row.amount_paid) === null)
        errors.push('Paid amount must be a valid INR amount.');
      if (row.amount_paid.trim() && (parseAmount(row.amount_paid) ?? 0) > (parseAmount(row.invoice_amount) ?? 0))
        errors.push('Paid amount cannot exceed invoice amount.');
      const key = row.invoice_number.trim().toLowerCase();
      if (refs.has(key)) errors.push('Duplicate invoice reference within this file.');
      refs.add(key);
      const existing = invoices.find((x) => x.reference.toLowerCase() === key);
      if (existing) {
        const same =
          existing.customer_name.toLowerCase() === row.customer_name.trim().toLowerCase() &&
          existing.due_date === row.due_date &&
          existing.original_paise === parseAmount(row.invoice_amount) &&
          existing.invoice_date === (row.invoice_date || null) &&
          existing.paid_paise === (parseAmount(row.amount_paid || '0') ?? 0);
        if (same) labels[i + 2] = 'Duplicate · existing invoice unchanged';
        else errors.push('Conflict · invoice reference exists with different details; review before update.');
      }
      if (errors.length) bad.push({ row_number: i + 2, reason: errors.join(' ') });
      else {
        labels[i + 2] = labels[i + 2] ?? 'New invoice';
        good.push({ ...row, amount_paid: row.amount_paid.trim() || '0' });
      }
    });
    setMapped(good);
    setInvalid(bad);
    setPreviewLabels(labels);
  };

  const startImport = (file: File) => {
    void file.text().then((text) => {
      const rows = parseCsv(text);
      if (!rows.length) {
        addToast({ type: 'error', title: 'Empty CSV', message: 'Choose a CSV with a header row.' });
        return;
      }
      const h = rows[0].map((x) => x.trim());
      const bodyRows = rows.slice(1);
      setHeaders(h);
      setRawRows(bodyRows);
      setCsvRawRows(Object.fromEntries(bodyRows.map((r, i) => [i + 2, r])));
      setSourceName(file.name);
      const detected: Record<string, string> = {};
      for (const field of FIELDS) {
        const normalize = (v: string) => v.toLowerCase().replace(/[_-]/g, ' ').trim();
        const found = h.find((v) => SYNONYMS[field].some((x) => normalize(x) === normalize(v)));
        if (found) detected[field] = found;
      }
      setMapping(detected);
      setImportResult(null);
      if (['customer_name', 'invoice_number', 'due_date', 'invoice_amount'].every((f) => Boolean(detected[f]))) {
        runPreview(h, bodyRows, detected);
      } else {
        setMapped([]);
        setInvalid([]);
        setPreviewLabels({});
      }
    });
  };

  const preview = () => runPreview(headers, rawRows, mapping);

  const commit = async () => {
    setBusy(true);
    try {
      const result = await automationApi.importReceivables(sourceName, mapped);
      setImportResult(result);
      setInvalid((prev) => [...prev, ...result.rejected]);
      await load();
      addToast({
        type: result.rejected?.length ? 'warning' : 'success',
        title: 'Import complete',
        message: `${result.imported} new, ${result.unchanged} unchanged, ${(result.rejected ?? []).length + invalid.length} rejected.`,
      });
    } catch (e: any) {
      addToast({ type: 'error', title: 'Import failed', message: e.message });
    } finally {
      setBusy(false);
    }
  };

  const openInvoice = async (invoice: Invoice) => {
    setSelected(invoice);
    setReminder(null);
    setReplyResult(null);
    try {
      setHistory(await automationApi.receivableHistory(invoice.id));
    } catch {
      setHistory({ payments: [], followups: [] });
    }
  };

  const openEdit = (invoice: Invoice) => {
    setEditing(invoice);
    setEditForm({
      customer_name: invoice.customer_name,
      customer_phone: invoice.customer_phone ?? '',
      customer_email: invoice.customer_email ?? '',
      invoice_date: invoice.invoice_date ?? '',
      due_date: invoice.due_date,
      invoice_amount: invoice.amount,
      notes: invoice.notes ?? '',
    });
  };

  const saveEdit = async () => {
    if (!editing) return;
    setEditBusy(true);
    try {
      const res = await automationApi.updateReceivable(editing.id, editForm);
      addToast({ type: 'success', title: 'Invoice updated', message: `${editing.reference} saved.` });
      setEditing(null);
      await load();
      if (selected?.id === editing.id && res?.invoice) {
        setSelected(res.invoice);
      }
    } catch (e: any) {
      addToast({ type: 'error', title: 'Update failed', message: e.message });
    } finally {
      setEditBusy(false);
    }
  };

  const openSend = (target: Invoice | 'bulk') => {
    setSendTarget(target);
    setSendResult(null);
    const defaultLang = automation.language || 'english';
    setSendLanguage(defaultLang);
    if (target === 'bulk') {
      setSendChannel('email');
      setSendMessage('');
    } else {
      setSendChannel(target.customer_email ? 'email' : target.customer_phone ? 'whatsapp' : 'all');
      setSendMessage(buildDefaultMessage(target, defaultLang));
    }
  };

  const submitSend = async () => {
    if (!sendTarget) return;
    setSendBusy(true);
    setSendResult(null);
    try {
      if (sendTarget === 'bulk') {
        const res = await automationApi.sendAllReceivables({
          channel: sendChannel,
          scope: sendScope,
          language: sendLanguage,
        });
        setSendResult(res);
        addToast({
          type: res.failed_count > 0 && res.sent_count === 0 ? 'warning' : 'success',
          title: 'Reminders processed',
          message: `${res.sent_count} sent, ${res.skipped_count} skipped, ${res.failed_count} failed across ${res.processed} invoice(s).`,
        });
      } else {
        const res = await automationApi.sendReceivableReminder(sendTarget.id, {
          channel: sendChannel,
          message: sendMessage,
          language: sendLanguage,
        });
        setSendResult(res);
        addToast({
          type: res.sent_count > 0 ? 'success' : 'warning',
          title: res.sent_count > 0 ? 'Reminder sent' : 'Reminder not sent',
          message: res.results?.[0]?.detail || `${res.sent_count} sent, ${res.skipped_count} skipped.`,
        });
        if (selected?.id === sendTarget.id) {
          setHistory(await automationApi.receivableHistory(sendTarget.id));
        }
      }
    } catch (e: any) {
      addToast({ type: 'error', title: 'Send failed', message: e.message });
    } finally {
      setSendBusy(false);
    }
  };

  const toggleAutoChannel = (ch: 'email' | 'whatsapp' | 'sms') => {
    setAutomation((prev) => {
      const exists = prev.channels.includes(ch);
      const next = exists ? prev.channels.filter((c) => c !== ch) : [...prev.channels, ch];
      return { ...prev, channels: next.length ? next : [ch] };
    });
  };

  const saveAutomation = async () => {
    setAutomateBusy(true);
    setAutomateResult(null);
    try {
      const res = await automationApi.saveReceivableAutomation({
        enabled: automation.enabled,
        channels: automation.channels,
        pre_due_days: automation.pre_due_days,
        on_due_date: automation.on_due_date,
        overdue_repeat_days: automation.overdue_repeat_days,
        send_time: automation.send_time,
        language: automation.language,
      });
      if (res?.settings) setAutomation(res.settings);
      addToast({
        type: 'success',
        title: res?.settings?.enabled ? 'Automation enabled' : 'Automation paused',
        message: 'Receivables auto-reminder rules saved.',
      });
    } catch (e: any) {
      addToast({ type: 'error', title: 'Could not save automation', message: e.message });
    } finally {
      setAutomateBusy(false);
    }
  };

  const runAutomationNow = async () => {
    setAutomateBusy(true);
    setAutomateResult(null);
    try {
      if (!automation.enabled) {
        const saved = await automationApi.saveReceivableAutomation({
          enabled: true,
          channels: automation.channels,
          pre_due_days: automation.pre_due_days,
          on_due_date: automation.on_due_date,
          overdue_repeat_days: automation.overdue_repeat_days,
          send_time: automation.send_time,
          language: automation.language,
        });
        if (saved?.settings) setAutomation(saved.settings);
      }
      const res = await automationApi.runReceivableAutomation();
      if (res?.settings) setAutomation(res.settings);
      setAutomateResult(res);
      addToast({
        type: 'success',
        title: 'Automation run complete',
        message: `Processed ${res.processed} invoice(s): ${res.sent_count} sent, ${res.skipped_count} skipped.`,
      });
    } catch (e: any) {
      addToast({ type: 'error', title: 'Automation run failed', message: e.message });
    } finally {
      setAutomateBusy(false);
    }
  };

  const addPayment = async () => {
    if (!selected || !payment) return;
    setBusy(true);
    try {
      await automationApi.recordReceivablePayment(selected.id, { amount: payment, payment_date: paymentDate });
      setPayment('');
      await load();
      const fresh = (await automationApi.receivables()).invoices.find((x: Invoice) => x.id === selected.id);
      if (fresh) {
        setSelected(fresh);
        setHistory(await automationApi.receivableHistory(fresh.id));
      }
      addToast({ type: 'success', title: 'Payment recorded', message: 'Invoice balance updated.' });
    } catch (e: any) {
      addToast({ type: 'error', title: 'Payment not recorded', message: e.message });
    } finally {
      setBusy(false);
    }
  };

  const createReminder = async () => {
    if (!selected) return;
    try {
      setReminder(await automationApi.createReceivableReminder(selected.id, { channel: 'preview' }));
    } catch (e: any) {
      addToast({ type: 'error', title: 'Reminder unavailable', message: e.message });
    }
  };

  const classify = async () => {
    if (!selected || !reply.trim()) return;
    try {
      setReplyResult(await automationApi.classifyReceivableReply(selected.id, reply));
      const h = await automationApi.receivableHistory(selected.id);
      setHistory(h);
      setReply('');
    } catch (e: any) {
      addToast({ type: 'error', title: 'Reply not classified', message: e.message });
    }
  };

  const downloadRejected = () => {
    const quote = (v: string) => `"${v.replace(/"/g, '""')}"`;
    const csv = [
      ['row_number', ...headers, 'reason'].map(quote).join(','),
      ...invalid.map((x) => [String(x.row_number), ...(csvRawRows[x.row_number] ?? []), x.reason].map((v) => quote(String(v))).join(',')),
    ].join('\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'receivables-rejected.csv';
    a.click();
    URL.revokeObjectURL(url);
  };

  const downloadTemplate = () => {
    const url = URL.createObjectURL(new Blob([TEMPLATE], { type: 'text/csv' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'repayx-receivables-template.csv';
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleCsvPicked = (file?: File) => {
    if (!file) return;
    startImport(file);
    setImportOpen(true);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) handleCsvPicked(file);
  };

  return (
    <div className="mx-auto max-w-7xl space-y-5">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-slate-900">Business Receivables</h1>
            <span className="rounded-full bg-emerald-50 px-2.5 py-1 text-[10px] font-bold text-emerald-700">
              Persisted · {format(0).slice(0, 1)} INR
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            Invoices, customer balances, payments, and follow-ups. No reminders are sent during import.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => {
              setAutomateResult(null);
              setAutomateOpen(true);
            }}
            className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-xs font-semibold transition-colors ${
              automation.enabled
                ? 'border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100'
                : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            <CalendarClock className="h-4 w-4 text-emerald-700" />
            <span>Automate</span>
            {automation.enabled && (
              <span className="rounded-full bg-emerald-700 px-1.5 py-0.5 text-[9px] font-bold text-white">ON</span>
            )}
          </button>

          <button
            type="button"
            disabled={summary.unpaidCount === 0}
            onClick={() => openSend('bulk')}
            className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-bold text-emerald-800 hover:bg-emerald-100 disabled:cursor-not-allowed disabled:opacity-40 transition-colors"
          >
            <Send className="h-4 w-4" />
            <span>Send Reminders</span>
          </button>

          <button
            type="button"
            onClick={downloadTemplate}
            className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-semibold hover:bg-slate-50"
          >
            <ArrowDownToLine className="h-4 w-4" />
            CSV template
          </button>

          <label className="flex cursor-pointer items-center gap-2 rounded-xl bg-emerald-700 px-3.5 py-2 text-xs font-bold text-white hover:bg-emerald-800 transition-colors">
            <FileUp className="h-4 w-4" />
            Upload CSV
            <input
              type="file"
              accept=".csv,text/csv"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = '';
                handleCsvPicked(f);
              }}
            />
          </label>
        </div>
      </header>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[
          ['Total Outstanding', summary.total],
          ['Overdue Amount', summary.overdue],
          ['Due Today', summary.today],
          ['Follow-ups Due', summary.followups],
        ].map(([label, value]) => (
          <div key={String(label)} className="rounded-2xl border border-slate-200 bg-white p-4">
            <p className="text-xs text-slate-500">{label}</p>
            <p className="mt-2 text-xl font-bold text-slate-900">
              {typeof value === 'number' && String(label) !== 'Follow-ups Due' ? format(value) : value}
            </p>
          </div>
        ))}
      </section>

      {customerFilter !== 'all' && focusedCustomer.length > 0 && (
        <section className="rounded-2xl border border-emerald-200 bg-emerald-50 p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="font-bold">{focusedCustomer[0].customer_name}</h2>
              <p className="text-slate-600">
                {focusedCustomer.length} invoice(s) · Total outstanding {format(focusedOutstanding)}
              </p>
            </div>
            <p className="text-slate-600">{focusedCustomer[0].customer_phone || focusedCustomer[0].customer_email || 'No contact on file'}</p>
          </div>
        </section>
      )}

      <section className="rounded-2xl border border-slate-200 bg-white p-4">
        <div className="mb-4 grid gap-2 md:grid-cols-4">
          <label className="relative">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
            <input
              className="w-full rounded-xl border border-slate-200 py-2 pl-9 pr-3 text-xs"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search customer or invoice"
            />
          </label>
          <select
            className="rounded-xl border border-slate-200 px-3 py-2 text-xs"
            value={customerFilter}
            onChange={(e) => setCustomerFilter(e.target.value)}
          >
            <option value="all">All customers</option>
            {customers.map(([id, row]) => (
              <option key={id} value={id}>
                {row.customer_name}
              </option>
            ))}
          </select>
          <select
            className="rounded-xl border border-slate-200 px-3 py-2 text-xs"
            value={dueFilter}
            onChange={(e) => setDueFilter(e.target.value)}
          >
            <option value="all">All due dates</option>
            <option value="today">Due today</option>
            <option value="upcoming">Due today or later</option>
            <option value="overdue">Overdue</option>
          </select>
          <select
            className="rounded-xl border border-slate-200 px-3 py-2 text-xs"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="all">All payment statuses</option>
            <option>Unpaid</option>
            <option>Partially Paid</option>
            <option>Paid</option>
            <option value="overdue">Overdue</option>
          </select>
        </div>

        {loading ? (
          <p className="p-8 text-center text-sm text-slate-500">Loading invoices…</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  {['Customer', 'Invoice', 'Due Date', 'Outstanding', 'Payment Status', 'Overdue', 'Actions'].map((x) => (
                    <th key={x} className="border-b px-3 py-3 font-semibold">
                      {x}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.map((x) => (
                  <tr key={x.id} className="border-b last:border-0 hover:bg-slate-50">
                    <td className="px-3 py-3">
                      <button className="text-left font-bold text-slate-900" onClick={() => void openInvoice(x)}>
                        {x.customer_name}
                      </button>
                      <div className="mt-1 text-[10px] text-slate-500">
                        {x.customer_phone || x.customer_email || 'No contact on file'}
                      </div>
                    </td>
                    <td className="px-3 py-3 font-mono">{x.reference}</td>
                    <td className="px-3 py-3">{x.due_date}</td>
                    <td className="px-3 py-3 font-bold">{format(x.outstanding_paise)}</td>
                    <td className="px-3 py-3">{x.payment_status}</td>
                    <td className="px-3 py-3">{x.is_overdue ? `${x.days_overdue} days overdue` : '—'}</td>
                    <td className="px-3 py-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          disabled={x.outstanding_paise === 0}
                          onClick={() => openSend(x)}
                          className="inline-flex items-center gap-1 rounded-lg bg-emerald-700 px-2.5 py-1.5 text-[11px] font-semibold text-white hover:bg-emerald-800 disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          <Send className="h-3 w-3" />
                          Send
                        </button>
                        <button
                          type="button"
                          onClick={() => openEdit(x)}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-semibold text-slate-700 hover:bg-slate-100"
                        >
                          <Pencil className="h-3 w-3" />
                          Edit
                        </button>
                        <button
                          type="button"
                          onClick={() => void openInvoice(x)}
                          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-semibold text-slate-700 hover:bg-slate-100"
                        >
                          Open
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>

            {!filtered.length &&
              (invoices.length === 0 ? (
                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragOver(true);
                  }}
                  onDragLeave={() => setDragOver(false)}
                  onDrop={handleDrop}
                  className={`mt-4 flex flex-col items-center justify-center rounded-2xl border-2 border-dashed p-8 text-center transition-colors ${
                    dragOver ? 'border-emerald-600 bg-emerald-50/70' : 'border-slate-200 bg-slate-50/60'
                  }`}
                >
                  <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-emerald-100 text-emerald-700">
                    <FileUp className="h-5 w-5" />
                  </div>
                  <p className="text-sm font-bold text-slate-900">Upload your Business Receivables CSV</p>
                  <p className="mt-1 max-w-md text-xs text-slate-500">
                    Drag & drop a <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">.csv</code> file here, or click below to select your file and preview invoices before saving.
                  </p>
                  <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
                    <label className="flex cursor-pointer items-center gap-2 rounded-xl bg-emerald-700 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-800 transition-colors">
                      <FileUp className="h-4 w-4" />
                      Upload CSV File
                      <input
                        type="file"
                        accept=".csv,text/csv"
                        className="hidden"
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          e.target.value = '';
                          handleCsvPicked(f);
                        }}
                      />
                    </label>
                    <button
                      type="button"
                      onClick={downloadTemplate}
                      className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                    >
                      <ArrowDownToLine className="h-4 w-4" />
                      Download CSV template
                    </button>
                  </div>
                </div>
              ) : (
                <p className="p-8 text-center text-sm text-slate-500">No invoices match these filters.</p>
              ))}
          </div>
        )}
      </section>

      {/* CSV Import Modal */}
      {importOpen && (
        <Modal isOpen={importOpen} onClose={() => setImportOpen(false)} title="Upload & Import Business Invoices CSV">
          <div className="max-h-[75vh] space-y-4 overflow-y-auto">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-slate-600">
                {sourceName ? (
                  <>
                    File: <span className="font-semibold text-slate-900">{sourceName}</span> ·{' '}
                  </>
                ) : null}
                Map spreadsheet columns, inspect row issues, then confirm. CSV upload never sends reminders.
              </p>
              <label className="cursor-pointer rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-semibold text-slate-700 hover:bg-slate-50">
                Choose another CSV
                <input
                  type="file"
                  accept=".csv,text/csv"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    e.target.value = '';
                    if (f) startImport(f);
                  }}
                />
              </label>
            </div>
            {!mapped.length && !rawRows.length ? (
              <label
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={handleDrop}
                className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed p-8 text-center text-sm transition-colors ${
                  dragOver ? 'border-emerald-600 bg-emerald-50' : 'border-slate-200 hover:bg-slate-50'
                }`}
              >
                <FileUp className="mb-2 h-6 w-6 text-emerald-700" />
                <span className="font-semibold text-slate-800">Click or drop a CSV file here</span>
                <input
                  type="file"
                  accept=".csv,text/csv"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    e.target.value = '';
                    if (f) startImport(f);
                  }}
                />
              </label>
            ) : (
              <>
                <div className="grid gap-2 sm:grid-cols-3">
                  {FIELDS.map((field) => (
                    <label key={field} className="text-[11px] font-semibold">
                      {field}
                      {['customer_name', 'invoice_number', 'due_date', 'invoice_amount'].includes(field) ? ' *' : ''}
                      <select
                        className="mt-1 w-full rounded-lg border p-2 text-xs"
                        value={mapping[field] ?? ''}
                        onChange={(e) => setMapping({ ...mapping, [field]: e.target.value })}
                      >
                        <option value="">Not mapped</option>
                        {headers.map((h) => (
                          <option key={h} value={h}>
                            {h}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
                <button onClick={preview} className="rounded-xl bg-slate-800 px-3 py-2 text-xs font-bold text-white">
                  Preview rows
                </button>
                {(mapped.length > 0 || invalid.length > 0) && (
                  <>
                    <p className="text-xs">
                      Preview: {mapped.length} valid rows, {invalid.length} invalid rows. Duplicate references are rejected during save; changed existing invoices require review and are not overwritten.
                    </p>
                    <div className="max-h-48 overflow-auto rounded-lg border">
                      {mapped.slice(0, 8).map((r) => (
                        <div key={r.row_number} className="border-b p-2 text-[11px]">
                          Row {r.row_number}: {previewLabels[r.row_number]} · {r.customer_name} · {r.invoice_number} · {r.invoice_amount} · paid {r.amount_paid || '0'} · due {r.due_date}
                        </div>
                      ))}
                      {invalid.map((x) => (
                        <div key={`bad${x.row_number}`} className="p-2 text-[11px] text-rose-700">
                          Row {x.row_number}: {x.reason}
                        </div>
                      ))}
                    </div>
                    {invalid.length > 0 && (
                      <button onClick={downloadRejected} className="rounded-lg border px-3 py-2 text-xs">
                        Download rejected rows and reasons
                      </button>
                    )}
                    <div className="flex justify-end gap-2">
                      <button onClick={() => setImportOpen(false)} className="rounded-lg border px-3 py-2 text-xs">
                        Cancel
                      </button>
                      <button
                        disabled={!mapped.length || busy}
                        onClick={() => void commit()}
                        className="rounded-lg bg-emerald-700 px-4 py-2 text-xs font-bold text-white disabled:opacity-40"
                      >
                        {busy ? 'Saving…' : `Confirm import ${mapped.length} valid rows`}
                      </button>
                    </div>
                  </>
                )}
                {importResult && (
                  <p className="rounded-lg bg-emerald-50 p-3 text-xs">
                    Saved {importResult.imported}; unchanged {importResult.unchanged}; rejected {importResult.rejected?.length}.
                  </p>
                )}
              </>
            )}
          </div>
        </Modal>
      )}

      {/* Edit Invoice Modal */}
      {editing && (
        <Modal isOpen onClose={() => setEditing(null)} title={`Edit Invoice · ${editing.reference}`}>
          <div className="space-y-3 text-xs">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="font-semibold text-slate-700">
                Customer Name *
                <input
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={editForm.customer_name}
                  onChange={(e) => setEditForm({ ...editForm, customer_name: e.target.value })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Phone Number
                <input
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={editForm.customer_phone}
                  onChange={(e) => setEditForm({ ...editForm, customer_phone: e.target.value })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Email Address
                <input
                  type="email"
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={editForm.customer_email}
                  onChange={(e) => setEditForm({ ...editForm, customer_email: e.target.value })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Invoice Amount (INR) *
                <input
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={editForm.invoice_amount}
                  onChange={(e) => setEditForm({ ...editForm, invoice_amount: e.target.value })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Invoice Date
                <input
                  type="date"
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={editForm.invoice_date}
                  onChange={(e) => setEditForm({ ...editForm, invoice_date: e.target.value })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Due Date *
                <input
                  type="date"
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={editForm.due_date}
                  onChange={(e) => setEditForm({ ...editForm, due_date: e.target.value })}
                />
              </label>
            </div>
            <label className="block font-semibold text-slate-700">
              Notes
              <textarea
                rows={2}
                className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                value={editForm.notes}
                onChange={(e) => setEditForm({ ...editForm, notes: e.target.value })}
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setEditing(null)} className="rounded-lg border px-3 py-2 text-xs font-semibold">
                Cancel
              </button>
              <button
                type="button"
                disabled={editBusy || !editForm.customer_name.trim() || !editForm.due_date || !editForm.invoice_amount}
                onClick={() => void saveEdit()}
                className="rounded-lg bg-emerald-700 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-800 disabled:opacity-40"
              >
                {editBusy ? 'Saving…' : 'Save Changes'}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Send Reminder Modal (Single or Bulk) */}
      {sendTarget && (
        <Modal
          isOpen
          onClose={() => setSendTarget(null)}
          title={sendTarget === 'bulk' ? 'Send Reminders to Unpaid Invoices' : `Send Reminder · ${sendTarget.reference}`}
        >
          <div className="space-y-4 text-xs">
            {sendTarget !== 'bulk' ? (
              <div className="rounded-xl bg-slate-50 p-3">
                <div className="font-bold text-slate-900">
                  {sendTarget.customer_name} · Outstanding {format(sendTarget.outstanding_paise)}
                </div>
                <div className="mt-1 text-slate-600">
                  Email: {sendTarget.customer_email || 'Not on file'} · Phone: {sendTarget.customer_phone || 'Not on file'}
                </div>
              </div>
            ) : (
              <label className="block font-semibold text-slate-700">
                Target Scope
                <select
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={sendScope}
                  onChange={(e) => setSendScope(e.target.value as any)}
                >
                  <option value="all_unpaid">All Unpaid / Partially Paid ({summary.unpaidCount})</option>
                  <option value="due_today_and_overdue">Due Today & Overdue ({summary.followups})</option>
                  <option value="overdue">Overdue Only</option>
                </select>
              </label>
            )}

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="font-semibold text-slate-700">
                Channel
                <select
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={sendChannel}
                  onChange={(e) => setSendChannel(e.target.value as ChannelOption)}
                >
                  <option value="email">Email</option>
                  <option value="whatsapp">WhatsApp</option>
                  <option value="sms">SMS</option>
                  <option value="all">All Channels</option>
                </select>
              </label>
              <label className="font-semibold text-slate-700">
                Language
                <select
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={sendLanguage}
                  onChange={(e) => {
                    const nextLang = e.target.value as 'english' | 'hindi' | 'hinglish';
                    setSendLanguage(nextLang);
                    if (sendTarget !== 'bulk') {
                      setSendMessage(buildDefaultMessage(sendTarget, nextLang));
                    }
                  }}
                >
                  <option value="english">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hindi">Hindi</option>
                </select>
              </label>
            </div>

            {sendTarget !== 'bulk' && (
              <label className="block font-semibold text-slate-700">
                Reminder Message
                <textarea
                  rows={4}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={sendMessage}
                  onChange={(e) => setSendMessage(e.target.value)}
                />
              </label>
            )}

            {sendResult && (
              <div className="space-y-1.5 rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                <div className="flex items-center gap-1.5 font-bold text-emerald-900">
                  <CheckCircle2 className="h-4 w-4" />
                  Sent: {sendResult.sent_count} · Skipped: {sendResult.skipped_count} · Failed: {sendResult.failed_count}
                </div>
                {(sendResult.results ?? []).slice(0, 6).map((r: any, idx: number) => (
                  <div key={idx} className="text-[11px] text-slate-700">
                    {r.reference} ({r.channel}): <b>{r.status}</b> — {r.detail}
                  </div>
                ))}
              </div>
            )}

            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setSendTarget(null)} className="rounded-lg border px-3 py-2 text-xs font-semibold">
                Close
              </button>
              <button
                type="button"
                disabled={sendBusy}
                onClick={() => void submitSend()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-700 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-800 disabled:opacity-40"
              >
                <Send className="h-3.5 w-3.5" />
                {sendBusy ? 'Sending…' : 'Send Now'}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Automate Receivables Modal */}
      {automateOpen && (
        <Modal isOpen onClose={() => setAutomateOpen(false)} title="Automate Business Receivables Reminders">
          <div className="space-y-4 text-xs">
            <label className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-200 bg-slate-50 p-3">
              <div>
                <div className="font-bold text-slate-900">Enable Automated Follow-ups</div>
                <div className="text-[11px] text-slate-500">
                  Automatically trigger reminders before due date, on due date, and for overdue invoices.
                </div>
              </div>
              <input
                type="checkbox"
                className="h-4 w-4 accent-emerald-700"
                checked={automation.enabled}
                onChange={(e) => setAutomation({ ...automation, enabled: e.target.checked })}
              />
            </label>

            <div>
              <div className="mb-1.5 font-semibold text-slate-700">Automation Channels</div>
              <div className="flex flex-wrap gap-2">
                {([
                  ['email', 'Email', Mail],
                  ['whatsapp', 'WhatsApp', MessageSquare],
                  ['sms', 'SMS', Smartphone],
                ] as const).map(([ch, label, Icon]) => {
                  const active = automation.channels.includes(ch);
                  return (
                    <button
                      key={ch}
                      type="button"
                      onClick={() => toggleAutoChannel(ch)}
                      className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
                        active ? 'border-emerald-600 bg-emerald-50 text-emerald-800' : 'border-slate-200 bg-white text-slate-600'
                      }`}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="font-semibold text-slate-700">
                Pre-Due Reminder (days before)
                <input
                  type="number"
                  min={0}
                  max={30}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={automation.pre_due_days}
                  onChange={(e) => setAutomation({ ...automation, pre_due_days: Number(e.target.value) || 0 })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Overdue Repeat Every (days)
                <input
                  type="number"
                  min={1}
                  max={30}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={automation.overdue_repeat_days}
                  onChange={(e) => setAutomation({ ...automation, overdue_repeat_days: Math.max(1, Number(e.target.value) || 1) })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Daily Send Time
                <input
                  type="time"
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={automation.send_time}
                  onChange={(e) => setAutomation({ ...automation, send_time: e.target.value })}
                />
              </label>
              <label className="font-semibold text-slate-700">
                Language
                <select
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-normal"
                  value={automation.language}
                  onChange={(e) => setAutomation({ ...automation, language: e.target.value as any })}
                >
                  <option value="english">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hindi">Hindi</option>
                </select>
              </label>
            </div>

            <label className="flex items-center gap-2 font-semibold text-slate-700">
              <input
                type="checkbox"
                className="h-4 w-4 accent-emerald-700"
                checked={automation.on_due_date}
                onChange={(e) => setAutomation({ ...automation, on_due_date: e.target.checked })}
              />
              Send reminder on invoice due date
            </label>

            {automation.last_run_at && (
              <p className="text-[11px] text-slate-500">Last automation run: {automation.last_run_at}</p>
            )}

            {automateResult && (
              <div className="space-y-1 rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                <div className="font-bold text-emerald-900">
                  Run summary: {automateResult.processed} invoice(s) · {automateResult.sent_count} sent · {automateResult.skipped_count} skipped
                </div>
                {(automateResult.results ?? []).slice(0, 5).map((r: any, i: number) => (
                  <div key={i} className="text-[11px] text-slate-700">
                    {r.reference} ({r.channel}): <b>{r.status}</b> — {r.detail}
                  </div>
                ))}
              </div>
            )}

            <div className="flex flex-wrap justify-between gap-2 pt-2">
              <button
                type="button"
                disabled={automateBusy || summary.unpaidCount === 0}
                onClick={() => void runAutomationNow()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-600 bg-emerald-50 px-3.5 py-2 text-xs font-bold text-emerald-800 hover:bg-emerald-100 disabled:opacity-40"
              >
                <Play className="h-3.5 w-3.5" />
                Run Automation Now
              </button>
              <div className="flex gap-2">
                <button type="button" onClick={() => setAutomateOpen(false)} className="rounded-lg border px-3 py-2 text-xs font-semibold">
                  Close
                </button>
                <button
                  type="button"
                  disabled={automateBusy}
                  onClick={() => void saveAutomation()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-700 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-800 disabled:opacity-40"
                >
                  <Zap className="h-3.5 w-3.5" />
                  {automateBusy ? 'Saving…' : 'Save Automation'}
                </button>
              </div>
            </div>
          </div>
        </Modal>
      )}

      {/* Invoice Detail Modal */}
      {selected && (
        <Modal isOpen onClose={() => setSelected(null)} title={`${selected.customer_name} · ${selected.reference}`}>
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-slate-50 p-3 text-xs">
              <div className="grid flex-1 grid-cols-2 gap-2">
                <p>
                  Invoice amount <b>{format(selected.original_paise)}</b>
                </p>
                <p>
                  Outstanding <b>{format(selected.outstanding_paise)}</b>
                </p>
                <p>
                  Due date <b>{selected.due_date}</b>
                </p>
                <p>
                  Status{' '}
                  <b>
                    {selected.payment_status}
                    {selected.is_overdue ? ` · ${selected.days_overdue} days overdue` : ''}
                  </b>
                </p>
              </div>
              <div className="flex gap-1.5">
                <button
                  type="button"
                  onClick={() => openEdit(selected)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-semibold"
                >
                  <Pencil className="h-3 w-3" />
                  Edit
                </button>
                <button
                  type="button"
                  disabled={selected.outstanding_paise === 0}
                  onClick={() => openSend(selected)}
                  className="inline-flex items-center gap-1 rounded-lg bg-emerald-700 px-2.5 py-1.5 text-[11px] font-semibold text-white disabled:opacity-40"
                >
                  <Send className="h-3 w-3" />
                  Send
                </button>
              </div>
            </div>

            <div className="rounded-xl bg-slate-50 p-3">
              <h3 className="mb-2 text-xs font-bold">Record payment</h3>
              <div className="flex flex-wrap gap-2">
                <input
                  aria-label="Payment amount"
                  value={payment}
                  onChange={(e) => setPayment(e.target.value)}
                  placeholder="Amount INR"
                  className="min-w-28 flex-1 rounded-lg border p-2 text-xs"
                />
                <input
                  aria-label="Payment date"
                  type="date"
                  value={paymentDate}
                  onChange={(e) => setPaymentDate(e.target.value)}
                  className="rounded-lg border p-2 text-xs"
                />
                <button
                  disabled={busy || !payment || selected.outstanding_paise === 0}
                  onClick={() => void addPayment()}
                  className="rounded-lg bg-emerald-700 px-3 py-2 text-xs font-bold text-white disabled:opacity-40"
                >
                  Record
                </button>
              </div>
            </div>

            <div className="rounded-xl border p-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-bold">Payment reminder preview</h3>
                <button
                  disabled={selected.outstanding_paise === 0}
                  onClick={() => void createReminder()}
                  className="rounded-lg border px-2.5 py-1.5 text-xs"
                >
                  Generate preview
                </button>
              </div>
              {reminder && (
                <div className="mt-2 space-y-2 text-xs">
                  <p className="rounded-lg bg-slate-50 p-3">{reminder.message}</p>
                  <p className="text-amber-700">{reminder.detail}</p>
                  <button
                    onClick={() => void navigator.clipboard?.writeText(reminder.message)}
                    className="flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-2 text-white"
                  >
                    <Copy className="h-3.5 w-3.5" />
                    Copy reminder
                  </button>
                </div>
              )}
            </div>

            <div className="rounded-xl border p-3">
              <h3 className="text-xs font-bold">Classify customer reply</h3>
              <div className="mt-2 flex gap-2">
                <input
                  value={reply}
                  onChange={(e) => setReply(e.target.value)}
                  placeholder="I already paid / Please resend invoice / amount is wrong"
                  className="min-w-0 flex-1 rounded-lg border p-2 text-xs"
                />
                <button onClick={() => void classify()} className="rounded-lg bg-indigo-700 px-3 py-2 text-xs font-bold text-white">
                  Review
                </button>
              </div>
              {replyResult && (
                <p className="mt-2 text-xs">
                  Intent: <b>{replyResult.intent}</b> · {replyResult.status}. {replyResult.message}
                </p>
              )}
            </div>

            <div>
              <h3 className="mb-2 text-xs font-bold">Payment history</h3>
              {(history?.payments ?? []).map((p: any, i: number) => (
                <div key={i} className="border-b py-2 text-xs">
                  {p.payment_date} · {format(p.amount_paise)} · {p.kind}
                </div>
              ))}
            </div>

            <div>
              <h3 className="mb-2 text-xs font-bold">Follow-up history</h3>
              {(history?.followups ?? []).map((f: any, i: number) => (
                <div key={i} className="border-b py-2 text-xs">
                  {f.created_at} · {f.channel} · {f.status}
                  {f.intent ? ` · ${f.intent}` : ''}
                </div>
              ))}
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
};
