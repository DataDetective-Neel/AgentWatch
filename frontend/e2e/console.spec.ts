import { expect, test, type Page } from '@playwright/test'

function environment(name: string) {
  const value = process.env[name]
  if (!value) throw new Error('Run python -m scripts.test_console to provision the browser test.')
  return value
}

const fixture = JSON.parse(environment('AW_E2E_DATA')) as Record<string, string>
const tenant = '/api/v1/tenants/apex-manufacturing'

async function signIn(page: Page, token: string) {
  await page.goto('/')
  await page.getByLabel('Access token').fill(token)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Overview', exact: true })).toBeVisible()
}

async function capture(page: Page, file: string, path: string) {
  await expect(page.getByText(/loading records/i)).toHaveCount(0)
  await page.screenshot({ path: `${path}/${file}.png`, animations: 'disabled' })
}

function sidebarLink(page: Page, name: string) {
  return page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name })
}

test('company oversight, switched reviewer, protected approval, incident and transaction trace', async ({ page, request }, testInfo) => {
  const admin = environment('AW_E2E_ADMIN')
  const finance = environment('AW_E2E_FINANCE')
  const other = environment('AW_E2E_OTHER_ADMIN')
  const headers = (token: string) => ({ Authorization: `Bearer ${token}` })
  const directory = testInfo.outputDir

  await signIn(page, admin)
  expect(await page.evaluate((token) => [localStorage, sessionStorage].some((storage) =>
    Object.values(storage).some((value) => value.includes(token))), admin)).toBe(false)
  await expect(page.getByRole('heading', { name: 'Activity trend' })).toBeVisible()
  await capture(page, 'overview', directory)

  await sidebarLink(page, 'Human Approvals').click()
  await page.locator(`a[href="/approvals/vendor/${fixture.vendor_case_id}"]`).first().click()
  await expect(page.getByRole('heading', { name: 'Review summary' })).toBeVisible()
  await expect(page.getByText('Potential duplicate suppliers', { exact: false }).first()).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve onboarding review' })).toHaveCount(0)
  await capture(page, 'vendor-review-oversight', directory)

  await sidebarLink(page, 'Invoices').click()
  await page.locator(`a[href="/invoices/${fixture.invalid_invoice_id}"]`).first().click()
  await expect(page.getByRole('heading', { name: 'Purchase order and receipt comparison' })).toBeVisible()
  await expect(page.getByText(/missing.receipt|no verified receipt|receipt.*missing|receipt.*required|receipt.*verified/i).first()).toBeVisible()
  await capture(page, 'invoice-investigation', directory)

  await sidebarLink(page, 'Incidents').click()
  await page.locator(`a[href="/incidents/${fixture.incident_id}"]`).first().click()
  await expect(page.getByRole('heading', { name: 'Investigation record' })).toBeVisible()
  await expect(page.getByText('Investigate the unknown simulator outcome', { exact: false }).first()).toBeVisible()
  await capture(page, 'incident-investigation', directory)
  await page.getByRole('button', { name: 'Update incident' }).click()
  const investigation = page.getByRole('dialog', { name: 'Update incident' })
  await investigation.getByLabel('Status').selectOption('INVESTIGATING')
  await investigation.getByLabel('Reason').fill('Review the recorded execution attempt')
  await investigation.getByRole('button', { name: 'Save update' }).click()
  await expect(page.getByText('Review the recorded execution attempt', { exact: true })).toBeVisible()
  await page.locator(`a[href="/payments/${fixture.unknown_payment_id}"]`).first().click()
  await expect(page.getByRole('heading', { name: 'Reconciliation evidence' })).toBeVisible()
  await expect(page.getByText('Unknown', { exact: true }).first()).toBeVisible()

  const approvalPath = `${tenant}/payments/${fixture.finance_payment_id}/approval`
  const approvalBody = { payment_version: 1, decision: 'APPROVE', reason: 'Reviewed the bound invoice and beneficiary' }
  expect((await request.post(approvalPath, { headers: headers(admin), data: approvalBody })).status()).toBe(403)
  const otherSession = await request.get('/api/v1/session', { headers: headers(other) })
  expect((await otherSession.json()).tenant_id).toBe('second-company')
  expect((await request.get(`${tenant}/payments/${fixture.finance_payment_id}`, { headers: headers(other) })).status()).toBe(403)
  expect((await request.get(`/api/v1/tenants/second-company/payments/${fixture.finance_payment_id}`, {
    headers: headers(other),
  })).status()).toBe(404)

  await sidebarLink(page, 'Human Approvals').click()
  await page.getByRole('button', { name: 'Payment approval', exact: true }).click()
  await page.locator(`a[href="/approvals/payment/${fixture.finance_payment_id}"]`).first().click()
  await expect(page.getByRole('heading', { name: 'Policy evaluation' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Review summary' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve payment', exact: true })).toHaveCount(0)

  await page.getByRole('button', { name: /sign out|log out/i }).click()
  await signIn(page, environment('AW_E2E_REVIEWER'))
  await sidebarLink(page, 'Human Approvals').click()
  await page.locator(`a[href="/approvals/vendor/${fixture.vendor_case_id}"]`).first().click()
  await expect(page.getByRole('table', { name: 'Vendor duplicate candidates' })).toContainText('Address')
  await expect(page.getByRole('button', { name: 'Request evidence', exact: true })).toBeVisible()
  await capture(page, 'vendor-review', directory)

  await page.getByRole('button', { name: /sign out|log out/i }).click()
  await signIn(page, finance)
  await sidebarLink(page, 'Human Approvals').click()
  await page.getByRole('button', { name: 'Payment approval', exact: true }).click()
  await page.locator(`a[href="/approvals/payment/${fixture.finance_payment_id}"]`).first().click()
  await expect(page.getByText(/850,000|8,50,000/).first()).toBeVisible()
  await capture(page, 'payment-approval', directory)
  await page.getByRole('button', { name: 'Approve payment', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await dialog.getByLabel(/reason/i).fill(approvalBody.reason)
  const decision = page.waitForResponse((response) => response.url().endsWith(approvalPath) && response.request().method() === 'POST')
  await dialog.getByRole('button', { name: /approve|confirm/i }).click()
  const result = await decision
  expect(result.ok()).toBe(true)
  const approved = await result.json()
  expect(approved.status).toBe('APPROVED')
  await expect(page.getByText('Approved', { exact: true }).first()).toBeVisible()
  const search = page.getByLabel('Search trace or entity ID')
  await search.fill(approved.trace_id)
  await search.press('Enter')
  await expect(page.getByRole('heading', { name: 'Payment Review', exact: true })).toBeVisible()
  await expect(page.getByText('finance-manager', { exact: true })).toBeVisible()

  const before = await request.get(`${tenant}/payments/${fixture.changed_payment_id}/approval-requirements`, { headers: headers(finance) })
  expect(await before.json()).toMatchObject({ binding_current: false, payment: { status: 'HOLD' } })
  const unknown = await request.get(`${tenant}/payments/${fixture.unknown_payment_id}/execution`, { headers: headers(finance) })
  expect(await unknown.json()).toMatchObject({ status: 'RECONCILIATION_REQUIRED', attempt: { status: 'UNKNOWN' } })

  await sidebarLink(page, 'Audit Explorer').click()
  await page.getByLabel(/trace id/i).fill(fixture.settled_trace_id)
  await page.getByRole('button', { name: 'Apply filters' }).click()
  const trace = page.locator(`a[href="/audit/traces/${fixture.settled_trace_id}"]`).first()
  await trace.click()
  await expect(page.getByRole('heading', { name: 'Audit trace', exact: true })).toBeVisible()
  await expect(page.getByText(/payment simulate/i).first()).toBeVisible()
  await expect(page.getByText('payment-worker', { exact: true }).first()).toBeVisible()
  await capture(page, 'recorded-trace', directory)
  const timeline = await request.get(`${tenant}/audit/timeline/payment/${fixture.settled_payment_id}`, { headers: headers(finance) })
  const events = (await timeline.json()).items
  const actions = events.map((event: { action: string }) => event.action)
  expect(actions).toEqual(expect.arrayContaining(['VENDOR_CREATE', 'VENDOR_ACTIVATE', 'INVOICE_SUBMIT', 'INVOICE_VALIDATE',
    'PAYMENT_PROPOSE', 'PAYMENT_REVIEW', 'PAYMENT_SCHEDULE_REQUEST', 'PAYMENT_SIMULATE']))
  expect(events.find((event: { action: string }) => event.action === 'PAYMENT_SIMULATE'))
    .toMatchObject({ actor_id: 'payment-worker', agent_id: 'payment-agent-01', status: 'PAID' })
})

test('overview stays navigable at tablet width', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 900, height: 1050 })
  await signIn(page, environment('AW_E2E_ADMIN'))
  await expect(page.getByRole('heading', { name: 'Activity trend' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(900)
  await capture(page, 'overview-tablet', testInfo.outputDir)
})

test('risk intelligence links a worker-generated finding to recorded evidence and its incident', async ({ page }, testInfo) => {
  await signIn(page, environment('AW_E2E_ADMIN'))
  await sidebarLink(page, 'Risk Intelligence').click()
  await page.getByLabel('Detection rule').selectOption('R1')
  await page.locator(`a[href="/risk/${fixture.risk_finding_id}"]`).click()
  await expect(page.getByRole('heading', { name: 'Contributing events' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Vendor Bank Changed', exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Payment Proposed', exact: true })).toBeVisible()
  await capture(page, 'risk-finding', testInfo.outputDir)
  await page.getByRole('link', { name: 'Open linked incident' }).click()
  await expect(page.getByRole('heading', { name: 'Investigation record' })).toBeVisible()
})
