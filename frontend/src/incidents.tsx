import { useMutation, useQueryClient } from '@tanstack/react-query'
import { FileSearch, PanelTopOpen } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { ApiError, hasRole, incidentRoles, useSession, useTenantQuery, type Page } from './api'
import { Badge, ConfirmDialog, EntityLink, Fields, PageHeader, PageState, Pagination, ReportButton, formatDate, humanize, shortId } from './components'

const transitions = {
  OPEN: ['INVESTIGATING'],
  INVESTIGATING: ['AWAITING_EVIDENCE', 'RESOLVED'],
  AWAITING_EVIDENCE: ['INVESTIGATING', 'RESOLVED'],
  RESOLVED: ['INVESTIGATING', 'CLOSED'],
  CLOSED: [],
} as const
const severities = ['LOW', 'MEDIUM', 'HIGH', 'CRITICAL']

type IncidentStatus = keyof typeof transitions
type Incident = {
  incident_id: string
  source_event_id: string
  source_trace_id: string | null
  entity_type: string | null
  entity_id: string | null
  agent_id: string | null
  severity: string
  status: IncidentStatus
  reason: string
  detection_reason: string | null
  assigned_reviewer_id: string | null
  resolution_notes: string | null
  created_at: string
  updated_at: string
  policy_version_id: string | null
  evidence_ids: string[]
  violation_codes: string[]
}

type IncidentHistory = {
  id: string
  occurred_at: string
  actor_id: string
  status: IncidentStatus
  previous_status: IncidentStatus | null
  assigned_reviewer_id: string | null
  reason: string
  trace_id: string
}

export function Incidents() {
  const { session } = useSession()
  const allowed = hasRole(session, ...incidentRoles)
  const [search, setSearch] = useSearchParams()
  const status = search.get('status') ?? ''
  const severity = search.get('severity') ?? ''
  const offsetParam = Number(search.get('offset'))
  const offset = Number.isSafeInteger(offsetParam) && offsetParam >= 0 ? offsetParam : 0
  const query = useTenantQuery<Page<Incident>>('/dashboard/incidents', { status, severity, limit: 25, offset }, { enabled: allowed })

  function update(name: string, value: string) {
    setSearch((current) => {
      const next = new URLSearchParams(current)
      if (value) next.set(name, value)
      else next.delete(name)
      if (name !== 'offset') next.delete('offset')
      return next
    })
  }

  return <div className="stack">
    <PageHeader title="Incidents" description="Investigate escalations, assign reviewers, and record resolutions.">{allowed && <ReportButton report="incidents" params={{ status, severity }} />}</PageHeader>
    {!allowed && <div className="panel"><PageState empty="Your role does not have access to incident investigations." /></div>}
    {allowed && <section className="panel">
      <div className="panel-heading"><div><h2>Investigation queue</h2><p>{hasRole(session, 'COMPANY_ADMIN', 'AUDITOR') ? 'Open a new incident from its source audit event.' : 'Browse and inspect company incidents.'}</p></div>
        <div className="inline-actions">
          <select aria-label="Incident status" value={status} onChange={(event) => update('status', event.target.value)}><option value="">All statuses</option>{Object.keys(transitions).map((value) => <option key={value} value={value}>{humanize(value)}</option>)}</select>
          <select aria-label="Incident severity" value={severity} onChange={(event) => update('severity', event.target.value)}><option value="">All severities</option>{severities.map((value) => <option key={value} value={value}>{humanize(value)}</option>)}</select>
        </div>
      </div>
      <PageState loading={query.isPending} error={query.error} empty={!query.data?.items.length && 'No incidents match these filters.'} onRetry={() => void query.refetch()} />
      {query.data && <>
        {!!query.data.items.length && <div className="table-wrap"><table className="data-table"><thead><tr>
          <th scope="col">Incident / reason</th><th scope="col">Severity</th><th scope="col">Status</th><th scope="col">Agent / entity</th><th scope="col">Reviewer</th><th scope="col">Updated (IST)</th>
        </tr></thead><tbody>{query.data.items.map((incident) => <tr key={incident.incident_id}>
          <td><Link className="table-primary" to={`/incidents/${incident.incident_id}`} title={incident.incident_id}>{shortId(incident.incident_id)}</Link><span className="table-sub ellipsis" title={incident.reason}>{incident.reason}</span></td>
          <td><Badge value={incident.severity} /></td><td><Badge value={incident.status} /></td>
          <td>{incident.agent_id ?? '—'}<span className="table-sub"><EntityLink kind={incident.entity_type} id={incident.entity_id} /></span></td>
          <td>{incident.assigned_reviewer_id ?? 'Unassigned'}</td><td><time dateTime={incident.updated_at}>{formatDate(incident.updated_at)}</time></td>
        </tr>)}</tbody></table></div>}
        <Pagination total={query.data.total} limit={query.data.limit} offset={offset} onChange={(value) => update('offset', String(value))} />
      </>}
    </section>}
  </div>
}

