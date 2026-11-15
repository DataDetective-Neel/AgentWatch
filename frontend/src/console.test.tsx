import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import { App } from './App'
import { SessionProvider } from './api'
import { type AuditEvent } from './audit'

const tenant = '/api/v1/tenants/apex-manufacturing'
const traceId = '24b9953d8ab147f292fe2e25bdca3017'
const eventId = 'd2975342-bfa1-4ef2-8b1b-c5f45a9e5d84'
const invoiceId = 'daaecbb7-1bf7-4bed-8434-c01c08b4ceb4'
const incidentId = 'bc116c92-7f4f-4a2b-b92e-78d69081ae4d'
const timestamp = '2026-11-12T15:00:00.000Z'
const auditEvent: AuditEvent = {
  id: eventId, occurred_at: timestamp, actor_id: 'finance-manager', agent_id: 'payment-agent-01', agent_kind: 'payment',
  action: 'PAYMENT_REVIEW', decision: 'ALLOW', tenant_id: 'apex-manufacturing', trace_id: traceId, executed: false,
  status: 'PENDING_APPROVAL', transitions: [], reason: 'Simulated bank record awaiting confirmation',
  policy_version_id: '4d4cdfcd-fbd6-4aa7-830c-0e9d747eb610', policy_version: 2,
  entity_type: 'invoice', entity_id: invoiceId, evidence_ids: [], details: { payment_version: 1 },
}
const summary = {
  metrics: {
    total_protected_actions: 246, allowed_actions: 160, held_actions: 62, rejected_actions: 24,
    pending_human_reviews: 3, open_incidents: 2, verified_vendors: 10, validated_invoices: 22,
    scheduled_payments: 5, simulated_payments_completed: 16, payments_requiring_reconciliation: 1,
  },
  trend: [], decisions: [], agents: [], severities: [], recent: [], approvals: [],
}

function serve(role: string, responder?: (url: URL, options: RequestInit) => Response) {
  const fetcher = vi.fn(async (path: string, options: RequestInit) => {
    const url = new URL(path, 'http://localhost')
    if (url.pathname === '/api/v1/session') return Response.json({ tenant_id: 'apex-manufacturing', company_name: 'Apex Manufacturing Pvt. Ltd.', user_id: 'test-reviewer', roles: [role] })
    if (url.pathname === `${tenant}/dashboard/summary`) return Response.json(summary)
    return responder?.(url, options) ?? Response.json({ detail: 'Unexpected endpoint' }, { status: 403 })
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}

async function signIn(path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } })
  const user = userEvent.setup()
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><SessionProvider><App /></SessionProvider></MemoryRouter></QueryClientProvider>)
  await user.type(screen.getByLabelText('Access token'), 'test-token')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  return { user, client }
}

afterEach(() => vi.unstubAllGlobals())

it('hides cross-agent risk from department-only roles', async () => {
  const fetcher = serve('DEPARTMENT_MANAGER')
  await signIn('/risk')
  expect(await screen.findByText('Your role does not have access to risk findings.')).toBeVisible()
  expect(screen.queryByRole('link', { name: 'Risk Intelligence' })).not.toBeInTheDocument()
  expect(fetcher.mock.calls.some(([path]) => path.includes('/risk/'))).toBe(false)
})

