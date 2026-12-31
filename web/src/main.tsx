import { StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { boot, devSignIn, get, signedIn, signIn, signOut, type Any } from './api'
import { Admin, Dashboard, Mailbox, OneEmail, Orders, Reports, Sent, Tasks } from './pages'
import { Review } from './Review'
import { cap, Problem } from './ui'
import './style.css'

const useHash = () => {
  const [h, set] = useState(location.hash)
  useEffect(() => { const f = () => { set(location.hash); scrollTo(0, 0) }; addEventListener('hashchange', f); return () => removeEventListener('hashchange', f) }, [])
  return h.replace(/^#\//, '').split('/')
}

function App() {
  const [cfg, setCfg] = useState<Any | null>(null), [me, setMe] = useState<Any | null>(null), [error, setError] = useState(''), [page, arg] = useHash()
  useEffect(() => { boot().then(async c => { setCfg(c); if (signedIn()) setMe(await get('/me')) }).catch(e => setError((e as Error).message)) }, [])
  if (error) return <main><Problem>{error}</Problem></main>
  if (!cfg) return null
  if (!me) return signedIn() ? null : cfg.auth === 'dev' ? <DevLogin /> : <main className="login"><h1>Purchase orders</h1><button className="primary" onClick={signIn}>Sign in with your company account</button></main>
  if (!me.grants.length) return <main><Problem>Your account has no role in this app. Ask an administrator for access.</Problem><button onClick={signOut}>Sign out</button></main>
  const nav: [string, string, string[]][] = [['', 'Dashboard', ['']], ['tasks', 'Tasks', ['tasks', 'pos']], ['emails', 'Mailbox', ['emails', 'mail']], ['orders', 'Orders', ['orders']], ['reports', 'Reports', ['reports']]]
  if (me.grants.includes('admin')) nav.push(['admin', 'Admin', ['admin']])
  return <><nav className="top" aria-label="Main"><strong>Purchase orders</strong>{nav.map(([p, t, on]) => <a key={p} href={`#/${p}`} aria-current={on.includes(page ?? '') ? 'page' : undefined}>{t}</a>)}<span className="grow" />{cfg.env !== 'production' && <span className="tag warn">{cap(cfg.env)}</span>}<span>{me.name}</span><button className="link" onClick={signOut}>Sign out</button></nav>
    <main className={page === 'pos' ? 'wide' : ''}>{page === 'pos' ? <Review key={arg} id={arg} me={me} /> : page === 'emails' && arg ? <OneEmail key={arg} id={arg} me={me} /> : page === 'mail' && arg === 'sent' ? <Sent me={me} /> : page === 'emails' || page === 'mail' ? <Mailbox key={arg} category={arg} me={me} /> : page === 'tasks' ? <Tasks me={me} /> : page === 'orders' ? <Orders state={arg || undefined} /> : page === 'reports' ? <Reports /> : page === 'admin' && me.grants.includes('admin') ? <Admin /> : <Dashboard />}</main></>
}

function DevLogin() {
  const [name, setName] = useState('Test user'), [roles, setRoles] = useState(['approver', 'admin'])
  return <main className="login"><h1>Purchase orders</h1><p className="notice">Local development sign-in. Deployed environments use the company account.</p><form onSubmit={async e => { e.preventDefault(); await devSignIn(name, roles); location.reload() }}><label>Name<input value={name} onChange={e => setName(e.target.value)} required /></label>
    <fieldset><legend>Roles</legend>{['viewer', 'reviewer', 'approver', 'admin'].map(r => <label className="check" key={r}><input type="checkbox" checked={roles.includes(r)} onChange={e => setRoles(x => e.target.checked ? [...x, r] : x.filter(y => y !== r))} />{cap(r)}</label>)}</fieldset><button className="primary">Sign in</button></form></main>
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
