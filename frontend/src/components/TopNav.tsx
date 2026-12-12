import { useEffect, useMemo, useState } from 'react'
import { motion } from 'framer-motion'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { LogIn, LogOut } from 'lucide-react'

import { useAuth } from '../features/auth/useAuth'
import { MobileHeaderMenu, MobileNav } from './MobileNav'
import { KaviMark } from './KaviMark'
import { asRepoId, readStoredRepoId, storeRepoId } from '../utils/repoId'
import './TopNav.css'

const navItems = [
  { to: '/chat', label: 'Chat' },
  { to: '/repositories', label: 'Repositories' },
  { to: '/why', label: 'Why-Lens' },
  { to: '/insights', label: 'Insights' },
  { to: '/timeline', label: 'Timeline' },
  { to: '/settings', label: 'Settings' },
]


export function TopNav() {
  const { isAuthenticated, logout } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [scrolled, setScrolled] = useState(false)
  const [storedRepoId, setStoredRepoId] = useState<string | null>(() => {
    return readStoredRepoId()
  })

  const activeRepoId = useMemo(() => {
    const queryRepoId = asRepoId(new URLSearchParams(location.search).get('repoId'))
    return queryRepoId || storedRepoId
  }, [location.search, storedRepoId])

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 48)
    onScroll()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])

  useEffect(() => {
    const queryRepoId = asRepoId(new URLSearchParams(location.search).get('repoId'))
    if (!queryRepoId) return
    setStoredRepoId(queryRepoId)
    storeRepoId(queryRepoId)
  }, [location.search])

  const resolveNavTarget = (path: string) => {
    if (!activeRepoId) return path
    if (path === '/chat' || path === '/timeline' || path === '/why' || path === '/insights') {
      return `${path}?repoId=${encodeURIComponent(activeRepoId)}`
    }
    return path
  }

  return (
    <>

      <header className="kavi-topnav-wrap">
        {/* We use a relative wrapper so the absolute nav-links can center against the full bar */}
        <motion.div
          className={`kavi-topnav-inner${scrolled ? ' on' : ''}`}
          style={{ position: 'relative' }}
          animate={{ y: scrolled ? 0 : 4 }}
          transition={{ type: 'spring', stiffness: 280, damping: 30, mass: 0.5 }}
        >
          {/* Logo */}
          <NavLink to="/" className="kavi-nav-logo" aria-label="Kavi home">
            <span className="kavi-nav-logomark"><KaviMark size={26} /></span>
          </NavLink>

          {/* Centred nav links */}
          <nav className="kavi-nav-links" aria-label="Main navigation">
            {navItems.map((item) => (
              <NavLink
                key={item.to}
                to={resolveNavTarget(item.to)}
                className={({ isActive }) =>
                  `kavi-nav-link${isActive ? ' active' : ''}`
                }
              >
                {({ isActive }) => (
                  <>
                    {isActive && <motion.span layoutId="kavi-nav-pill" className="kavi-nav-pill" transition={{ type: 'spring', stiffness: 420, damping: 34 }} />}
                    <span className="kavi-nav-text">{item.label}</span>
                  </>
                )}
              </NavLink>
            ))}
          </nav>

          {/* Auth button */}
          <div className="kavi-nav-right">
            {isAuthenticated && <MobileHeaderMenu resolve={resolveNavTarget} onLogout={logout} />}
            {isAuthenticated ? (
              <button onClick={logout} className="kavi-nav-btn kavi-nav-btn-logout">
                <LogOut size={14} />
                Logout
              </button>
            ) : (
              <button onClick={() => navigate('/login?returnTo=%2Fconnect-github')} className="kavi-nav-btn">
                <LogIn size={14} />
                Login
              </button>
            )}
          </div>
        </motion.div>
      </header>
      {isAuthenticated && <MobileNav resolve={resolveNavTarget} />}
    </>
  )
}
