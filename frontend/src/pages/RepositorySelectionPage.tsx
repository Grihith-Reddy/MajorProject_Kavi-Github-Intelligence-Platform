import { useEffect, useRef, useState } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { AlertTriangle, ArrowRight, Clock3, FolderGit2, GitPullRequest, Handshake, RefreshCw, Search, UserRound } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { shortTimeAgo } from '../utils/format'

import { useAsync } from '../hooks/useAsync'
import { useApiClient } from '../services/apiClient'
import {
  RepositorySummary,
  SyncJob,
  SyncJobProgress,
  getSyncJob,
  listRepositories,
  syncRepository,
} from '../services/githubService'
import { getRepositoryHealth, type RepositoryHealth } from '../services/insightsService'
import { getApiErrorMessage } from '../utils/errors'
import { useToast } from '../features/toast/toastContext'
import cloudImg from '../assets/cloud.webp'
import './RepositorySelectionPage.css'

// ─── Card colour palette (matches landing page pastel cards) ─────────────────
const CARD_COLORS = ['var(--kv-sand)', 'var(--kv-lilac)', 'var(--kv-peach)', 'var(--kv-ice)', 'var(--kv-sage)', 'var(--kv-mint)']

const SYNC_PHASE_LABELS: Record<string, string> = {
  queued: 'Waiting for a worker',
  connecting: 'Connecting to GitHub',
  listing: 'Checking what changed',
  analyzing: 'Reading pull requests',
  finishing: 'Building memory',
  completed: 'Done',
}

function SyncProgressCapsule({ progress }: { progress?: SyncJobProgress & { status?: string } }) {
  const phase = progress?.phase ?? 'queued'
  const total = Number(progress?.total ?? 0)
  const processed = Math.min(Number(progress?.processed ?? 0), total || Infinity)
  const determinate = phase === 'analyzing' && total > 0
  const percent = determinate ? Math.max(4, Math.round((processed / total) * 100)) : phase === 'finishing' ? 100 : 0

  return (
    <div className="repo-progress" role="status" aria-live="polite">
      <div className="repo-progress-head">
        <span className="repo-progress-phase">{SYNC_PHASE_LABELS[phase] ?? 'Syncing'}</span>
        {determinate && <span className="repo-progress-count font-archivo">{processed} / {total}</span>}
      </div>
      <div className="repo-progress-track">
        {determinate || phase === 'finishing' ? (
          <motion.div
            className="repo-progress-fill"
            initial={false}
            animate={{ width: `${percent}%` }}
            transition={{ type: 'spring', stiffness: 120, damping: 22 }}
          />
        ) : (
          <div className="repo-progress-fill is-indeterminate" />
        )}
      </div>
      <AnimatePresence mode="wait" initial={false}>
        <motion.p
          key={progress?.current_pr ?? phase}
          className="repo-progress-detail font-archivo"
          initial={{ opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -4 }}
          transition={{ duration: 0.18 }}
        >
          {progress?.current_pr
            ? `#${progress.current_pr} · ${progress.current_title || 'Untitled pull request'}`
            : phase === 'listing'
              ? 'Only new or updated pull requests are analyzed.'
              : 'This keeps running even if you leave the page.'}
        </motion.p>
      </AnimatePresence>
    </div>
  )
}

function RepoHealthStrip({ repoId, health }: { repoId: string; health: RepositoryHealth }) {
  const insights = (tab: string) => `/insights?repoId=${encodeURIComponent(repoId)}&tab=${tab}`
  return (
    <div className="repo-health">
      {health.open_promises > 0 && (
        <Link to={insights('promises')} className="repo-health-chip is-promise" title="Commitments from reviews that no later PR has kept yet">
          <Handshake size={12} /> {health.open_promises} open promise{health.open_promises === 1 ? '' : 's'}
        </Link>
      )}
      {health.at_risk_modules > 0 ? (
        <Link to={insights('map')} className="repo-health-chip is-risk" title="Modules whose only expert has gone quiet">
          <AlertTriangle size={12} /> {health.at_risk_modules} at-risk module{health.at_risk_modules === 1 ? '' : 's'}
        </Link>
      ) : health.single_expert_modules > 0 ? (
        <Link to={insights('map')} className="repo-health-chip" title="Modules where one person holds most of the context">
          <UserRound size={12} /> {health.single_expert_modules} single-expert
        </Link>
      ) : null}
      <span className="repo-health-chip is-muted"><Clock3 size={12} /> {health.synced_at ? `Synced ${shortTimeAgo(health.synced_at) || 'earlier'}` : 'Never synced'}</span>
    </div>
  )
}

