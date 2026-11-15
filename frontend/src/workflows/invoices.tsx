import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { useTenantQuery, type Page } from '../api'
import { Badge, Fields, formatDate, humanize, PageHeader, PageState, shortId } from '../components'
import {
  amount, canInspectReview, CaseHistory, day, DOMAIN_ROLES, exactMinor, KeyLink, LIMIT, ListFilter, Notice, OlderNewer,
  Panel, PolicyLink, POLL, ReportButton, ReviewLink, Rules, Table, Timeline, useListParams, useRoles,
} from './common'
import type { Invoice, InvoiceValidation, Order, Receipt, ReviewCase } from './types'

const STATUSES = ['RECEIVED', 'EXTRACTED', 'PENDING_VALIDATION', 'VALIDATED', 'HOLD', 'DISPUTED', 'REJECTED']

function InvoiceRow({ row }: { row: Invoice }) {
  const roles = useRoles()
  const validations = useTenantQuery<InvoiceValidation[]>(`/invoices/${row.invoice_id}/validation-history`, { limit: 1 }, { enabled: row.validation_version > 0 })
  const review = useTenantQuery<Page<ReviewCase>>('/dashboard/reviews', {
    kind: 'invoice', entity_id: row.invoice_id, limit: 1,
  }, { enabled: canInspectReview('invoice', roles) && ['HOLD', 'DISPUTED', 'REJECTED'].includes(row.status) })
  const vendor = row.extraction?.fields?.supplier_name
  const current = validations.data?.find((entry) => entry.revision === row.revision)
  const latestCase = review.data?.items[0]
  return (
    <tr>
      <td><KeyLink kind="invoice" id={row.invoice_id}>{row.invoice_number || 'Unnumbered invoice'}</KeyLink><small className="workflow-cell-note mono" title={row.invoice_id}>{shortId(row.invoice_id)}</small></td>
      <td>{row.vendor_id ? <KeyLink kind="vendor" id={row.vendor_id}>{vendor}</KeyLink> : vendor ?? '—'}</td>
      <td className="workflow-money">{amount(row.total_amount_minor, row.currency)}</td>
      <td>{row.extraction?.fields?.po_number ?? '—'}</td>
      <td>{day(row.due_date)}</td>
      <td><Badge value={row.status} />{row.status === 'VALIDATED' && !row.validation_current && <small className="workflow-cell-note">Validation is stale</small>}</td>
      <td>{validations.isError ? <span className="error">Reasons unavailable</span> : <Rules values={current?.failure_codes} empty={validations.isLoading ? 'Loading…' : '—'} />}</td>
      <td>{latestCase ? <ReviewLink item={latestCase}><Badge value={latestCase.status} /></ReviewLink> : <span className="muted">{review.isError ? 'Review unavailable' : review.isLoading ? 'Loading…' : '—'}</span>}</td>
    </tr>
  )
}

export function Invoices() {
  const { selected, offset, update } = useListParams(STATUSES)
  const query = useTenantQuery<Invoice[]>('/invoices', { status: selected || undefined, limit: LIMIT + 1, offset }, POLL)
  const rows = query.data ?? []
  return (
    <div className="stack">
      <PageHeader title="Invoices" description="Trace validation outcomes, procurement matches, and invoice disputes.">
        <ReportButton report="invoice-validation" label="Export validation history" allowed={DOMAIN_ROLES.invoice} />
      </PageHeader>
      <Panel title="Invoice register" actions={<ListFilter label="Validation status" value={selected} options={STATUSES} onChange={(value) => update('status', value)} />}>
        <PageState loading={query.isLoading} error={query.error} empty={query.isSuccess && rows.length === 0 ? 'No invoices match these filters.' : undefined} onRetry={() => query.refetch()} />
        {rows.length > 0 && (
          <Table label="Invoices" headings={['Invoice', 'Vendor', 'Amount', 'PO reference', 'Due date', 'Validation', 'Failure reasons', 'Review status']}>
            {rows.slice(0, LIMIT).map((row) => <InvoiceRow key={row.invoice_id} row={row} />)}
          </Table>
        )}
        {rows.length > LIMIT || offset > 0 ? <OlderNewer limit={LIMIT} offset={offset} count={rows.length} onChange={(next) => update('offset', next ? String(next) : '')} /> : null}
      </Panel>
    </div>
  )
}

export function scaledQuantity(value: string) {
  const [mantissa, exponent] = value.toLowerCase().split('e')
  const [whole, fraction = ''] = mantissa.split('.')
  const digits = BigInt(whole + fraction)
  if (!digits) return 0n
  const scale = 4 + Number(exponent ?? 0) - fraction.length
  return scale >= 0 ? digits * 10n ** BigInt(scale) : digits / 10n ** BigInt(-scale)
}

function formatQuantity(value: bigint) {
  const fraction = (value % 10_000n).toString().padStart(4, '0').replace(/0+$/, '')
  return `${(value / 10_000n).toString()}${fraction ? `.${fraction}` : ''}`
}

