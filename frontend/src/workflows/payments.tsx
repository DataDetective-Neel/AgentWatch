import { Link, useParams } from 'react-router'
import { useTenantQuery } from '../api'
import { Badge, Fields, formatDate, humanize, PageHeader, PageState, shortId } from '../components'
import {
  amount, canInspectReview, day, DOMAIN_ROLES, KeyLink, LIMIT, ListFilter, maskedReference, Notice, OlderNewer, Panel,
  PolicyLink, POLL, ReportButton, ReviewLink, Rules, Table, Timeline, useListParams, useRoles,
} from './common'
import type { Attempt, Execution, Invoice, Payment, PaymentRequirements, Reconciliation, Vendor } from './types'

const STATUSES = ['PROPOSED', 'PENDING_CHECKS', 'HOLD', 'PENDING_APPROVAL', 'APPROVED', 'SCHEDULED', 'EXECUTING', 'PAID', 'REJECTED', 'CANCELLED', 'RECONCILIATION_REQUIRED', 'FAILED']

function PaymentRow({ row }: { row: Payment }) {
  const canInspectReconciliation = canInspectReview('reconciliation', useRoles())
  const vendor = useTenantQuery<Vendor>(`/vendors/${row.vendor_id}`)
  const invoice = useTenantQuery<Invoice>(`/invoices/${row.invoice_id}`)
  const approval = useTenantQuery<PaymentRequirements>(`/payments/${row.payment_id}/approval-requirements`)
  const execution = useTenantQuery<Execution>(`/payments/${row.payment_id}/execution`, undefined, {
    enabled: ['SCHEDULED', 'EXECUTING', 'PAID', 'FAILED', 'RECONCILIATION_REQUIRED'].includes(row.status),
  })
  const reviewed = approval.data
  const reconciliation = execution.data?.reconciliation
  return (
    <tr>
      <td><KeyLink kind="payment" id={row.payment_id} /><small className="workflow-cell-note">v{row.payment_version}</small></td>
      <td><KeyLink kind="invoice" id={row.invoice_id}>{invoice.data?.invoice_number}</KeyLink></td>
      <td><KeyLink kind="vendor" id={row.vendor_id}>{vendor.data?.legal_name}</KeyLink></td>
      <td className="workflow-money">{amount(row.amount_minor, row.currency)}</td>
      <td className="mono workflow-nowrap">{maskedReference(row.account_ref_id)}</td>
      <td>{approval.isError ? 'Unavailable' : <Rules values={reviewed?.required_roles} empty={reviewed ? 'None required' : 'Loading…'} />}</td>
      <td><Badge value={row.status} />{reviewed?.missing_roles.length ? <small className="workflow-cell-note">{reviewed.missing_roles.length} missing</small> : null}</td>
      <td>{day(row.due_date)}</td>
      <td>{execution.isError ? 'Unavailable' : <Badge value={execution.data?.attempt?.status ?? execution.data?.schedule?.status} />}</td>
      <td>{reconciliation ? canInspectReconciliation
        ? <ReviewLink item={{ kind: 'reconciliation', case_id: reconciliation.reconciliation_id }}><Badge value={reconciliation.reconciliation_status} /></ReviewLink>
        : <Badge value={reconciliation.reconciliation_status} /> : '—'}</td>
    </tr>
  )
}

export function Payments() {
  const { selected, offset, update } = useListParams(STATUSES)
  const query = useTenantQuery<Payment[]>('/payments', { status: selected || undefined, limit: LIMIT + 1, offset }, POLL)
  const rows = query.data ?? []
  return (
    <div className="stack">
      <PageHeader title="Payments" description="Inspect approval requirements, scheduling, simulated execution, and reconciliation.">
        <ReportButton report="payment-execution" label="Export execution history" allowed={DOMAIN_ROLES.payment} />
      </PageHeader>
      <Panel title="Payment register" actions={<ListFilter label="Payment status" value={selected} options={STATUSES} onChange={(value) => update('status', value)} />}>
        <PageState loading={query.isLoading} error={query.error} empty={query.isSuccess && rows.length === 0 ? 'No payments match these filters.' : undefined} onRetry={() => query.refetch()} />
        {rows.length > 0 && (
          <Table label="Payments" headings={['Payment', 'Invoice', 'Vendor', 'Amount', 'Beneficiary', 'Required approvals', 'Payment status', 'Due date', 'Execution', 'Reconciliation']}>
            {rows.slice(0, LIMIT).map((row) => <PaymentRow key={row.payment_id} row={row} />)}
          </Table>
        )}
        {rows.length > LIMIT || offset > 0 ? <OlderNewer limit={LIMIT} offset={offset} count={rows.length} onChange={(next) => update('offset', next ? String(next) : '')} /> : null}
      </Panel>
    </div>
  )
}

