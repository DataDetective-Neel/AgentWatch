import { useSearchParams, Link } from 'react-router'
import { Bar, BarChart, CartesianGrid, Cell, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Activity, AlertOctagon, ArrowUpRight, Bot, CalendarDays, Check, CirclePause, CircleX, ClipboardCheck, Flag, Workflow } from 'lucide-react'
import { hasRole, incidentRoles, invoiceRoles, overviewTotalsPath, paymentRoles, reviewRoles, useSession, useTenantQuery, vendorRoles } from './api'
import { Badge, PageHeader, PageState, formatDate, humanize, numberFormat } from './components'
import { agentOptions, DateFilters, PanelHeading, indiaDateRange, type AuditEvent } from './audit'

type Count = { label: string; count: number }
type Trend = { date: string; allow: number; hold: number; reject: number }
type Summary = {
  metrics: Record<string, number>
  trend: Trend[]
  decisions: Count[]
  agents: Count[]
  severities: Count[]
  recent: AuditEvent[]
  approvals: Count[]
}

const kpis = [
  { key: 'total_protected_actions', label: 'Protected actions', icon: Activity, tone: 'blue' },
  { key: 'allowed_actions', label: 'Allowed actions', icon: Check, tone: 'green' },
  { key: 'held_actions', label: 'Held actions', icon: CirclePause, tone: 'amber' },
  { key: 'rejected_actions', label: 'Rejected actions', icon: CircleX, tone: 'red' },
] as const
const followUps = [
  { key: 'pending_human_reviews', label: 'Pending human reviews', to: '/approvals', icon: ClipboardCheck, roles: reviewRoles },
  { key: 'open_incidents', label: 'Open incidents', to: '/incidents', icon: Flag, roles: incidentRoles },
  { key: 'payments_requiring_reconciliation', label: 'Reconciliation required', to: '/payments?status=RECONCILIATION_REQUIRED', icon: AlertOctagon, roles: paymentRoles },
] as const
const workflowMetrics = [
  { key: 'verified_vendors', label: 'Verified vendors', to: '/vendors', roles: vendorRoles },
  { key: 'validated_invoices', label: 'Validated invoices', to: '/invoices?status=VALIDATED', roles: invoiceRoles },
  { key: 'scheduled_payments', label: 'Scheduled payments', to: '/payments?status=SCHEDULED', roles: paymentRoles },
  { key: 'simulated_payments_completed', label: 'Simulated payments completed', to: '/payments?status=PAID', roles: paymentRoles },
] as const
const colors: Record<string, string> = { ALLOW: '#15835d', HOLD: '#bb7612', REJECT: '#cc4459', LOW: '#5475b8', MEDIUM: '#bb7612', HIGH: '#ca602f', CRITICAL: '#b93856' }
const trendDate = new Intl.DateTimeFormat('en-GB', { month: 'short', day: 'numeric', timeZone: 'UTC' })

