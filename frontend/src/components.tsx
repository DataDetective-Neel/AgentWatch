import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { AlertCircle, ChevronLeft, ChevronRight, Download, Inbox, RefreshCw, X } from 'lucide-react'
import { Link } from 'react-router'
import { ApiError, useSession, type Params } from './api'

export const numberFormat = new Intl.NumberFormat('en-IN')
const dateFormat = new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' })

export function formatDate(value?: string | null) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.valueOf()) ? value : dateFormat.format(date)
}

export function humanize(value?: string | null) {
  if (!value) return '—'
  return value.replace(/[_-]+/g, ' ').toLowerCase().replace(/\b\w/g, (letter) => letter.toUpperCase())
}

export function shortId(value?: string | null) {
  return value ? (value.length > 14 ? `${value.slice(0, 8)}…${value.slice(-4)}` : value) : '—'
}

export function PageHeader({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return <header className="page-header"><div><h1>{title}</h1>{description && <p>{description}</p>}</div>{children && <div className="header-actions">{children}</div>}</header>
}

export function Badge({ value }: { value?: string | null }) {
  if (!value) return <span className="muted">—</span>
  const status = value.toUpperCase()
  const tone = /^(REJECT|REJECTED|CRITICAL|FAILED|SUSPENDED|DISPUTED|RECONCILIATION_REQUIRED)$/.test(status) ? 'danger'
    : /^(HOLD|HIGH|MEDIUM|AWAITING|PENDING|REQUIRES|OPEN)/.test(status) || status === 'AWAITING_EVIDENCE' ? 'warning'
    : /^(ALLOW|ACTIVE|APPROVE|APPROVED|VERIFIED|VALIDATED|PAID|RESOLVED|COMPLETED|SUCCESS|SUCCEEDED)$/.test(status) ? 'success'
    : /^(INVESTIGATING|SCHEDULED|EXECUTING)$/.test(status) ? 'info' : 'neutral'
  return <span className={`badge badge-${tone}`}><span aria-hidden="true" />{status === 'LOW' ? 'Low' : humanize(status)}</span>
}

export function ErrorMessage({ error }: { error: unknown }) {
  return <div className="error" role="alert"><AlertCircle size={17} aria-hidden="true" /><div>{error instanceof Error ? error.message : String(error ?? 'Something went wrong.')}
    {error instanceof ApiError && error.traceId && <small>Trace {error.traceId}</small>}
  </div></div>
}

export function PageState({ loading, error, empty, onRetry }: { loading?: boolean; error?: unknown; empty?: string | boolean; onRetry?: () => void }) {
  if (loading) return <div className="page-state" role="status"><RefreshCw size={18} aria-hidden="true" />Loading records…</div>
  if (error) return <div className="page-state"><ErrorMessage error={error} />{onRetry && <button className="button" type="button" onClick={onRetry}>Try again</button>}</div>
  if (empty) return <div className="page-state"><Inbox size={20} aria-hidden="true" /><span>{typeof empty === 'boolean' ? 'No records found.' : empty}</span></div>
  return null
}

export function Pagination({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  return <nav aria-label="Pagination" className="pagination">
    <span aria-live="polite">{!total ? '0 results' : `${numberFormat.format(Math.min(offset + 1, total))}–${numberFormat.format(Math.min(offset + limit, total))} of ${numberFormat.format(total)}`}</span>
    <div>
      <button className="button icon-button" type="button" aria-label="Previous page" disabled={offset <= 0} onClick={() => onChange(Math.max(0, offset - limit))}><ChevronLeft size={16} /></button>
      <button className="button icon-button" type="button" aria-label="Next page" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)}><ChevronRight size={16} /></button>
    </div>
  </nav>
}

export function Fields({ values }: { values: Record<string, ReactNode> }) {
  return <dl className="fields">{Object.entries(values).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value ?? '—'}</dd></div>)}</dl>
}

export function Disclosure({ title, value }: { title: string; value: unknown }) {
  return <details className="disclosure"><summary>{title}</summary><pre>{JSON.stringify(value, null, 2) ?? '—'}</pre></details>
}

export function EntityLink({ kind, id, children }: { kind?: string | null; id?: string | null; children?: ReactNode }) {
  const base = kind && { vendor: 'vendors', invoice: 'invoices', payment: 'payments', incident: 'incidents' }[kind.toLowerCase()]
  if (!id) return <span className="muted">—</span>
  return base ? <Link to={`/${base}/${encodeURIComponent(id)}`} title={id}>{children ?? shortId(id)}</Link> : <span title={id}>{children ?? shortId(id)}</span>
}

export function ReportButton({ report, params }: { report: string; params?: Params }) {
  const { downloadReport } = useSession()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)

  async function download() {
    setPending(true)
    setError(null)
    try {
      await downloadReport(report, params)
    } catch (problem) {
      setError(problem)
    } finally {
      setPending(false)
    }
  }

  return <div className="report-action"><button type="button" className="button" disabled={pending} onClick={download}><Download size={16} />{pending ? 'Exporting…' : 'Export CSV'}</button>{error ? <ErrorMessage error={error} /> : null}</div>
}

export function ConfirmDialog({ title, description, confirmLabel = 'Confirm', confirmDisabled, pending, error, onCancel, onConfirm, children }: {
  title: string
  description?: string
  confirmLabel?: string
  confirmDisabled?: boolean
  pending?: boolean
  error?: unknown
  onCancel: () => void
  onConfirm: (event?: FormEvent<HTMLFormElement>) => void
  children?: ReactNode
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    const focused = document.activeElement
    const element = dialog.current
    if (element && typeof element.showModal === 'function') element.showModal()
    else element?.setAttribute('open', '')
    heading.current?.focus()
    return () => {
      if (element?.open && typeof element.close === 'function') element.close()
      if (focused instanceof HTMLElement && focused.isConnected) focused.focus()
    }
  }, [])

  return <dialog ref={dialog} className="confirm-dialog" aria-label={title} onCancel={(event) => { event.preventDefault(); if (!pending) onCancel() }}>
    <form onSubmit={(event) => { event.preventDefault(); if (!pending && !confirmDisabled) onConfirm(event) }}>
      <header><h2 ref={heading} tabIndex={-1}>{title}</h2><button type="button" className="button icon-button" aria-label="Close dialog" disabled={pending} onClick={onCancel}><X size={16} /></button></header>
      {description && <p className="muted">{description}</p>}
      {children}
      {error ? <ErrorMessage error={error} /> : null}
      <footer><button type="button" className="button" disabled={pending} onClick={onCancel}>Cancel</button><button className="button primary" type="submit" disabled={pending || confirmDisabled}>{pending ? 'Saving…' : confirmLabel}</button></footer>
    </form>
  </dialog>
}
