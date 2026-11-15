export type Kind = 'vendor' | 'invoice' | 'payment' | 'reconciliation'
export type PolicyKind = Exclude<Kind, 'reconciliation'>
export type Money = number | string

export interface ReviewCase {
  case_id: string
  kind: Kind
  entity_id: string
  created_at: string
  status: string
  priority: string
  required_roles: string[]
  policy_version_id: string | null
  reason: string
  evidence_summary?: string[]
  decided_by?: string | null
  decided_at?: string | null
  allowed_decisions?: string[]
}

export interface Vendor {
  vendor_id: string
  legal_name: string
  gstin: string | null
  registration_number: string
  address: string
  status: string
  verification_version: number
  created_at: string
  updated_at: string
}

export interface VendorSummary {
  bank_status: string
  duplicate_status: string
  open_review_case_id: string | null
  pending_evidence: string[]
}

export interface VendorMatch {
  vendor_id: string
  signals: { kind: string; strength: string }[]
}

export interface VendorScreening extends VendorSummary {
  aliases: { alias_name: string; alias_type: string }[]
  beneficiary_reference: string | null
  bank_account_version: number | null
  matches?: VendorMatch[]
  review_cases: ReviewCase[]
}

export interface Evidence {
  evidence_id: string
  evidence_type: string
  storage_reference: string
  verification_status: string
  verification_version: number
  submitted_at: string
  verified_by: string | null
  verified_at: string | null
  superseded_at: string | null
}

export interface VendorReview {
  case_id: string
  reason: string
  status: string
  verification_version: number
  assigned_reviewer: string | null
  decision_reason: string | null
  matches: VendorMatch[]
  vendor: Vendor
  evidence: Evidence[]
}

export interface InvoiceLine {
  po_line_number: number
  description: string
  quantity: string
  unit_price_minor: Money
  tax_minor: Money
  line_total_minor: Money
}

interface Extraction {
  status: string
  issue: string | null
  confidence: string | null
  field_pages: Record<string, number[]>
  fields: {
    supplier_name: string
    gstin: string | null
    po_number: string
    invoice_number: string
    invoice_date: string
    due_date: string
    currency: string
    subtotal_minor: Money
    tax_minor: Money
    total_amount_minor: Money
    source_document_ref: string | null
    lines: InvoiceLine[]
  } | null
}

export interface Invoice {
  invoice_id: string
  vendor_id: string | null
  po_id: string | null
  invoice_number: string | null
  invoice_date: string | null
  due_date: string | null
  currency: string | null
  total_amount_minor: Money | null
  status: string
  source_document_ref: string | null
  extraction: Extraction
  validation_version: number
  revision: number
  validation_current: boolean
}

interface OrderLine {
  po_line_id: string
  line_number: number
  item_description: string
  quantity_ordered: string
  unit_price_minor: Money
  tax_amount_minor: Money
  line_total_minor: Money
}

export interface Order {
  po_number: string
  status: string
  category: string
  currency: string
  authorized_amount_minor: Money
  payment_terms_days: number
  lines: OrderLine[]
}

export interface Receipt {
  receipt_id: string
  receipt_number: string
  status: string
  received_at: string
  evidence_ref: string
  lines: { po_line_id: string; quantity_accepted: string; quantity_received: string }[]
}

export interface InvoiceValidation {
  validation_id: string
  policy_version_id: string
  result: string
  failure_codes: string[]
  evidence_refs: string[]
  duplicate_classification: string
  duplicate_candidates: { invoice_id: string; classification: string; signals: string[] }[]
  trace_id: string
  validated_at: string
  validation_version: number
  revision: number
  snapshot: {
    matching_mode?: string
    invoice_extraction?: Extraction
    purchase_order?: Order | null
    receipts?: Receipt[]
  }
}

export interface InvoiceReview {
  case_id: string
  reason: string
  status: string
  resolution: string | null
  assigned_reviewer: string | null
  invoice: Invoice
  validation: InvoiceValidation | null
  purchase_order: Order | null
  receipts: Receipt[]
}

export interface Payment {
  payment_id: string
  invoice_id: string
  vendor_id: string
  account_ref_id: string
  bank_account_version: number
  amount_minor: Money
  currency: string
  due_date: string
  policy_version_id: string
  status: string
  payment_version: number
  invoice_validation_version: number
  purchase_category: string
  created_by_agent_id: string
}

export interface PaymentRequirements {
  payment: Payment
  active_policy_version_id: string | null
  mandatory_controls: string[]
  binding_current: boolean
  required_roles: string[]
  missing_roles: string[]
  caller_approval_roles: string[]
  failure_codes: string[]
  approvals: {
    approval_id: string
    reviewer_id: string
    reviewer_role: string
    decision: string
    payment_version: number
    bank_account_version: number
    policy_version_id: string
    amount_minor: Money
    currency: string
    valid: boolean
    reason: string
    decided_at: string
  }[]
  invoice_status: string
  invoice_validation_id: string | null
  vendor_status: string | null
  vendor_evidence_ids: string[]
  bank_evidence_id: string | null
  evidence_refs: string[]
}

export interface Reconciliation {
  reconciliation_id: string
  attempt_id: string
  reconciliation_status: string
  observed_executor_status: string
  resolved_by: string | null
  resolution_reason: string | null
  created_at: string
  resolved_at: string | null
}

export interface Attempt {
  attempt_id: string
  operation_key: string
  attempt_number: number
  status: string
  claimed_at: string
  completed_at: string | null
  executor_reference: string | null
  failure_reason: string | null
}

export interface Execution {
  status: string
  schedule: {
    schedule_id: string
    scheduled_for: string
    status: string
    last_checked_at: string | null
    next_check_at: string | null
  } | null
  attempt: Attempt | null
  reconciliation: Reconciliation | null
}

export interface GatewayDecision {
  decision: string
  executed: boolean
  reason: string
  trace_id: string
  status?: string
  vendor_status?: string
  invoice_status?: string
  payment_version?: number
  approval_id?: string
  approval_decision?: string
  reviewer_role?: string
  observed_executor_status?: string
}

export type Configuration = Record<string, Money | boolean | string[]>

export interface PolicyVersion {
  id: string
  policy_type: PolicyKind
  version: number
  configuration: Configuration
  effective_at: string
  status: 'draft' | 'active' | 'retired'
  created_at: string
  created_by: string
  retired_at: string | null
}

export interface Policy {
  policy_type: PolicyKind
  active_version: PolicyVersion | null
}