export function RepositorySelectionPage() {
  const api = useApiClient()
  const navigate = useNavigate()
  const toast = useToast()
  const { data, error, loading, setData } = useAsync(() => listRepositories(api), [api])
  const [health, setHealth] = useState<Record<string, RepositoryHealth>>({})
  useEffect(() => {
    if (!data) return
    let active = true
    getRepositoryHealth(api).then((result) => { if (active) setHealth(result) }).catch(() => undefined)
    return () => { active = false }
  }, [api, data])

  const [syncing, setSyncing] = useState<Record<string, boolean>>({})
  const [syncError, setSyncError] = useState<string | null>(null)
  const [syncNotice, setSyncNotice] = useState<string | null>(null)
  const [syncedRepoIds, setSyncedRepoIds] = useState<Record<string, string>>({})
  const [searchQuery, setSearchQuery] = useState('')
  const [syncProgress, setSyncProgress] = useState<Record<string, SyncJobProgress & { status?: string }>>({})

  const pollAbortRef = useRef(false)
  useEffect(() => {
    pollAbortRef.current = false
    return () => { pollAbortRef.current = true }
  }, [])

  const waitForJob = async (repoFullName: string, jobId: string): Promise<SyncJob> => {
    const startedAt = Date.now()
    for (;;) {
      if (pollAbortRef.current) throw new Error('cancelled')
      const job = await getSyncJob(api, jobId)
      setSyncProgress((prev) => ({ ...prev, [repoFullName]: { ...(job.progress ?? {}), status: job.status } }))
      if (job.status === 'completed') return job
      if (job.status === 'failed') throw new Error(job.last_error || 'Sync failed')
      if (Date.now() - startedAt > 45 * 60 * 1000) throw new Error('Sync is taking unusually long; it will keep running in the background.')
      await new Promise((resolve) => setTimeout(resolve, 1200))
    }
  }

  const handleSync = async (repo: RepositorySummary) => {
    setSyncing((prev) => ({ ...prev, [repo.full_name]: true }))
    setSyncProgress((prev) => ({ ...prev, [repo.full_name]: { phase: 'queued', processed: 0, total: 0, status: 'queued' } }))
    setSyncError(null)
    setSyncNotice(null)

    try {
      const started = await syncRepository(api, repo.full_name)
      const job = await waitForJob(repo.full_name, started.job_id)
      let syncedRepoId = job.repo_id ?? job.result_summary?.repo_id
      const syncedPrs = job.result_summary?.synced_prs ?? 0

      // Refresh counts from the knowledge base: an incremental sync may process
      // zero PRs simply because nothing changed since the last run.
      const refreshed = await listRepositories(api)
      setData(refreshed)
      const refreshedRepo = refreshed.repositories.find((item) => item.id === repo.id)
      const totalPrs = refreshedRepo?.pr_count ?? syncedPrs
      syncedRepoId = syncedRepoId ?? refreshedRepo?.repo_uuid ?? undefined

      if (syncedRepoId) {
        setSyncedRepoIds((prev) => ({ ...prev, [repo.full_name]: syncedRepoId as string }))
      }

      if (syncedRepoId && totalPrs > 0) {
        toast.success(`${repo.full_name} synced`, { description: syncedPrs ? `${syncedPrs} pull request${syncedPrs === 1 ? '' : 's'} analysed.` : 'Already up to date.' })
        if (repo.synced_at) {
          setSyncNotice(
            syncedPrs > 0
              ? `${repo.full_name} is up to date. ${syncedPrs} pull request${syncedPrs === 1 ? '' : 's'} refreshed.`
              : `${repo.full_name} is already up to date. Nothing changed since the last sync.`
          )
        } else {
          setTimeout(() => { if (!pollAbortRef.current) navigate(`/chat?repoId=${syncedRepoId}`) }, 450) // not after leaving the page
        }
      } else if (totalPrs === 0) {
        setSyncNotice(
          `Sync completed for ${repo.full_name}, but no pull-request discussions were found. Chat remains disabled.`
        )
      }
    } catch (err) {
      if (err instanceof Error && err.message === 'cancelled') return
      setSyncError(getApiErrorMessage(err, 'Failed to sync repository'))
    } finally {
      setSyncing((prev) => ({ ...prev, [repo.full_name]: false }))
      setSyncProgress((prev) => {
        const next = { ...prev }
        delete next[repo.full_name]
        return next
      })
    }
  }

  const filteredRepos =
    data?.repositories?.filter((repo) =>
      repo.full_name.toLowerCase().includes(searchQuery.trim().toLowerCase())
    ) ?? []

  return (
    <>
      {/* Global rules: they must only apply while this page is mounted. */}
      <style>{`
        a.repo-health-chip:hover { transform: translateY(-1px); background: var(--kv-solid); color: var(--kv-on-solid); }

        @media (prefers-reduced-motion: reduce) {
          *, *::before, *::after { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }
        }
      `}</style>

      <div className="repo-page">

        {/* ── Hero card ── */}
        <motion.div
          className="repo-hero-card"
          initial={{ opacity: 0, scale: 0.97 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.7, ease: [0.16, 1, 0.3, 1] }}
        >
          <img src={cloudImg} alt="" className="hero-cloud-bg" />

          <div className="repo-hero-text">
            <p className="repo-eyebrow">Repository workspace</p>
            <h1 className="repo-hero-h1 font-archivo">
              Select a<br />repository.
            </h1>
          </div>

          <div className="repo-search-wrap">
            <div className="repo-search">
              <Search size={16} color="rgb(var(--kv-ink-rgb) / 0.45)" />
              <input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Filter repositories…"
                aria-label="Filter repositories"
              />
            </div>
          </div>
        </motion.div>

        {/* ── Notices ── */}
        <AnimatePresence>
          {syncError && (
            <motion.div
              key="error"
              className="repo-notice error font-archivo"
              initial={{ opacity: 0, y: -8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -8 }}
            >
              {syncError}
            </motion.div>
          )}
          {syncNotice && (
            <motion.div
              key="notice"
              className="repo-notice info font-archivo"
              initial={{ opacity: 0, y: -8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -8 }}
            >
              {syncNotice}
            </motion.div>
          )}
        </AnimatePresence>

        {/* ── Loading ── */}
        {loading && (
          <div className="repo-grid" aria-busy="true" aria-label="Loading repositories">
            {[...Array(6)].map((_, i) => (
              <motion.div
                key={i}
                className="repo-skeleton-card"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ delay: i * 0.05 }}
              />
            ))}
          </div>
        )}

        {/* ── Error ── */}
        {error && (
          <div className="repo-empty">
            <div className="repo-empty-icon">
              <FolderGit2 size={24} color="rgb(var(--kv-ink-rgb) / 0.4)" />
            </div>
            <p className="font-archivo">{getApiErrorMessage(error, "Couldn't load your repositories")}</p>
          </div>
        )}

        {/* ── Repository grid ── */}
        {!loading && !error && (
          <>
            {filteredRepos.length > 0 ? (
              <section className="repo-grid" aria-label="Repositories">
                {filteredRepos.map((repo, index) => {
                  const synced = Boolean(repo.synced_at)
                  const hasNoPrHistory = synced && (repo.pr_count ?? 0) === 0
                  const isSyncing = Boolean(syncing[repo.full_name])
                  const resolvedRepoId = syncedRepoIds[repo.full_name] ?? repo.repo_uuid ?? null
                  const canOpenChat = Boolean(resolvedRepoId) && !hasNoPrHistory
                  const cardColor = CARD_COLORS[index % CARD_COLORS.length]

                  return (
                    <motion.article
                      key={repo.id}
                      className="repo-card"
                      style={{ background: cardColor }}
                      initial={{ opacity: 0, y: 20 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{
                        type: 'spring',
                        stiffness: 200,
                        damping: 26,
                        delay: index * 0.06,
                      }}
                    >
                      <div>
                        <div className="repo-card-top">
                          <div className="repo-icon-wrap">
                            <FolderGit2 size={20} color="var(--kv-ink)" strokeWidth={1.5} />
                          </div>
                          <div className="repo-card-actions">
                            {canOpenChat && (
                              <button
                                type="button"
                                className="repo-resync-btn"
                                onClick={() => handleSync(repo)}
                                disabled={isSyncing}
                                aria-label={`Check ${repo.full_name} for new pull requests`}
                                title="Check for new pull requests"
                              >
                                <RefreshCw size={14} strokeWidth={1.75} />
                              </button>
                            )}
                            <span className={`repo-badge${synced ? ' synced' : ''}`}>
                              {synced ? 'Synced' : repo.private ? 'Private' : 'Public'}
                            </span>
                          </div>
                        </div>

                        <p className="repo-name font-archivo">{repo.full_name}</p>
                        <p className="repo-meta font-archivo">Default branch: {repo.default_branch}</p>

                        <div className="repo-stats">
                          <span className="repo-stat-pill font-archivo">
                            <GitPullRequest size={12} />
                            {(repo.pr_count ?? 0).toString()} PRs
                          </span>
                          {!synced && (
                            <span className="repo-stat-pill font-archivo">Not synced</span>
                          )}
                          {synced && !repo.private && (
                            <span className="repo-stat-pill font-archivo">Public</span>
                          )}
                        </div>

                        {resolvedRepoId && health[resolvedRepoId] && (
                          <RepoHealthStrip repoId={resolvedRepoId} health={health[resolvedRepoId]} />
                        )}
                      </div>

                      <div>
                        {isSyncing ? (
                          <SyncProgressCapsule progress={syncProgress[repo.full_name]} />
                        ) : (
                        <button
                          onClick={() => {
                            if (canOpenChat) {
                              navigate(`/chat?repoId=${resolvedRepoId}`)
                              return
                            }
                            handleSync(repo)
                          }}
                          disabled={isSyncing}
                          className={`repo-btn font-archivo ${canOpenChat ? 'repo-btn-dark' : 'repo-btn-outline'}`}
                        >
                          {canOpenChat ? (
                            <>
                              Open Chat
                              <ArrowRight size={14} />
                            </>
                          ) : synced ? (
                            <>
                              Resync
                              <RefreshCw size={14} />
                            </>
                          ) : (
                            <>
                              Analyze PRs
                              <ArrowRight size={14} />
                            </>
                          )}
                        </button>
                        )}

                        {hasNoPrHistory && (
                          <p className="repo-no-prs font-archivo">
                            No PR discussions found — chat stays unavailable.
                          </p>
                        )}
                      </div>
                    </motion.article>
                  )
                })}
              </section>
            ) : (
              <motion.div
                className="repo-empty"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: 0.4 }}
              >
                <div className="repo-empty-icon">
                  <Search size={24} color="rgb(var(--kv-ink-rgb) / 0.4)" />
                </div>
                <p className="font-archivo">
                  {(data?.repositories?.length ?? 0) === 0
                    ? 'No repositories found. Check that the KAVI GitHub App can see your repositories.'
                    : 'No repositories match your filter.'}
                </p>
              </motion.div>
            )}
          </>
        )}

      </div>
    </>
  )
}
