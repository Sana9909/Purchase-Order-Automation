import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { get } from './api'

export const words = (s?: string | null) => (s ?? '').replaceAll('_', ' ')
export const cap = (s?: string | null) => { const w = words(s); return w.charAt(0).toUpperCase() + w.slice(1) }
export const when = (s?: string | null) => s ? new Date(s).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '–'
export const span = (s?: number | null) => s == null ? '–' : s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : s < 172800 ? `${(s / 3600).toFixed(1)} h` : `${(s / 86400).toFixed(1)} days`
export const money = (v?: string | null, c?: string | null) => v == null ? '–' : `${Number(v).toLocaleString(undefined, { minimumFractionDigits: c === 'JPY' ? 0 : 2, maximumFractionDigits: 4 })} ${c ?? ''}`

const TONE: Record<string, string> = {
  booked: 'good', answered: 'good', sent: 'good', done: 'good', pass: 'good', needs_review: 'warn', awaiting_approval: 'info', failed: 'bad', error: 'bad', fail: 'bad', unclear: 'bad',
  creating: 'busy', checking_sap: 'busy', extracting: 'busy', validating: 'busy', simulating: 'busy', held: 'warn', capped: 'warn', none: 'warn',
}
export const Tag = ({ v }: { v?: string | null }) => <span className={`tag ${TONE[v ?? ''] ?? ''}`}>{cap(v) || '–'}</span>
export const Problem = ({ children }: { children: ReactNode }) => <p className="problem" role="alert">{children}</p>

export function useLoad(path: string, everyMs = 0) {
  const [data, set] = useState<any>(null)
  const [error, setError] = useState('')
  const live = useRef(path)
  live.current = path
  const load = useCallback(async () => {
    try { const d = await get(path); if (live.current === path) { set(d); setError('') } }
    catch (e) { if (live.current === path) setError((e as Error).message) }
  }, [path])
  useEffect(() => {
    void load()
    if (!everyMs) return
    const t = setInterval(() => { if (!document.hidden) void load() }, everyMs)
    return () => clearInterval(t)
  }, [load, everyMs])
  return { data, error, load }
}

export function Pager({ page, total, size, go }: { page: number; total: number; size: number; go: (n: number) => void }) {
  if (total <= size) return null
  return <div className="row end"><button disabled={page < 2} onClick={() => go(page - 1)}>Previous</button><span>{(page - 1) * size + 1}–{Math.min(page * size, total)} of {total}</span>
    <button disabled={page * size >= total} onClick={() => go(page + 1)}>Next</button></div>
}

export function Dialog({ title, action, danger, noteLabel, needNote, children, onClose, onOk }: {
  title: string; action: string; danger?: boolean; noteLabel?: string; needNote?: boolean; children?: ReactNode; onClose: () => void; onOk: (note: string) => Promise<void>
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [note, setNote] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('')
  useEffect(() => { ref.current?.showModal() }, [])
  const ok = async () => { setBusy(true); try { await onOk(note) } catch (e) { setError((e as Error).message); setBusy(false) } }
  return <dialog ref={ref} onClose={onClose} aria-labelledby="dt"><h2 id="dt">{title}</h2>{children}
    {noteLabel && <label>{noteLabel}<textarea value={note} onChange={e => setNote(e.target.value)} rows={3} autoFocus /></label>}
    {error && <Problem>{error}</Problem>}
    <div className="row end"><button onClick={onClose} disabled={busy}>Cancel</button><button className={danger ? 'danger' : 'primary'} disabled={busy || (needNote && !note.trim())} onClick={ok}>{busy ? 'Working…' : action}</button></div>
  </dialog>
}
