import { useCallback, useEffect, useMemo, useState } from 'react'
import { post, raw, type Any } from './api'
import { Source } from './Source'
import { cap, Dialog, money, Problem, Tag, useLoad, when, words } from './ui'

const HEADER = ['po_number', 'po_date', 'customer_id', 'buyer_name', 'ship_to', 'bill_to', 'currency', 'payment_terms', 'delivery_date', 'tax', 'freight', 'total']
const LINE = ['sku', 'description', 'quantity', 'unit', 'price', 'amount', 'delivery_date']
const LABEL: Any = { po_number: 'PO number', customer_id: 'Customer (SAP number)', buyer_name: 'Buyer in document', ship_to: 'Ship-to', po_date: 'PO date', bill_to: 'Bill-to', sku: 'Item number', price: 'Unit price', amount: 'Line amount', delivery_date: 'Delivery date' }
const SOURCE = ['sender_not_genuine', 'unknown_sender', 'new_ship_to', 'message_id_conflict']
const label = (n: string) => LABEL[n] ?? cap(n)
const key = (line: number, name: string) => `${line}:${name}`

export function Review({ id, me }: { id: string; me: Any }) {
  const { data: po, error, load } = useLoad(`/pos/${id}`, 5000)
  const [edits, setEdits] = useState<Record<string, string>>({}), [dropped, setDropped] = useState<number[]>([]), [added, setAdded] = useState<number[]>([])
  const [picked, setPicked] = useState<string | null>(null), [holder, setHolder] = useState<string | null>(null), [dialog, setDialog] = useState<string | null>(null)
  const [accept, setAccept] = useState<Any[]>([]), [problem, setProblem] = useState(''), [busy, setBusy] = useState(false), [remember, setRemember] = useState(true), [tab, setTab] = useState<'document' | 'mail'>('document')
  const can = (g: string) => me.grants.includes(g)
  const open = po && ['needs_review', 'awaiting_approval', 'failed'].includes(po.state)

  useEffect(() => {
    if (!open || !can('review')) return
    const claim = () => post(`/pos/${id}/claim`).then(r => setHolder(r.result)).catch(() => {})
    void claim()
    const t = setInterval(claim, 60_000)
    return () => { clearInterval(t); void raw(`/pos/${id}/release`, 'POST', {}).catch(() => {}) }
  }, [id, open]) // eslint-disable-line

  const fields = useMemo(() => new Map<string, Any>((po?.fields ?? []).map((f: Any) => [key(f.line_no, f.name), f])), [po])
  const done = useCallback(async () => { setDialog(null); setEdits({}); setDropped([]); setAdded([]); setAccept([]); setProblem(''); await load() }, [load])
  if (error && !po) return <Problem>{error}</Problem>
  if (!po) return <p className="quiet pad">Loading…</p>

  const reasons: Any[] = po.task?.reasons ?? []
  const mine = holder === me.name
  const editable = mine && ['needs_review', 'awaiting_approval'].includes(po.state)
  const lines = [...new Set<number>([...po.fields.filter((f: Any) => f.line_no > 0).map((f: Any) => f.line_no), ...added])].filter(n => !dropped.includes(n)).sort((a, b) => a - b)
  const changed = Object.keys(edits).length + dropped.length > 0
  const reasonAt = (line: number, name: string) => reasons.find(r => (r.line ?? 0) === line && r.field === name)
  const sendCorrections = async () => {
    setBusy(true); setProblem('')
    try {
      await post(`/pos/${id}/correct`, { changes: Object.entries(edits).map(([k, value]) => { const [l, ...n] = k.split(':'); return { line: Number(l), name: n.join(':'), value } }).filter(c => !dropped.includes(c.line)), drop_lines: dropped, remember })
      await done()
    } catch (e) { setProblem((e as Error).message) }
    setBusy(false)
  }
  const confirmValue = (line: number, name: string) => setEdits(x => ({ ...x, [key(line, name)]: fields.get(key(line, name))?.value ?? '' }))
  const cell = (line: number, name: string, bare = false) => {
    const k = key(line, name), f = fields.get(k), r = reasonAt(line, name), v = edits[k] ?? f?.value ?? ''
    return <div className={`field ${r ? 'doubt' : ''} ${picked === k ? 'picked' : ''} ${k in edits ? 'edited' : ''}`} key={k}>
      {!bare && <label htmlFor={k}>{label(name)}</label>}
      <input id={k} aria-label={bare ? `${label(name)}, line ${line}` : undefined} aria-invalid={!!r} aria-describedby={r ? `${k}-why` : undefined} placeholder={name === 'customer_id' && po.customer_id ? `${po.customer_id} (matched)` : undefined} value={v} readOnly={!editable} onFocus={() => { setPicked(k); setTab('document') }}
        onChange={e => setEdits(x => { const y = { ...x }; if (e.target.value === (f?.value ?? '')) delete y[k]; else y[k] = e.target.value; return y })} />
      {f?.source === 'human' && !(k in edits) && <small title={`Set by ${f.set_by}`}>Set by {f.set_by}</small>}
      {r && <small id={`${k}-why`} className="why">{r.message}{r.code === 'low_confidence' && editable && !(k in edits) && <button className="link" onClick={() => confirmValue(line, name)}>Confirm as read</button>}</small>}
    </div>
  }
  const doubtfulFirst = [...HEADER].sort((a, b) => Number(!!reasonAt(0, b)) - Number(!!reasonAt(0, a)))
  const shadow = po.mode === 'shadow' || po.rollout === 'shadow'
  const sim = po.simulation

  return <div className="review">
    <header className="bar">
      <a href="#/tasks">← Tasks</a><h1>{po.kind === 'enquiry' ? 'Enquiry' : po.po_number ?? fields.get('0:po_number')?.value ?? 'PO without a number'}</h1><Tag v={po.state} /><span className="quiet">{po.customer ?? 'Unknown customer'}</span>
      {po.sap_order && <span>SAP order <b>{po.sap_order}</b></span>}<span className="grow" />
      {holder && !mine && open && <span className="tag warn">{holder} is working on this</span>}
    </header>
    {(problem || error) && <Problem>{problem || error}</Problem>}
    <div className="split">
      <section className="pane doc" aria-label="Original">
        <div className="tabs" role="tablist"><button role="tab" aria-selected={tab === 'document'} onClick={() => setTab('document')}>{po.attachment?.name ?? 'Document'}</button><button role="tab" aria-selected={tab === 'mail'} onClick={() => setTab('mail')}>Email</button></div>
        {tab === 'mail' ? <div className="pad"><h2>{po.email.subject}</h2><p>{po.email.sender} <span className={`tag ${po.email.dmarc === 'pass' ? 'good' : 'bad'}`}>{po.email.dmarc === 'pass' ? 'Sender verified' : 'Sender not verified'}</span></p><pre>{po.email.body_text}</pre><a href={`#/emails/${po.email.id}`}>Open the email and its status tracker</a></div>
          : po.attachment ? <Source file={po.attachment} mark={picked ? fields.get(picked)?.position ?? null : null} /> : <p className="quiet pad">No document</p>}
      </section>
      <section className="pane" aria-label="Fields">
        {reasons.length > 0 && <div className="reasons"><h2>{reasons.length === 1 ? 'One point to check' : `${reasons.length} points to check`}</h2><ul>{reasons.map((r, i) => <li key={i} className={SOURCE.includes(r.code) ? 'alarm' : ''}>
          {can('approve') && po.waivable.includes(r.code) && mine && <input type="checkbox" aria-label={`Accept: ${r.message}`} checked={accept.includes(r)} onChange={e => setAccept(a => e.target.checked ? [...a, r] : a.filter(x => x !== r))} />}
          <span>{r.line ? <b>Line {r.line}: </b> : null}{r.message}</span>{r.code === 'new_ship_to' && can('approve') && mine && <button className="link" onClick={() => setDialog('shipto')}>Add to this customer</button>}</li>)}</ul>
          {accept.length > 0 && <button onClick={() => setDialog('waive')}>Accept {accept.length} selected…</button>}</div>}
        {po.state !== 'failed' && <><div className="fields">{doubtfulFirst.map(n => cell(0, n))}</div>
          <h2>Lines</h2><div className="scroll"><table className="edit"><thead><tr><th>#</th>{LINE.map(n => <th key={n}>{label(n)}</th>)}<th /></tr></thead><tbody>{lines.map(n => <tr key={n}><td>{n}</td>{LINE.map(f => <td key={f} className={`c-${f}`}>{cell(n, f, true)}</td>)}
            <td>{editable && <button className="link" aria-label={`Remove line ${n}`} onClick={() => setDropped(d => [...d, n])}>Remove</button>}</td></tr>)}</tbody></table></div>
          {editable && <button className="link" onClick={() => setAdded(a => [...a, Math.max(0, ...lines, ...dropped, ...a) + 1])}>Add a line</button>}</>}
        {sim && <div className="sim"><h2>SAP simulation</h2><p>Net value <b>{money(sim.net_amount, po.currency)}</b>{po.net_amount && <> · PO net <b>{money(po.net_amount, po.currency)}</b></>} · Credit {sim.credit_ok ? 'OK' : 'exceeded'}</p>
          <ul>{sim.lines.map((l: Any) => <li key={l.line_no}>Line {l.line_no}: {Number(l.available).toLocaleString()} available{l.date?.length === 10 && ` by ${l.date}`}</li>)}</ul></div>}
        <details><summary>History</summary><ol className="log">{po.audit.map((a: Any) => <li key={a.id}><time>{when(a.at)}</time> {a.actor}: {a.action === 'state' ? `${words(a.detail.from)} → ${words(a.detail.to)}` : a.action === 'field' ? `${label(a.detail.field)}${a.detail.line ? ` (line ${a.detail.line})` : ''}: ${a.detail.from ?? 'empty'} → ${a.detail.to ?? 'empty'}` : words(a.action)}{a.detail.note && ` – ${a.detail.note}`}</li>)}</ol></details>
      </section>
    </div>
    <footer className="bar actions">
      {editable && Object.keys(edits).some(k => k.endsWith(':sku')) && <label className="check"><input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} />Remember item numbers for this customer</label>}
      <span className="grow" />
      {mine && open && <button className="quietbtn" onClick={() => setDialog('reject')}>{po.state === 'failed' ? 'Close…' : 'Reject…'}</button>}
      {editable && <button className="quietbtn" onClick={() => setDialog('cancel')}>Cancelled by customer…</button>}
      {mine && po.state === 'awaiting_approval' && can('approve') && <button onClick={() => setDialog('back')}>Send back…</button>}
      {editable && <button className={po.state === 'needs_review' || changed ? 'primary' : ''} disabled={busy} onClick={sendCorrections}>{busy ? 'Checking…' : changed ? 'Save and simulate' : 'Simulate again'}</button>}
      {mine && po.state === 'awaiting_approval' && can('approve') && !changed && <button className="primary" disabled={shadow} title={shadow ? 'Shadow run: orders are still keyed by hand' : ''} onClick={() => setDialog('approve')}>Create in SAP…</button>}
      {po.state === 'booked' && !po.wrong_order && can('review') && <button className="quietbtn" onClick={() => setDialog('wrong')}>Report a wrong order…</button>}
      {['creating', 'checking_sap', 'validating', 'simulating', 'extracting'].includes(po.state) && <span className="quiet">Working… this page updates itself</span>}
      {shadow && po.state === 'awaiting_approval' && <span className="quiet">Shadow run: key this order by hand</span>}
    </footer>
    {dialog === 'approve' && <Dialog title={`Create this order in SAP?`} action="Create order" onClose={() => setDialog(null)} onOk={async () => { await post(`/pos/${id}/approve`, { run: po.run }); await done() }}>
      <p>{po.customer}, PO {po.po_number}, {lines.length} {lines.length === 1 ? 'line' : 'lines'}, {money(po.total, po.currency)}.</p></Dialog>}
    {dialog === 'waive' && <Dialog title="Accept these warnings?" action="Accept" needNote noteLabel="Why is this acceptable?" onClose={() => setDialog(null)} onOk={async note => { await post(`/pos/${id}/waive`, { reasons: accept, note }); await done() }}>
      <ul>{accept.map((r, i) => <li key={i}>{r.message}</li>)}</ul>{accept.some(r => SOURCE.includes(r.code)) && <p className="problem">Confirm with the customer first, using a phone number or address already on file. Do not use contact details from this email.</p>}</Dialog>}
    {dialog === 'shipto' && <ShipTo onClose={() => setDialog(null)} onOk={async code => { await post(`/pos/${id}/ship-to`, { code }); await done() }} />}
    {dialog === 'back' && <Dialog title="Send back for review?" action="Send back" needNote noteLabel="What needs checking?" onClose={() => setDialog(null)} onOk={async note => { await post(`/pos/${id}/send-back`, { note }); await done() }} />}
    {dialog === 'reject' && <Dialog title="Reject this PO?" action="Reject" danger needNote noteLabel="Reason" onClose={() => setDialog(null)} onOk={async note => { await post(`/pos/${id}/finish`, { outcome: 'rejected', note }); await done() }}><p>It will not be booked. This cannot be undone.</p></Dialog>}
    {dialog === 'cancel' && <Dialog title="Did the customer cancel this PO?" action="Mark as cancelled" danger needNote noteLabel="How did they tell you?" onClose={() => setDialog(null)} onOk={async note => { await post(`/pos/${id}/finish`, { outcome: 'cancelled', note }); await done() }}><p>It will not be booked. This cannot be undone.</p></Dialog>}
    {dialog === 'wrong' && <Dialog title="Report a wrong order?" action="Report" danger needNote noteLabel="What is wrong?" onClose={() => setDialog(null)} onOk={async note => { await post(`/pos/${id}/report-wrong`, { note }); await done() }}><p>This stops automatic booking for {po.customer}. Correct the order itself in SAP.</p></Dialog>}
  </div>
}

function ShipTo({ onClose, onOk }: { onClose: () => void; onOk: (code: string) => Promise<void> }) {
  const [code, setCode] = useState('')
  return <Dialog title="Add this ship-to to the customer?" action="Add address" onClose={onClose} onOk={async () => { if (!code.trim()) throw new Error('Enter the SAP code'); await onOk(code) }}>
    <p className="problem">Confirm with the customer first, using contact details already on file. Do not use those in this email.</p><label>SAP ship-to number<input value={code} onChange={e => setCode(e.target.value)} autoFocus /></label></Dialog>
}
