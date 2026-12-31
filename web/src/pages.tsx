import { useState } from 'react'
import { post, put, type Any } from './api'
import { cap, Dialog, money, Pager, Problem, span, Tag, useLoad, when, words } from './ui'

const CATS = ['new_po', 'availability_enquiry', 'status_enquiry', 'po_change', 'po_cancellation', 'other', 'waiting', 'auto', 'repeat']
const CAT: Any = { new_po: 'New POs', availability_enquiry: 'Availability', status_enquiry: 'Status', po_change: 'Changes', po_cancellation: 'Cancellations', other: 'Other', waiting: 'Waiting', auto: 'Automatic mail', repeat: 'Repeats' }

export function Dashboard() {
  const { data: d, error } = useLoad('/dashboard', 15000)
  if (!d) return error ? <Problem>{error}</Problem> : <p className="quiet pad">Loading…</p>
  const { summary: s, health: h } = d, st = (n: string) => s.states[n] ?? 0
  const busy = ['extracting', 'validating', 'simulating', 'creating', 'checking_sap'].reduce((n, x) => n + st(x), 0)
  return <><h1>Dashboard</h1>{error && <Problem>{error}</Problem>}
    {d.mode === 'shadow' && <p className="notice"><b>Shadow run.</b> Orders are read and compared, but nothing is booked and no replies are sent.</p>}
    {h.dead_letters > 0 && <Problem>{h.dead_letters} {h.dead_letters === 1 ? 'message' : 'messages'} could not be processed. An admin can retry them under Admin.</Problem>}
    <div className="stats">
      <a href="#/tasks"><b>{s.open_tasks}</b>Open tasks</a><a href="#/orders/awaiting_approval"><b>{st('awaiting_approval')}</b>Awaiting approval</a><a href="#/orders/needs_review"><b>{st('needs_review')}</b>Need review</a><a href="#/orders/booked"><b>{st('booked')}</b>Booked, 30 days</a>
    </div>
    <div className="cols"><section><h2>Received and booked per day</h2><Bars rows={s.daily} /><h2>Emails, 30 days</h2><Results e={s.emails} /><h2>Emails by type, 30 days</h2><dl>{CATS.filter(c => s.categories[c]).map(c => <div key={c}><dt>{CAT[c]}</dt><dd>{s.categories[c]}</dd></div>)}</dl></section>
      <section><h2>System</h2><dl><dt>In progress</dt><dd>{busy}</dd><dt>Oldest waiting</dt><dd>{h.oldest_waiting_minutes} min</dd><dt>SAP errors, last hour</dt><dd>{h.sap_error_percent}% of {h.sap_calls_last_hour} calls</dd><dt>Automatic booking</dt><dd>{d.auto_create_enabled ? 'On' : 'Off'}</dd><dt>Automatic replies</dt><dd>{d.replies_enabled ? 'On' : 'Off'}</dd><dt>AI cost today</dt><dd>{s.ai_cost_today.toFixed(2)}</dd></dl></section></div></>
}

function Bars({ rows }: { rows: Any[] }) {
  if (!rows.length) return <p className="quiet">No POs yet.</p>
  const max = Math.max(...rows.map(r => r.received)), w = 24
  return <figure><svg viewBox={`0 0 ${Math.max(rows.length, 14) * w} 130`} role="img" aria-label="POs received and booked per day">{rows.map((r, i) => <g key={r.day}><title>{`${r.day}: ${r.received} received, ${r.booked} booked`}</title><rect className="b1" x={i * w + 3} width={w - 6} y={110 - r.received / max * 100} height={r.received / max * 100} rx="2" /><rect className="b2" x={i * w + 3} width={w - 6} y={110 - r.booked / max * 100} height={r.booked / max * 100} rx="2" />
    {(i === 0 || i === rows.length - 1 && i > 2) && <text x={i ? i * w + w - 3 : 3} y="125" textAnchor={i ? 'end' : 'start'}>{r.day.slice(5)}</text>}</g>)}</svg><figcaption><i className="k1" /> Received <i className="k2" /> Booked · highest day {max}</figcaption></figure>
}

