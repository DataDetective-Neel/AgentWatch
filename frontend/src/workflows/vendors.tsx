import { Link, useParams } from 'react-router'
import { useTenantQuery, type Page } from '../api'
import { Badge, Fields, formatDate, humanize, PageHeader, PageState, Pagination, shortId } from '../components'
import {
  canInspectReview, CaseHistory, Decisions, DOMAIN_ROLES, KeyLink, LIMIT, ListFilter, Panel, POLL,
  ReportButton, ReviewLink, Rules, Table, Timeline, useListParams, useRoles,
} from './common'
import type { Evidence, Vendor, VendorMatch, VendorScreening, VendorSummary } from './types'

const STATUSES = ['DRAFT', 'PENDING_VERIFICATION', 'PENDING_REVIEW', 'VERIFIED', 'ACTIVE', 'REJECTED', 'SUSPENDED']

export function Vendors() {
  const canInspect = canInspectReview('vendor', useRoles())
  const { selected, offset, update } = useListParams(STATUSES)
  const query = useTenantQuery<Page<Vendor & VendorSummary>>('/dashboard/vendors', { status: selected || undefined, limit: LIMIT, offset }, POLL)
  const rows = query.data?.items ?? []
  return (
    <div className="stack">
      <PageHeader title="Vendors" description="Track supplier onboarding, verification, and duplicate screening.">
        <ReportButton report="vendor-verification" label="Export verification history" allowed={DOMAIN_ROLES.vendor} />
      </PageHeader>
      <Panel title="Vendor register" actions={<ListFilter label="Verification status" value={selected} options={STATUSES} onChange={(value) => update('status', value)} />}>
        <PageState loading={query.isLoading} error={query.error} empty={query.isSuccess && rows.length === 0 ? 'No vendors match these filters.' : undefined} onRetry={() => query.refetch()} />
        {rows.length > 0 && (
          <Table label="Vendors" headings={['Vendor', 'Verification', 'Bank verification', 'Duplicate screening', 'Pending evidence', 'Review case', 'Last updated']}>
            {rows.map((row) => (
              <tr key={row.vendor_id}>
                <td><KeyLink kind="vendor" id={row.vendor_id}>{row.legal_name}</KeyLink><small className="workflow-cell-note mono" title={row.vendor_id}>{shortId(row.vendor_id)}</small></td>
                <td><Badge value={row.status} /></td>
                <td>{row.bank_status ? <Badge value={row.bank_status} /> : '—'}</td>
                <td>{row.duplicate_status ? <Badge value={row.duplicate_status} /> : '—'}</td>
                <td>{row.pending_evidence?.length ? row.pending_evidence.map(humanize).join(', ') : '—'}</td>
                <td>{row.open_review_case_id ? canInspect ? <ReviewLink item={{ kind: 'vendor', case_id: row.open_review_case_id }} /> : <span title={row.open_review_case_id}>{shortId(row.open_review_case_id)}</span> : '—'}</td>
                <td>{formatDate(row.updated_at)}</td>
              </tr>
            ))}
          </Table>
        )}
        {query.data && (query.data.total > LIMIT || offset > 0) && <Pagination total={query.data.total} limit={LIMIT} offset={offset} onChange={(next) => update('offset', next ? String(next) : '')} />}
      </Panel>
    </div>
  )
}

export function EvidenceTable({ evidence }: { evidence: Evidence[] }) {
  if (!evidence.length) return <p className="workflow-inset muted">No evidence has been submitted.</p>
  return (
    <Table label="Vendor evidence" headings={['Evidence', 'Reference', 'Attestation', 'Verification version', 'Submitted', 'Verified by']}>
      {evidence.map((row) => (
        <tr key={row.evidence_id}>
          <td><strong>{humanize(row.evidence_type)}</strong>{row.superseded_at && <small className="workflow-cell-note">Superseded {formatDate(row.superseded_at)}</small>}</td>
          <td className="mono workflow-break">{row.storage_reference}</td>
          <td><Badge value={row.verification_status} /></td>
          <td>v{row.verification_version}</td>
          <td>{formatDate(row.submitted_at)}</td>
          <td>{row.verified_by ?? '—'}{row.verified_at && <small className="workflow-cell-note">{formatDate(row.verified_at)}</small>}</td>
        </tr>
      ))}
    </Table>
  )
}

