import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ChevronRight, Filter, Flag, GitBranch, ListEnd } from 'lucide-react'
import { Link, useLocation, useParams, useSearchParams } from 'react-router'
import { hasRole, useSession, useTenantQuery, type Page, type Params } from './api'
import { Badge, Disclosure, EntityLink, Fields, PageHeader, PageState, Pagination, ReportButton, formatDate, humanize, shortId } from './components'
import { OpenIncidentAction } from './incidents'

export type AuditEvent = {
  id: string
  occurred_at: string
  actor_id: string | null
  agent_id: string | null
  agent_kind: string | null
  action: string
  decision: string
  tenant_id: string
  policy_version_id: string | null
  policy_version: number | null
  trace_id: string
  executed: boolean | null
  status: string | null
  transitions: string[]
  reason: string | null
  evidence_ids: string[]
  entity_type: string | null
  entity_id: string | null
  details: Record<string, unknown>
}

const limit = 25
const datePattern = /^\d{4}-\d{2}-\d{2}$/

export const agentOptions = [['vendor', 'Vendor Agent'], ['invoice', 'Invoice Agent'], ['payment', 'Payment Agent']]

export function indiaDateRange(from: string | null, to: string | null) {
  const start = from && datePattern.test(from) ? new Date(`${from}T00:00:00+05:30`) : null
  const end = to && datePattern.test(to) ? new Date(`${to}T00:00:00+05:30`) : null
  return {
    start: start && !Number.isNaN(+start) ? start.toISOString() : undefined,
    end: end && !Number.isNaN(+end) ? new Date(+end + 86_400_000).toISOString() : undefined,
  }
}

export function SelectFilter({ name, label, value, options, onChange }: {
  name?: string
  label: string
  value: string
  options: string[][]
  onChange: (value: string) => void
}) {
  return <label className="filter-field">{label}<select name={name} value={value} onChange={(event) => onChange(event.target.value)}>{options.map(([key, text]) => <option value={key} key={key}>{text}</option>)}</select></label>
}

export function DateFilters({ from, to, update }: { from: string; to: string; update: (name: string, value: string) => void }) {
  return <>
    <label className="filter-field">From<input type="date" value={from} max={to || undefined} onChange={(event) => update('from', event.target.value)} /></label>
    <label className="filter-field">Through<input type="date" value={to} min={from || undefined} onChange={(event) => update('to', event.target.value)} /></label>
  </>
}

export function offsetFrom(search: URLSearchParams) {
  const offset = Number(search.get('offset'))
  return Number.isSafeInteger(offset) && offset >= 0 ? offset : 0
}

export function AuditExplorer({ activity = false }: { activity?: boolean }) {
  const [search, setSearch] = useSearchParams()
  const [form, setForm] = useState<Record<string, string>>({})
  const offset = offsetFrom(search)
  const trace = search.get('trace_id')
  const from = search.get('from') ?? ''
  const to = search.get('to') ?? ''
  const filterNames = activity ? ['action', 'entity_id', 'trace_id'] : ['action', 'actor', 'entity_id', 'trace_id', 'policy_version_id']
  const filters: Params = {
    agent: search.get('agent'),
    decision: search.get('decision'),
    ...Object.fromEntries(filterNames.map((name) => [name, search.get(name)])),
    ...indiaDateRange(from, to),
  }
  const query = useTenantQuery<Page<AuditEvent>>(activity ? '/dashboard/activity' : '/audit/events', { ...filters, offset, limit })
  const filterKey = search.toString()
  useEffect(() => setForm(Object.fromEntries(new URLSearchParams(filterKey))), [filterKey])

  function update(name: string, value: string) {
    setForm((values) => ({ ...values, [name]: value }))
  }
  function apply(event: FormEvent) {
    event.preventDefault()
    const next = new URLSearchParams()
    for (const [key, value] of Object.entries(form)) {
      if (key !== 'offset' && value.trim()) next.set(key, value.trim())
    }
    setSearch(next)
  }
  function changePage(next: number) {
    setSearch((previous) => {
      const params = new URLSearchParams(previous)
      params.set('offset', `${next}`)
      return params
    })
  }
  const actions = ['Action', 'Actor ID', 'Entity ID', 'Trace ID', 'Policy version ID']
  const labels = Object.fromEntries(['action', 'actor', 'entity_id', 'trace_id', 'policy_version_id'].map((field, index) => [field, actions[index]]))
  const agent = form.agent ?? ''

  return <div className="stack">
    <PageHeader title={activity ? 'Agent Activity' : 'Audit Explorer'} description={activity ? 'Inspect agent requests, policy decisions, and execution outcomes.' : 'Search recorded policy decisions and follow transactions across workflows.'}>
      {!activity && <ReportButton report="audit" params={filters} />}
    </PageHeader>
    <form className="panel audit-filter" onSubmit={apply}>
      <div className="filter-grid">
        <SelectFilter label="Agent" value={agent} options={[['', 'All agents'], ...agentOptions, ...(agent && !agentOptions.some(([id]) => id === agent) ? [[agent, agent]] : [])]} onChange={(value) => update('agent', value)} />
        <SelectFilter label="Decision" value={form.decision ?? ''} options={[['', 'All decisions'], ['ALLOW', 'Allow'], ['HOLD', 'Hold'], ['REJECT', 'Reject'], ['REQUIRES_REVIEW', 'Requires review'], ...(!activity ? [['SUCCEEDED', 'Succeeded']] : [])]} onChange={(value) => update('decision', value)} />
        <DateFilters from={form.from ?? ''} to={form.to ?? ''} update={update} />
        {filterNames.map((field) => <label key={field} className="filter-field">{labels[field]}<input placeholder={field === 'action' ? 'e.g. PAYMENT_APPROVAL' : `Search by ${labels[field].toLowerCase()}`} value={form[field] ?? ''} onChange={(event) => update(field, event.target.value)} /></label>)}
      </div>
      <div className="filter-actions"><span className="muted">Dates and times use IST.</span><button className="button" type="button" onClick={() => { setForm({}); setSearch({}) }}>Clear</button><button className="button primary" type="submit"><Filter size={15} />Apply filters</button></div>
    </form>
    <section className="panel" aria-label={activity ? 'Agent activity records' : 'Audit events'}>
      <div className="panel-heading"><div><h2>{activity ? 'Protected actions' : 'Recorded events'}</h2></div>{trace && <Link className="button" to={`/audit/traces/${encodeURIComponent(trace)}`}><GitBranch size={16} />Open trace</Link>}</div>
      <PageState loading={query.isPending} error={query.error} empty={!query.data?.items.length && 'No events match these filters.'} onRetry={() => void query.refetch()} />
      {query.data && <><EventTable events={query.data.items} activity={activity} /><Pagination total={query.data.total} limit={query.data.limit} offset={offset} onChange={changePage} /></>}
    </section>
  </div>
}