export function IncidentDetail() {
  const { id = '' } = useParams()
  const { session } = useSession()
  const allowed = hasRole(session, ...incidentRoles)
  const path = `/incidents/${encodeURIComponent(id)}`
  const query = useTenantQuery<Incident>(path, undefined, { enabled: allowed })
  const history = useTenantQuery<IncidentHistory[]>(`${path}/timeline`, undefined, { enabled: allowed })
  const [edit, setEdit] = useState<Incident | null>(null)
  const incident = query.data

  return <div className="stack">
    <PageHeader title="Incident investigation" description={id}>{incident && hasRole(session, 'COMPANY_ADMIN', 'AUDITOR') && incident.status !== 'CLOSED' && <button className="button primary" type="button" onClick={() => setEdit(incident)}>Update incident</button>}</PageHeader>
    {allowed ? <PageState loading={query.isPending} error={query.error} onRetry={() => void query.refetch()} /> : <PageState empty="Your role does not have access to incident investigations." />}
    {incident && <>
      <section className="panel"><div className="panel-heading"><div><h2>Investigation record</h2><p>{incident.reason}</p></div><div className="inline-actions"><Badge value={incident.severity} /><Badge value={incident.status} /></div></div>
        <div className="panel-body stack">
          <Fields values={{ 'Related agent': incident.agent_id, Entity: <EntityLink kind={incident.entity_type} id={incident.entity_id} />, 'Assigned reviewer': incident.assigned_reviewer_id ?? 'Unassigned', 'Opened (IST)': formatDate(incident.created_at), 'Updated (IST)': formatDate(incident.updated_at),
            'Detection reason': incident.detection_reason ?? 'No reason recorded by the source event.', 'Policy violations': incident.violation_codes.length ? incident.violation_codes.map(humanize).join(', ') : 'None recorded',
            'Policy version': incident.policy_version_id && <Link to={`/policies?version=${incident.policy_version_id}`}>{shortId(incident.policy_version_id)}</Link>, 'Resolution notes': incident.resolution_notes,
            Evidence: incident.evidence_ids.length ? <ul className="evidence-list">{incident.evidence_ids.map((item) => <li key={item}><code>{item}</code></li>)}</ul> : 'None recorded',
          }} />
          <div className="inline-actions"><Link className="button" to={`/audit/events/${incident.source_event_id}`}><FileSearch size={16} />Source audit event</Link>{incident.source_trace_id && <Link className="button" to={`/audit/traces/${encodeURIComponent(incident.source_trace_id)}`}>Source trace</Link>}</div>
        </div>
      </section>
      <section className="panel"><div className="panel-heading"><div><h2>Investigation timeline</h2><p>Recorded status and assignment changes</p></div></div>
        <PageState loading={history.isPending} error={history.error} empty={!history.data?.length && 'No incident history recorded.'} onRetry={() => void history.refetch()} />
        {!!history.data?.length && <ol className="incident-history">{history.data.map((event) => <li key={event.id}>
          <div><Badge value={event.previous_status} /><span aria-hidden="true"> → </span><Badge value={event.status} /><p>{event.reason}</p></div>
          <div className="muted"><Link to={`/audit/events/${event.id}`}>{formatDate(event.occurred_at)} IST</Link><br />{event.actor_id} · Reviewer {event.assigned_reviewer_id ?? 'unassigned'}</div>
        </li>)}</ol>}
      </section>
      {edit && <IncidentForm incident={edit} onClose={() => setEdit(null)} />}
    </>}
  </div>
}