it('opens a risk finding and its recorded evidence links', async () => {
  const finding = {
    finding_id: eventId, rule_id: 'R1', rule_name: 'Bank change followed by payment', rule_version: 1,
    severity: 'HIGH', risk_score: 82, score_components: { base: 60, recency: 22 }, status: 'OPEN', incident_id: incidentId,
    assigned_reviewer_id: null, explanation: 'A payment proposal followed a recorded bank change.',
    reviewer_guidance: 'Check the beneficiary attestation.', detected_at: timestamp, event_timestamp: timestamp,
    vendor_id: null, invoice_id: invoiceId, payment_id: null, contributing_event_ids: [eventId],
    contributing_agents: ['vendor', 'payment'], financial_exposure_minor: 85_000_000, currency: 'INR',
  }
  serve('AUDITOR', (url) => {
    if (url.pathname.endsWith('/risk/summary')) return Response.json({ open_findings: 1, high_severity_findings: 1,
      affected_vendors: 0, related_invoices: 1, related_payments: 0, by_rule: [], trend: [] })
    if (url.pathname.endsWith('/risk/findings')) return Response.json({ items: [finding], total: 1, limit: 25, offset: 0 })
    if (url.pathname.endsWith('/risk/pipeline')) return Response.json({ mode: 'local', snowflake_status: 'NOT_CONFIGURED' })
    return Response.json({ ...finding, events: [{ event_id: eventId, event_type: 'PAYMENT_PROPOSED', event_timestamp: timestamp,
      trace_id: traceId, decision: 'REQUIRES_REVIEW', outcome: 'PENDING_APPROVAL', agent_kind: 'payment', actor_id: 'payment-agent-01',
      executed: true, policy_version_id: null, evidence_refs: [],
    }] })
  })
  const { user } = await signIn('/risk')
  await user.click(await screen.findByRole('link', { name: 'Bank change followed by payment' }))
  expect(await screen.findByText('Check the beneficiary attestation.')).toBeVisible()
  expect(screen.getByRole('link', { name: 'Open linked incident' })).toHaveAttribute('href', `/incidents/${incidentId}`)
  expect(screen.getByRole('link', { name: 'Payment Proposed' })).toHaveAttribute('href', `/audit/events/${eventId}`)
  expect(screen.getByRole('link', { name: 'View trace' })).toHaveAttribute('href', `/audit/traces/${traceId}`)
})

it('loads company totals and navigation and removes tenant state on sign out', async () => {
  const fetcher = serve('COMPANY_ADMIN')
  const { user, client } = await signIn()
  expect(await screen.findByRole('heading', { name: 'Overview' })).toBeVisible()
  expect(await screen.findByText('246', { selector: 'dd' })).toBeVisible()
  expect(screen.getByText('Apex Manufacturing Pvt. Ltd.')).toBeVisible()
  expect(new Headers(fetcher.mock.calls[0][1].headers).get('Authorization')).toBe('Bearer test-token')
  await user.click(screen.getByRole('link', { name: 'Settings' }))
  expect(await screen.findByRole('heading', { name: 'Settings' })).toBeVisible()
  expect(screen.getByText('test-reviewer')).toBeVisible()
  await user.click(within(screen.getByRole('complementary')).getByRole('button', { name: 'Sign out' }))
  expect(await screen.findByRole('heading', { name: 'Sign in to AgentWatch' })).toBeVisible()
  expect(client.getQueryCache().getAll()).toHaveLength(0)
  expect(JSON.stringify(window.localStorage)).not.toContain('test-token')
})

it('applies agent and IST day filters on the server and paginates with the same scope', async () => {
  const fetcher = serve('COMPANY_ADMIN', (url) => {
    if (url.pathname === `${tenant}/dashboard/activity`) {
      const offset = Number(url.searchParams.get('offset'))
      return Response.json({ items: url.searchParams.get('agent') === 'payment' ? [auditEvent] : [], total: url.searchParams.get('agent') === 'payment' ? 26 : 0, limit: 25, offset })
    }
    return Response.json({}, { status: 404 })
  })
  const { user } = await signIn('/activity?from=2026-11-12&to=2026-11-12')
  expect(await screen.findByText('No events match these filters.')).toBeVisible()
  await user.selectOptions(screen.getByLabelText('Agent'), 'payment')
  await user.click(screen.getByRole('button', { name: 'Apply filters' }))
  expect(await screen.findByRole('link', { name: 'Payment Review' })).toHaveAttribute('href', `/audit/traces/${traceId}`)
  await user.click(screen.getByRole('button', { name: 'Next page' }))
  expect(await screen.findByText('26–26 of 26')).toBeVisible()
  const lastRequest = new URL(fetcher.mock.calls.at(-1)![0], 'http://localhost')
  expect(lastRequest.pathname).toBe(`${tenant}/dashboard/activity`)
  expect(Object.fromEntries(lastRequest.searchParams)).toMatchObject({ start: '2026-11-11T18:30:00.000Z', end: '2026-11-12T18:30:00.000Z', agent: 'payment', offset: '25' })
})

