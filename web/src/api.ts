import { PublicClientApplication, InteractionRequiredAuthError } from '@azure/msal-browser'

export type Any = Record<string, any>
type Config = { auth: 'dev' | 'entra'; tenant: string; client_id: string; env: string }
let config: Config
let msal: PublicClientApplication | null = null
const KEY = 'po-dev-token'

export async function boot(): Promise<Config> {
  config = await (await fetch('/api/config')).json()
  if (config.auth === 'entra') {
    msal = new PublicClientApplication({
      auth: { clientId: config.client_id, authority: `https://login.microsoftonline.com/${config.tenant}`, redirectUri: location.origin },
      cache: { cacheLocation: 'sessionStorage' },
    })
    await msal.initialize()
    const r = await msal.handleRedirectPromise()
    if (r?.account) msal.setActiveAccount(r.account)
    else if (!msal.getActiveAccount() && msal.getAllAccounts()[0]) msal.setActiveAccount(msal.getAllAccounts()[0])
  }
  return config
}

const scopes = () => [`api://${config.client_id}/access`]
export const signedIn = () => (msal ? !!msal.getActiveAccount() : !!sessionStorage.getItem(KEY))
export const signIn = () => msal!.loginRedirect({ scopes: scopes() })
export async function devSignIn(name: string, roles: string[]) {
  const r = await fetch('/api/dev/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ name, roles }) })
  sessionStorage.setItem(KEY, (await r.json()).token)
}
export async function signOut() {
  sessionStorage.removeItem(KEY)
  if (msal) await msal.logoutRedirect()
  else location.reload()
}

async function token(): Promise<string> {
  if (!msal) return sessionStorage.getItem(KEY) ?? ''
  try {
    return (await msal.acquireTokenSilent({ scopes: scopes() })).accessToken
  } catch (e) {
    if (e instanceof InteractionRequiredAuthError) await msal.acquireTokenRedirect({ scopes: scopes() })
    throw e
  }
}

export async function raw(path: string, method = 'GET', body?: unknown): Promise<Response> {
  let r: Response
  try {
    r = await fetch('/api' + path, {
      method, headers: { authorization: `Bearer ${await token()}`, ...(body !== undefined && { 'content-type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new Error('The server cannot be reached. Try again.')
  }
  if (r.status === 401 && !msal) { sessionStorage.removeItem(KEY); location.reload() }
  if (!r.ok) {
    const d = await r.json().catch(() => null)
    throw new Error(typeof d?.detail === 'string' ? d.detail : `The request failed (${r.status})`)
  }
  return r
}
export const get = async (p: string) => (await raw(p)).json()
export const post = async (p: string, body: unknown = {}) => (await raw(p, 'POST', body)).json()
export const put = async (p: string, body: unknown) => (await raw(p, 'PUT', body)).json()