export function Tasks({ me }: { me: Any }) {
  const { data, error, load } = useLoad('/tasks', 10000)
  const [type, setType] = useState('all'), [spot, setSpot] = useState<Any | null>(null)
  if (!data) return error ? <Problem>{error}</Problem> : <p className="quiet pad">Loading…</p>
  const types = ['review', 'approval', 'email', 'spot_check'], rows = data.filter((t: Any) => type === 'all' || t.type === type)
  return <><h1>Tasks</h1>{error && <Problem>{error}</Problem>}
    <div className="tabs" role="tablist">{['all', ...types].map(t => <button key={t} role="tab" aria-selected={type === t} onClick={() => setType(t)}>{cap(t)} {t === 'all' ? data.length : data.filter((x: Any) => x.type === t).length}</button>)}</div>
    {!rows.length ? <p className="quiet pad">Nothing to do here.</p> : <div className="scroll"><table><thead><tr><th>Task</th><th>PO or email</th><th>Customer or sender</th><th className="num">Total</th><th>Why</th><th>Waiting since</th><th>With</th></tr></thead><tbody>{rows.map((t: Any) => <tr key={t.id}>
      <td><Tag v={t.type} /></td><td>{t.type === 'spot_check' ? <button className="link" onClick={() => setSpot(t)}>{t.po_number}</button> : <a href={t.po_id ? `#/pos/${t.po_id}` : `#/emails/${t.email_id}`}>{t.po_number ?? t.subject}</a>}</td><td>{t.customer ?? t.sender}</td><td className="num">{t.total ? money(t.total, t.currency) : ''}</td>
      <td>{t.reasons.length ? <>{t.reasons[0].message}{t.reasons.length > 1 && <span className="quiet"> +{t.reasons.length - 1} more</span>}</> : t.shadow_order ? `Keyed by hand as SAP ${t.shadow_order}` : t.type === 'approval' ? 'All checks passed' : ''}</td><td>{when(t.opened_at)}</td><td>{t.assignee ?? ''}</td></tr>)}</tbody></table></div>}
    {spot && <SpotCheck t={spot} can={me.grants.includes('review')} onClose={() => { setSpot(null); void load() }} />}</>
}

function SpotCheck({ t, can, onClose }: { t: Any; can: boolean; onClose: () => void }) {
  const [wrong, setWrong] = useState(false)
  return <Dialog title={`Spot check: ${t.po_number}`} action={wrong ? 'Report as wrong' : 'Order is correct'} danger={wrong} onClose={onClose} onOk={async () => { if (!can) throw new Error('Your role does not allow this'); await post(`/tasks/${t.id}/spot-check`, { correct: !wrong }); onClose() }}>
    <p><a href={`#/pos/${t.po_id}`} target="_blank" rel="noreferrer">Open the PO</a> and compare the document with the SAP order.</p><label className="check"><input type="checkbox" checked={wrong} onChange={e => setWrong(e.target.checked)} />Something is wrong. This stops automatic booking for the customer.</label></Dialog>
}

export function Orders({ state }: { state?: string }) {
  const [q, setQ] = useState(''), [page, setPage] = useState(1)
  const { data, error } = useLoad(`/pos?page=${page}&q=${encodeURIComponent(q)}${state ? `&state=${state}` : ''}`, 15000)
  return <><h1>Orders</h1><div className="row"><input type="search" aria-label="Search orders" placeholder="PO number, SAP order or customer" value={q} onChange={e => { setQ(e.target.value); setPage(1) }} />
    <select aria-label="State" value={state ?? ''} onChange={e => { location.hash = `#/orders/${e.target.value}`; setPage(1) }}><option value="">All states</option>{['awaiting_approval', 'needs_review', 'creating', 'checking_sap', 'booked', 'answered', 'failed', 'rejected', 'cancelled'].map(s => <option key={s} value={s}>{cap(s)}</option>)}</select></div>
    {error && <Problem>{error}</Problem>}{data && (!data.items.length ? <p className="quiet pad">No orders match.</p> : <div className="scroll"><table><thead><tr><th>PO</th><th>State</th><th>Customer</th><th className="num">Total</th><th>SAP order</th><th>Booked by</th><th>Received</th></tr></thead><tbody>{data.items.map((p: Any) => <tr key={p.id}><td><a href={`#/pos/${p.id}`}>{p.po_number ?? (p.kind === 'enquiry' ? 'Enquiry' : 'No number')}</a></td><td><Tag v={p.state} /></td><td>{p.customer ?? '–'}</td><td className="num">{money(p.total, p.currency)}</td><td>{p.sap_order ?? ''}</td><td>{p.auto_booked ? 'Automatic' : p.approved_by ?? ''}</td><td>{when(p.created_at)}</td></tr>)}</tbody></table></div>)}
    {data && <Pager page={page} total={data.total} size={data.page_size} go={setPage} />}</>
}