export function OpenIncidentAction({ eventId }: { eventId: string }) {
  const [open, setOpen] = useState(false)
  return <><button className="button" type="button" onClick={() => setOpen(true)}><PanelTopOpen size={16} />Open incident</button>{open && <IncidentForm sourceEventId={eventId} onClose={() => setOpen(false)} />}</>
}

function IncidentForm({ incident, sourceEventId, onClose }: { incident?: Incident; sourceEventId?: string; onClose: () => void }) {
  const { tenantRequest } = useSession()
  const queries = useQueryClient()
  const navigate = useNavigate()
  const [reason, setReason] = useState('')
  const [reviewer, setReviewer] = useState(incident?.assigned_reviewer_id ?? '')
  const [severity, setSeverity] = useState('')
  const [status, setStatus] = useState<IncidentStatus>(incident?.status ?? 'OPEN')
  const [validation, setValidation] = useState<Error | null>(null)
  const mutation = useMutation({
    mutationFn: () => tenantRequest<Incident>(incident ? `/incidents/${incident.incident_id}` : '/incidents', {
      method: incident ? 'PATCH' : 'POST',
      body: incident ? { status, expected_status: incident.status, expected_updated_at: incident.updated_at, assigned_reviewer_id: reviewer.trim() || null, reason: reason.trim() }
        : { source_event_id: sourceEventId, assigned_reviewer_id: reviewer.trim() || null, severity: severity || null, reason: reason.trim() },
    }),
    onSuccess: (saved) => {
      void queries.invalidateQueries({ queryKey: ['tenant'] })
      onClose()
      if (!incident) void navigate(`/incidents/${saved.incident_id}`)
    },
    onError: (error) => {
      if (incident && error instanceof ApiError && error.status === 409) void queries.invalidateQueries({ queryKey: ['tenant'] })
    },
  })
  const stale = incident && mutation.error instanceof ApiError && mutation.error.status === 409
  return <ConfirmDialog title={incident ? 'Update incident' : 'Open incident'} description={incident ? 'The status, assignment, and reason will be recorded in the investigation timeline.' : 'Create a company incident linked to this recorded audit event.'}
    confirmLabel={incident ? 'Save update' : 'Create incident'} confirmDisabled={stale} pending={mutation.isPending} error={validation ?? mutation.error} onCancel={onClose} onConfirm={() => {
      if (!reason.trim()) { setValidation(new Error('Enter a reason for the incident.')); return }
      if (incident && status === incident.status && (reviewer.trim() || null) === incident.assigned_reviewer_id) { setValidation(new Error('Change the status or assigned reviewer.')); return }
      setValidation(null)
      mutation.mutate()
    }}>
    {incident ? <label className="filter-field">Status<select value={status} onChange={(event) => setStatus(event.target.value as IncidentStatus)}>{[incident.status, ...transitions[incident.status]].map((value) => <option key={value} value={value}>{humanize(value)}</option>)}</select></label>
      : <label className="filter-field">Severity<select value={severity} onChange={(event) => setSeverity(event.target.value)}><option value="">Use source-event rules</option>{severities.map((value) => <option key={value} value={value}>{humanize(value)}</option>)}</select></label>}
    <label className="filter-field">Assigned reviewer ID<input maxLength={100} placeholder="Optional" value={reviewer} onChange={(event) => setReviewer(event.target.value)} /></label>
    <label className="filter-field">Reason<textarea required maxLength={500} rows={3} value={reason} onChange={(event) => { setReason(event.target.value); setValidation(null) }} /></label>
    {stale && <p className="muted">Close this dialog and review the refreshed incident before making another update.</p>}
  </ConfirmDialog>
}
