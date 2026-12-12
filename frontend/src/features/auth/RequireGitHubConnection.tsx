import { useState } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router-dom'

import { ErrorState } from '../../components/ErrorState'
import { useAsync } from '../../hooks/useAsync'
import { useApiClient } from '../../services/apiClient'
import { getGitHubStatus } from '../../services/githubService'
import { useAuth } from './useAuth'

// Routes are keyed by path (for page transitions), so this guard remounts on every navigation.
// Remember who was already confirmed connected so the page shows at once while the check repeats.
let confirmedUser: string | null = null

export function RequireGitHubConnection() {
  const api = useApiClient()
  const location = useLocation()
  const { user } = useAuth()
  const [attempt, setAttempt] = useState(0)
  const { data, error, loading } = useAsync(() => getGitHubStatus(api), [api, attempt])
  const knownConnected = Boolean(user?.sub) && confirmedUser === user?.sub

  if (loading) {
    return knownConnected ? <Outlet /> : <div style={{ minHeight: '100vh', background: 'var(--kv-surface)' }} />
  }

  if (error) {
    if (knownConnected) return <Outlet />
    return (
      <div className="kv-state-page">
        <ErrorState message="We couldn’t check your GitHub connection." onRetry={() => setAttempt((n) => n + 1)} />
      </div>
    )
  }

  if (!data?.connected) {
    confirmedUser = null
    return <Navigate to="/connect-github" replace state={{ from: location.pathname }} />
  }

  confirmedUser = user?.sub ?? null
  return <Outlet />
}