export function DuplicateMatches({ matches }: { matches: VendorMatch[] }) {
  if (!matches.length) return <p className="workflow-inset muted">No duplicate candidates recorded for this review.</p>
  return (
    <Table label="Vendor duplicate candidates" headings={['Candidate', 'Screening signal', 'Strength']}>
      {matches.flatMap((match) => match.signals.map((signal) => (
        <tr key={`${match.vendor_id}-${signal.kind}`}>
          <td><KeyLink kind="vendor" id={match.vendor_id} /></td>
          <td>{humanize(signal.kind)}</td>
          <td><Badge value={signal.strength} /></td>
        </tr>
      )))}
    </Table>
  )
}

export function VendorDetail() {
  const { id = '' } = useParams()
  const roles = useRoles()
  const canInspectEvidence = roles.some((role) => ['VENDOR_VERIFIER', 'VENDOR_REVIEWER'].includes(role))
  const vendor = useTenantQuery<Vendor>(`/vendors/${id}`, undefined, POLL)
  const screening = useTenantQuery<VendorScreening>(`/dashboard/vendors/${id}/screening`, undefined, { ...POLL, enabled: vendor.isSuccess })
  const evidence = useTenantQuery<Evidence[]>(`/vendors/${id}/evidence`, undefined, { ...POLL, enabled: canInspectEvidence && vendor.isSuccess })
  const row = vendor.data
  const screen = screening.data
  return (
    <div className="stack">
      <PageHeader title={row?.legal_name ?? 'Vendor details'} description={row ? `Vendor ID ${row.vendor_id}` : undefined}>
        {row && <ReportButton report="vendor-verification" label="Export verification history" id={id} allowed={DOMAIN_ROLES.vendor} />}
      </PageHeader>
      <PageState loading={vendor.isLoading} error={vendor.error} onRetry={() => vendor.refetch()} />
      {row && (
        <>
          <div className="workflow-grid">
            <Panel title="Supplier identity">
              <Fields values={{
                'Legal name': row.legal_name,
                GSTIN: row.gstin ?? '—',
                'Registration number': row.registration_number,
                'Registered address': row.address,
                'Verification version': `v${row.verification_version}`,
                Created: formatDate(row.created_at),
                'Last updated': formatDate(row.updated_at),
              }} />
            </Panel>
            <Panel title="Onboarding controls">
              <PageState loading={screening.isLoading} error={screening.error} onRetry={() => screening.refetch()} />
              <Fields values={{
                Status: <Badge value={row.status} />,
                'Bank verification': screen?.bank_status ? <Badge value={screen.bank_status} /> : '—',
                'Beneficiary reference': screen?.beneficiary_reference || '—',
                'Bank-account version': screen?.bank_account_version ? `v${screen.bank_account_version}` : '—',
                'Duplicate screening': screen?.duplicate_status ? <Badge value={screen.duplicate_status} /> : '—',
                'Pending evidence': <Rules values={screen?.pending_evidence} empty={screen ? 'None recorded' : '—'} />,
                'Open review': screen?.open_review_case_id ? canInspectReview('vendor', roles) ? <ReviewLink item={{ kind: 'vendor', case_id: screen.open_review_case_id }}>Inspect review case</ReviewLink> : shortId(screen.open_review_case_id) : '—',
              }} />
            </Panel>
          </div>
          <Decisions key={id} minimumReason={3} options={!vendor.isError && row.status === 'ACTIVE' && roles.includes('COMPANY_ADMIN') ? [{
            label: 'Suspend vendor', path: `/vendors/${id}/suspension`, danger: true,
            description: <>Suspend <strong>{row.legal_name}</strong>. A suspended supplier cannot be used in future payment checks.</>,
          }] : []} />
          <Panel title="Registered aliases">
            {screen && (screen.aliases.length
              ? <Table label="Registered vendor aliases" headings={['Name', 'Type']}>{screen.aliases.map((alias) => <tr key={`${alias.alias_name}-${alias.alias_type}`}><td>{alias.alias_name}</td><td>{humanize(alias.alias_type)}</td></tr>)}</Table>
              : <p className="workflow-inset muted">No alias records.</p>)}
          </Panel>
          {canInspectEvidence && (
            <Panel title="Evidence and verification history">
              <PageState loading={evidence.isLoading} error={evidence.error} onRetry={() => evidence.refetch()} />
              {evidence.data && <EvidenceTable evidence={evidence.data} />}
            </Panel>
          )}
          {screen?.matches && <Panel title="Duplicate candidates"><DuplicateMatches matches={screen.matches} /></Panel>}
          <CaseHistory key={id} kind="vendor" id={id} summary={screen?.review_cases} />
          <Timeline kind="vendor" id={id} />
        </>
      )}
      <Link to="/vendors" className="workflow-back">Back to vendors</Link>
    </div>
  )
}
