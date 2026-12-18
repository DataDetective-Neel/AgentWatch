import { useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowDownToLine, ArrowUpRight, ChevronRight, CircleAlert, History } from 'lucide-react'
import { Link, useSearchParams } from 'react-router'
import { ApiError, useSession, useTenantQuery, type Page } from '../api'
import { Badge, ConfirmDialog, formatDate, humanize, PageState, Pagination, shortId } from '../components'
import type { GatewayDecision, Kind, Money, PolicyKind, PolicyVersion, ReviewCase } from './types'

export const LIMIT = 15
export const POLL = { refetchInterval: 30_000 }
export const REVIEW_LABEL: Record<Kind, string> = {
  vendor: 'Vendor onboarding',
  invoice: 'Invoice dispute',
  payment: 'Payment approval',
  reconciliation: 'Reconciliation',
}
export const GOVERNANCE_ROLES = ['COMPANY_ADMIN', 'AUDITOR', 'FINANCE_MANAGER', 'CFO']
export const DOMAIN_ROLES = {
  vendor: [...GOVERNANCE_ROLES, 'VENDOR_REVIEWER', 'VENDOR_VERIFIER'],
  invoice: [...GOVERNANCE_ROLES, 'INVOICE_REVIEWER', 'RECEIPT_VERIFIER'],
  payment: [...GOVERNANCE_ROLES, 'DEPARTMENT_MANAGER'],
}

export function useRoles() {
  return useSession().session!.roles
}

export function canInspectReview(kind: Kind, roles: string[]) {
  return roles.some((role) => GOVERNANCE_ROLES.includes(role)) ||
    roles.includes(kind === 'vendor' ? 'VENDOR_REVIEWER' : kind === 'invoice' ? 'INVOICE_REVIEWER' : kind === 'payment' ? 'DEPARTMENT_MANAGER' : '')
}

export function useListParams(options?: readonly string[], name = 'status') {
  const [params, setParams] = useSearchParams()
  const input = params.get(name) ?? ''
  const selected = options?.includes(input) ? input : ''
  const rawOffset = Number(params.get('offset') ?? 0)
  const offset = Number.isSafeInteger(rawOffset) && rawOffset > 0 ? rawOffset : 0
  function update(name: string, value: string) {
    const next = new URLSearchParams(params)
    if (name !== 'offset') next.delete('offset')
    if (value) next.set(name, value)
    else next.delete(name)
    setParams(next)
  }
  return { selected, offset, update }
}

export function ListFilter({ label, value, options, onChange }: {
  label: string
  value: string
  options: readonly string[]
  onChange: (value: string) => void
}) {
  return (
    <label className="workflow-filter">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">All statuses</option>
        {options.map((option) => <option key={option} value={option}>{humanize(option)}</option>)}
      </select>
    </label>
  )
}

export function OlderNewer({ limit, offset, count, onChange }: {
  limit: number
  offset: number
  count: number
  onChange: (offset: number) => void
}) {
  return (
    <div className="workflow-pager" aria-label="Pagination">
      <span className="muted">{count ? `Showing ${offset + 1}–${offset + Math.min(limit, count)}` : 'No records on this page'}</span>
      <div>
        <button className="button" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>Previous</button>
        <button className="button" disabled={count <= limit} onClick={() => onChange(offset + limit)}>Next</button>
      </div>
    </div>
  )
}

export function Panel({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="panel workflow-panel">
      <header className="workflow-panel-heading">
        <h2>{title}</h2>
        {actions}
      </header>
      {children}
    </section>
  )
}