export function Overview() {
  const { session } = useSession()
  const [search, setSearch] = useSearchParams()
  const from = search.get('from') ?? ''
  const to = search.get('to') ?? ''
  const agent = search.get('agent') ?? ''
  const dateRange = indiaDateRange(from, to)
  const params = { ...(agent && { agent }), ...(dateRange.start && { start: dateRange.start }), ...(dateRange.end && { end: dateRange.end }) }
  const query = useTenantQuery<Summary>(overviewTotalsPath, params, { refetchInterval: 60_000 })
  const data = query.data
  const hasApprovals = hasRole(session, ...reviewRoles)
  const hasIncidents = hasRole(session, ...incidentRoles)
  const visibleFollowUps = followUps.filter(({ roles }) => hasRole(session, ...roles))
  const visibleWorkflows = workflowMetrics.filter(({ roles }) => hasRole(session, ...roles))

  function update(name: string, value: string) {
    setSearch((current) => {
      const next = new URLSearchParams(current)
      if (value) next.set(name, value)
      else next.delete(name)
      return next
    }, { replace: true })
  }

  return <div className="stack overview">
    <PageHeader title="Overview" description="Monitor protected actions, exceptions, and work awaiting human review.">
      <div className="overview-agent"><Bot size={16} aria-hidden="true" /><select aria-label="Agent" value={agent} onChange={(event) => update('agent', event.target.value)}>
        <option value="">All agents</option>{agentOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}{agent && !agentOptions.some(([value]) => value === agent) && <option value={agent}>{agent}</option>}
      </select></div>
      <details className="date-picker"><summary className="button"><CalendarDays size={16} />{from || to ? 'Date filter active' : 'All dates'}</summary>
        <div className="date-popover"><strong>Date range (IST)</strong><DateFilters from={from} to={to} update={update} />
          <button className="button" type="button" onClick={() => setSearch(agent ? { agent } : {}, { replace: true })}>Clear dates</button>
        </div>
      </details>
    </PageHeader>
    <PageState loading={query.isPending} error={query.error} onRetry={() => void query.refetch()} />
    {data && <>
      <dl className="metrics" aria-label="Protected action totals">{kpis.map(({ key, label, icon: Icon, tone }) => <div className="metric panel" key={key}>
        <dt><span className={`metric-icon tone-${tone}`}><Icon size={17} aria-hidden="true" /></span>{label}</dt>
        <dd>{numberFormat.format(data.metrics[key])}</dd>
      </div>)}</dl>
      {!!visibleFollowUps.length && <div className="panel follow-ups" aria-label="Work requiring attention">{visibleFollowUps.map(({ key, label, to: href, icon: Icon }) => <Link key={key} to={href}>
        <Icon size={18} aria-hidden="true" /><span>{label}</span><strong>{numberFormat.format(data.metrics[key])}</strong><ArrowUpRight size={15} aria-hidden="true" />
      </Link>)}</div>}
      <div className="overview-grid">
        <section className="panel">
          <PanelHeading title="Activity trend" subtitle="Protected actions by day (IST)"><Link to={`/activity${search.size ? `?${search}` : ''}`} className="text-link">View activity <ArrowUpRight size={14} /></Link></PanelHeading>
          <TrendChart data={data.trend} />
        </section>
        <section className="panel"><PanelHeading title="Decision distribution" subtitle="Outcomes across protected actions" /><DecisionChart data={data.decisions} total={data.metrics.total_protected_actions} /></section>
      </div>
      <div className={`overview-grid${hasApprovals ? '' : ' single'}`}>
        <section className="panel"><PanelHeading title="Recent high-priority events" subtitle="Latest holds, reviews, and rejections" /><RecentEvents events={data.recent} /></section>
        {hasApprovals && <section className="panel"><PanelHeading title="Pending approval summary" subtitle="Open work in the selected scope" /><CountList data={data.approvals} href="/approvals" /></section>}
      </div>
      <div className={`overview-grid even${hasIncidents ? '' : ' single'}`}>
        <section className="panel"><PanelHeading title="Agent activity breakdown" subtitle="Protected actions by agent type" /><Bars data={data.agents.map(({label, count}) => ({ label: `${humanize(label)} Agent`, count }))} /></section>
        {hasIncidents && <section className="panel"><PanelHeading title="Incidents by severity" subtitle="Open investigations by classification" /><Bars data={data.severities.map(({label, count}) => ({ label: humanize(label), count }))} palette={colors} /></section>}
      </div>
      {!!visibleWorkflows.length && <section className="panel">
        <PanelHeading title="Workflow snapshot" subtitle="Current records in the selected scope"><Workflow size={20} className="muted" /></PanelHeading>
        <div className="workflow-totals">{visibleWorkflows.map(({ key, label, to: href }) => <Link key={key} to={href}><span>{label}</span><strong>{numberFormat.format(data.metrics[key])}</strong></Link>)}</div>
      </section>}
    </>}
  </div>
}

