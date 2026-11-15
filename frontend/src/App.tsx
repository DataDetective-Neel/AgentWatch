import { lazy, Suspense, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Activity, ArrowRight, Bell, Building2, ChevronRight, ClipboardCheck, CreditCard, FileSearch, FileText, Flag, LayoutDashboard, LogOut, Menu, Moon, Radar, Search, Settings as SettingsIcon, ShieldCheck, Sun, X } from 'lucide-react'
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router'
import { hasRole, incidentRoles, invoiceRoles, overviewTotalsPath, paymentRoles, reviewRoles, useSession, useTenantQuery, vendorRoles } from './api'
import { AuditEventDetail, AuditExplorer, AuditTimeline, AuditTrace } from './audit'
import { ErrorMessage, Fields, PageHeader, PageState, humanize } from './components'
import { IncidentDetail, Incidents } from './incidents'
import { ApprovalDetail, Approvals, InvoiceDetail, Invoices, PaymentDetail, Payments, Policies, VendorDetail, Vendors } from './workflows'

const Overview = lazy(() => import('./overview').then(({ Overview }) => ({ default: Overview })))
const RiskIntelligence = lazy(() => import('./risk').then(({ RiskIntelligence }) => ({ default: RiskIntelligence })))
const RiskDetail = lazy(() => import('./risk').then(({ RiskDetail }) => ({ default: RiskDetail })))

const navigation = [
  { label: 'Overview', path: '/', icon: LayoutDashboard },
  { label: 'Agent Activity', path: '/activity', icon: Activity },
  { label: 'Vendors', path: '/vendors', icon: Building2, roles: vendorRoles },
  { label: 'Invoices', path: '/invoices', icon: FileText, roles: invoiceRoles },
  { label: 'Payments', path: '/payments', icon: CreditCard, roles: paymentRoles },
  { label: 'Incidents', path: '/incidents', icon: Flag, roles: incidentRoles, governance: true },
  { label: 'Risk Intelligence', path: '/risk', icon: Radar, roles: incidentRoles, governance: true },
  { label: 'Human Approvals', path: '/approvals', icon: ClipboardCheck, roles: reviewRoles, governance: true },
  { label: 'Audit Explorer', path: '/audit', icon: FileSearch, governance: true },
  { label: 'Policies', path: '/policies', icon: ShieldCheck, governance: true },
  { label: 'Settings', path: '/settings', icon: SettingsIcon, governance: true },
]

type Theme = 'light' | 'dark'

export function App() {
  const { session } = useSession()
  const [theme, setTheme] = useState<Theme>(() => {
    try { return window.localStorage.getItem('agentwatch-theme') === 'dark' ? 'dark' : 'light' }
    catch { return 'light' }
  })
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try { window.localStorage.setItem('agentwatch-theme', theme) } catch { /* Appearance still applies in this tab. */ }
  }, [theme])

  if (!session) return <Login />

  return <Routes><Route element={<Shell />}>
    <Route index element={<Suspense fallback={<PageState loading />}><Overview /></Suspense>} />
    <Route path="activity" element={<AuditExplorer key="activity" activity />} />
    <Route path="audit" element={<AuditExplorer key="audit" />} />
    <Route path="audit/events/:eventId" element={<AuditEventDetail />} />
    <Route path="audit/traces/:traceId" element={<AuditTrace />} />
    <Route path="audit/timeline/:kind/:id" element={<AuditTimeline />} />
    <Route path="incidents" element={<Incidents />} />
    <Route path="incidents/:id" element={<IncidentDetail />} />
    <Route path="risk" element={<Suspense fallback={<PageState loading />}><RiskIntelligence /></Suspense>} />
    <Route path="risk/:id" element={<Suspense fallback={<PageState loading />}><RiskDetail /></Suspense>} />
    <Route path="vendors" element={<Vendors />} />
    <Route path="vendors/:id" element={<VendorDetail />} />
    <Route path="invoices" element={<Invoices />} />
    <Route path="invoices/:id" element={<InvoiceDetail />} />
    <Route path="payments" element={<Payments />} />
    <Route path="payments/:id" element={<PaymentDetail />} />
    <Route path="approvals" element={<Approvals />} />
    <Route path="approvals/:kind/:id" element={<ApprovalDetail />} />
    <Route path="policies" element={<Policies />} />
    <Route path="settings" element={<Settings theme={theme} updateTheme={setTheme} />} />
    <Route path="*" element={<Navigate to="/" replace />} />
  </Route></Routes>
}