const TABS = (counts: Any, category?: string) => <nav className="tabs" aria-label="Email type"><a aria-current={!category ? 'page' : undefined} href="#/emails">All</a>{CATS.filter(c => counts?.[c] || c === category).map(c => <a key={c} aria-current={c === category ? 'page' : undefined} href={`#/mail/${c}`}>{CAT[c]} {counts?.[c] ?? 0}</a>)}<a aria-current={category === 'sent' ? 'page' : undefined} href="#/mail/sent">Sent</a></nav>

function NewEmail({ onClose }: { onClose: () => void }) {
  const [id] = useState(() => crypto.randomUUID()), [to, setTo] = useState(''), [subject, setSubject] = useState('')
  return <Dialog title="New email" action="Send" noteLabel="Message" needNote onClose={onClose} onOk={async text => { await post('/sent', { id, to, subject, text }); onClose(); location.hash = '#/mail/sent' }}>
    <label>To<input type="email" value={to} onChange={e => setTo(e.target.value)} /></label><label>Subject<input value={subject} onChange={e => setSubject(e.target.value)} maxLength={500} /></label></Dialog>
}

export function Sent({ me }: { me: Any }) {
  const [page, setPage] = useState(1), [write, setWrite] = useState(false), { data, error, load } = useLoad(`/sent?page=${page}`, 5000)
  return <><div className="row"><h1>Mailbox</h1><span className="grow" />{me.grants.includes('review') && <button onClick={() => setWrite(true)}>New email…</button>}</div>{TABS({}, 'sent')}{error && <Problem>{error}</Problem>}
    {data && (!data.items.length ? <p className="quiet pad">Nothing sent yet.</p> : <div className="scroll"><table><thead><tr><th>Subject</th><th>To</th><th>Written by</th><th>Status</th><th>Time</th></tr></thead><tbody>{data.items.map((r: Any) => <tr key={r.id}><td>{r.email_id ? <a href={`#/emails/${r.email_id}`}>{r.subject}</a> : <details><summary>{r.subject}</summary><pre>{r.body}</pre></details>}</td><td>{r.recipient}</td><td>{r.by_hand ? 'A person' : 'The app'}</td><td><Tag v={r.status} /></td><td>{when(r.created_at)}</td></tr>)}</tbody></table></div>)}
    {data && <Pager page={page} total={data.total} size={data.page_size} go={setPage} />}{write && <NewEmail onClose={() => { setWrite(false); void load() }} />}</>
}

