import { useEffect, useRef, useState } from 'react'
import { motion } from 'framer-motion'
import { ArrowDown, ArrowUp, Check, CheckCircle2, ChevronDown, FileSearch, Image as ImageIcon, Minus, Quote, X } from 'lucide-react'
import { assetUrl, type Chunk, type Hit, type PaneId } from '@/lib/types'
import { cn, fmtScore, locationLabel } from '@/lib/utils'
import { Prose } from '@/lib/highlight'
import { useApp } from '@/store/app'
import { usePaneAnnotation, type Relevance } from '@/lib/annotations'
import { Badge, Tip } from '@/components/ui'

const SCORE_META: Record<string, { label: string; tip: string }> = {
  bm25: { label: 'BM25', tip: 'BM25 keyword score (unbounded)' },
  dense: { label: 'cos', tip: 'Dense cosine similarity (−1…1)' },
  fused: { label: 'fused', tip: 'Fusion score (RRF or weighted)' },
  rerank: { label: 'rerank', tip: 'Reranker score' },
}

export function ChunkCard({ pane, hit, chunk, rank, terms, cited, dropped }: {
  pane: PaneId; hit: Hit; chunk?: Chunk; rank: number; terms: string[]; cited: boolean; dropped?: boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  const focus = useApp((s) => s.focus)
  const showInDoc = useApp((s) => s.showInDoc)
  const [flash, setFlash] = useState(0)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    if (focus && focus.pane === pane && focus.chunkId === hit.chunk_id) {
      ref.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      setFlash(focus.nonce)
      setExpanded(true)
    }
  }, [focus, pane, hit.chunk_id])

  const before = hit.ranks.retrieval
  const after = hit.ranks.rerank
  const moved = before !== undefined && after !== undefined && before !== after
  const long = (chunk?.text.length ?? 0) > 700

  return (
    <motion.div
      ref={ref}
      layout="position"
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: dropped ? 0.5 : 1, y: 0 }}
      transition={{ duration: 0.2, delay: Math.min(rank, 8) * 0.025 }}
      className={cn('group rounded-xl border bg-surface transition-colors', cited ? 'border-pc' : 'border-line', dropped && 'border-dashed')}
    >
      <div key={flash} className={cn('rounded-xl', flash ? 'animate-flash' : '')}>
        <div className="flex flex-wrap items-center gap-1.5 px-3 pt-2.5">
          <span className={cn('num flex h-5 min-w-5 items-center justify-center rounded-md px-1 text-[11px] font-semibold', dropped ? 'bg-elevated text-subtle' : 'bg-pc-soft text-pc')}>
            {dropped ? '–' : `#${rank}`}
          </span>
          <span className="num text-[11.5px] font-semibold text-fg">{hit.chunk_id}</span>
          {moved && (
            <Tip content={`Rank before rerank #${before} → after #${after}`}>
              <span className={cn('num inline-flex items-center gap-0.5 rounded px-1 text-[10.5px]', after! < before! ? 'bg-good/10 text-good' : 'bg-bad/10 text-bad')}>
                {after! < before! ? <ArrowUp className="h-2.5 w-2.5" /> : <ArrowDown className="h-2.5 w-2.5" />}#{before}→#{after}
              </span>
            </Tip>
          )}
          {before !== undefined && after !== undefined && !moved && <span className="num inline-flex items-center text-[10.5px] text-subtle"><Minus className="h-2.5 w-2.5" /></span>}
          {cited && <Badge tone="pane"><Quote className="h-2.5 w-2.5" />cited</Badge>}
          {!!chunk?.images?.length && (
            <Tip content="This chunk contains text generated from an image (OCR + vision model description)">
              <span><Badge tone="accent"><ImageIcon className="h-2.5 w-2.5" />{chunk.images.length === 1 ? 'figure' : `${chunk.images.length} figures`}</Badge></span>
            </Tip>
          )}
          <span className="min-w-0 flex-1 truncate text-[11px] text-muted" title={chunk ? locationLabel(chunk) : ''}>{chunk ? locationLabel(chunk) : ''}</span>
          <span className="num text-[10.5px] text-subtle">{chunk?.tokens ?? '?'} tok</span>
        </div>
        <div className="flex flex-wrap gap-1 px-3 pt-1.5">
          {Object.entries(SCORE_META).map(([k, m]) => hit.scores[k] !== undefined && (
            <Tip key={k} content={`${m.tip}${hit.ranks[k] ? ` · rank #${hit.ranks[k]} in this list` : ''}`}>
              <span className="num inline-flex items-center gap-1 rounded-md border border-line bg-bg/50 px-1.5 py-px text-[10.5px]">
                <span className="text-subtle">{m.label}</span><span className="text-fg">{fmtScore(hit.scores[k])}</span>
                {hit.ranks[k] && <span className="text-subtle">#{hit.ranks[k]}</span>}
              </span>
            </Tip>
          ))}
          {hit.drop_reason && (
            <span className={cn('rounded-md px-1.5 py-px text-[10.5px]', dropped ? 'bg-bad/10 text-bad' : 'bg-elevated text-muted')}>
              {dropped ? `dropped by ${hit.dropped_by}: ` : ''}{hit.drop_reason}
            </span>
          )}
        </div>
        {!!chunk?.images?.length && (
          <div className="flex gap-1.5 overflow-x-auto px-3 pt-2">
            {chunk.images.map((a) => (
              <a key={a} href={assetUrl(a)} target="_blank" rel="noreferrer" title="Open the image" className="shrink-0">
                <img src={assetUrl(a)} alt="" loading="lazy" className="h-20 max-w-[200px] rounded-md border border-line bg-white object-contain" />
              </a>
            ))}
          </div>
        )}
        <div className={cn('relative px-3 pb-2 pt-2', !expanded && long && 'max-h-[180px] overflow-hidden')}>
          {chunk ? <Prose text={chunk.text} terms={terms} /> : <span className="text-xs text-subtle">chunk text unavailable</span>}
          {!expanded && long && <div className="pointer-events-none absolute inset-x-0 bottom-0 h-12 bg-gradient-to-t from-surface to-transparent" />}
        </div>
        <div className="flex items-center gap-1 border-t border-line/60 px-2 py-1">
          {long && (
            <button onClick={() => setExpanded(!expanded)} className="flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-elevated hover:text-fg">
              <ChevronDown className={cn('h-3 w-3 transition-transform', expanded && 'rotate-180')} />{expanded ? 'Collapse' : 'Expand'}
            </button>
          )}
          {cited && <span className="flex items-center gap-1 text-[11px] text-pc"><CheckCircle2 className="h-3 w-3" />used in answer</span>}
          {!dropped && <RelevanceToggle pane={pane} chunkId={hit.chunk_id} />}
          <button onClick={() => showInDoc(pane, hit.chunk_id)} className="ml-auto flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-elevated hover:text-fg">
            <FileSearch className="h-3 w-3" />Show in document
          </button>
        </div>
      </div>
    </motion.div>
  )
}

