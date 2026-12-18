import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import { SessionProvider, useSession } from '../api'
import { ApprovalDetail } from './approvals'
import { amount } from './common'
import { scaledQuantity } from './invoices'
import { serializeDraft } from './policies'
import type { Payment, PaymentRequirements } from './types'
import { Vendors } from './vendors'

const paymentId = '2efa3867-6108-4569-b00c-7b1aca604f90'
const invoiceId = 'f9cc2f4b-babb-4950-bdff-f884ca265466'
const vendorId = 'b3bc8f30-0658-46e7-8cb1-5dcc0cc72134'
const policyId = '01ac65fa-21b7-46e8-a92d-fbd385d85ebc'
const traceId = '90fe0b2c7aed42b4952a0cae314c8c47'
const timestamp = '2026-11-10T08:00:00Z'
const payment: Payment = {
  payment_id: paymentId, invoice_id: invoiceId, vendor_id: vendorId, account_ref_id: '92de740e-cf43-4c7e-8e40-c86f0035a0fe',
  amount_minor: 85_000_000, currency: 'INR', due_date: '2026-11-16', bank_account_version: 2,
  policy_version_id: policyId, status: 'PENDING_APPROVAL', payment_version: 7, invoice_validation_version: 4,
  purchase_category: 'materials', created_by_agent_id: 'payment-agent-01',
}

function SignedIn() {
  const { session, login } = useSession()
  const location = useLocation()
  if (!session) return <button onClick={() => void login('example-token')}>Sign in</button>
  return <>
    <output aria-label="Location">{location.search}</output>
    <Routes>
      <Route path="/vendors" element={<Vendors />} />
      <Route path="/approvals/:kind/:id" element={<ApprovalDetail />} />
    </Routes>
  </>
}

async function open(path: string, roles: string[], handler: (url: URL, init?: RequestInit) => Response) {
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://agentwatch.test')
    if (url.pathname === '/api/v1/session') return Promise.resolve(Response.json({
      tenant_id: 'apex', company_name: 'Apex Manufacturing', user_id: 'finance-manager', roles,
    }))
    return Promise.resolve(handler(url, init))
  }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const user = userEvent.setup()
  render(<QueryClientProvider client={client}><SessionProvider><MemoryRouter initialEntries={[path]}><SignedIn /></MemoryRouter></SessionProvider></QueryClientProvider>)
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  return user
}

function paymentMock({ eligible = true, conflict = false } = {}) {
  let approved = false
  const submitted = vi.fn()
  return {
    submitted,
    handle(url: URL, init?: RequestInit) {
      const path = url.pathname.replace('/api/v1/tenants/apex', '')
      if (path === `/payments/${paymentId}/approval`) {
        submitted(JSON.parse(init!.body as string))
        if (conflict) return Response.json({ decision: 'HOLD', reason: 'Payment version changed', trace_id: traceId, executed: false }, { status: 409 })
        approved = true
        return Response.json({ decision: 'ALLOW', reason: 'Reviewer decision recorded', status: 'APPROVED', executed: true,
          trace_id: traceId, approval_id: 'approval-1', approval_decision: 'APPROVE', reviewer_role: 'FINANCE_MANAGER', payment_version: 7 })
      }
      if (path === `/payments/${paymentId}/approval-requirements`) {
        return Response.json({
          payment: { ...payment, status: approved ? 'APPROVED' : 'PENDING_APPROVAL' },
          binding_current: true, active_policy_version_id: policyId, mandatory_controls: ['vendor_verified'],
          required_roles: ['FINANCE_MANAGER'], missing_roles: approved ? [] : ['FINANCE_MANAGER'],
          caller_approval_roles: eligible && !approved ? ['FINANCE_MANAGER'] : [], approvals: [],
          failure_codes: [], vendor_status: 'ACTIVE', invoice_status: 'VALIDATED', evidence_refs: [],
        } satisfies Partial<PaymentRequirements>)
      }
      if (path === `/dashboard/reviews/payment/${paymentId}`) return Response.json({
        case_id: paymentId, kind: 'payment', entity_id: paymentId, created_at: timestamp, status: approved ? 'APPROVED' : 'PENDING_APPROVAL',
        reason: 'Awaiting the required approval roles', policy_version_id: policyId, priority: 'HIGH', required_roles: ['FINANCE_MANAGER'],
      })
      if (path.startsWith('/audit/timeline')) return Response.json({ items: [{
        id: '2b1d73a4-38b1-4425-8026-8275771070fe', action: 'PAYMENT_PROPOSE', agent_id: 'payment-agent-01',
        occurred_at: timestamp, decision: 'HOLD', trace_id: traceId,
      }], total: 1, offset: 0, limit: 8 })
      if (path === '/policies/payment/versions') return Response.json([{
        id: policyId, version: 1, status: 'active', configuration: { mandatory_controls: ['vendor_verified'] },
      }])
      if (path === `/vendors/${vendorId}`) return Response.json({ legal_name: 'Steel Supply' })
      if (path === `/invoices/${invoiceId}`) return Response.json({ invoice_number: 'AW-014' })
      return Response.json({ detail: 'Missing fixture' }, { status: 404 })
    },
  }
}

