import axios from 'axios'
import { motion } from 'framer-motion'
import { Github, Shield, Link2, ArrowRight, MoveRight } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { useApiClient } from '../services/apiClient'
import { getGitHubConnectUrl } from '../services/githubService'
import { getApiErrorMessage } from '../utils/errors'
import { SkyCanvas } from '../features/landing/SkyCanvas'
import { KaviMark } from '../components/KaviMark'
import './GitHubConnectPage.css'

export function GitHubConnectPage() {
  const api = useApiClient()
  const navigate = useNavigate()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleConnect = async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await getGitHubConnectUrl(api)
      window.location.href = data.url
    } catch (err) {
      if (axios.isAxiosError(err) && err.response?.status === 401) {
        navigate('/login?returnTo=%2Fconnect-github', { replace: true })
        return
      }
      setError(
        getApiErrorMessage(
          err,
          'Unable to start GitHub connection. Verify backend is running.'
        )
      )
      setLoading(false)
    }
  }

  return (
    <>

      <div className="connect-page-wrapper">
        <div className="connect-card">
          <SkyCanvas className="connect-sky" />

          <motion.div 
            initial={{ opacity: 0, scale: 0.9 }}
            animate={{ opacity: 1, scale: 1 }}
            transition={{ duration: 0.5, ease: "easeOut" }}
            className="inner-content"
          >
            {/* Logo Header visual */}
            <div className="connection-visual">
              <div className="visual-circle">
                <span style={{ display: 'inline-flex', color: 'var(--kv-ink)' }}><KaviMark size={26} /></span>
              </div>
              <MoveRight className="text-gray-400" size={20} />
              <div className="visual-circle">
                <Github size={24} fill="var(--kv-ink)" />
              </div>
            </div>

            <h1 className="text-center font-archivo" style={{ fontSize: 'clamp(22px, 6vw, 28px)', fontWeight: 700, color: 'var(--kv-ink)', marginBottom: '8px' }}>
              Connect GitHub
            </h1>
            
            <p className="text-center" style={{ color: 'var(--kv-ink-2)', fontSize: '15px', marginBottom: '32px', lineHeight: 1.5 }}>
              Kavi builds your team's architecture memory by indexing pull-request discussions.
            </p>

            <div className="features">
              <div className="feature-row">
                <Shield size={18} style={{ color: 'var(--kv-ink)', marginTop: '2px' }} />
                <div>
                  <p className="font-archivo" style={{ fontWeight: 600, fontSize: '14px', color: 'var(--kv-ink)' }}>Read-only Access</p>
                  <p style={{ fontSize: '13px', color: 'var(--kv-ink-2)' }}>Kavi never modifies your code or settings.</p>
                </div>
              </div>

              <div className="feature-row">
                <Link2 size={18} style={{ color: 'var(--kv-ink)', marginTop: '2px' }} />
                <div>
                  <p className="font-archivo" style={{ fontWeight: 600, fontSize: '14px', color: 'var(--kv-ink)' }}>Context Indexing</p>
                  <p style={{ fontSize: '13px', color: 'var(--kv-ink-2)' }}>We only index metadata from your PR threads.</p>
                </div>
              </div>
            </div>

            {error && (
              <div style={{ marginTop: '16px', padding: '12px', background: '#fee2e2', borderRadius: '12px', color: '#b91c1c', fontSize: '13px' }}>
                {error}
              </div>
            )}

            <button
              onClick={handleConnect}
              disabled={loading}
              className="btn-github font-archivo"
            >
              <Github size={18} />
              {loading ? 'Redirecting...' : 'Continue with GitHub'}
              <ArrowRight size={16} />
            </button>

            
          </motion.div>
        </div>
      </div>
    </>
  )
}