export function Mailbox({ category, me }: { category?: string; me: Any }) {
  const [write, setWrite] = useState(false)
  const [q, setQ] = useState(''), [page, setPage] = useState(1)
  const { data, error } = useLoad(`/emails?page=${page}&q=${encodeURIComponent(q)}${category ? `&category=${category}` : ''}`, 15000)
  return <><div className="row"><h1>Mailbox</h1><span className="grow" />{me.grants.includes('review') && <button onClick={() => setWrite(true)}>New email…</button>}</div>{write && <NewEmail onClose={() => setWrite(false)} />}{TABS(data?.counts, category)}
    <input type="search" aria-label="Search emails" placeholder="Subject or sender" value={q} onChange={e => { setQ(e.target.value); setPage(1) }} />{error && <Problem>{error}</Problem>}
    {data && (!data.items.length ? <p className="quiet pad">No emails match.</p> : <div className="scroll"><table><thead><tr><th>Subject</th><th>Sender</th><th>Type</th><th>Sender check</th><th>POs</th><th>Received</th></tr></thead><tbody>{data.items.map((m: Any) => <tr key={m.id}><td><a href={`#/emails/${m.id}`}>{m.subject || 'No subject'}</a></td><td>{m.sender}</td><td>{CAT[m.category ?? 'waiting']}</td><td><Tag v={m.dmarc} /></td><td>{m.po_states.map((s: string, i: number) => <Tag key={i} v={s} />)}</td><td>{when(m.received_at)}</td></tr>)}</tbody></table></div>)}
    {data && <Pager page={page} total={data.total} size={data.page_size} go={setPage} />}</>
}

const STEP: Any = { classify: 'Find the type', translate: 'Translate', read: 'Read the files', extract: 'Find the fields', validate: 'Check', simulate: 'Simulate in SAP', answer: 'Answer' }
export function OneEmail({ id, me }: { id: string; me: Any }) {
  const { data: m, error, load } = useLoad(`/emails/${id}`, 8000)
  const [asked, setEnglish] = useState(''), [problem, setProblem] = useState(''), [close, setClose] = useState<Any | null>(null), [cat, setCat] = useState(''), [answer, setAnswer] = useState(false)
  const english = asked || m?.translation || ''
  const same = CATS.slice(0, 6).includes(m?.category)
  if (!m) return error ? <Problem>{error}</Problem> : <p className="quiet pad">Loading…</p>
  const run = (f: () => Promise<unknown>) => f().then(() => { setProblem(''); return load() }).catch(e => setProblem((e as Error).message))
  const open = m.tasks.filter((t: Any) => !t.closed_at), can = me.grants.includes('review')
  return <><header className="bar"><a href="#/emails">← Mailbox</a><h1>{m.subject || 'No subject'}</h1></header>{(problem || error) && <Problem>{problem || error}</Problem>}
    {open.map((t: Any) => <div className="reasons" key={t.id}><ul>{t.reasons.map((r: Any, i: number) => <li key={i}>{r.message}</li>)}</ul>{can && <button onClick={() => setClose(t)}>Mark as done…</button>}</div>)}
    <div className="cols"><section><p>From {m.sender_name} &lt;{m.sender}&gt; <span className={`tag ${m.dmarc === 'pass' ? 'good' : 'bad'}`}>{m.dmarc === 'pass' ? 'Sender verified' : 'Sender not verified'}</span><br /><span className="quiet">{when(m.received_at)}</span></p>
      {m.html ? <iframe title="Email" sandbox="" srcDoc={`<style>body{font:14px system-ui;margin:12px}</style>${m.html}`} /> : <pre>{m.body_text}</pre>}
      {m.language && m.language !== 'en' && !english && <button onClick={() => run(async () => setEnglish((await post(`/emails/${id}/translate`)).text))}>Translate to English</button>}{english && <><h2>English, for reading only</h2><pre>{english}</pre></>}
      {can && m.sender && <p><button onClick={() => setAnswer(true)}>Reply…</button></p>}
      <h2>Files</h2><ul>{m.attachments.map((a: Any) => <li key={a.id}>{a.name} <span className="quiet">{a.error ? `cannot be processed: ${words(a.error)}` : a.role === 'po' ? 'holds an order' : words(a.role)}</span></li>)}</ul>
      {m.replies.length > 0 && <><h2>Replies</h2>{m.replies.map((r: Any) => <div key={r.id}><Tag v={r.status} /> {when(r.created_at)}<pre>{r.body}</pre></div>)}</>}</section>
      <section><h2>Status tracker</h2><ol className="track"><li className="done">Received<small>{when(m.created_at)}</small></li>{m.steps.filter((s: Any) => STEP[s.step] || s.step.startsWith('check')).map((s: Any) => <li key={s.id} className={s.status}>{STEP[s.step] ?? 'Look for the order in SAP'}<small>{s.status === 'done' ? when(s.ended_at) : s.status === 'error' ? `Failed ${s.attempt} times, will retry` : 'Running'}</small></li>)}</ol>
        {m.pos.length > 0 && <><h2>POs in this email</h2><ul>{m.pos.map((p: Any) => <li key={p.id}><a href={`#/pos/${p.id}`}>{p.po_number ?? (p.kind === 'enquiry' ? 'Enquiry' : 'No number')}</a> <Tag v={p.state} /></li>)}</ul></>}
        <h2>Type</h2><p>{CAT[m.category ?? 'waiting']}</p>{can && <div className="row"><select aria-label="New type" value={cat} onChange={e => setCat(e.target.value)}><option value="">{same ? `Same type: ${CAT[m.category]}` : 'Change type to…'}</option>{CATS.slice(0, 6).filter(c => c !== m.category).map(c => <option key={c} value={c}>{CAT[c]}</option>)}</select><button disabled={!cat && !same} onClick={() => run(async () => { await post(`/emails/${id}/reclassify`, { category: cat || m.category }); setCat('') })}>Process again</button></div>}</section></div>
    {answer && <Dialog title={`Reply to ${m.sender}`} action="Send" noteLabel="Message" needNote onClose={() => setAnswer(false)} onOk={async text => { await post(`/emails/${id}/reply`, { text }); setAnswer(false); await load() }}>{m.dmarc !== 'pass' && <Problem>The sender is not verified. Do not share order details.</Problem>}</Dialog>}
    {close && <Dialog title="Mark this as done?" action="Done" noteLabel="What did you do?" needNote onClose={() => setClose(null)} onOk={async note => { await post(`/tasks/${close.id}/close`, { note }); setClose(null); await load() }} />}</>
}