function Brand() {
  return <div className="brand"><span className="brand-mark"><ShieldCheck size={22} strokeWidth={1.9} /></span><span>AgentWatch</span></div>
}

function Login() {
  const { login, expired } = useSession()
  const [token, setToken] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (pending || !token.trim()) return
    setPending(true)
    setError(null)
    try { await login(token.trim()) }
    catch (problem) { setError(problem) }
    finally { setPending(false) }
  }

  return <main className="login-page">
    <div className="login-cover"><Brand /><div><div className="login-rule" /><strong>Governance for enterprise agents</strong><p>Review decisions, resolve exceptions, and trace activity across procurement and payments.</p></div></div>
    <div className="login-side"><form className="login-form stack" onSubmit={submit} autoComplete="off">
      <div><h1>Sign in to AgentWatch</h1><p className="muted">Use an access token issued for your company account.</p></div>
      {expired && <p className="notice" role="status">Your session expired. Sign in again to continue.</p>}
      <label className="filter-field">Access token<input type="password" value={token} maxLength={128} spellCheck={false} autoComplete="off" placeholder="Enter access token" required onChange={(event) => setToken(event.target.value)} /></label>
      {error ? <ErrorMessage error={error} /> : null}
      <button type="submit" className="button primary" disabled={pending || !token.trim()}>{pending ? 'Signing in…' : 'Sign in'}<ArrowRight size={17} /></button>
      <p className="login-note">Your token stays in memory for this browser tab.</p>
    </form></div>
  </main>
}