function TrendChart({ data }: { data: Trend[] }) {
  if (!data.length) return <PageState empty="No protected actions in this date range." />
  const outcomes = [['allow', 'Allowed'], ['hold', 'Held'], ['reject', 'Rejected']]
  return <div className="trend-area">
    <ul className="chart-legend" aria-label="Trend legend">{outcomes.map(([key, label]) => <li key={key}><i style={{ background: colors[key.toUpperCase()] }} />{label}</li>)}</ul>
    <div className="trend-chart">
      <ResponsiveContainer width="100%" height="100%" minWidth={0}>
        <BarChart data={data} margin={{ left: -17, right: 15, top: 13, bottom: 0 }} barGap={3}>
          <CartesianGrid stroke="var(--line)" strokeDasharray="4 4" vertical={false} />
          <XAxis dataKey="date" tickFormatter={(date) => trendDate.format(new Date(date))} axisLine={false} tickLine={false} tickMargin={9} minTickGap={24} tick={{ fill: 'var(--muted)', fontSize: 11 }} />
          <YAxis allowDecimals={false} axisLine={false} tickLine={false} tick={{ fill: 'var(--muted)', fontSize: 11 }} />
          <Tooltip labelFormatter={(date) => typeof date === 'string' ? trendDate.format(new Date(date)) : date} cursor={{ fill: 'var(--surface-alt)' }} contentStyle={{ background: 'var(--surface)', borderColor: 'var(--line)', borderRadius: 8 }} />
          {outcomes.map(([key, label]) => <Bar key={key} dataKey={key} name={label} fill={colors[key.toUpperCase()]} maxBarSize={24} radius={[3, 3, 0, 0]} isAnimationActive={false} />)}
        </BarChart>
      </ResponsiveContainer>
    </div>
  </div>
}

function DecisionChart({ data, total }: { data: Count[]; total: number }) {
  return <div className="decision-body">
    {total > 0 ? <div className="donut">
      <ResponsiveContainer width="100%" height="100%" minWidth={0}>
        <PieChart><Pie data={data} nameKey="label" dataKey="count" innerRadius="70%" outerRadius="93%" stroke="var(--surface)" strokeWidth={2} startAngle={90} endAngle={-270} isAnimationActive={false}>
          {data.map(({ label }) => <Cell key={label} fill={colors[label] ?? 'var(--accent)'} />)}
        </Pie></PieChart>
      </ResponsiveContainer>
      <div className="donut-label"><strong>{numberFormat.format(total)}</strong><span>Decisions</span></div>
    </div> : <PageState empty="No decisions in this date range." />}
    <ul className="count-list" aria-label="Decision totals">{data.map(({ label, count }) => <li key={label}>
      <span><i style={{ background: colors[label] ?? 'var(--accent)' }} />{humanize(label)}</span><strong>{numberFormat.format(count)}</strong>
    </li>)}</ul>
  </div>
}

function Bars({ data, palette }: { data: Count[]; palette?: Record<string, string> }) {
  if (!data.length) return <PageState empty="No records in the selected scope." />
  const max = Math.max(1, ...data.map(({ count }) => count))
  return <ul className="bar-list">{data.map(({ label, count }) => <li key={label}>
    <span>{label}</span><span className="bar-track" aria-hidden="true"><span style={{ width: `${count / max * 100}%`, background: palette?.[label.toUpperCase()] }} /></span><strong>{numberFormat.format(count)}</strong>
  </li>)}</ul>
}

function CountList({ data, href }: { data: Count[]; href: string }) {
  return <div className="approval-summary"><ul className="count-list">{data.map(({ label, count }) => <li key={label}><span>{label}</span><strong>{numberFormat.format(count)}</strong></li>)}</ul>
    <Link className="text-link" to={href}>Open human approvals <ArrowUpRight size={14} /></Link>
  </div>
}

function RecentEvents({ events }: { events: AuditEvent[] }) {
  if (!events.length) return <PageState empty="No high-priority events in the selected scope." />
  return <div className="table-wrap"><table className="data-table compact-table"><thead><tr><th scope="col">Event</th><th scope="col">Decision</th><th scope="col">Time (IST)</th></tr></thead><tbody>
    {events.map((event) => <tr key={event.id}><td><Link className="table-primary" to={`/audit/events/${event.id}`}>{humanize(event.action)}</Link><span className="table-sub ellipsis" title={event.reason ?? undefined}>{event.reason ?? event.agent_id}</span></td><td><Badge value={event.decision} /></td><td><time dateTime={event.occurred_at}>{formatDate(event.occurred_at)}</time></td></tr>)}
  </tbody></table></div>
}
