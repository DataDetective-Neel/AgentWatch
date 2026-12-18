import { Clock3, Radar, ShieldAlert } from 'lucide-react'
import { useParams, useSearchParams, Link } from 'react-router'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { hasRole, incidentRoles, useSession, useTenantQuery, type Page } from './api'
import { DateFilters, indiaDateRange, offsetFrom, SelectFilter } from './audit'
import { Badge, EntityLink, Fields, formatDate, humanize, numberFormat, PageHeader, PageState, Pagination, shortId } from './components'
import { amount } from './workflows/common'

const pageSize = 25
const rules = [
  ['R1', 'Bank change followed by payment'], ['R2', 'Rapid new-vendor activity'], ['R3', 'Repeated invoice holds'],
  ['R4', 'Repeated payment attempts'], ['R5', 'Approval concentration'], ['R6', 'Unresolved vendor identity concern'],
]
const severities = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW']
const statuses = ['OPEN', 'INVESTIGATING', 'AWAITING_EVIDENCE', 'RESOLVED', 'CLOSED']
const polling = { refetchInterval: 60_000 }

type Finding = {
  finding_id: string; rule_id: string; rule_name: string; rule_version: number; severity: string; risk_score: number;
  score_components: Record<string, number>; status: string; incident_id: string; assigned_reviewer_id: string | null;
  explanation: string; reviewer_guidance: string; detected_at: string; event_timestamp: string;
  vendor_id: string | null; invoice_id: string | null; payment_id: string | null;
  contributing_event_ids: string[]; contributing_agents: string[];
  financial_exposure_minor: number | string | null; currency: string | null;
}
type Event = {
  event_id: string; event_type: string; event_timestamp: string; agent_kind: string | null; actor_id: string | null;
  trace_id: string; decision: string; outcome: string | null; executed: boolean | null; policy_version_id: string | null;
  evidence_refs: string[];
}
type Summary = {
  open_findings: number; high_severity_findings: number; affected_vendors: number; related_invoices: number;
  related_payments: number; by_rule: { label: string; count: number }[]; trend: { date: string; count: number }[];
}
type Pipeline = {
  mode: string; pending_outbox: number; local_pending: number; delivery_failures: number; retries: number;
  dead_letter_events: number; snowflake_status: string; ingestion_lag_seconds: number | null;
  correlation_lag_seconds: number | null; delivery_latency_seconds: number | null; duplicate_events_suppressed: number;
}

