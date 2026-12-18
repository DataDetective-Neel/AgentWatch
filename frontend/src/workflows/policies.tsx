import { useState, type FormEvent } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { GitCompareArrows, Plus } from 'lucide-react'
import { useSearchParams } from 'react-router'
import { ApiError, useSession, useTenantQuery } from '../api'
import { Badge, ConfirmDialog, Fields, formatDate, humanize, PageHeader, PageState, shortId } from '../components'
import { amount, exactMinor, Notice, Panel, POLL, Table, Timeline, useRoles } from './common'
import type { Configuration, Policy, PolicyKind, PolicyVersion } from './types'

const KINDS: PolicyKind[] = ['payment', 'vendor', 'invoice']
const MAX_MINOR = 999_999_999_999_999_999n
const VENDOR_CONTROLS = ['identity_verified', 'registration_verified', 'duplicate_screening', 'bank_verified', 'reviewer_clearance']
const DEFAULTS: Record<PolicyKind, Configuration> = {
  payment: { currency: 'INR', mandatory_controls: [] },
  vendor: { mandatory_controls: [], name_similarity_threshold: 0.88, address_similarity_threshold: 0.9 },
  invoice: { allowed_currencies: [], two_way_categories: [], possible_duplicate_date_window_days: 0 },
}

interface PolicyField {
  key: string
  label: string
  type: 'minor' | 'integer' | 'decimal' | 'quantity' | 'flag' | 'list' | 'controls' | 'currency'
  min?: number
  max?: number
  pattern?: RegExp
  hint?: string
}

const SCHEMA: Record<PolicyKind, PolicyField[]> = {
  payment: [
    { key: 'currency', label: 'Currency', type: 'currency' },
    { key: 'automatic_max_minor', label: 'Automatic approval ceiling', type: 'minor', min: 1 },
    { key: 'department_manager_max_minor', label: 'Department Manager ceiling', type: 'minor', min: 1 },
    { key: 'finance_manager_max_minor', label: 'Finance Manager ceiling', type: 'minor', min: 1 },
    { key: 'mandatory_controls', label: 'Mandatory controls', type: 'list', min: 1, max: 32, pattern: /^[a-z][a-z0-9_]{0,63}$/, hint: 'Comma-separated control identifiers.' },
  ],
  vendor: [
    { key: 'mandatory_controls', label: 'Mandatory controls', type: 'controls', min: 1, max: 5 },
    { key: 'name_similarity_threshold', label: 'Name similarity threshold', type: 'decimal', min: 0.7, max: 1 },
    { key: 'address_similarity_threshold', label: 'Address similarity threshold', type: 'decimal', min: 0.7, max: 1 },
  ],
  invoice: [
    { key: 'allowed_currencies', label: 'Allowed currencies', type: 'list', min: 1, max: 32, pattern: /^[A-Z]{3}$/, hint: 'Comma-separated three-letter codes such as INR.' },
    { key: 'require_bank_verification', label: 'Require bank verification', type: 'flag' },
    { key: 'vendor_verification_max_age_days', label: 'Maximum vendor verification age (days)', type: 'integer', min: 1, max: 3650 },
    { key: 'max_invoice_age_days', label: 'Maximum invoice age (days)', type: 'integer', min: 0, max: 3650 },
    { key: 'two_way_categories', label: 'Two-way matching categories', type: 'list', max: 32, pattern: /^[a-z][a-z0-9_-]{0,39}$/, hint: 'Comma-separated category identifiers.' },
    { key: 'rounding_tolerance_minor', label: 'Rounding tolerance', type: 'minor' },
    { key: 'unit_price_variance_minor', label: 'Unit price variance', type: 'minor' },
    { key: 'receipt_overdelivery_quantity', label: 'Receipt overdelivery quantity', type: 'quantity', hint: 'Up to 11 whole digits and four decimal places.' },
    { key: 'tax_variance_minor', label: 'Tax variance', type: 'minor' },
    { key: 'due_date_variance_days', label: 'Due date variance (days)', type: 'integer', min: 0, max: 365 },
    { key: 'possible_duplicate_date_window_days', label: 'Possible duplicate window (days)', type: 'integer', min: 0, max: 365 },
    { key: 'require_reviewer', label: 'Require invoice reviewer', type: 'flag' },
  ],
}