export function PaymentBinding({ payment }: { payment: Payment }) {
  const vendor = useTenantQuery<Vendor>(`/vendors/${payment.vendor_id}`)
  const invoice = useTenantQuery<Invoice>(`/invoices/${payment.invoice_id}`)
  return (
    <Panel title="Payment binding">
      <Fields values={{
        Status: <Badge value={payment.status} />,
        Amount: <strong className="workflow-money">{amount(payment.amount_minor, payment.currency)}</strong>,
        Invoice: <KeyLink kind="invoice" id={payment.invoice_id}>{invoice.data?.invoice_number}</KeyLink>,
        Vendor: <KeyLink kind="vendor" id={payment.vendor_id}>{vendor.data?.legal_name}</KeyLink>,
        'Beneficiary reference': <span className="mono">{maskedReference(payment.account_ref_id)}</span>,
        'Due date': day(payment.due_date),
        'Payment version': `v${payment.payment_version}`,
        'Bank-account version': `v${payment.bank_account_version}`,
        'Invoice validation version': `v${payment.invoice_validation_version}`,
        'Bound policy': <PolicyLink kind="payment" id={payment.policy_version_id} />,
        'Purchase category': humanize(payment.purchase_category),
        'Proposing agent': payment.created_by_agent_id,
      }} />
    </Panel>
  )
}

export function PaymentControls({ requirements }: { requirements: PaymentRequirements }) {
  return (
    <Panel title="Policy evaluation">
      {!requirements.binding_current && (
        <div className="workflow-inset"><Notice>The bound payment no longer matches current policy or evidence. The payment workflow must recheck the binding before a reviewer can act.</Notice></div>
      )}
      <Fields values={{
        'Binding': requirements.binding_current ? 'Current' : 'Requires recheck',
        'Active policy': <PolicyLink kind="payment" id={requirements.active_policy_version_id} />,
        'Required roles': <Rules values={requirements.required_roles} empty="No approval required by amount" />,
        'Missing approvals': <Rules values={requirements.missing_roles} />,
        'Mandatory controls': <Rules values={requirements.mandatory_controls} />,
        'Blocking checks': <Rules values={requirements.failure_codes} empty="None recorded" />,
        'Invoice status': <Badge value={requirements.invoice_status} />,
        'Vendor status': <Badge value={requirements.vendor_status} />,
        'Validation reference': requirements.invoice_validation_id && <span className="mono" title={requirements.invoice_validation_id}>{shortId(requirements.invoice_validation_id)}</span>,
        'Bank evidence ID': requirements.bank_evidence_id && <span className="mono" title={requirements.bank_evidence_id}>{shortId(requirements.bank_evidence_id)}</span>,
      }} />
      {requirements.evidence_refs.length > 0 && (
        <div className="workflow-inset">
          <h3>Evidence references</h3>
          <ul className="workflow-rules mono workflow-break">{requirements.evidence_refs.map((reference) => <li key={reference}>{reference}</li>)}</ul>
        </div>
      )}
    </Panel>
  )
}

export function PaymentDecisions({ requirements }: { requirements: PaymentRequirements }) {
  return (
    <Panel title="Completed approval decisions">
      {requirements.approvals.length ? (
        <Table label="Completed payment decisions" headings={['Reviewer', 'Role', 'Decision', 'Payment version', 'Bank version', 'Amount', 'Binding', 'Reason', 'Decided at']}>
          {requirements.approvals.map((row) => (
            <tr key={row.approval_id}>
              <td>{row.reviewer_id}</td><td>{humanize(row.reviewer_role)}</td><td><Badge value={row.decision} /></td>
              <td>v{row.payment_version}</td><td>v{row.bank_account_version}</td><td className="workflow-money">{amount(row.amount_minor, row.currency)}</td>
              <td>{row.valid ? 'Current' : 'Does not count'}</td><td>{row.reason}</td><td>{formatDate(row.decided_at)}</td>
            </tr>
          ))}
        </Table>
      ) : <p className="workflow-inset muted">No approval decisions recorded.</p>}
    </Panel>
  )
}