export function InvoiceComparison({ invoice, validation, order, receipts }: {
  invoice: Invoice
  validation?: InvoiceValidation | null
  order?: Order | null
  receipts?: Receipt[]
}) {
  const snapshot = validation?.snapshot
  const source = snapshot?.invoice_extraction ?? invoice.extraction
  const purchaseOrder = snapshot ? snapshot.purchase_order : order
  const receiptRows = snapshot ? snapshot.receipts ?? [] : receipts ?? []
  const matchingMode = snapshot?.matching_mode
  const fields = source.fields
  const documentReference = snapshot ? fields?.source_document_ref : invoice.source_document_ref
  const failure = (codes: string[]) => validation?.failure_codes.some((code) => codes.includes(code))
  const accepted = new Map<string, bigint>()
  for (const receipt of receiptRows.filter((row) => row.status === 'VERIFIED')) {
    for (const line of receipt.lines) {
      accepted.set(line.po_line_id, (accepted.get(line.po_line_id) ?? 0n) + scaledQuantity(line.quantity_accepted))
    }
  }
  return (
    <>
      <Panel title={validation ? 'Validation evidence' : 'Extracted invoice'}>
        <Fields values={{
          'Extraction': <Badge value={source.status} />,
          'Extraction issue': source.issue && humanize(source.issue),
          'Source document': documentReference && <code className="mono workflow-break">{documentReference}</code>,
          'Supplier': fields?.supplier_name,
          'GSTIN': fields?.gstin,
          'Invoice number': fields?.invoice_number,
          'Invoice date': day(fields?.invoice_date),
          'Due date': day(fields?.due_date),
          'Subtotal': amount(fields?.subtotal_minor, fields?.currency),
          'Tax': amount(fields?.tax_minor, fields?.currency),
          'Total': amount(fields?.total_amount_minor, fields?.currency),
          'Match mode': matchingMode ? humanize(matchingMode) : '—',
          'Validation result': validation && <Badge value={validation.result} />,
          'Validation policy': <PolicyLink kind="invoice" id={validation?.policy_version_id} />,
          'Failure reasons': <Rules values={validation?.failure_codes} empty={validation ? 'None recorded' : 'Awaiting validation'} />,
        }} />
      </Panel>
      <Panel title="Purchase order and receipt comparison">
        <Fields values={{
          'Invoice PO reference': fields?.po_number,
          'Matched purchase order': purchaseOrder?.po_number,
          'Purchase order status': purchaseOrder && <Badge value={purchaseOrder.status} />,
          'Authorized amount': purchaseOrder && <span className={failure(['PO_AMOUNT_EXCEEDED']) ? 'workflow-mismatch' : ''}>{amount(purchaseOrder.authorized_amount_minor, purchaseOrder.currency)}</span>,
          'Payment terms': purchaseOrder && <span className={failure(['DUE_DATE_MISMATCH']) ? 'workflow-mismatch' : ''}>{purchaseOrder.payment_terms_days} days</span>,
          'PO currency': purchaseOrder && <span className={failure(['PO_CURRENCY_MISMATCH']) ? 'workflow-mismatch' : ''}>{purchaseOrder.currency}</span>,
        }} />
        {fields?.lines.length ? (
          <Table label="Invoice and procurement line comparison" headings={['PO line', 'Item', 'Invoiced quantity', 'Ordered quantity', 'Accepted quantity', 'Invoice unit price', 'PO unit price', 'Invoice line total']}>
            {fields.lines.map((line, index) => {
              const target = purchaseOrder?.lines.find((candidate) => candidate.line_number === line.po_line_number)
              const received = target && accepted.get(target.po_line_id)
              const quantity = scaledQuantity(line.quantity)
              const invoicePrice = exactMinor(line.unit_price_minor)
              const orderPrice = exactMinor(target?.unit_price_minor)
              return (
                <tr key={`${line.po_line_number}-${index}`}>
                  <td>{line.po_line_number}{purchaseOrder && !target && <small className="workflow-mismatch">No PO line</small>}</td>
                  <td>{line.description}</td>
                  <td className={target && quantity > scaledQuantity(target.quantity_ordered) ? 'workflow-mismatch' : ''}>{line.quantity}</td>
                  <td>{target?.quantity_ordered ?? '—'}</td>
                  <td className={received != null && matchingMode === 'THREE_WAY' && quantity > received ? 'workflow-mismatch' : ''}>{received != null ? formatQuantity(received) : '—'}</td>
                  <td className={failure(['UNIT_PRICE_MISMATCH']) && invoicePrice !== null && orderPrice !== null && invoicePrice !== orderPrice ? 'workflow-mismatch' : ''}>{amount(line.unit_price_minor, fields.currency)}</td>
                  <td>{amount(target?.unit_price_minor, purchaseOrder?.currency)}</td>
                  <td>{amount(line.line_total_minor, fields.currency)}</td>
                </tr>
              )
            })}
          </Table>
        ) : <p className="workflow-inset muted">No extracted line items.</p>}
        {receiptRows.length ? (
          <Table label="Goods receipts" headings={['Goods receipt', 'Status', 'Evidence reference', 'Received']}>
            {receiptRows.map((row) => <tr key={row.receipt_id}><td>{row.receipt_number}</td><td><Badge value={row.status} /></td><td className="mono workflow-break">{row.evidence_ref}</td><td>{formatDate(row.received_at)}</td></tr>)}
          </Table>
        ) : <p className="workflow-inset muted">{matchingMode === 'TWO_WAY' ? 'This category uses two-way matching.' : 'No verified receipt was recorded in this evidence.'}</p>}
      </Panel>
      {validation && (
        <Panel title="Duplicate detection" actions={<Badge value={validation.duplicate_classification} />}>
          {validation.duplicate_candidates.length ? (
            <Table label="Invoice duplicate candidates" headings={['Invoice', 'Classification', 'Signals']}>
              {validation.duplicate_candidates.map((candidate) => <tr key={candidate.invoice_id}><td><KeyLink kind="invoice" id={candidate.invoice_id} /></td><td><Badge value={candidate.classification} /></td><td><Rules values={candidate.signals} /></td></tr>)}
            </Table>
          ) : <p className="workflow-inset muted">No duplicate invoice candidates recorded.</p>}
        </Panel>
      )}
    </>
  )
}