function Shell() {
  const { session, logout } = useSession()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const [mobileNav, setMobileNav] = useState(false)
  const page = navigation.find(({ path }) => path === '/' ? pathname === path : pathname.startsWith(path))
  const currentRole = displayRole(session!.roles[0])
  const name = displayRole(session!.user_id)
  const initial = name.split(' ').filter(Boolean).slice(0, 2).map((part) => part[0]).join('')
  const notifications = useTenantQuery<{ metrics: Record<string, number> }>(overviewTotalsPath, undefined, { refetchInterval: 60_000 })
  const reviewAllowed = hasRole(session, ...reviewRoles)
  const incidentAllowed = hasRole(session, ...incidentRoles)
  const reviewCount = reviewAllowed ? notifications.data?.metrics.pending_human_reviews ?? 0 : 0
  const incidentCount = incidentAllowed ? notifications.data?.metrics.open_incidents ?? 0 : 0
  const hasNotifications = reviewCount > 0 || incidentCount > 0
  const pageScrolled = useRef<HTMLDivElement>(null)
  const menuButton = useRef<HTMLButtonElement>(null)
  const closeMenuButton = useRef<HTMLButtonElement>(null)
  useEffect(() => { pageScrolled.current?.scrollTo?.(0, 0); setMobileNav(false) }, [pathname])
  useEffect(() => {
    if (!mobileNav) return
    const desktop = window.matchMedia('(min-width: 861px)')
    const restoreFocus = menuButton.current
    function onResize(event: MediaQueryListEvent) { if (event.matches) setMobileNav(false) }
    function onKeyDown(event: KeyboardEvent) { if (event.key === 'Escape') setMobileNav(false) }
    desktop.addEventListener('change', onResize)
    window.addEventListener('keydown', onKeyDown)
    closeMenuButton.current?.focus()
    return () => {
      desktop.removeEventListener('change', onResize)
      window.removeEventListener('keydown', onKeyDown)
      restoreFocus?.focus()
    }
  }, [mobileNav])

  function item(entry: typeof navigation[number]) {
    if (entry.roles && !hasRole(session, ...entry.roles)) return null
    return <NavLink to={entry.path} key={entry.path} end={entry.path === '/'} className="nav-item" onClick={() => setMobileNav(false)}>
      <entry.icon size={17} strokeWidth={1.8} aria-hidden="true" /><span>{entry.label}</span>
      {entry.path === '/approvals' && reviewCount > 0 && <span className="nav-count" aria-label={`${reviewCount} pending`}>{reviewCount}</span>}
    </NavLink>
  }

  return <div className="app-shell">
    <a href="#main" className="skip-link" tabIndex={mobileNav ? -1 : undefined}>Skip to main content</a>
    {mobileNav && <button type="button" tabIndex={-1} aria-label="Close menu" className="mobile-scrim" onClick={() => setMobileNav(false)} />}
    <aside id="sidebar" className={`sidebar${mobileNav ? ' mobile-open' : ''}`} aria-label="Application navigation">
      <Link to="/" className="brand-link" aria-label="AgentWatch overview"><Brand /></Link>
      <button type="button" ref={closeMenuButton} className="sidebar-close icon-button" aria-label="Close menu" onClick={() => setMobileNav(false)}><X size={20} /></button>
      <div className="workspace-identity"><div className="workspace-icon"><Building2 size={18} aria-hidden="true" /></div><div><strong title={session!.company_name}>{session!.company_name}</strong><small>Company workspace</small></div></div>
      <nav aria-label="Main navigation">
        <div className="nav-group"><p>Operations</p>{navigation.filter((entry) => !entry.governance).map(item)}</div>
        <div className="nav-group"><p>Governance</p>{navigation.filter((entry) => entry.governance).map(item)}</div>
      </nav>
      <div className="sidebar-user">
        <span className="avatar" aria-hidden="true">{initial}</span><div title={session!.user_id}><strong>{name}</strong><small>{currentRole}</small></div>
        <button type="button" className="signout icon-button" aria-label="Sign out" title="Sign out" onClick={() => { logout(); void navigate('/', { replace: true }) }}><LogOut size={18} /></button>
      </div>
    </aside>
    <div className="app-body" ref={pageScrolled} inert={mobileNav}>
      <header className="topbar">
        <div className="topbar-left"><button type="button" ref={menuButton} className="button icon-button mobile-toggle" aria-controls="sidebar" aria-expanded={mobileNav} aria-label="Open menu" onClick={() => setMobileNav(true)}><Menu size={20} /></button>
          <nav className="breadcrumbs" aria-label="Breadcrumb"><Link to="/">Workspace</Link><ChevronRight size={13} aria-hidden="true" />{page ? pathname === page.path ? <span aria-current="page">{page.label}</span> : <><Link to={page.path}>{page.label}</Link><ChevronRight size={13} aria-hidden="true" /><span aria-current="page">{breadcrumbDetail(pathname)}</span></> : null}</nav>
        </div>
        <div className="topbar-actions"><GlobalSearch />
          <details className="notifications"><summary className="button icon-button" aria-label={hasNotifications ? 'Notifications, items need attention' : 'Notifications'}><Bell size={18} />{hasNotifications && <i aria-hidden="true" />}</summary>
            <div className="notifications-popover"><strong>Notifications</strong>
              {notifications.isPending ? <p>Loading notifications…</p> : notifications.isError ? <p>Notifications are unavailable.</p> : hasNotifications ? <>
                {reviewCount > 0 && <Link to="/approvals" onClick={closeDetails}>{reviewCount} pending human {reviewCount === 1 ? 'review' : 'reviews'}</Link>}
                {incidentCount > 0 && <Link to="/incidents" onClick={closeDetails}>{incidentCount} open {incidentCount === 1 ? 'incident' : 'incidents'}</Link>}
              </> : <p>No pending notifications.</p>}
            </div>
          </details>
        </div>
      </header>
      <main id="main" className="workspace-main" tabIndex={-1}><Outlet /></main>
    </div>
  </div>
}