it('shows recorded execution separately from a permissive audit decision', async () => {
  serve('DEPARTMENT_MANAGER', (url) => url.pathname === `${tenant}/audit/traces/${traceId}` ? Response.json([auditEvent]) : Response.json({}, { status: 404 }))
  await signIn(`/audit/traces/${traceId}`)
  expect(await screen.findByRole('heading', { name: 'Audit trace' })).toBeVisible()
  expect(await screen.findByText('Operation did not execute')).toBeVisible()
  expect(screen.getAllByText('Allow')).toHaveLength(2)
  expect(screen.getByText('None recorded', { selector: 'strong' })).toBeVisible()
  expect(screen.getByRole('link', { name: 'View transaction timeline' })).toHaveAttribute('href', `/audit/timeline/invoice/${invoiceId}`)
  expect(within(screen.getByRole('navigation', { name: 'Main navigation' })).queryByRole('link', { name: 'Incidents' })).not.toBeInTheDocument()
})

it('returns to sign-in when the tenant API rejects an expired session', async () => {
  serve('AUDITOR', () => Response.json({ detail: 'Invalid token' }, { status: 401 }))
  const { client } = await signIn('/audit')
  expect(await screen.findByText('Your session expired. Sign in again to continue.')).toBeVisible()
  expect(screen.queryByRole('heading', { name: 'Audit Explorer' })).not.toBeInTheDocument()
  expect(client.getQueryCache().getAll()).toHaveLength(0)
})

it('retains a denied audit response with its trace for investigation', async () => {
  serve('AUDITOR', () => Response.json({ detail: 'Audit read permission denied' }, { status: 403, headers: { 'X-Trace-ID': traceId } }))
  await signIn('/audit')
  const error = await screen.findByRole('alert')
  expect(error).toHaveTextContent('Audit read permission denied')
  expect(error).toHaveTextContent(traceId)
  expect(screen.getByRole('heading', { name: 'Audit Explorer' })).toBeVisible()
})

it('preserves an incident conflict for review without assuming the status changed', async () => {
  const snapshot = {
    incident_id: incidentId, source_event_id: eventId, source_trace_id: traceId, entity_type: 'invoice', entity_id: invoiceId,
    agent_id: 'invoice-agent-01', severity: 'HIGH', status: 'OPEN', reason: 'Inspect missing approval', detection_reason: 'Missing approval',
    assigned_reviewer_id: null, resolution_notes: null, created_at: timestamp, updated_at: timestamp,
    policy_version_id: null, evidence_ids: [], violation_codes: [],
  }
  const fetcher = serve('AUDITOR', (url, options) => {
    if (url.pathname.endsWith('/timeline')) return Response.json([])
    if (options.method === 'PATCH') return Response.json({ detail: 'This incident has changed. Refresh and review its latest state.' }, { status: 409 })
    return Response.json(snapshot)
  })
  const { user } = await signIn(`/incidents/${incidentId}`)
  await user.click(await screen.findByRole('button', { name: 'Update incident' }))
  const dialog = screen.getByRole('dialog')
  await user.selectOptions(within(dialog).getByLabelText('Status'), 'INVESTIGATING')
  await user.type(within(dialog).getByLabelText('Reason'), 'Checking approval records')
  await user.click(within(dialog).getByRole('button', { name: 'Save update' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent(/this incident has changed/i)
  const patch = fetcher.mock.calls.find(([, options]) => options.method === 'PATCH')
  expect(JSON.parse(String(patch?.[1].body))).toMatchObject({ status: 'INVESTIGATING', expected_status: 'OPEN', expected_updated_at: timestamp })
  await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByText('Open', { exact: true })).toBeVisible()
})