export function RiskIntelligence() {
  const { session } = useSession()
  const allowed = hasRole(session, ...incidentRoles)
  const [search, setSearch] = useSearchParams()
  const offset = offsetFrom(search)
  const from = search.get('from') ?? ''
  const through = search.get('to') ?? ''
  const rule = search.get('rule_id') ?? ''
  const status = search.get('status') ?? ''
  const severity = search.get('severity') ?? ''
  const filters = { rule_id: rule, status, severity, ...indiaDateRange(from, through) }
  const options = { ...polling, enabled: allowed }
  const summary = useTenantQuery<Summary>('/risk/summary', filters, options)
  const findings = useTenantQuery<Page<Finding>>('/risk/findings', { ...filters, offset, limit: pageSize }, options)
  const pipeline = useTenantQuery<Pipeline>('/risk/pipeline', undefined, options)

  function filter(name: string, value: string) {
    setSearch((current) => {
      const next = new URLSearchParams(current)
      if (name !== 'offset') next.delete('offset')
      if (value) next.set(name, value)
      else next.delete(name)
      return next
    })
  }

  return <div className="stack">
    <PageHeader title="Risk Intelligence" description="Investigate cross-agent activity, supporting evidence, and linked incidents." />
    {!allowed ? <PageState empty="Your role does not have access to risk findings." /> : <>
      <section className="panel audit-filter" aria-label="Risk filters">
        <div className="filter-grid">
          <SelectFilter label="Detection rule" value={rule} options={[["", "All rules"], ...rules]} onChange={(value) => filter('rule_id', value)} />
          <SelectFilter label="Severity" value={severity} options={[["", "All severities"], ...severities.map((value) => [value, humanize(value)])]} onChange={(value) => filter('severity', value)} />
          <SelectFilter label="Incident status" value={status} options={[["", "All statuses"], ...statuses.map((value) => [value, humanize(value)])]} onChange={(value) => filter('status', value)} />
          <DateFilters from={from} to={through} update={filter} />
        </div>
      </section>
      <PageState loading={summary.isPending} error={summary.error} onRetry={() => void summary.refetch()} />
      {summary.data && <RiskMetrics summary={summary.data} />}
      <section className="panel">
        <div className="panel-heading"><div><h2>Risk findings</h2><p>Scores prioritize investigations.</p></div></div>
        <PageState loading={findings.isPending} error={findings.error} empty={!findings.data?.items.length && 'No risk findings match these filters.'} onRetry={() => void findings.refetch()} />
        {!!findings.data?.items.length && <div className="table-wrap"><table className="data-table">
          <thead><tr><th scope="col">Finding</th><th scope="col">Severity and score</th><th scope="col">Related records</th><th scope="col">Agents</th><th scope="col">Detected (IST)</th><th scope="col">Incident status</th></tr></thead>
          <tbody>{findings.data.items.map((finding) => <tr key={finding.finding_id}>
            <td><Link className="table-primary" to={`/risk/${finding.finding_id}`}>{finding.rule_name}</Link><span className="table-sub">{finding.rule_id} · {shortId(finding.finding_id)}</span></td>
            <td><Badge value={finding.severity} /><span className="table-sub">{finding.risk_score} / 100</span></td>
            <td><EntityLinks finding={finding} /></td>
            <td>{agentNames(finding.contributing_agents)}</td>
            <td><time dateTime={finding.detected_at}>{formatDate(finding.detected_at)}</time></td>
            <td><Badge value={finding.status} /></td>
          </tr>)}</tbody>
        </table></div>}
        {findings.data && <Pagination total={findings.data.total} limit={pageSize} offset={offset} onChange={(next) => filter('offset', next ? String(next) : '')} />}
      </section>
      <section className="panel">
        <div className="panel-heading"><div><h2>Analytics pipeline</h2><p>Latest worker activity for this company</p></div></div>
        <PageState loading={pipeline.isPending} error={pipeline.error} onRetry={() => void pipeline.refetch()} />
        {pipeline.data && <div className="panel-body"><Fields values={{
          'Delivery mode': pipeline.data.mode === 'local' ? 'Local PostgreSQL' : 'Snowflake',
          'Snowflake status': <Badge value={pipeline.data.snowflake_status} />,
          'Pending delivery': pipeline.data.pending_outbox, 'Pending local projection': pipeline.data.local_pending,
          Retries: pipeline.data.retries, 'Delivery failures': pipeline.data.delivery_failures,
          'Dead-letter events': pipeline.data.dead_letter_events, 'Duplicates suppressed': pipeline.data.duplicate_events_suppressed,
          'Ingestion lag': seconds(pipeline.data.ingestion_lag_seconds), 'Correlation lag': seconds(pipeline.data.correlation_lag_seconds),
          'Delivery latency': seconds(pipeline.data.delivery_latency_seconds),
        }} /></div>}
      </section>
    </>}
  </div>
}

function seconds(value: number | null) {
  return value == null ? '—' : `${numberFormat.format(Math.round(value))} s`
}

function agentNames(agents: string[]) {
  return agents.length ? agents.map((agent) => `${humanize(agent)} Agent`).join(', ') : '—'
}

function EntityLinks({ finding }: { finding: Finding }) {
  const entities = [['vendor', finding.vendor_id], ['invoice', finding.invoice_id], ['payment', finding.payment_id]]
    .filter(([, id]) => Boolean(id))
  return entities.length ? <ul className="evidence-list">{entities.map(([kind, id]) => <li key={kind}>
    <EntityLink kind={kind} id={id}>{humanize(kind)} {shortId(id)}</EntityLink>
  </li>)}</ul> : <span className="muted">—</span>
}

