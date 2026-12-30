import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { useEffect, useRef, useState } from 'react'
import { raw, type Any } from './api'
import { Problem } from './ui'

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

/** Shows the original document and marks where the selected value was read. */
export function Source({ file, mark }: { file: Any; mark: Any | null }) {
  const [pdf, setPdf] = useState<pdfjs.PDFDocumentProxy | null>(null), [image, setImage] = useState(''), [blocks, setBlocks] = useState<Any[] | null>(null), [error, setError] = useState('')
  useEffect(() => {
    let off = false, url = '', doc: pdfjs.PDFDocumentLoadingTask | null = null
    setPdf(null); setImage(''); setBlocks(null); setError('')
    const go = async () => {
      if (['pdf', 'word', 'image'].includes(file.kind)) {
        const b = await (await raw(`/attachments/${file.id}/content`)).blob()
        if (off) return
        if (b.type === 'application/pdf') { doc = pdfjs.getDocument({ data: await b.arrayBuffer() }); const d = await doc.promise; if (!off) setPdf(d); return }
        if (b.type.startsWith('image/')) { url = URL.createObjectURL(b); setImage(url); return }
      }
      const d = await (await raw(`/attachments/${file.id}/blocks`)).json()
      if (!off) setBlocks(d)
    }
    go().catch(e => { if (!off) setError((e as Error).message) })
    return () => { off = true; if (url) URL.revokeObjectURL(url); void doc?.destroy() }
  }, [file.id, file.kind])
  const marks: Any[] = mark?.blocks ?? []
  if (file.error) return <Problem>This file cannot be shown: {file.error}</Problem>
  if (error) return <Problem>{error}</Problem>
  if (pdf) return <div>{Array.from({ length: pdf.numPages }, (_, i) => <Page key={i} pdf={pdf} n={i + 1} marks={marks.filter(m => m.page === i + 1)} />)}</div>
  if (image) return <div className="page"><img src={image} alt="Original document" /><Marks marks={marks} /></div>
  if (blocks) return blocks[0]?.col ? <Grid blocks={blocks} marks={marks} /> : <Lines blocks={blocks} marks={marks} />
  return <p className="quiet pad">Loading the document…</p>
}

function useShow(on: boolean, dep: unknown) {
  const ref = useRef<any>(null)
  useEffect(() => { if (on) ref.current?.scrollIntoView({ block: 'center', behavior: 'smooth' }) }, [on, dep])
  return ref
}

function Marks({ marks }: { marks: Any[] }) {
  const ref = useShow(marks.length > 0, JSON.stringify(marks))
  return <>{marks.filter(m => m.box).map((m, i) => <i key={i} ref={i ? undefined : ref} className="mark" style={{ left: `${m.box[0] * 100 - .4}%`, top: `${m.box[1] * 100 - .3}%`, width: `${(m.box[2] - m.box[0]) * 100 + .8}%`, height: `${(m.box[3] - m.box[1]) * 100 + .6}%` }} />)}</>
}

function Page({ pdf, n, marks }: { pdf: pdfjs.PDFDocumentProxy; n: number; marks: Any[] }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    let task: pdfjs.RenderTask | null = null, off = false
    void pdf.getPage(n).then(p => {
      if (off || !canvas.current) return
      const v = p.getViewport({ scale: 1.8 })
      canvas.current.width = v.width; canvas.current.height = v.height
      task = p.render({ canvas: canvas.current, viewport: v })
      task.promise.catch(() => { /* cancelled when the page closes */ })
    })
    return () => { off = true; task?.cancel() }
  }, [pdf, n])
  return <div className="page"><canvas ref={canvas} role="img" aria-label={`Page ${n}`} /><Marks marks={marks} /></div>
}

function Grid({ blocks, marks }: { blocks: Any[]; marks: Any[] }) {
  const on = new Set(marks.map(m => m.n)), ref = useShow(marks.length > 0, JSON.stringify(marks))
  return <>{[...new Set(blocks.map(b => b.sheet))].map(sheet => {
    const mine = blocks.filter(b => b.sheet === sheet), cols = Math.max(...mine.map(b => b.col)), rows = [...new Set(mine.map(b => b.row))]
    return <div key={sheet ?? ''} className="scroll">{sheet && <h3>{sheet}</h3>}<table className="grid"><tbody>{rows.map(r => <tr key={r}><th scope="row">{r}</th>{Array.from({ length: cols }, (_, c) => {
      const b = mine.find(x => x.row === r && x.col === c + 1)
      return <td key={c} ref={b && b.n === marks[0]?.n ? ref : undefined} className={b && on.has(b.n) ? 'on' : ''}>{b?.text}</td>
    })}</tr>)}</tbody></table></div>
  })}</>
}

function Lines({ blocks, marks }: { blocks: Any[]; marks: Any[] }) {
  const on = new Set(marks.map(m => m.n)), ref = useShow(marks.length > 0, JSON.stringify(marks))
  return <div className="lines">{blocks.map(b => <p key={b.n} ref={b.n === marks[0]?.n ? ref : undefined} className={on.has(b.n) ? 'on' : ''}>{b.text}</p>)}</div>
}
