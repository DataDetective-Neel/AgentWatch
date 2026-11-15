import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { ApiError, useSession, useTenantQuery, type Page } from '../api'
import { Badge, Fields, formatDate, humanize, PageHeader, PageState, Pagination, shortId } from '../components'
import {
  amount, BoundPolicy, canInspectReview, CaseHistory, Decisions, exactMinor, KeyLink, LIMIT,
  maskedReference, Notice, Panel, PolicyLink, POLL, REVIEW_LABEL,
  ReviewLink, Rules, Table, Timeline, useListParams, useRoles, type DecisionOption,
} from './common'
import { InvoiceComparison } from './invoices'
import { Attempts, PaymentBinding, PaymentControls, PaymentDecisions, ReconciliationEvidence } from './payments'
import { DuplicateMatches, EvidenceTable } from './vendors'
import type { InvoiceReview, Kind, PaymentRequirements, Reconciliation, ReviewCase, VendorReview } from './types'

const KINDS = ['vendor', 'invoice', 'payment', 'reconciliation'] as const
const INVOICE_DECISIONS = {
  AUTHORIZE_RETRY: ['Authorize retry', 'The next validation run will recheck the invoice against current policy and evidence.'],
  REQUEST_CORRECTION: ['Request correction', 'Return the invoice to the submitting agent for correction before revalidation.'],
  DISPUTE: ['Dispute invoice', 'Record a dispute and hold the invoice for review.'],
  REJECT: ['Reject invoice', 'Reject this invoice through the invoice review workflow.'],
}
const VENDOR_DECISIONS = {
  APPROVE: ['Approve onboarding review', 'The gateway will re-evaluate current onboarding controls and determine the supplier status.'],
  REQUEST_EVIDENCE: ['Request evidence', 'Return onboarding to verification with your evidence request.'],
  REJECT: ['Reject onboarding', 'End onboarding for this supplier.'],
}

function queueKinds(roles: string[]) {
  return KINDS.filter((kind) => canInspectReview(kind, roles))
}

export function Approvals() {
  const roles = useRoles()
  const visible = queueKinds(roles)
  const { selected, offset, update } = useListParams(visible, 'kind')
  const kind = (selected || visible[0]) as Kind | undefined
  const query = useTenantQuery<Page<ReviewCase>>('/dashboard/reviews', { kind, limit: LIMIT, offset }, { ...POLL, enabled: Boolean(kind) })
  const rows = query.data?.items ?? []
  return (
    <div className="stack">
      <PageHeader title="Human Approvals" description="Review actions held for independent human judgment." />
      {!kind && <PageState empty="Your role has no review queues." />}
      {kind && (
        <>
          <nav className="workflow-tabs" aria-label="Review queues">
            {visible.map((value) => <button type="button" key={value} aria-current={value === kind ? 'page' : undefined} onClick={() => update('kind', value)}>{REVIEW_LABEL[value]}</button>)}
          </nav>
          <Panel title={REVIEW_LABEL[kind]}>
            <PageState loading={query.isLoading} error={query.error} empty={query.isSuccess && !rows.length ? 'No open cases in this queue.' : undefined} onRetry={() => query.refetch()} />
            {rows.length > 0 && (
              <Table label="Human review cases" headings={['Case', 'Priority', 'Related record', 'Requested action', 'Required authority', 'Policy version', 'Opened', 'Status']}>
                {rows.map((item) => (
                  <tr key={item.case_id}>
                    <td><ReviewLink item={item} /><small className="workflow-cell-note">{REVIEW_LABEL[item.kind]}</small></td>
                    <td><Badge value={item.priority} /></td>
                    <td><KeyLink kind={item.kind === 'reconciliation' ? 'payment' : item.kind} id={item.entity_id} /></td>
                    <td>{item.reason}{item.evidence_summary?.length ? <small className="workflow-cell-note">{item.evidence_summary.map(humanize).join(', ')}</small> : null}</td>
                    <td><Rules values={item.required_roles} /></td>
                    <td><PolicyLink kind={item.kind === 'reconciliation' ? 'payment' : item.kind} id={item.policy_version_id} /></td>
                    <td>{formatDate(item.created_at)}</td>
                    <td><Badge value={item.status} /></td>
                  </tr>
                ))}
              </Table>
            )}
            {query.data && (query.data.total > LIMIT || offset > 0) && <Pagination total={query.data.total} limit={LIMIT} offset={offset} onChange={(next) => update('offset', next ? String(next) : '')} />}
          </Panel>
        </>
      )}
    </div>
  )
}

