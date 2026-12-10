import { useEffect, useMemo, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  FileCode2,
  GitCommitHorizontal,
  GitPullRequest,
  MessageSquareText,
  ScanLine,
  Search,
} from 'lucide-react'
import { safeExternalUrl } from '../utils/safeUrl'
import { formatDay } from '../utils/format'

import cloudImg from '../assets/cloud.webp'
import { CodeLens } from '../features/whylens/CodeLens'
import { HistorySlider } from '../features/whylens/HistorySlider'
import { COMMIT_COLOR, PR_COLORS, segmentKey } from '../features/whylens/whyLensUtils'
import { useAsync } from '../hooks/useAsync'
import { useApiClient } from '../services/apiClient'
import { getRepositoryTree, getWhyLens, type WhyLensResponse, type WhySegment } from '../services/insightsService'
import { listKnowledgeFiles } from '../services/knowledgeService'
import { getApiErrorMessage } from '../utils/errors'
import { asRepoId, readStoredRepoId } from '../utils/repoId'
import './WhyLensPage.css'

const CARD_COLORS = ['var(--kv-sand)', 'var(--kv-lilac)', 'var(--kv-peach)', 'var(--kv-ice)', 'var(--kv-sage)', 'var(--kv-mint)']

// ── File picker ─────────────────────────────────────────────────────────────

function FilePicker({ repoId, onPick }: { repoId: string; onPick: (path: string) => void }) {
  const api = useApiClient()
  const { data, loading, error } = useAsync(() => getRepositoryTree(api, repoId), [api, repoId])
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [highlight, setHighlight] = useState(0)

  const matches = useMemo(() => {
    const files = data?.files ?? []
    const q = query.trim().toLowerCase()
    if (!q) return []
    return files
      .filter((file) => file.path.toLowerCase().includes(q))
      .sort((a, b) => {
        const aName = a.path.split('/').pop()!.toLowerCase().includes(q) ? 0 : 1
        const bName = b.path.split('/').pop()!.toLowerCase().includes(q) ? 0 : 1
        return aName - bName || a.path.length - b.path.length
      })
      .slice(0, 8)
  }, [data, query])

  const pick = (path: string) => {
    setQuery('')
    setOpen(false)
    onPick(path)
  }

  return (
    <div className="wl-picker">
      <div className="wl-search">
        <Search size={16} color="rgb(var(--kv-ink-rgb) / 0.45)" />
        <input
          value={query}
          onChange={(event) => { setQuery(event.target.value); setOpen(true); setHighlight(0) }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 120)}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown') { event.preventDefault(); setHighlight((h) => Math.min(h + 1, matches.length - 1)) }
            if (event.key === 'ArrowUp') { event.preventDefault(); setHighlight((h) => Math.max(h - 1, 0)) }
            if (event.key === 'Enter' && matches[highlight]) pick(matches[highlight].path)
            if (event.key === 'Escape') setOpen(false)
          }}
          placeholder={loading ? 'Loading files…' : error ? 'File list unavailable' : 'Open a file…'}
          aria-label="Search repository files"
          role="combobox"
          aria-autocomplete="list"
          aria-controls="wl-file-results"
          aria-expanded={open && matches.length > 0}
          aria-activedescendant={open && matches[highlight] ? `wl-file-${highlight}` : undefined}
          disabled={Boolean(error)}
        />
      </div>
      <AnimatePresence>
        {open && matches.length > 0 && (
          <motion.ul
            id="wl-file-results"
            role="listbox"
            aria-label="Matching files"
            className="wl-results"
            initial={{ opacity: 0, y: -6, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -6, scale: 0.98 }}
            transition={{ type: 'spring', stiffness: 380, damping: 30 }}
          >
            {matches.map((file, index) => {
              const parts = file.path.split('/')
              const name = parts.pop()
              return (
                <li key={file.path} role="presentation">
                  <button
                    type="button"
                    id={`wl-file-${index}`}
                    role="option"
                    aria-selected={index === highlight}
                    tabIndex={-1}
                    className={index === highlight ? 'is-active' : ''}
                    onMouseDown={(event) => { event.preventDefault(); pick(file.path) }}
                    onMouseEnter={() => setHighlight(index)}
                  >
                    <FileCode2 size={14} />
                    <span className="wl-result-name">{name}</span>
                    <span className="wl-result-dir">{parts.join('/')}</span>
                  </button>
                </li>
              )
            })}
          </motion.ul>
        )}
      </AnimatePresence>
    </div>
  )
}