type FormValues = Record<string, string | string[] | boolean>

function formValues(kind: PolicyKind, source?: Configuration): FormValues {
  const values = { ...DEFAULTS[kind], ...source }
  return Object.fromEntries(SCHEMA[kind].map((field) => {
    const value = values[field.key]
    return [field.key, field.type === 'minor' ? exactMinor(value as number | string | undefined)?.toString() ?? ''
      : Array.isArray(value) && field.type === 'list' ? value.join(', ')
        : value === undefined ? '' : typeof value === 'number' ? String(value) : value]
  }))
}

export function serializeDraft(kind: PolicyKind, values: FormValues, effectiveAt = '') {
  const settings: string[] = []
  const thresholds: bigint[] = []
  for (const field of SCHEMA[kind]) {
    const value = values[field.key]
    const input = typeof value === 'string' ? value.trim() : ''
    let serialized: string
    if (field.type === 'minor') {
      if (!/^\d{1,18}$/.test(input) || BigInt(input) < BigInt(field.min ?? 0) || BigInt(input) > MAX_MINOR) {
        throw new Error(`${field.label} must be a whole number in minor units from ${field.min ?? 0} to ${MAX_MINOR}.`)
      }
      const exact = BigInt(input)
      thresholds.push(exact)
      serialized = exact.toString()
    } else if (field.type === 'integer' || field.type === 'decimal') {
      const valid = field.type === 'integer' ? /^\d+$/.test(input) : /^\d+(\.\d+)?$/.test(input)
      const numeric = Number(input)
      if (!valid || numeric < field.min! || numeric > field.max!) {
        throw new Error(`${field.label} must be between ${field.min} and ${field.max}.`)
      }
      serialized = JSON.stringify(numeric)
    } else if (field.type === 'quantity') {
      if (!/^\d{1,11}(\.\d{1,4})?$/.test(input)) throw new Error('Receipt overdelivery quantity must have up to 11 whole digits and four decimal places.')
      serialized = JSON.stringify(input)
    } else if (field.type === 'list' || field.type === 'controls') {
      const list = Array.isArray(value) ? value : input.split(',').map((part) => part.trim()).filter(Boolean)
      if (list.length < (field.min ?? 0) || list.length > field.max!) throw new Error(`${field.label} accepts ${field.min ?? 0} to ${field.max} entries.`)
      if (new Set(list).size !== list.length) throw new Error(`${field.label} must use distinct entries.`)
      if (field.type === 'controls' && list.some((part) => !VENDOR_CONTROLS.includes(part)) || field.pattern && list.some((part) => !field.pattern!.test(part))) {
        throw new Error(`Check the format of each entry in ${field.label.toLowerCase()}.`)
      }
      serialized = JSON.stringify(list)
    } else {
      serialized = JSON.stringify(field.type === 'flag' ? value === true : 'INR')
    }
    settings.push(`${JSON.stringify(field.key)}:${serialized}`)
  }
  if (kind === 'payment' && !(thresholds[0] < thresholds[1] && thresholds[1] < thresholds[2])) {
    throw new Error('Each payment approval ceiling must be greater than the previous one.')
  }
  const effective = effectiveAt ? new Date(effectiveAt) : null
  if (effective && Number.isNaN(effective.valueOf())) throw new Error('Choose a valid effective date.')
  return `{"configuration":{${settings.join(',')}}${effective ? `,"effective_at":${JSON.stringify(effective.toISOString())}` : ''}}`
}