function ValidationHistory({ id }: { id: string }) {
  const [offset, setOffset] = useState(0)
  const query = useTenantQuery<InvoiceValidation[]>(`/invoices/${id}/validation-history`, { limit: LIMIT + 1, offset }, POLL)
  const rows = query.data ?? []
  return (
    <Panel title="Validation history">
      <PageState loading={query.isLoading} error={query.error} empty={query.isSuccess && !rows.length ? 'No validation has been recorded.' : undefined} onRetry={() => query.refetch()} />
      {rows.length > 0 && (
        <Table label="Invoice validation history" headings={['Version', 'Revision', 'Result', 'Failure reasons', 'Policy', 'Validated at', 'Trace']}>
          {rows.slice(0, LIMIT).map((entry) => <tr key={entry.validation_id}>
            <td>v{entry.validation_version}</td><td>{entry.revision}</td><td><Badge value={entry.result} /></td><td><Rules values={entry.failure_codes} /></td>
            <td><PolicyLink kind="invoice" id={entry.policy_version_id} /></td><td>{formatDate(entry.validated_at)}</td>
            <td><Link className="workflow-record-link" to={`/audit/traces/${entry.trace_id}`}>{shortId(entry.trace_id)}</Link></td>
          </tr>)}
        </Table>
      )}
      {rows.length > LIMIT || offset > 0 ? <OlderNewer limit={LIMIT} offset={offset} count={rows.length} onChange={setOffset} /> : null}
    </Panel>
  )
}

export function InvoiceDetail() {
  const { id = '' } = useParams()
  const roles = useRoles()
  const query = useTenantQuery<Invoice>(`/invoices/${id}`, undefined, POLL)
  const current = useTenantQuery<InvoiceValidation[]>(`/invoices/${id}/validation-history`, { limit: 1 }, { ...POLL, enabled: Boolean(query.data?.validation_version) })
  const row = query.data
  const validation = current.data?.[0]
  return (
    <div className="stack">
      <PageHeader title={row?.invoice_number || 'Invoice details'} description={row && `Invoice ID ${row.invoice_id}`}>
        {row && <ReportButton report="invoice-validation" label="Export validation history" id={id} allowed={DOMAIN_ROLES.invoice} />}
      </PageHeader>
      <PageState loading={query.isLoading} error={query.error} onRetry={() => query.refetch()} />
      {row && (
        <>
          <Panel title="Invoice status">
            <Fields values={{
              'Status': <Badge value={row.status} />,
              'Vendor': row.vendor_id ? <KeyLink kind="vendor" id={row.vendor_id}>{row.extraction?.fields?.supplier_name}</KeyLink> : row.extraction?.fields?.supplier_name,
              'Total': amount(row.total_amount_minor, row.currency),
              'Due date': day(row.due_date),
              'Invoice revision': `v${row.revision}`,
            }} />
          </Panel>
          {row.status === 'VALIDATED' && !row.validation_current && <Notice>Validation is stale. Current policy and evidence must be checked by the invoice workflow.</Notice>}
          {validation && validation.revision !== row.revision && <Notice>The latest validation used invoice revision {validation.revision}. Current revision {row.revision} is awaiting validation.</Notice>}
          <PageState loading={current.isLoading} error={current.error} onRetry={() => current.refetch()} />
          <InvoiceComparison invoice={row} validation={validation} />
          <ValidationHistory key={id} id={id} />
          {canInspectReview('invoice', roles) && <CaseHistory key={`case-${id}`} kind="invoice" id={id} />}
          <Timeline kind="invoice" id={id} />
        </>
      )}
      <Link to="/invoices" className="workflow-back">Back to invoices</Link>
    </div>
  )
}