function paymentOptions(requirements: PaymentRequirements | undefined, role: string, roles: string[]): DecisionOption[] {
  if (!requirements || requirements.payment.status !== 'PENDING_APPROVAL' || !requirements.binding_current
    || !roles.includes(role) || !requirements.caller_approval_roles.includes(role)
    || !requirements.required_roles.includes(role) || !requirements.missing_roles.includes(role)
    || exactMinor(requirements.payment.amount_minor) === null) return []
  const payment = requirements.payment
  return (['APPROVE', 'REJECT'] as const).map((decision) => ({
    label: decision === 'APPROVE' ? 'Approve payment' : 'Reject payment',
    path: `/payments/${payment.payment_id}/approval`,
    body: { decision, payment_version: payment.payment_version, approval_for: role },
    danger: decision === 'REJECT',
    description: (
      <Fields values={{
        Amount: amount(payment.amount_minor, payment.currency),
        Role: humanize(role),
        'Payment version': `v${payment.payment_version}`,
        'Bank-account version': `v${payment.bank_account_version}`,
        'Beneficiary reference': maskedReference(payment.account_ref_id),
        'Policy version': <span className="mono workflow-break">{payment.policy_version_id}</span>,
      }} />
    ),
  }))
}

function domainOptions<T extends string>(decisions: Record<T, string[]>, allowed: T[], path: string, idempotent = false): DecisionOption[] {
  return (Object.entries<string[]>(decisions) as [T, string[]][]).filter(([code]) => allowed.includes(code)).map(([decision, [label, description]]) => ({
    label, path, body: { decision }, description, idempotent, danger: decision === 'REJECT',
  }))
}