function DraftForm({ kind, source, onCancel, onSaved }: {
  kind: PolicyKind
  source?: Configuration
  onCancel: () => void
  onSaved: (version: PolicyVersion) => void
}) {
  const [values, setValues] = useState(() => formValues(kind, source))
  const [effectiveAt, setEffectiveAt] = useState('')
  const { tenantRequest } = useSession()
  const job = useMutation({
    mutationFn: (rawJson: string) => tenantRequest<PolicyVersion>(`/policies/${kind}/versions`, { method: 'POST', rawJson }),
    onSuccess: onSaved,
  })
  const [error, setError] = useState('')

  function update(key: string, value: FormValues[string]) {
    setValues((previous) => ({ ...previous, [key]: value }))
    setError('')
    job.reset()
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    try {
      job.mutate(serializeDraft(kind, values, effectiveAt))
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Check the policy configuration.')
    }
  }

  return (
    <Panel title={`Create ${kind} policy draft`}>
      <form className="workflow-inset workflow-policy-form" onSubmit={submit}>
        <Notice>Once activated, this draft will govern future authorization checks. Review mandatory controls and thresholds before activation.</Notice>
        <fieldset className="workflow-form-grid" disabled={job.isPending} aria-label="Policy configuration">
          {SCHEMA[kind].map((field) => {
            const value = values[field.key]
            if (field.type === 'controls') {
              const current = Array.isArray(value) ? value : []
              return (
                <fieldset key={field.key} className="workflow-choice-list">
                  <legend>{field.label}</legend>
                  {VENDOR_CONTROLS.map((control) => (
                    <label key={control}><input type="checkbox" checked={current.includes(control)} onChange={(event) => update(field.key, event.target.checked ? [...current, control] : current.filter((entry) => entry !== control))} />{humanize(control)}</label>
                  ))}
                </fieldset>
              )
            }
            if (field.type === 'flag') {
              return <label key={field.key} className="workflow-checkbox"><input type="checkbox" checked={value === true} onChange={(event) => update(field.key, event.target.checked)} />{field.label}</label>
            }
            const asText = typeof value === 'string' ? value : ''
            return (
              <label key={field.key} className="workflow-field">
                <span>{field.label}</span>
                {field.type === 'currency' ? <input value="INR" readOnly /> : <input
                  value={asText}
                  required={field.type !== 'list' || (field.min ?? 0) > 0}
                  inputMode={field.type === 'integer' || field.type === 'minor' ? 'numeric' : field.type === 'decimal' || field.type === 'quantity' ? 'decimal' : undefined}
                  maxLength={field.type === 'minor' ? 18 : undefined}
                  onChange={(event) => update(field.key, event.target.value)}
                />}
                {field.type === 'minor' ? <small className="muted">{kind === 'payment' ? 'Integer paise' : 'Integer minor units'}{asText && /^\d+$/.test(asText) && kind === 'payment' ? ` · ${amount(asText, 'INR')}` : ''}</small> : field.hint && <small className="muted">{field.hint}</small>}
              </label>
            )
          })}
          <label className="workflow-field"><span>Effective date (local time)</span><input type="datetime-local" value={effectiveAt} onChange={(event) => setEffectiveAt(event.target.value)} /><small className="muted">Optional. The draft can be activated immediately when left blank.</small></label>
        </fieldset>
        {(error || job.error) && <p className="error" role="alert">{error || job.error?.message}</p>}
        <div className="workflow-actions"><button className="button primary" disabled={job.isPending}>{job.isPending ? 'Saving…' : 'Save draft'}</button><button type="button" className="button" onClick={onCancel} disabled={job.isPending}>Cancel</button></div>
      </form>
    </Panel>
  )
}

function displaySetting(field: PolicyField, configuration: Configuration) {
  const value = configuration[field.key]
  if (Array.isArray(value)) return value.map((entry) => field.key === 'allowed_currencies' ? entry : humanize(entry)).join(', ') || 'None'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (field.type === 'minor' && configuration.currency === 'INR') return amount(value, 'INR')
  if (field.type === 'minor') return exactMinor(value)?.toLocaleString('en-IN') ?? 'Exact amount unavailable'
  return value ?? '—'
}