function displayRole(value?: string) {
  return value?.toUpperCase() === 'CFO' ? 'CFO' : value ? humanize(value) : 'Member'
}

function breadcrumbDetail(path: string) {
  const group = path.split('/')[2]
  if (path.startsWith('/audit/')) return ({ events: 'Event', traces: 'Trace', timeline: 'Timeline' })[group] ?? 'Detail'
  if (path.startsWith('/approvals/')) return 'Review case'
  if (path.startsWith('/incidents/')) return 'Investigation'
  if (path.startsWith('/risk/')) return 'Finding'
  return 'Detail'
}

function closeDetails(event: React.MouseEvent) {
  event.currentTarget.closest('details')?.removeAttribute('open')
}

function GlobalSearch() {
  const navigate = useNavigate()
  const ref = useRef<HTMLInputElement>(null)
  const [term, setTerm] = useState('')
  const [error, setError] = useState(false)
  useEffect(() => {
    function keydown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        ref.current?.focus()
      }
    }
    window.addEventListener('keydown', keydown)
    return () => window.removeEventListener('keydown', keydown)
  }, [])

  function search(event: FormEvent) {
    event.preventDefault()
    const value = term.trim().toLowerCase()
    if (!value) return
    if (/^[\da-f]{32}$/.test(value)) void navigate(`/audit/traces/${value}`)
    else if (/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/.test(value)) void navigate(`/audit?entity_id=${value}`)
    else { setError(true); return }
    setTerm('')
    setError(false)
    ref.current?.blur()
  }

  return <form className="global-search" role="search" onSubmit={search}>
    <Search size={17} aria-hidden="true" /><input ref={ref} aria-label="Search trace or entity ID" aria-describedby={error ? 'search-error' : undefined} aria-invalid={error} placeholder="Search trace or entity ID" value={term} onChange={(event) => { setTerm(event.target.value); setError(false) }} />
    <kbd aria-hidden="true">Ctrl K</kbd>{error && <span id="search-error" role="alert">Enter a complete trace ID or entity UUID.</span>}
  </form>
}

function Settings({ theme, updateTheme }: { theme: Theme; updateTheme: (theme: Theme) => void }) {
  const { session, logout } = useSession()
  const navigate = useNavigate()
  const choices: { value: Theme; label: string; icon: ReactNode }[] = [{ value: 'light', label: 'Light', icon: <Sun size={18} /> }, { value: 'dark', label: 'Dark', icon: <Moon size={18} /> }]

  return <div className="stack"><PageHeader title="Settings" description="View your company, permissions, and console preferences." />
    <section className="panel"><div className="panel-heading"><div><h2>Account</h2></div></div>
      <div className="panel-body stack"><Fields values={{ Company: session!.company_name, Tenant: session!.tenant_id, 'User ID': session!.user_id, Roles: session!.roles.map(displayRole).join(', ') || 'Member' }} />
        <div className="inline-actions"><button className="button" type="button" onClick={() => { logout(); void navigate('/', { replace: true }) }}><LogOut size={16} />Sign out</button></div></div>
    </section>
    <section className="panel"><div className="panel-heading"><div><h2>Appearance</h2><p>Choose the color theme for this browser.</p></div></div>
      <div className="panel-body inline-actions" aria-label="Color theme">{choices.map(({ value, label, icon }) => <button key={value} type="button" className={`button${value === theme ? ' selected-button' : ''}`} aria-pressed={value === theme} onClick={() => updateTheme(value)}>{icon}{label}</button>)}</div>
    </section>
  </div>
}