/** Human relevance label for this chunk (feeds gold questions and judge-agreement in the Annotations tab). */
function RelevanceToggle({ pane, chunkId }: { pane: PaneId; chunkId: string }) {
  const { current, save, canAnnotate } = usePaneAnnotation(pane)
  if (!canAnnotate) return null
  const label = current?.chunk_labels?.[chunkId]
  const set = (v: Relevance) => {
    const { [chunkId]: _old, ...rest } = current?.chunk_labels ?? {}
    save({ chunk_labels: label === v ? rest : { ...rest, [chunkId]: v } })
  }
  const cls = (on: boolean, tone: string) => cn('flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition-colors',
    on ? tone : 'text-muted hover:bg-elevated hover:text-fg')
  return (
    <div className="flex items-center gap-0.5">
      <Tip content="Mark as relevant: it contains the answer"><button aria-pressed={label === 'relevant'} onClick={() => set('relevant')} className={cls(label === 'relevant', 'bg-good/10 text-good')}><Check className="h-3 w-3" />Relevant</button></Tip>
      <Tip content="Mark as not relevant"><button aria-pressed={label === 'irrelevant'} onClick={() => set('irrelevant')} className={cls(label === 'irrelevant', 'bg-bad/10 text-bad')}><X className="h-3 w-3" />Not relevant</button></Tip>
    </div>
  )
}