// ── Page ────────────────────────────────────────────────────────────────────

export function WhyLensPage() {
  const api = useApiClient()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const repoId = asRepoId(searchParams.get('repoId')) || readStoredRepoId()
  const path = searchParams.get('path')
  const lineParam = Number(searchParams.get('line')) || null

  const [data, setData] = useState<WhyLensResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [activeKey, setActiveKey] = useState<string | null>(null)
  const [hoverKey, setHoverKey] = useState<string | null>(null)
  const [focusLine, setFocusLine] = useState<number | null>(null)
  const [asOf, setAsOf] = useState<string | null>(null)
  const [historySegments, setHistorySegments] = useState<WhySegment[]>([])

  const { data: hotFiles } = useAsync(() => (repoId ? listKnowledgeFiles(api, repoId) : Promise.resolve(null)), [api, repoId])

  useEffect(() => {
    if (!repoId || !path) { setData(null); return }
    let active = true
    setLoading(true)
    setError(null)
    getWhyLens(api, repoId, path, asOf)
      .then((result) => {
        if (!active) return
        setData(result)
        // Keep the newest blame's dates as slider stops while scrubbing into the past.
        if (!asOf) setHistorySegments(result.segments)
        const target = lineParam
          ? result.segments.find((s) => s.start_line <= lineParam && s.end_line >= lineParam)
          : result.segments.find((s) => s.pr_number && s.pr_number === result.prs[0]?.pr_number) ?? result.segments[0]
        setActiveKey(target ? segmentKey(target) : null)
        setFocusLine(lineParam)
      })
      .catch((err) => { if (active) setError(getApiErrorMessage(err, 'Unable to open this file')) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [api, repoId, path, lineParam, asOf])

  useEffect(() => { setAsOf(null); setHistorySegments([]) }, [path])

  const colorByPr = useMemo(() => {
    const map = new Map<number, string>()
    data?.prs.forEach((pr, index) => map.set(pr.pr_number, PR_COLORS[index % PR_COLORS.length]))
    return map
  }, [data])
  const colorFor = (segment: WhySegment) => (segment.pr_number ? colorByPr.get(segment.pr_number) ?? PR_COLORS[0] : COMMIT_COLOR)

  const activeSegments = useMemo(() => data?.segments.filter((s) => segmentKey(s) === activeKey) ?? [], [data, activeKey])
  const activeSegment = activeSegments[0] ?? null
  const activePr = activeSegment?.pr_number ? data?.prs.find((pr) => pr.pr_number === activeSegment.pr_number) ?? null : null
  const activeRange = activeSegments.length
    ? { start: Math.min(...activeSegments.map((s) => s.start_line)), end: Math.max(...activeSegments.map((s) => s.end_line)) }
    : null
  const totalBlamedLines = data?.segments.reduce((sum, s) => sum + (s.end_line - s.start_line + 1), 0) ?? 0
  const commitOnlyLines = data?.segments.filter((s) => !s.pr_number).reduce((sum, s) => sum + (s.end_line - s.start_line + 1), 0) ?? 0

  const openPath = (nextPath: string) => {
    const params = new URLSearchParams()
    if (repoId) params.set('repoId', repoId)
    params.set('path', nextPath)
    setSearchParams(params)
  }

  const askAboutSelection = () => {
    if (!repoId || !data || !activeRange) return
    const question = `Why do lines ${activeRange.start}-${activeRange.end} of ${data.path} exist, and what would break if I changed them?`
    navigate(`/chat?repoId=${encodeURIComponent(repoId)}&ask=${encodeURIComponent(question)}`)
  }

  const selectPr = (prNumber: number) => {
    const segment = data?.segments.find((s) => s.pr_number === prNumber)
    if (!segment) return
    setActiveKey(segmentKey(segment))
    setFocusLine(segment.start_line)
  }

  if (!repoId) {
    return (
      <div className="wl-empty">
        <p className="wl-empty-title">No repository selected</p>
        <p className="wl-empty-text">Open a synced repository first to trace why its code exists.</p>
        <Link to="/repositories" className="kv-btn kv-btn-dark">Open repositories <ArrowRight size={14} /></Link>
      </div>
    )
  }

  const fileName = path?.split('/').pop()
  const directory = path?.split('/').slice(0, -1).join('/')

  return (
    <>
      <div className="wl-page">
        <motion.header
          className="wl-hero"
          initial={{ opacity: 0, scale: 0.97 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.7, ease: [0.16, 1, 0.3, 1] }}
        >
          <div className="wl-hero-clip"><img src={cloudImg} alt="" className="wl-hero-cloud" /></div>
          <div className="wl-hero-text">
            <p className="wl-eyebrow"><ScanLine size={14} /> Why-Lens</p>
            <h1 className="wl-hero-h1">{fileName ?? <>Why does this<br />code exist?</>}</h1>
            {directory !== undefined && <p className="wl-hero-path">{directory || 'repository root'}</p>}
          </div>
          <FilePicker repoId={repoId} onPick={openPath} />
        </motion.header>

        {!path && (
          <section>
            <p className="kv-eyebrow" style={{ margin: '8px 4px 12px' }}>Most-changed files</p>
            <div className="wl-hot-grid">
              {((hotFiles?.files ?? []) as Array<{ file_path: string; reference_count?: number }>).slice(0, 9).map((file, index) => (
                <motion.button
                  key={file.file_path}
                  type="button"
                  className="wl-hot-card"
                  style={{ background: CARD_COLORS[index % CARD_COLORS.length] }}
                  onClick={() => openPath(file.file_path)}
                  initial={{ opacity: 0, y: 16 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ type: 'spring', stiffness: 200, damping: 26, delay: index * 0.05 }}
                >
                  <span className="wl-hot-icon"><FileCode2 size={18} strokeWidth={1.5} /></span>
                  <span className="wl-hot-name">{file.file_path.split('/').pop()}</span>
                  <span className="wl-hot-dir">{file.file_path.split('/').slice(0, -1).join('/') || 'repository root'}</span>
                  <span className="wl-hot-foot">
                    <span className="kv-pill" style={{ background: 'rgb(var(--kv-veil-rgb) / 0.55)' }}><GitPullRequest size={11} /> {file.reference_count ?? 0} PRs</span>
                    <ArrowRight size={15} />
                  </span>
                </motion.button>
              ))}
            </div>
            {!(hotFiles?.files ?? []).length && (
              <div className="wl-empty" style={{ marginTop: 0 }}>
                <p className="wl-empty-text">Search for any file above to see which pull requests shaped each of its lines.</p>
              </div>
            )}
          </section>
        )}

        {path && loading && !data && (
          <div className="wl-layout" aria-busy="true">
            <div className="wl-skeleton" style={{ height: 520 }} />
            <div className="wl-skeleton" style={{ height: 360 }} />
          </div>
        )}

        {path && error && !loading && (
          <div className="wl-empty">
            <p className="wl-empty-title">Couldn’t open {fileName}</p>
            <p className="wl-empty-text">{error}</p>
          </div>
        )}

        {path && data && !error && (
          <HistorySlider segments={historySegments.length ? historySegments : data.segments} value={asOf} onChange={setAsOf} disabled={loading} />
        )}

        {path && data && !error && (
          <div className={`wl-layout${loading ? ' is-loading' : ''}`}>
            <CodeLens
              data={data}
              colorFor={colorFor}
              activeKey={activeKey}
              hoverKey={hoverKey}
              onHover={setHoverKey}
              onSelect={(segment) => setActiveKey(segmentKey(segment))}
              focusLine={focusLine}
            />

            <aside className="wl-side">
              <div className="wl-card">
                <p className="kv-eyebrow">Who shaped this file</p>
                <div className="wl-composition" role="group" aria-label="Share of lines by pull request">
                  {data.prs.filter((pr) => pr.line_count > 0).map((pr) => (
                    <motion.button
                      key={pr.pr_number}
                      type="button"
                      title={`PR #${pr.pr_number}: ${pr.line_count} lines`}
                      aria-label={`PR #${pr.pr_number}: ${pr.line_count} lines`}
                      aria-pressed={activePr?.pr_number === pr.pr_number}
                      onClick={() => selectPr(pr.pr_number)}
                      initial={{ flexGrow: 0 }}
                      animate={{ flexGrow: pr.line_count }}
                      transition={{ type: 'spring', stiffness: 120, damping: 20 }}
                      style={{ background: colorByPr.get(pr.pr_number), flexBasis: 0 }}
                      className={activePr?.pr_number === pr.pr_number ? 'is-active' : ''}
                    />
                  ))}
                  {commitOnlyLines > 0 && (
                    <motion.span aria-hidden initial={{ flexGrow: 0 }} animate={{ flexGrow: commitOnlyLines }} style={{ background: '#C9CDD1', flexBasis: 0 }} />
                  )}
                </div>
                <ul className="wl-legend">
                  {data.prs.slice(0, 6).map((pr) => (
                    <li key={pr.pr_number}>
                      <button type="button" onClick={() => selectPr(pr.pr_number)} className={activePr?.pr_number === pr.pr_number ? 'is-active' : ''}>
                        <span className="wl-dot" style={{ background: colorByPr.get(pr.pr_number) }} />
                        <span className="wl-legend-title">#{pr.pr_number} {pr.title}</span>
                        <span className="wl-legend-share">{totalBlamedLines ? Math.round((pr.line_count / totalBlamedLines) * 100) : 0}%</span>
                      </button>
                    </li>
                  ))}
                  {commitOnlyLines > 0 && (
                    <li>
                      <span className="wl-legend-static">
                        <span className="wl-dot" style={{ background: '#C9CDD1' }} />
                        <span className="wl-legend-title">Direct commits (no PR)</span>
                        <span className="wl-legend-share">{Math.round((commitOnlyLines / Math.max(totalBlamedLines, 1)) * 100)}%</span>
                      </span>
                    </li>
                  )}
                </ul>
              </div>

              <AnimatePresence mode="wait">
                {activeSegment && (
                  <motion.div
                    key={activeKey}
                    className="wl-card wl-intent"
                    initial={{ opacity: 0, y: 12 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -6, transition: { duration: 0.12 } }}
                    transition={{ type: 'spring', stiffness: 320, damping: 28 }}
                  >
                    <div className="wl-intent-head">
                      <span className="wl-intent-band" style={{ background: colorFor(activeSegment) }} />
                      {activePr ? (
                        <span className="kv-pill"><GitPullRequest size={11} /> PR #{activePr.pr_number}</span>
                      ) : (
                        <span className="kv-pill"><GitCommitHorizontal size={11} /> {activeSegment.commit_short}</span>
                      )}
                      {activeRange && <span className="kv-pill">Lines {activeRange.start}–{activeRange.end}</span>}
                    </div>
                    <p className="wl-intent-title">{activePr?.title ?? activeSegment.commit_headline ?? 'Direct commit'}</p>
                    <p className="wl-intent-meta">
                      {(activePr?.author_login ?? activeSegment.author_login ?? activeSegment.author_name) || 'Unknown author'}
                      {' · '}
                      {formatDay(activePr?.merged_at ?? activeSegment.committed_at)}
                    </p>

                    {activePr?.intent ? (
                      <blockquote className="wl-intent-quote">{activePr.intent}</blockquote>
                    ) : activePr && !activePr.indexed ? (
                      <p className="wl-intent-note">KAVI hasn’t indexed this pull request yet. Resync the repository to capture its intent.</p>
                    ) : !activePr ? (
                      <p className="wl-intent-note">These lines were committed directly, without a pull request, so no discussion was recorded.</p>
                    ) : null}

                    {activePr?.summary && <p className="wl-intent-summary">{activePr.summary}</p>}

                    {!!activePr?.decisions?.length && (
                      <div className="wl-intent-block">
                        <p className="kv-eyebrow">Decisions</p>
                        <ul>
                          {activePr.decisions.slice(0, 5).map((decision, i) => (
                            <li key={i}><CheckCircle2 size={13} /> {decision}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {!!activePr?.risks?.length && (
                      <div className="wl-intent-block is-risk">
                        <p className="kv-eyebrow">Risks noted</p>
                        <ul>
                          {activePr.risks.slice(0, 4).map((risk, i) => (
                            <li key={i}><AlertTriangle size={13} /> {risk}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    <div className="wl-intent-actions">
                      <button type="button" className="kv-btn kv-btn-dark kv-btn-sm" onClick={askAboutSelection}>
                        <MessageSquareText size={14} /> Ask KAVI about these lines
                      </button>
                      {safeExternalUrl(activePr?.url ?? activeSegment.pr_url) && (
                        <a className="kv-btn kv-btn-soft kv-btn-sm" href={safeExternalUrl(activePr?.url ?? activeSegment.pr_url)} target="_blank" rel="noreferrer">
                          Open PR <ArrowUpRight size={14} />
                        </a>
                      )}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </aside>
          </div>
        )}
      </div>
    </>
  )
}