function EventTable({ events, activity }: { events: AuditEvent[]; activity: boolean }) {
  if (!events.length) return null
  return <div className="table-wrap"><table className="data-table"><thead><tr>
    <th scope="col">Action / event</th><th scope="col">Timestamp (IST)</th><th scope="col">{activity ? 'Agent / tenant' : 'Actor / agent'}</th><th scope="col">Decision</th><th scope="col">{activity ? 'Workflow status' : 'Evidence'}</th><th scope="col">Entity</th><th scope="col">Policy</th><th scope="col">Trace ID</th>
  </tr></thead><tbody>{events.map((event) => <tr key={event.id}>
    <td><Link className="table-primary" to={`/audit/${activity ? `traces/${encodeURIComponent(event.trace_id)}` : `events/${event.id}`}`}>{humanize(event.action)}</Link><span className="table-sub mono" title={event.id}>{shortId(event.id)}</span></td>
    <td><time dateTime={event.occurred_at}>{formatDate(event.occurred_at)}</time></td>
    <td>{activity ? (event.agent_id ?? (event.agent_kind ? `${humanize(event.agent_kind)} Agent` : '—')) : event.actor_id ?? event.agent_id ?? '—'}<span className="table-sub">{activity ? event.tenant_id : event.actor_id && event.agent_id}</span></td>
    <td><Badge value={event.decision} /></td>
    <td>{activity ? <Badge value={event.status} /> : event.evidence_ids.length ? <span title={event.evidence_ids.join(', ')}>{shortId(event.evidence_ids[0])}{event.evidence_ids.length > 1 && ` +${event.evidence_ids.length - 1}`}</span> : '—'}</td>
    <td><EntityLink kind={event.entity_type} id={event.entity_id} /><span className="table-sub">{event.entity_type && humanize(event.entity_type)}</span></td>
    <td><PolicyRef event={event} /></td>
    <td><Link className="mono" title={event.trace_id} to={`/audit/traces/${encodeURIComponent(event.trace_id)}`}>{shortId(event.trace_id)}</Link></td>
  </tr>)}</tbody></table></div>
}

function PolicyRef({ event }: { event: AuditEvent }) {
  if (!event.policy_version_id) return <span className="muted">—</span>
  return <Link title={event.policy_version_id} to={`/policies?version=${encodeURIComponent(event.policy_version_id)}`}>{event.policy_version === null ? shortId(event.policy_version_id) : `v${event.policy_version}`}</Link>
}

export function AuditEventDetail() {
  const { eventId = '' } = useParams()
  const query = useTenantQuery<AuditEvent>(`/audit/events/${encodeURIComponent(eventId)}`)
  return <div className="stack">
    <PageHeader title="Audit event" description={query.data ? humanize(query.data.action) : undefined}>
      {query.data && <Link className="button" to={`/audit/traces/${encodeURIComponent(query.data.trace_id)}`}><GitBranch size={16} />View trace</Link>}
    </PageHeader>
    <PageState loading={query.isPending} error={query.error} onRetry={() => void query.refetch()} />
    {query.data && <EventDetail event={query.data} allowIncident />}
  </div>
}