export function Table({ label, headings, children }: {
  label: string
  headings: readonly string[]
  children: ReactNode
}) {
  return (
    <div className="table-wrap">
      <table className="data-table" aria-label={label}>
        <thead><tr>{headings.map((column) => <th key={column} scope="col">{column}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

export function KeyLink({ kind, id, children }: { kind: PolicyKind; id: string; children?: ReactNode }) {
  const paths = { vendor: 'vendors', invoice: 'invoices', payment: 'payments' }
  return <Link className="workflow-record-link" to={`/${paths[kind]}/${id}`} title={id}>{children ?? shortId(id)}</Link>
}

export function ReviewLink({ item, children }: { item: Pick<ReviewCase, 'kind' | 'case_id'>; children?: ReactNode }) {
  return <Link className="workflow-record-link" to={`/approvals/${item.kind}/${item.case_id}`} title={item.case_id}>{children ?? shortId(item.case_id)}</Link>
}

export function PolicyLink({ kind, id }: { kind: PolicyKind; id?: string | null }) {
  return id ? <Link className="workflow-record-link" title={id} to={`/policies?type=${kind}&version=${id}`}>{shortId(id)}</Link> : <span className="muted">—</span>
}

export function Rules({ values, empty = 'None' }: { values?: string[]; empty?: string }) {
  return values?.length
    ? <ul className="workflow-rules">{values.map((value) => <li key={value}>{humanize(value)}</li>)}</ul>
    : <span className="muted">{empty}</span>
}

export function exactMinor(value: Money | null | undefined): bigint | null {
  if (typeof value === 'number' && Number.isSafeInteger(value)) return BigInt(value)
  if (typeof value === 'string' && /^\d+$/.test(value)) return BigInt(value)
  return null
}

export function amount(value: Money | null | undefined, currency: string | null | undefined) {
  if (value == null || !currency) return '—'
  const exact = exactMinor(value)
  if (exact === null) return 'Exact amount unavailable'
  const formatter = new Intl.NumberFormat('en-IN', {
    style: 'currency', currency, minimumFractionDigits: 2, maximumFractionDigits: 2,
  })
  return formatter.formatToParts(exact / 100n)
    .map((part) => part.type === 'fraction' ? (exact % 100n).toString().padStart(2, '0') : part.value)
    .join('')
}

export function day(value: string | null | undefined) {
  if (!value) return '—'
  return new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date(value))
}

export function maskedReference(id?: string | null) {
  return id ? `•••• ${id.slice(-6)}` : '—'
}

export function Notice({ children }: { children: ReactNode }) {
  return <div className="workflow-notice"><CircleAlert size={17} aria-hidden /><div>{children}</div></div>
}

export function ReportButton({ report, label, id, allowed = GOVERNANCE_ROLES }: {
  report: string
  label: string
  id?: string
  allowed?: string[]
}) {
  const roles = useRoles()
  const { downloadReport } = useSession()
  const job = useMutation({ mutationFn: () => downloadReport(report, { entity_id: id }) })
  if (!roles.some((role) => allowed.includes(role))) return null
  return (
    <div className="workflow-report">
      <button className="button" onClick={() => job.mutate()} disabled={job.isPending}>
        <ArrowDownToLine size={15} aria-hidden />{job.isPending ? 'Exporting…' : label}
      </button>
      {job.isError && <span className="error" role="alert">{job.error.message}</span>}
    </div>
  )
}

interface AuditEvent {
  id: string
  action: string
  actor_id: string | null
  agent_id: string | null
  occurred_at: string
  trace_id: string
  status?: string | null
  decision: string | null
}

export function Timeline({ kind, id, policyVersionId }: {
  kind: PolicyKind
  id?: string
  policyVersionId?: string
}) {
  const roles = useRoles()
  const permitted = roles.some((role) => (policyVersionId ? GOVERNANCE_ROLES : DOMAIN_ROLES[kind]).includes(role))
  const path = policyVersionId ? '/audit/events' : `/audit/timeline/${kind}/${id}`
  const events = useTenantQuery<Page<AuditEvent>>(path, {
    policy_version_id: policyVersionId, limit: 8,
  }, { ...POLL, enabled: permitted && Boolean(id || policyVersionId) })
  if (!permitted) return null
  const href = policyVersionId
    ? `/audit?policy_version_id=${policyVersionId}`
    : `/audit/timeline/${kind}/${id}`
  return (
    <Panel title="Audit timeline" actions={<Link className="button" to={href}>Open audit explorer <ArrowUpRight size={14} aria-hidden /></Link>}>
      <PageState loading={events.isLoading} error={events.error} empty={events.data?.items.length === 0 ? 'No recorded audit events.' : undefined} onRetry={() => events.refetch()} />
      {events.data && events.data.items.length > 0 && (
        <ol className="workflow-timeline">
          {events.data.items.map((event) => (
            <li key={event.id}>
              <History size={15} aria-hidden />
              <div>
                <Link to={`/audit/events/${event.id}`}>{humanize(event.action)}</Link>
                <p className="muted">{event.actor_id ?? event.agent_id ?? 'System'} <time dateTime={event.occurred_at}>{formatDate(event.occurred_at)}</time></p>
              </div>
              {(event.status || event.decision) && <Badge value={event.status ?? event.decision!} />}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  )
}

export function CaseHistory({ kind, id, summary }: { kind: Kind; id: string; summary?: ReviewCase[] }) {
  const [offset, setOffset] = useState(0)
  const roles = useRoles()
  const canInspect = canInspectReview(kind, roles)
  const cases = useTenantQuery<Page<ReviewCase>>('/dashboard/reviews', { kind, entity_id: id, limit: LIMIT, offset }, { ...POLL, enabled: canInspect })
  const rows = canInspect ? cases.data?.items : summary
  return (
    <Panel title="Review history">
      <PageState loading={cases.isLoading} error={cases.error} empty={rows?.length === 0 ? 'No recorded review cases.' : undefined} onRetry={() => cases.refetch()} />
      {rows && rows.length > 0 && (
        <Table label="Review history" headings={['Case', 'Status', 'Reason', 'Opened', 'Reviewer']}>
          {rows.map((item) => (
            <tr key={item.case_id}>
              <td>{canInspect ? <ReviewLink item={item} /> : <span title={item.case_id}>{shortId(item.case_id)}</span>}</td>
              <td><Badge value={item.status} /></td>
              <td>{item.reason}</td>
              <td>{formatDate(item.created_at)}</td>
              <td>{item.decided_by || '—'}</td>
            </tr>
          ))}
        </Table>
      )}
      {cases.data && (cases.data.total > LIMIT || offset > 0) && <Pagination total={cases.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
    </Panel>
  )
}

export function BoundPolicy({ kind, id }: { kind: PolicyKind; id?: string | null }) {
  const versions = useTenantQuery<PolicyVersion[]>(`/policies/${kind}/versions`, undefined, { enabled: Boolean(id) })
  const version = versions.data?.find((entry) => entry.id === id)
  return (
    <Panel title="Applicable policy" actions={id ? <Link className="button" to={`/policies?type=${kind}&version=${id}`}>Inspect version <ChevronRight size={14} aria-hidden /></Link> : undefined}>
      {id ? (
        <>
          <PageState loading={versions.isLoading} error={versions.error} onRetry={() => versions.refetch()} />
          {version ? (
            <>
              <p className="workflow-inset"><strong>{humanize(kind)} v{version.version}</strong> <Badge value={version.status} /></p>
              <div className="workflow-inset"><Rules values={Array.isArray(version.configuration.mandatory_controls) ? version.configuration.mandatory_controls : Object.keys(version.configuration).filter((key) => version.configuration[key] === true)} empty="Review the version for validation limits." /></div>
            </>
          ) : versions.isSuccess && <p className="workflow-inset muted">Policy version {id}</p>}
        </>
      ) : <p className="workflow-inset muted">No policy version is recorded for this case.</p>}
    </Panel>
  )
}

export interface DecisionOption {
  label: string
  path: string
  body?: Record<string, string | number>
  description?: ReactNode
  idempotent?: boolean
  danger?: boolean
}

interface PendingDecision {
  option: DecisionOption
  key: string
  reason: string
}

function gatewayResult(body: unknown): GatewayDecision | undefined {
  if (body && typeof body === 'object' && 'trace_id' in body && 'decision' in body && 'reason' in body) return body as GatewayDecision
}

export function Decisions({ options, minimumReason = 1 }: { options: DecisionOption[]; minimumReason?: number }) {
  const { tenantRequest } = useSession()
  const client = useQueryClient()
  const [selected, setSelected] = useState<DecisionOption>()
  const [reason, setReason] = useState('')
  const [reasonError, setReasonError] = useState('')
  const [outcome, setOutcome] = useState<GatewayDecision>()
  const job = useMutation({
    mutationFn: ({ option, key, reason }: PendingDecision) => tenantRequest<GatewayDecision>(option.path, {
      method: 'POST',
      body: { ...option.body, reason },
      headers: option.idempotent ? { 'Idempotency-Key': key } : undefined,
    }),
    onSuccess: async (result) => {
      setOutcome(result)
      setSelected(undefined)
      await client.invalidateQueries()
    },
    onError: async (error) => {
      if (error instanceof ApiError) {
        const result = gatewayResult(error.body)
        if (result) setOutcome(result)
        if ([403, 409].includes(error.status)) await client.invalidateQueries()
      }
    },
  })
  const resultingStatus = outcome?.status ?? outcome?.vendor_status ?? outcome?.invoice_status
  const stale = (job.error instanceof ApiError && job.error.status === 409) ||
    Boolean(selected && !options.some((option) => option.label === selected.label && option.path === selected.path &&
      JSON.stringify(option.body) === JSON.stringify(selected.body)))
  if (!options.length && !selected && !outcome) return null
  return (
    <Panel title="Reviewer actions">
      {options.length > 0 && (
        <div className="workflow-inset workflow-actions">
          {options.map((option, index) => (
            <button
              key={option.label}
              className={`button${index === 0 && !option.danger ? ' primary' : ''}${option.danger ? ' workflow-danger' : ''}`}
              disabled={job.isPending}
              onClick={() => {
                job.reset()
                setReason('')
                setReasonError('')
                setSelected(option)
              }}
            >{option.label}</button>
          ))}
        </div>
      )}
      {outcome && (
        <div className="workflow-inset workflow-decision" role="status">
          <div><strong>Gateway decision</strong> <Badge value={outcome.decision} /></div>
          <p>{outcome.reason}</p>
          {outcome.approval_id && <p>Recorded decision <Badge value={outcome.approval_decision ?? ''} /> for {humanize(outcome.reviewer_role ?? '')} on payment v{outcome.payment_version}.</p>}
          {resultingStatus && <p>Resulting status <Badge value={resultingStatus} /></p>}
          {outcome.observed_executor_status && <p>Simulator outcome <Badge value={outcome.observed_executor_status} /></p>}
          <Link className="workflow-record-link" to={`/audit/traces/${outcome.trace_id}`}>View decision trace <ArrowUpRight size={14} aria-hidden /></Link>
        </div>
      )}
      {selected && <ConfirmDialog
        title={selected.label}
        confirmLabel={selected.label}
        confirmDisabled={stale}
        pending={job.isPending}
        onCancel={() => setSelected(undefined)}
        onConfirm={() => {
          const trimmedReason = reason.trim()
          if (stale) return
          if (trimmedReason.length < minimumReason) {
            setReasonError(`Enter a reason of at least ${minimumReason} character${minimumReason === 1 ? '' : 's'}.`)
            return
          }
          const previous = job.variables
          const key = previous?.reason === trimmedReason ? previous.key : crypto.randomUUID()
          job.mutate({ option: selected, key, reason: trimmedReason })
        }}
      >
        {selected.description && <div className="workflow-dialog-context">{selected.description}</div>}
        <label className="workflow-field">
          <span>Decision reason</span>
          <textarea value={reason} maxLength={500} rows={3} onChange={(event) => { setReason(event.target.value); setReasonError('') }} required />
        </label>
        {reasonError && <p className="error" role="alert">{reasonError}</p>}
        {(job.error || stale) && <p className="error" role="alert">{stale ? 'This record changed. Close this dialog and review the latest evidence. ' : ''}{job.error?.message}</p>}
      </ConfirmDialog>}
    </Panel>
  )
}