const share = (n: number, of: number) => of ? `${(n / of * 100).toFixed(1)}%` : '–'
const Results = ({ e }: { e: Any }) => <dl>{[['total', 'Total'], ['processed', 'Processed'], ['in_review', 'In manual review'], ['failed', 'Failed'], ['successful', 'Successful']].map(([k, n]) => <div key={k}><dt>{n}</dt><dd>{e[k]}</dd></div>)}</dl>

export function Reports() {
  const [days, setDays] = useState(30), { data: s, error } = useLoad(`/reports?days=${days}`)
  if (!s) return error ? <Problem>{error}</Problem> : <p className="quiet pad">Loading…</p>
  const max = Math.max(1, ...s.review_reasons.map((r: Any) => r.count))
  return <><div className="row"><h1>Reports</h1><span className="grow" /><select aria-label="Period" value={days} onChange={e => setDays(Number(e.target.value))}>{[7, 30, 90, 365].map(d => <option key={d} value={d}>Last {d} days</option>)}</select></div>
    <div className="stats"><div><b>{span(s.median_turnaround_seconds)}</b>Median time, email to booked</div><div><b>{span(s.p95_turnaround_seconds)}</b>95% are booked within</div><div><b>{span(s.median_review_seconds)}</b>Median time per task</div><div><b>{s.reviews_closed}</b>Tasks closed</div><div><b>{span(s.median_reply_seconds)}</b>Median time, email to reply</div><div><b>{share(s.quality.untouched, s.quality.booked)}</b>Booked with no human touch</div><div><b>{share(s.quality.fields_right, s.quality.fields)}</b>Fields read correctly</div><div><b>{share(s.quality.corrected, s.quality.booked)}</b>Booked orders that were corrected</div></div>
    <div className="cols"><section><h2>Why POs needed a person</h2>{!s.review_reasons.length ? <p className="quiet">No reviews in this period.</p> : <ul className="hbars">{s.review_reasons.map((r: Any) => <li key={r.code}><span>{cap(r.code)}</span><i style={{ width: `${r.count / max * 100}%` }} /><b>{r.count}</b></li>)}</ul>}</section>
      <section><h2>POs by state</h2><dl>{Object.entries(s.states).map(([k, v]) => <div key={k}><dt>{cap(k)}</dt><dd>{String(v)}</dd></div>)}</dl><h2>Emails by type</h2><dl>{Object.entries(s.categories).map(([k, v]) => <div key={k}><dt>{CAT[k] ?? k}</dt><dd>{String(v)}</dd></div>)}</dl>
        <h2>Emails by result</h2><Results e={s.emails} /><h2>SAP</h2><dl>{[['simulate', 'Simulations'], ['create', 'Orders created']].map(([k, n]) => <div key={k}><dt>{n}</dt><dd>{s.sap[k].ok} succeeded, {s.sap[k].refused} refused, {s.sap[k].no_answer} without an answer</dd></div>)}</dl>
        <h2>Shadow run</h2><p>{s.shadow.compared ? `${s.shadow.matching} of ${s.shadow.compared} orders keyed by hand match what the app read.` : 'No orders compared yet.'}</p></section></div></>
}