function EventDetail({ event, allowIncident, compact }: { event: AuditEvent; allowIncident?: boolean; compact?: boolean }) {
  const { session } = useSession()
  const canOpen = allowIncident && hasRole(session, 'COMPANY_ADMIN', 'AUDITOR') && !['INCIDENT_OPEN', 'INCIDENT_UPDATE'].includes(event.action)
  const timeline = event.entity_id && ['vendor', 'invoice', 'payment'].includes(event.entity_type ?? '')
    ? `/audit/timeline/${event.entity_type}/${encodeURIComponent(event.entity_id)}` : null
  const execution = typeof event.details.observed_executor_status === 'string' ? event.details.observed_executor_status : null
  return <section className={compact ? 'trace-card' : 'panel event-detail'}>
    <div className="panel-heading"><div><h2>{humanize(event.action)}</h2><p><time dateTime={event.occurred_at}>{formatDate(event.occurred_at)} IST</time></p></div><Badge value={event.decision} /></div>
    <div className="event-body stack">
      <div className="stages">
        <div><span>Proposed action</span><strong>{humanize(event.action)}</strong></div>
        <div><span>{event.decision === 'SUCCEEDED' ? 'Recorded decision' : 'Policy decision'}</span><Badge value={event.decision} /></div>
        <div><span>State transition</span><strong>{event.transitions.length ? event.transitions.map((value) => humanize(value)).join(' → ') : 'None recorded'}</strong></div>
        <div><span>Execution outcome</span><strong>{execution ? humanize(execution) : event.executed === null ? 'Unrecorded' : event.executed ? 'Operation committed' : 'Operation did not execute'}</strong></div>
      </div>
      {event.reason && <p className="event-reason"><Flag size={16} aria-hidden="true" />{event.reason}</p>}
      <Fields values={{ 'Event ID': <code>{event.id}</code>, 'Workflow status': <Badge value={event.status} />, Actor: event.actor_id, Agent: event.agent_id, Tenant: event.tenant_id,
        Entity: <EntityLink kind={event.entity_type} id={event.entity_id}>{event.entity_type && `${humanize(event.entity_type)} ${shortId(event.entity_id)}`}</EntityLink>, 'Policy version': <PolicyRef event={event} />,
        Evidence: event.evidence_ids.length ? <ul className="evidence-list">{event.evidence_ids.map((id) => <li key={id}><code>{id}</code></li>)}</ul> : 'None recorded',
        'Trace ID': <code>{event.trace_id}</code>,
      }} />
      <Disclosure title="Recorded event metadata" value={event.details} />
      {(timeline || canOpen || compact) && <div className="inline-actions">
        {compact && <Link to={`/audit/events/${event.id}`} className="button">Open event<ChevronRight size={15} /></Link>}
        {timeline && <Link to={timeline} className="button"><ListEnd size={16} />View transaction timeline</Link>}
        {canOpen && <OpenIncidentAction eventId={event.id} />}
      </div>}
    </div>
  </section>
}

export function AuditTrace() {
  const { traceId = '' } = useParams()
  const query = useTenantQuery<AuditEvent[]>(`/audit/traces/${encodeURIComponent(traceId)}`)
  return <div className="stack"><PageHeader title="Audit trace" description={traceId} />
    <PageState loading={query.isPending} error={query.error} empty={!query.data?.length && 'This trace has no visible events.'} onRetry={() => void query.refetch()} />
    {query.data && <ol className="trace-list">{query.data.map((event) => <li key={event.id}><EventDetail event={event} compact /></li>)}</ol>}
  </div>
}

export function AuditTimeline() {
  const { kind = '', id = '' } = useParams()
  const [search, setSearch] = useSearchParams()
  const offset = offsetFrom(search)
  const location = useLocation()
  const query = useTenantQuery<Page<AuditEvent>>(`/audit/timeline/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`, { offset, limit })
  return <div className="stack"><PageHeader title="Transaction timeline" description={`${humanize(kind)} ${id}`}>
    <EntityLink kind={kind} id={id}>Open {kind}</EntityLink></PageHeader>
    <PageState loading={query.isPending} error={query.error} empty={!query.data?.items.length && 'This transaction has no visible events.'} onRetry={() => void query.refetch()} />
    {query.data && <><ol className="trace-list">{query.data.items.map((event) => <li key={event.id}><EventDetail event={event} compact /></li>)}</ol>
      <Pagination total={query.data.total} limit={query.data.limit} offset={offset} onChange={(next) => setSearch({ offset: String(next) }, { state: location.state })} /></>}
  </div>
}

export function PanelHeading({ title, subtitle, children }: { title: string; subtitle?: string; children?: ReactNode }) {
  return <div className="panel-heading"><div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>{children}</div>
}