export function ReconciliationEvidence({ row }: { row: Reconciliation }) {
  const canInspect = canInspectReview('reconciliation', useRoles())
  return (
    <Panel title="Reconciliation evidence">
      <Fields values={{
        'Case': canInspect ? <ReviewLink item={{ kind: 'reconciliation', case_id: row.reconciliation_id }} /> : shortId(row.reconciliation_id),
        'Case status': <Badge value={row.reconciliation_status} />,
        'Observed simulator outcome': <Badge value={row.observed_executor_status} />,
        'Execution attempt': <span title={row.attempt_id} className="mono">{shortId(row.attempt_id)}</span>,
        'Opened': formatDate(row.created_at),
        'Resolved by': row.resolved_by,
        'Resolved at': formatDate(row.resolved_at),
        'Resolution reason': row.resolution_reason,
      }} />
    </Panel>
  )
}

export function Attempts({ paymentId }: { paymentId: string }) {
  const attempts = useTenantQuery<Attempt[]>(`/payments/${paymentId}/attempts`, undefined, POLL)
  return (
    <Panel title="Execution attempts">
      <PageState loading={attempts.isLoading} error={attempts.error} empty={attempts.data?.length === 0 ? 'No execution attempts recorded.' : undefined} onRetry={() => attempts.refetch()} />
      {attempts.data && attempts.data.length > 0 && (
        <Table label="Payment execution attempts" headings={['Attempt', 'Status', 'Claimed', 'Completed', 'Simulator reference', 'Reason']}>
          {attempts.data.map((row) => (
            <tr key={row.attempt_id}>
              <td title={row.attempt_id}>{row.attempt_number}<small className="workflow-cell-note mono">{shortId(row.attempt_id)}</small></td>
              <td><Badge value={row.status} /></td><td>{formatDate(row.claimed_at)}</td><td>{formatDate(row.completed_at)}</td>
              <td className="mono workflow-break">{row.executor_reference ?? '—'}</td><td>{row.failure_reason ?? '—'}</td>
            </tr>
          ))}
        </Table>
      )}
    </Panel>
  )
}

export function PaymentDetail() {
  const { id = '' } = useParams()
  const requirements = useTenantQuery<PaymentRequirements>(`/payments/${id}/approval-requirements`, undefined, POLL)
  const execution = useTenantQuery<Execution>(`/payments/${id}/execution`, undefined, { ...POLL, enabled: requirements.isSuccess })
  const row = requirements.data
  const schedule = execution.data?.schedule
  const reconciliation = execution.data?.reconciliation
  return (
    <div className="stack">
      <PageHeader title={row ? `Payment ${shortId(id)}` : 'Payment details'} description={row && `Payment ID ${id}`}>
        {row && <ReportButton report="payment-approval" label="Export approval history" id={id} allowed={DOMAIN_ROLES.payment} />}
        {row && <ReportButton report="payment-execution" label="Export execution history" id={id} allowed={DOMAIN_ROLES.payment} />}
      </PageHeader>
      <PageState loading={requirements.isLoading} error={requirements.error} onRetry={() => requirements.refetch()} />
      {row && (
        <>
          <div className="workflow-grid"><PaymentBinding payment={row.payment} /><PaymentControls requirements={row} /></div>
          {row.payment.status === 'PENDING_APPROVAL' && <div><ReviewLink item={{ kind: 'payment', case_id: id }}>Inspect approval case</ReviewLink></div>}
          <PaymentDecisions requirements={row} />
          <Panel title="Scheduling">
            <PageState loading={execution.isLoading} error={execution.error} empty={execution.isSuccess && !schedule ? 'No payment schedule recorded.' : undefined} onRetry={() => execution.refetch()} />
            {schedule && <Fields values={{
              'Schedule status': <Badge value={schedule.status} />,
              'Scheduled for': formatDate(schedule.scheduled_for),
              'Last checked': formatDate(schedule.last_checked_at),
              'Next check': formatDate(schedule.next_check_at),
            }} />}
          </Panel>
          <Attempts paymentId={id} />
          {reconciliation && <ReconciliationEvidence row={reconciliation} />}
          <Timeline kind="payment" id={id} />
        </>
      )}
      <Link to="/payments" className="workflow-back">Back to payments</Link>
    </div>
  )
}