afterEach(() => vi.unstubAllGlobals())

it('uses exact money and quantity values even beyond safe minor-unit precision', () => {
  expect(amount('999999999999999999', 'INR')).toBe('₹9,99,99,99,99,99,99,999.99')
  expect(amount(Number.MAX_SAFE_INTEGER + 1, 'INR')).toBe('Exact amount unavailable')
  expect(scaledQuantity('1E+2')).toBe(1000000n)
  expect(scaledQuantity('99999999999.99990')).toBe(999999999999999n)
  expect(scaledQuantity('0E+30')).toBe(0n)
})

it('preserves integer precision in policy drafts and rejects descending payment ceilings', () => {
  const values = {
    automatic_max_minor: '100', department_manager_max_minor: '200',
    finance_manager_max_minor: '999999999999999999', mandatory_controls: 'vendor_verified',
  }
  expect(serializeDraft('payment', values)).toContain('"finance_manager_max_minor":999999999999999999')
  expect(() => serializeDraft('payment', { ...values, department_manager_max_minor: '99' })).toThrow('greater')
})

it('syncs vendor pagination and status filters with the URL and displays empty responses', async () => {
  const calls: URL[] = []
  const user = await open('/vendors', ['COMPANY_ADMIN'], (url) => {
    calls.push(url)
    const offset = Number(url.searchParams.get('offset'))
    const status = url.searchParams.get('status')
    return Response.json({
      total: status ? 0 : 16, offset, limit: 15,
      items: status ? [] : [{
        vendor_id: vendorId, legal_name: offset ? 'Second page supplier' : 'Steel Supply',
        status: 'ACTIVE', bank_status: 'VERIFIED', duplicate_status: 'NO_MATCH_FOUND',
        updated_at: timestamp, pending_evidence: [],
      }],
    })
  })
  expect(await screen.findByRole('link', { name: 'Steel Supply' })).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Next page' }))
  expect(await screen.findByRole('link', { name: 'Second page supplier' })).toBeInTheDocument()
  expect(screen.getByLabelText('Location')).toHaveTextContent('offset=15')
  await user.selectOptions(screen.getByRole('combobox', { name: 'Verification status' }), 'SUSPENDED')
  expect(await screen.findByText('No vendors match these filters.')).toBeInTheDocument()
  expect(screen.getByLabelText('Location')).toHaveTextContent(/^\?status=SUSPENDED$/)
  expect(calls.at(-1)?.searchParams.get('offset')).toBe('0')
})

it('waits for confirmation, posts the exact bound role and version, and displays the gateway result', async () => {
  const api = paymentMock()
  const user = await open(`/approvals/payment/${paymentId}`, ['FINANCE_MANAGER'], api.handle)
  await user.click(await screen.findByRole('button', { name: 'Approve payment' }))
  const dialog = screen.getByRole('dialog', { name: 'Approve payment' })
  expect(within(dialog).getByText('₹8,50,000.00')).toBeInTheDocument()
  expect(within(dialog).getByText('v7')).toBeInTheDocument()
  expect(api.submitted).not.toHaveBeenCalled()
  await user.type(within(dialog).getByRole('textbox', { name: 'Decision reason' }), 'Reviewed the evidence')
  await user.click(within(dialog).getByRole('button', { name: 'Approve payment' }))
  await waitFor(() => expect(api.submitted).toHaveBeenCalledWith({
    decision: 'APPROVE', payment_version: 7, approval_for: 'FINANCE_MANAGER', reason: 'Reviewed the evidence',
  }))
  expect(await screen.findByText('Reviewer decision recorded')).toBeInTheDocument()
  expect(screen.getByText('Resulting status')).toHaveTextContent('Approved')
  expect(await screen.findByRole('link', { name: 'Payment Propose' })).toBeInTheDocument()
})

it('hides approval controls without caller eligibility even for an assigned Finance Manager', async () => {
  const api = paymentMock({ eligible: false })
  await open(`/approvals/payment/${paymentId}`, ['FINANCE_MANAGER'], api.handle)
  expect(await screen.findByText('Your account has no eligible approval role for the current payment version.')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Approve payment' })).not.toBeInTheDocument()
  expect(api.submitted).not.toHaveBeenCalled()
})

it('keeps the confirmation open on an API conflict and blocks replay of the stale decision', async () => {
  const api = paymentMock({ conflict: true })
  const user = await open(`/approvals/payment/${paymentId}`, ['FINANCE_MANAGER'], api.handle)
  await user.click(await screen.findByRole('button', { name: 'Approve payment' }))
  const dialog = screen.getByRole('dialog', { name: 'Approve payment' })
  await user.type(within(dialog).getByRole('textbox', { name: 'Decision reason' }), 'Reviewed the evidence')
  await user.click(within(dialog).getByRole('button', { name: 'Approve payment' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('Payment version changed')
  expect(within(dialog).getByRole('button', { name: 'Approve payment' })).toBeDisabled()
  expect(screen.queryByText('Approved')).not.toBeInTheDocument()
})