function ReviewWorkspace({ kind, id }: { kind: Kind; id: string }) {
  const roles = useRoles()
  const { session } = useSession()
  const [selectedRole, setSelectedRole] = useState('')
  const metadata = useTenantQuery<ReviewCase>(`/dashboard/reviews/${kind}/${id}`, undefined, POLL)
  const vendor = useTenantQuery<VendorReview>(`/vendor-review-cases/${id}`, undefined, { ...POLL, enabled: kind === 'vendor' && roles.includes('VENDOR_REVIEWER') })
  const invoice = useTenantQuery<InvoiceReview>(`/invoice-review-cases/${id}`, undefined, { ...POLL, enabled: kind === 'invoice' && roles.includes('INVOICE_REVIEWER') })
  const item = metadata.data
  const paymentId = kind === 'payment' ? id : kind === 'reconciliation' ? item?.entity_id : undefined
  const requirements = useTenantQuery<PaymentRequirements>(`/payments/${paymentId}/approval-requirements`, undefined, { ...POLL, enabled: Boolean(paymentId) })
  const reconciliation = useTenantQuery<Reconciliation | null>(`/payments/${paymentId}/reconciliation`, undefined, { ...POLL, enabled: kind === 'reconciliation' && Boolean(paymentId) })
  const payment = requirements.data
  const vendorCase = vendor.data
  const invoiceCase = invoice.data
  const reconciliationCase = reconciliation.data
  const entityId = item?.entity_id ?? vendorCase?.vendor.vendor_id ?? invoiceCase?.invoice.invoice_id ?? paymentId
  const entityKind = kind === 'reconciliation' ? 'payment' : kind
  const policyVersion = payment?.payment.policy_version_id ?? item?.policy_version_id ?? invoiceCase?.validation?.policy_version_id
  const eligibleRoles = payment?.caller_approval_roles.filter((role) => roles.includes(role)) ?? []
  const approvalRole = eligibleRoles.includes(selectedRole) ? selectedRole : eligibleRoles[0] ?? ''
  const nativeError = vendor.error ?? invoice.error ?? requirements.error ?? reconciliation.error
  let options: DecisionOption[] = []
  if (!metadata.isError && !nativeError) {
    if (kind === 'vendor' && vendorCase?.status === 'OPEN' && ['DRAFT', 'PENDING_VERIFICATION', 'PENDING_REVIEW', 'VERIFIED'].includes(vendorCase.vendor.status)
        && vendorCase.verification_version === vendorCase.vendor.verification_version && roles.includes('VENDOR_REVIEWER')) {
      const selfVerified = vendorCase.evidence.some((evidence) => !evidence.superseded_at && evidence.verified_by === session?.user_id)
      const allowed = (item?.allowed_decisions ?? []) as (keyof typeof VENDOR_DECISIONS)[]
      options = domainOptions(VENDOR_DECISIONS, allowed.filter((decision) => decision !== 'APPROVE' || !selfVerified), `/vendor-review-cases/${id}/decision`)
    } else if (kind === 'invoice' && invoiceCase?.status === 'OPEN' && roles.includes('INVOICE_REVIEWER')) {
      const supported = !invoiceCase.validation || invoiceCase.validation.revision === invoiceCase.invoice.revision ? item?.allowed_decisions ?? [] : []
      options = domainOptions(INVOICE_DECISIONS, supported as (keyof typeof INVOICE_DECISIONS)[], `/invoice-review-cases/${id}/decision`, true)
    } else if (kind === 'payment') {
      options = paymentOptions(payment, approvalRole, roles)
    } else if (kind === 'reconciliation' && paymentId && reconciliationCase?.reconciliation_id === id
      && item?.allowed_decisions?.includes('RECONCILE') && reconciliationCase.reconciliation_status === 'OPEN' && payment?.payment.status === 'RECONCILIATION_REQUIRED'
      && roles.some((role) => ['COMPANY_ADMIN', 'FINANCE_MANAGER', 'CFO'].includes(role))) {
      options = [{
        label: 'Refresh simulator observation',
        path: `/payments/${paymentId}/reconciliation`,
        description: 'Ask the payment workflow to check the existing execution attempt. The backend resolves the case when the simulator confirms an outcome.',
      }]
    }
  }
  const nativePending = vendor.isLoading || invoice.isLoading || requirements.isLoading || reconciliation.isLoading
  const showEvidence = Boolean(vendorCase || invoiceCase || payment || item)
  return (
    <div className="stack">
      <PageHeader title={REVIEW_LABEL[kind]} description={`Review case ${id}`}>
        {entityId && <KeyLink kind={entityKind} id={entityId}>Open {entityKind} record</KeyLink>}
      </PageHeader>
      <PageState loading={metadata.isLoading} error={metadata.error instanceof ApiError && metadata.error.status === 403 && showEvidence ? undefined : metadata.error} onRetry={() => metadata.refetch()} />
      <PageState loading={nativePending} error={nativeError} onRetry={() => {
        if (vendor.isError) void vendor.refetch()
        if (invoice.isError) void invoice.refetch()
        if (requirements.isError) void requirements.refetch()
        if (reconciliation.isError) void reconciliation.refetch()
      }} />
      {showEvidence && (
        <>
          <div className="workflow-grid">
            <Panel title="Review summary">
              <Fields values={{
                'Status': <Badge value={vendorCase?.status ?? invoiceCase?.status ?? reconciliationCase?.reconciliation_status ?? payment?.payment.status ?? item?.status} />,
                'Priority': <Badge value={item?.priority} />,
                'Why review is required': item?.reason ?? vendorCase?.reason ?? invoiceCase?.reason,
                'Required reviewer authority': <Rules values={item?.required_roles ?? payment?.required_roles} />,
                'Opened': formatDate(item?.created_at),
                'Reviewer': vendorCase?.assigned_reviewer ?? invoiceCase?.assigned_reviewer ?? item?.decided_by,
                'Decided at': formatDate(item?.decided_at),
                'Decision reason': vendorCase?.decision_reason ?? invoiceCase?.resolution,
              }} />
            </Panel>
            <BoundPolicy kind={entityKind} id={policyVersion} />
          </div>
          {kind === 'payment' && eligibleRoles.length > 0 && (
            <Panel title="Approval authority">
              <div className="workflow-inset">
                <label className="workflow-field workflow-role">
                  <span>Approval role</span>
                  <select value={approvalRole} onChange={(event) => setSelectedRole(event.target.value)}>
                    {eligibleRoles.map((role) => <option key={role} value={role}>{humanize(role)}</option>)}
                  </select>
                </label>
              </div>
            </Panel>
          )}
          {kind === 'payment' && payment?.payment.status === 'PENDING_APPROVAL' && !eligibleRoles.length && <Notice>Your account has no eligible approval role for the current payment version.</Notice>}
          {kind === 'payment' && payment && exactMinor(payment.payment.amount_minor) === null && <Notice>The browser could not read the exact payment amount. Approval is unavailable in this session.</Notice>}
        </>
      )}
      {vendorCase && (
        <>
          <Panel title="Supplier under review"><Fields values={{
            Supplier: <KeyLink kind="vendor" id={vendorCase.vendor.vendor_id}>{vendorCase.vendor.legal_name}</KeyLink>,
            Registration: vendorCase.vendor.registration_number,
            GSTIN: vendorCase.vendor.gstin,
            'Verification version': `v${vendorCase.verification_version}`,
          }} /></Panel>
          <Panel title="Evidence attestations"><EvidenceTable evidence={vendorCase.evidence} /></Panel>
          <Panel title="Duplicate candidates"><DuplicateMatches matches={vendorCase.matches} /></Panel>
        </>
      )}
      {invoiceCase && <InvoiceComparison invoice={invoiceCase.invoice} validation={invoiceCase.validation} order={invoiceCase.purchase_order} receipts={invoiceCase.receipts} />}
      {payment && <><div className="workflow-grid"><PaymentBinding payment={payment.payment} /><PaymentControls requirements={payment} /></div><PaymentDecisions requirements={payment} /></>}
      {kind === 'reconciliation' && paymentId && reconciliationCase?.reconciliation_id === id && <><ReconciliationEvidence row={reconciliationCase} /><Attempts paymentId={paymentId} /></>}
      {item?.evidence_summary?.length ? <Panel title="Evidence summary"><div className="workflow-inset"><Rules values={item.evidence_summary} /></div></Panel> : null}
      <Decisions options={options} minimumReason={kind === 'vendor' ? 3 : 1} />
      {entityId && ['vendor', 'invoice'].includes(kind) && <CaseHistory kind={kind} id={entityId} />}
      {entityId && <Timeline kind={entityKind} id={entityId} />}
      <Link to={`/approvals?kind=${kind}`} className="workflow-back">Back to Human Approvals</Link>
    </div>
  )
}

export function ApprovalDetail() {
  const { kind, id } = useParams()
  if (!id || !kind || !KINDS.includes(kind as Kind)) {
    return <div className="stack"><PageHeader title="Review case" /><PageState empty="This review case could not be found." /><Link to="/approvals" className="workflow-back">Back to Human Approvals</Link></div>
  }
  return <ReviewWorkspace key={`${kind}-${id}`} kind={kind as Kind} id={id} />
}