export function Admin() {
  const { data: d, error, load } = useLoad('/admin')
  const [ask, setAsk] = useState<{ title: string; text: string; danger?: boolean; run: () => Promise<unknown> } | null>(null), [gate, setGate] = useState<Any | null>(null), [problem, setProblem] = useState('')
  if (!d) return error ? <Problem>{error}</Problem> : <p className="quiet pad">Loading…</p>
  const s = d.settings, set = (k: string, value: unknown) => put(`/admin/settings/${k}`, { value })
  const g = gate ?? { min_pos: s.gate.min_pos ?? '', min_accuracy: s.gate.min_accuracy == null ? '' : +(s.gate.min_accuracy * 100).toFixed(2), spot_check_percent: s.gate.spot_check_percent ?? '' }
  const num = (v: unknown) => v === '' ? null : Number(v)
  const toggle = (k: string, on: string, off: string, text: string) => <div className="switch"><div><b>{s[k] ? on : off}</b><small>{text}</small></div><button className={s[k] ? 'danger' : ''} onClick={() => setAsk({ title: s[k] ? `${off}?` : `${on}?`, text, run: () => set(k, !s[k]) })}>{s[k] ? 'Switch off' : 'Switch on'}</button></div>
  return <><h1>Admin</h1>{problem && <Problem>{problem}</Problem>}
    <section><h2>Switches</h2><div className="switch"><div><b>{s.mode === 'live' ? 'Live' : 'Shadow run'}</b><small>In a shadow run nothing is booked and no replies are sent, for any customer.</small></div><button className={s.mode === 'live' ? 'danger' : ''} onClick={() => setAsk({ title: s.mode === 'live' ? 'Go back to a shadow run?' : 'Go live?', text: s.mode === 'live' ? 'All booking stops at once. Staff must key orders by hand.' : 'Customers on approval or automatic can be booked in SAP.', run: () => set('mode', s.mode === 'live' ? 'shadow' : 'live') })}>{s.mode === 'live' ? 'Return to shadow run' : 'Go live'}</button></div>
      {toggle('auto_create_enabled', 'Automatic booking on', 'Automatic booking off', 'Stops or allows booking without approval, for all customers.')}{toggle('replies_enabled', 'Automatic replies on', 'Automatic replies off', 'When off, a person answers enquiries.')}</section>
    <section><h2>Gate for automatic booking</h2><form className="row" onSubmit={e => { e.preventDefault(); set('gate', { min_pos: num(g.min_pos), min_accuracy: g.min_accuracy === '' ? null : Number(g.min_accuracy) / 100, spot_check_percent: num(g.spot_check_percent) }).then(() => { setGate(null); setProblem(''); return load() }).catch(e => setProblem((e as Error).message)) }}>
      <label>Minimum POs<input type="number" min="1" value={g.min_pos} onChange={e => setGate({ ...g, min_pos: e.target.value })} /></label><label>Field accuracy, %<input type="number" min="0.01" max="100" step="0.01" value={g.min_accuracy} onChange={e => setGate({ ...g, min_accuracy: e.target.value })} /></label><label>Spot checks, %<input type="number" min="0.1" max="100" step="0.1" value={g.spot_check_percent} onChange={e => setGate({ ...g, spot_check_percent: e.target.value })} /></label><button disabled={!gate}>Save</button></form></section>
    <section><h2>Customers</h2><div className="scroll"><table><thead><tr><th>Customer</th><th>Stage</th><th className="num">Booked</th><th className="num">Wrong</th><th className="num">Accuracy</th><th>Still needed for automatic booking</th></tr></thead><tbody>{d.customers.map((c: Any) => <tr key={c.id}><td>{c.name} <span className="quiet">{c.id}</span></td>
      <td><select aria-label={`Stage for ${c.name}`} value={c.rollout} onChange={e => { const rollout = e.target.value; setAsk({ title: `Move ${c.name} to ${rollout === 'auto' ? 'automatic booking' : rollout}?`, danger: rollout === 'auto', text: rollout === 'auto' ? 'By confirming you record the business sign-off in your name. Orders that pass every check are booked without approval.' : rollout === 'approval' ? 'A person approves every PO before it is booked.' : 'Nothing is booked for this customer.', run: () => put(`/admin/customers/${c.id}/rollout`, { rollout, sign_off: rollout === 'auto' }) }) }}><option value="shadow">Shadow</option><option value="approval">Approval</option><option value="auto" disabled={!c.gate_open || c.rollout === 'shadow'}>Automatic</option></select></td>
      <td className="num">{c.booked}</td><td className="num">{c.wrong}</td><td className="num">{c.accuracy == null ? '–' : `${(c.accuracy * 100).toFixed(1)}%`}</td><td>{c.gate_missing.join('; ') || (c.rollout === 'auto' ? `Signed off by ${c.signed_off_by}` : 'Business sign-off')}</td></tr>)}</tbody></table></div></section>
    <details><summary>Checking rules and alert limits</summary><p className="quiet">Values are in JSON. A value that would break a check is refused. Every change is recorded with your name.</p>
      {['confidence_thresholds', 'price_tolerance_percent', 'range_factor', 'mandatory_po', 'mandatory_po_line', 'mandatory_enquiry', 'mandatory_enquiry_line', 'alerts'].map(k => <Rule key={k + JSON.stringify(s[k])} name={k} value={s[k]} save={v => set(k, v).then(load)} />)}</details>
    <section><h2>Messages that could not be processed</h2>{!d.dead_letters.length ? <p className="quiet">None.</p> : <table><thead><tr><th>Step</th><th>Service</th><th>Error</th><th>Since</th><th /></tr></thead><tbody>{d.dead_letters.map((x: Any) => <tr key={x.id}><td><a href={x.type === 'reply.requested' ? '#/mail/sent' : `#/emails/${x.email_id}`}>{x.type}</a></td><td>{words(x.service)}</td><td>{x.error}</td><td>{when(x.created_at)}</td><td className="row"><button onClick={() => post(`/admin/dead-letters/${x.id}/retry`).then(load)}>Retry</button><button className="quietbtn" onClick={() => setAsk({ title: 'Dismiss this message?', text: 'It will not be processed. Handle the email by hand.', danger: true, run: () => post(`/admin/dead-letters/${x.id}/dismiss`) })}>Dismiss…</button></td></tr>)}</tbody></table>}</section>
    {ask && <Dialog title={ask.title} action="Confirm" danger={ask.danger} onClose={() => setAsk(null)} onOk={async () => { await ask.run(); setAsk(null); await load() }}><p>{ask.text}</p></Dialog>}</>
}

function Rule({ name, value, save }: { name: string; value: unknown; save: (v: unknown) => Promise<unknown> }) {
  const was = JSON.stringify(value), [text, setText] = useState(was), [error, setError] = useState('')
  const go = async () => {
    let v: unknown
    try { v = JSON.parse(text) } catch { setError('This is not valid JSON'); return }
    try { await save(v) } catch (e) { setError((e as Error).message) }
  }
  return <form className="rule" onSubmit={e => { e.preventDefault(); void go() }}><label>{cap(name)}<input value={text} onChange={e => setText(e.target.value)} spellCheck={false} /></label><button disabled={text === was}>Save</button>{error && <Problem>{error}</Problem>}</form>
}