function VersionComparison({ kind, version, history }: { kind: PolicyKind; version: PolicyVersion; history: PolicyVersion[] }) {
  const alternatives = history.filter((entry) => entry.id !== version.id)
  const [against, setAgainst] = useState('')
  const comparison = alternatives.find((entry) => entry.id === against)
  return (
    <Panel title={comparison ? 'Version comparison' : 'Policy configuration'} actions={alternatives.length > 0 && (
      <label className="workflow-filter"><GitCompareArrows size={16} aria-hidden /><span>Compare with</span><select value={against} onChange={(event) => setAgainst(event.target.value)}>
        <option value="">Choose a version</option>
        {alternatives.map((entry) => <option key={entry.id} value={entry.id}>v{entry.version} · {humanize(entry.status)}</option>)}
      </select></label>
    )}>
      <Table label="Policy configuration" headings={comparison ? ['Setting', `v${version.version}`, `v${comparison.version}`, 'Change'] : ['Setting', `v${version.version}`]}>
        {SCHEMA[kind].map((field) => {
          const selected = displaySetting(field, version.configuration)
          const previous = comparison && displaySetting(field, comparison.configuration)
          const changed = comparison && selected !== previous
          return <tr key={field.key} className={changed ? 'workflow-changed' : undefined}>
            <th scope="row">{field.label}</th><td>{selected}</td>
            {comparison && <><td>{previous}</td><td>{changed ? 'Changed' : '—'}</td></>}
          </tr>
        })}
      </Table>
    </Panel>
  )
}

