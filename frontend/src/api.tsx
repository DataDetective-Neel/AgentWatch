import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, useContext, useRef, useState, type ReactNode } from 'react'

export type Params = Record<string, string | number | undefined | null>
export type Page<T> = { items: T[]; total: number; limit: number; offset: number }
export type Session = { tenant_id: string; company_name: string; user_id: string; roles: string[] }
export type RequestOptions = { method: string; body?: unknown; rawJson?: string; headers?: Record<string, string> }

export class ApiError extends Error {
  constructor(public status: number, public body: unknown, public traceId: string | null) {
    const data = body as { detail?: unknown; reason?: unknown } | null
    const detail = data?.reason ?? data?.detail
    const message = Array.isArray(detail)
      ? detail.map((issue) => [issue.loc?.slice(1).join('.'), issue.msg].filter(Boolean).join(': ')).join('. ')
      : detail
    super(typeof message === 'string' && message ? message : `Request failed (${status}).`)
    this.name = 'ApiError'
  }
}

export const hasRole = (session: Session | null, ...roles: string[]) =>
  roles.some((role) => session?.roles.includes(role))

export const incidentRoles = ['COMPANY_ADMIN', 'AUDITOR', 'FINANCE_MANAGER', 'CFO']
export const reviewRoles = ['VENDOR_REVIEWER', 'INVOICE_REVIEWER', 'DEPARTMENT_MANAGER', 'FINANCE_MANAGER', 'CFO', 'COMPANY_ADMIN', 'AUDITOR']
export const vendorRoles = [...incidentRoles, 'VENDOR_REVIEWER', 'VENDOR_VERIFIER']
export const invoiceRoles = [...incidentRoles, 'INVOICE_REVIEWER', 'RECEIPT_VERIFIER']
export const paymentRoles = [...incidentRoles, 'DEPARTMENT_MANAGER']
export const overviewTotalsPath = '/dashboard/summary'

function searchParams(params: Params = {}) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value))
  }
  return search.size ? `?${search}` : ''
}

async function readJson<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T
  // Retain exact minor units when the browser exposes the JSON token source.
  return JSON.parse(await response.text(), (key, value, context?: { source: string }) =>
    key.endsWith('_minor') && typeof value === 'number' && !Number.isSafeInteger(value)
      ? context?.source ?? value
      : value,
  ) as T
}

async function request(path: string, token: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${token}`)
  if (init.body !== undefined) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(`/api/v1${path}`, { ...init, headers, cache: 'no-store' })
  } catch (error) {
    if (init.signal?.aborted) throw error
    throw new Error('Could not reach the AgentWatch API. Check the connection and try again.')
  }
  if (!response.ok) {
    const body = await readJson(response).catch(() => null)
    throw new ApiError(response.status, body, response.headers.get('X-Trace-ID'))
  }
  return response
}

type SessionApi = {
  session: Session | null
  expired: boolean
  login: (token: string) => Promise<void>
  logout: () => void
  tenantGet: <T>(path: string, params?: Params, signal?: AbortSignal) => Promise<T>
  tenantRequest: <T>(path: string, options: RequestOptions) => Promise<T>
  downloadReport: (report: string, params?: Params) => Promise<void>
}

const SessionContext = createContext<SessionApi | null>(null)

export function SessionProvider({ children }: { children: ReactNode }) {
  const queries = useQueryClient()
  const current = useRef<{ token: string; session: Session; controller: AbortController } | null>(null)
  const [session, setSession] = useState<Session | null>(null)
  const [expired, setExpired] = useState(false)

  function endSession(wasExpired: boolean) {
    current.current?.controller.abort()
    current.current = null
    queries.clear()
    setSession(null)
    setExpired(wasExpired)
  }

  async function login(token: string) {
    const response = await request('/session', token)
    const signedIn = await readJson<Session>(response)
    endSession(false)
    current.current = { token, session: signedIn, controller: new AbortController() }
    setSession(signedIn)
  }

  async function tenantFetch(path: string, init: RequestInit = {}) {
    const signedIn = current.current
    if (!signedIn) throw new ApiError(401, null, null)
    const sessionSignal = signedIn.controller.signal
    const signal = init.signal && typeof AbortSignal.any === 'function' ? AbortSignal.any([init.signal, sessionSignal]) : sessionSignal
    try {
      return await request(`/tenants/${encodeURIComponent(signedIn.session.tenant_id)}${path}`, signedIn.token, { ...init, signal })
    } catch (error) {
      if (error instanceof ApiError && error.status === 401 && current.current === signedIn) endSession(true)
      throw error
    }
  }

  async function tenantGet<T>(path: string, params?: Params, signal?: AbortSignal) {
    return readJson<T>(await tenantFetch(`${path}${searchParams(params)}`, { signal }))
  }

  async function tenantRequest<T>(path: string, options: RequestOptions) {
    const { method, headers, rawJson, body } = options
    return readJson<T>(await tenantFetch(path, { method, headers, body: rawJson ?? JSON.stringify(body) }))
  }

  async function downloadReport(report: string, params?: Params) {
    const response = await tenantFetch(`/reports/${encodeURIComponent(report)}${searchParams(params)}`)
    const target = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = target
    link.download = `agentwatch-${report}.csv`
    document.body.append(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(target), 1000)
  }

  return <SessionContext.Provider value={{ session, expired, login, logout: () => endSession(false), tenantGet, tenantRequest, downloadReport }}>{children}</SessionContext.Provider>
}

export function useSession() {
  const value = useContext(SessionContext)
  if (!value) throw new Error('SessionProvider is required.')
  return value
}

export function useTenantQuery<T>(path: string, params?: Params, options?: { enabled?: boolean; refetchInterval?: number }) {
  const { session, tenantGet } = useSession()
  return useQuery({
    queryKey: ['tenant', session?.tenant_id, session?.user_id, path, params ?? {}],
    queryFn: ({ signal }) => tenantGet<T>(path, params, signal),
    enabled: !!session && options?.enabled !== false,
    refetchInterval: options?.refetchInterval,
    staleTime: 20_000,
    retry: (attempt, error) => attempt < 1 && (!(error instanceof ApiError) || error.status >= 500),
  })
}