function RiskMetrics({ summary }: { summary: Summary }) {
  const totals = [['Open findings', summary.open_findings], ['High-severity open findings', summary.high_severity_findings],
    ['Affected vendors', summary.affected_vendors], ['Related invoices', summary.related_invoices], ['Related payments', summary.related_payments]] as const
  return <>
    <section className="panel panel-body" aria-label="Risk totals"><Fields values={Object.fromEntries(totals.map(([label, value]) => [label,
      <strong key={label} className="risk-total">{numberFormat.format(value)}</strong>,
    ]))} /></section>
    <div className="risk-charts">
      <section className="panel"><div className="panel-heading"><div><h2>Risk trend</h2><p>Findings by detection day (IST)</p></div></div>
        {summary.trend.length ? <div className="panel-body">
          <ResponsiveContainer width="100%" height={190} minWidth={0}>
            <BarChart data={summary.trend} accessibilityLayer margin={{ top: 8, right: 8 }}>
              <CartesianGrid stroke="var(--line)" vertical={false} />
              <XAxis dataKey="date" tick={{ fontSize: 12 }} tickFormatter={(value: string) => value.slice(5)} />
              <YAxis allowDecimals={false} width={36} tick={{ fontSize: 12 }} />
              <Tooltip /><Bar dataKey="count" name="Findings" fill="var(--accent)" maxBarSize={38} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div> : <PageState empty="No findings in this period." />}
      </section>
      <section className="panel"><div className="panel-heading"><div><h2>Findings by rule</h2></div></div>
        {summary.by_rule.length ? <div className="panel-body"><Fields values={Object.fromEntries(summary.by_rule.map(({ label, count }) => [
          `${label} ${rules.find(([id]) => id === label)?.[1] ?? ''}`, numberFormat.format(count),
        ]))} /></div> : <PageState empty="No rules triggered in this period." />}
      </section>
    </div>
  </>
}

export function RiskDetail() {
  const { id } = useParams()
  const { session } = useSession()
  const allowed = hasRole(session, ...incidentRoles)
  const query = useTenantQuery<Finding & { events: Event[] }>(`/risk/findings/${encodeURIComponent(id ?? '')}`, undefined,
    { ...polling, enabled: allowed && Boolean(id) })
  const finding = query.data
  return <div className="stack">
    <PageHeader title={finding?.rule_name ?? 'Risk finding'} description={finding ? `${finding.rule_id} · Rule version ${finding.rule_version}` : undefined}>
      {finding && <Link className="button" to={`/incidents/${finding.incident_id}`}><ShieldAlert size={16} />Open linked incident</Link>}
    </PageHeader>
    {!allowed ? <PageState empty="Your role does not have access to risk findings." /> : <PageState loading={query.isPending} error={query.error} onRetry={() => void query.refetch()} />}
    {finding && <>
      <section className="panel"><div className="panel-heading"><div><h2>What triggered this finding</h2><p>{finding.explanation}</p></div><Badge value={finding.severity} /></div>
        <div className="panel-body stack"><Fields values={{ 'Risk score': `${finding.risk_score} / 100`,
          'Detected (IST)': formatDate(finding.detected_at), 'Triggering event (IST)': formatDate(finding.event_timestamp),
          'Reviewer status': <Badge value={finding.status} />, 'Assigned reviewer': finding.assigned_reviewer_id,
          'Financial exposure': amount(finding.financial_exposure_minor, finding.currency),
          'Related records': <EntityLinks finding={finding} />, 'Contributing agents': agentNames(finding.contributing_agents),
        }} /><div><h3>Review guidance</h3><p>{finding.reviewer_guidance}</p></div></div>
      </section>
      <section className="panel"><div className="panel-heading"><div><h2>Score components</h2><p>Weighted factors used to prioritize this investigation</p></div></div>
        <div className="panel-body"><Fields values={Object.fromEntries(Object.entries(finding.score_components).map(([reason, points]) => [humanize(reason), points]))} /></div>
      </section>
      <section className="panel"><div className="panel-heading"><div><h2>Contributing events</h2><p>Recorded evidence in event-time order</p></div></div>
        {!finding.events.length ? <PageState empty="No contributing events are available." /> : <ol className="incident-history">{finding.events.map((event) => <li key={event.event_id}>
          <div className="risk-event"><div className="inline-actions"><Radar size={17} aria-hidden="true" /><Link to={`/audit/events/${event.event_id}`}>{humanize(event.event_type)}</Link><Badge value={event.decision} /><Badge value={event.outcome} /></div>
            <p>{event.agent_kind ? agentNames([event.agent_kind]) : 'Governance event'}{event.actor_id && ` · ${event.actor_id}`}</p>
            <div className="inline-actions"><Link to={`/audit/traces/${event.trace_id}`}>View trace</Link>{event.policy_version_id && <Link to={`/policies?version=${event.policy_version_id}`}>Policy {shortId(event.policy_version_id)}</Link>}
              {event.evidence_refs.length > 0 && <span>{event.evidence_refs.length} evidence {event.evidence_refs.length === 1 ? 'reference' : 'references'}</span>}</div>
          </div>
          <div className="muted"><Clock3 size={15} aria-hidden="true" /><time dateTime={event.event_timestamp}>{formatDate(event.event_timestamp)} IST</time></div>
        </li>)}</ol>}
      </section>
    </>}
  </div>
}