export function Policies() {
  const [search, setSearch] = useSearchParams()
  const requestedKind = search.get('type') as PolicyKind
  const typedLink = KINDS.includes(requestedKind)
  const requestedVersion = search.get('version')
  const isAdmin = useRoles().includes('COMPANY_ADMIN')
  const { tenantRequest } = useSession()
  const client = useQueryClient()
  const list = useTenantQuery<Policy[]>('/policies', undefined, POLL)
  const lookupById = Boolean(requestedVersion) && !typedLink
  const canLoad = (type: PolicyKind) => (lookupById || type === (typedLink ? requestedKind : 'payment')) &&
    Boolean(list.data?.some((entry) => entry.policy_type === type))
  const histories = {
    payment: useTenantQuery<PolicyVersion[]>('/policies/payment/versions', undefined, { ...POLL, enabled: canLoad('payment') }),
    vendor: useTenantQuery<PolicyVersion[]>('/policies/vendor/versions', undefined, { ...POLL, enabled: canLoad('vendor') }),
    invoice: useTenantQuery<PolicyVersion[]>('/policies/invoice/versions', undefined, { ...POLL, enabled: canLoad('invoice') }),
  }
  const detected = lookupById && KINDS.find((type) => histories[type].data?.some((entry) => entry.id === requestedVersion))
  const kind = detected || (typedLink ? requestedKind : 'payment')
  const current = list.data?.find((entry) => entry.policy_type === kind)
  const versions = histories[kind]
  const history = versions.data ?? []
  const active = current?.active_version
  const selected = requestedVersion ? history.find((entry) => entry.id === requestedVersion) : active ?? history[0]
  const versionQueries = lookupById ? KINDS.map((type) => histories[type]) : [versions]
  const versionError = versionQueries.find((query) => query.isError)?.error
  const versionLoading = versionQueries.some((query) => query.isLoading)
  const [showDraft, setShowDraft] = useState(false)
  const [activate, setActivate] = useState<PolicyVersion>()
  const [message, setMessage] = useState('')

  function select(nextKind: PolicyKind, version?: string) {
    setShowDraft(false)
    setActivate(undefined)
    const next = new URLSearchParams({ type: nextKind })
    if (version) next.set('version', version)
    setSearch(next)
  }

  async function refresh(version: PolicyVersion, note: string) {
    select(version.policy_type, version.id)
    setMessage(note)
    await client.invalidateQueries()
  }

  const activation = useMutation({
    mutationFn: (version: PolicyVersion) => tenantRequest<PolicyVersion>(`/policies/${version.policy_type}/versions/${version.version}/activate`, { method: 'POST' }),
    onSuccess: (version) => refresh(version, `Version ${version.version} is active.`),
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) void client.invalidateQueries()
    },
  })
  const mayActivate = isAdmin && !list.isError && !versions.isError && selected?.status === 'draft' &&
    new Date(selected.effective_at).getTime() <= Date.now() && (!active || selected.version > active.version)
  return (
    <div className="stack">
      <PageHeader title="Policies" description="Inspect effective policy, compare versions, and manage company policy drafts.">
        {isAdmin && list.isSuccess && <button className="button primary" type="button" onClick={() => { setMessage(''); setShowDraft(true) }}><Plus size={16} aria-hidden /> Create draft</button>}
      </PageHeader>
      <nav className="workflow-tabs" aria-label="Policy types">
        {KINDS.map((value) => <button type="button" key={value} aria-current={kind === value ? 'page' : undefined} onClick={() => { setMessage(''); select(value) }}>{humanize(value)} policy</button>)}
      </nav>
      {message && <div className="workflow-decision workflow-inset" role="status">{message}</div>}
      <PageState loading={list.isLoading || versionLoading} error={list.error ?? versionError} onRetry={() => {
        if (list.isError) void list.refetch()
        else versionQueries.filter((query) => query.isError).forEach((query) => { void query.refetch() })
      }} />
      {requestedVersion && !selected && list.isSuccess && !versionLoading && !versionError && !versionQueries.some((query) => query.isFetching) && <PageState empty="The linked policy version is unavailable. Select a version from the list." />}
      {showDraft && <DraftForm key={kind} kind={kind} source={selected?.configuration} onCancel={() => setShowDraft(false)} onSaved={(version) => refresh(version, `Draft version ${version.version} was created.`)} />}
      {list.isSuccess && !current && <PageState empty={`No ${kind} policy versions are recorded.`} />}
      {current && (
        <Panel title={`${humanize(kind)} policy versions`} actions={active ? <Badge value={`active`} /> : <span className="muted">No active version</span>}>
          {history.length ? <Table label={`${kind} policy versions`} headings={['Version', 'Status', 'Effective date', 'Created by', 'Retired date']}>
            {history.map((version) => (
              <tr key={version.id} className={selected?.id === version.id ? 'workflow-picked' : undefined}>
                <td><button type="button" className="workflow-record-link" onClick={() => select(kind, version.id)} aria-pressed={selected?.id === version.id}>Version {version.version}</button><small className="workflow-cell-note mono" title={version.id}>{shortId(version.id)}</small></td>
                <td><Badge value={version.status} /></td><td>{formatDate(version.effective_at)}</td><td>{version.created_by}</td><td>{formatDate(version.retired_at)}</td>
              </tr>
            ))}
          </Table> : null}
        </Panel>
      )}
      {selected && (
        <>
          <Panel title={`Version ${selected.version}`} actions={mayActivate && (
            <button className="button primary" type="button" onClick={() => { activation.reset(); setActivate(selected) }}>Activate draft</button>
          )}>
            <Fields values={{
              Status: <Badge value={selected.status} />,
              'Effective date': formatDate(selected.effective_at),
              'Created at': formatDate(selected.created_at),
              'Version ID': <span className="mono workflow-break">{selected.id}</span>,
            }} />
            {selected.status === 'draft' && !mayActivate && isAdmin && <div className="workflow-inset">
              <Notice>{active && active.version >= selected.version ? 'A later version is already active.' : 'Activation is available when the draft becomes effective.'}</Notice>
            </div>}
          </Panel>
          <VersionComparison key={selected.id} kind={kind} version={selected} history={history} />
          <Timeline kind={kind} policyVersionId={selected.id} />
        </>
      )}
      {activate && (
        <ConfirmDialog title="Activate draft policy" confirmLabel="Activate policy" pending={activation.isPending} error={activation.error}
          onCancel={() => setActivate(undefined)} onConfirm={() => activation.mutate(activate)}>
          <div className="workflow-dialog-context">
            <p>Activate {activate.policy_type} policy version {activate.version} for future authorization checks.</p>
            <Notice>The current active version will retire. Existing payment, invoice, or vendor bindings may require rechecks.</Notice>
          </div>
        </ConfirmDialog>
      )}
    </div>
  )
}
