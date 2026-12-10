import { useEffect, useRef, useState } from 'react'
import { cancelFrame, frame } from 'framer-motion'
import { ArrowRight, GitPullRequest, DatabaseZap, MessageSquareText, ShieldCheck, LockKeyhole } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { firebaseAuth } from '../features/auth/firebase'
import { useAuth } from '../features/auth/useAuth'
import { useAsync } from '../hooks/useAsync'
import { useApiClient } from '../services/apiClient'
import { getGitHubStatus } from '../services/githubService'
import { MemoryTimeline } from '../features/landing/MemoryTimeline'
import { MemoryWindow } from '../features/landing/MemoryWindow'
import { ParallaxHero } from '../features/landing/ParallaxHero'
import { KaviFooter } from '../features/landing/KaviFooter'
import { ScrollAssemble } from '../features/landing/ScrollAssemble'
import '../features/landing/landing2.css'
import { KaviMark } from '../components/KaviMark'
import { ThemeToggle } from '../features/theme/ThemeToggle'
import './LandingPage.css'

// ─── Data ─────────────────────────────────────────────────────────────────────


const FLOW_STEPS = [
  {
    icon: <GitPullRequest size={20} strokeWidth={1.5} />,
    title: 'Connect your repositories',
    body: 'Kavi syncs pull-request discussions and metadata with read-only GitHub access. No write permissions, ever.',
  },
  {
    icon: <DatabaseZap size={20} strokeWidth={1.5} />,
    title: 'Index decision memory',
    body: 'Intent, summaries, file-level impact, and architecture context are structured and stored for instant retrieval.',
  },
  {
    icon: <MessageSquareText size={20} strokeWidth={1.5} />,
    title: 'Ask in plain language',
    body: 'Get grounded answers tied directly to pull-request history — cited, traceable, and never hallucinated.',
  },
]

const OUTCOMES = [
  {
    id: '01',
    title: 'Onboarding without guesswork',
    body: 'New engineers ask plain questions and immediately see why systems evolved through pull-request decisions.',
    tag: 'Ramp faster',
  },
  {
    id: '02',
    title: 'Review conversations stay durable',
    body: 'Intent, caveats, and tradeoffs from past PRs remain queryable long after the original authors move on.',
    tag: 'Reduce context loss',
  },
  {
    id: '03',
    title: 'Architecture decisions become discoverable',
    body: 'During planning and incident response, teams trace change rationale without manually scanning old threads.',
    tag: 'Ship with confidence',
  },
]

const TRUST = [
  {
    icon: <ShieldCheck size={22} strokeWidth={1.4} />,
    title: 'Read-only repository access',
    body: 'Kavi reads metadata and discussion context without writing into your codebase.',
  },
  {
    icon: <LockKeyhole size={22} strokeWidth={1.4} />,
    title: 'Encrypted authentication tokens',
    body: 'GitHub credentials are encrypted at rest for safer production operation.',
  },
  {
    icon: <DatabaseZap size={22} strokeWidth={1.4} />,
    title: 'Context-grounded responses',
    body: 'Responses are based on indexed PR data instead of free-form assumptions.',
  },
]

const TESTIMONIALS = [
  {
    quote: 'Saved us hours during our last incident review. Found the exact PR where the regression was introduced in under a minute.',
    author: 'Sarah',
  },
  {
    quote: 'Onboarded two engineers last month. Neither had to ping me once about why something was built the way it was.',
    author: 'Marcus',
  },
  {
    quote: 'The answers are actually grounded. It cites the PR, the author, the date. I can verify everything it tells me.',
    author: 'Priya',
  },
  {
    quote: 'Finally a tool that respects that architecture decisions live in pull-request threads, not wiki pages nobody updates.',
    author: 'Tom',
  },
]

const FAQ_ITEMS = [
  {
    q: 'How does Kavi collect context?',
    a: 'Kavi syncs pull-request discussions and metadata, then structures intent, summaries, and file-level references for fast retrieval.',
  },
  {
    q: 'Does Kavi write code or modify repositories?',
    a: 'No. Repository integration is strictly read-only. Kavi focuses on indexing context so responses stay grounded in real PR history.',
  },
  {
    q: 'What happens if a repo has no PR history?',
    a: 'Kavi can still connect the repository, but chat features stay limited until pull-request discussions are available to index.',
  },
  {
    q: 'Can teams use this for onboarding and incident review?',
    a: 'Yes. Teams use Kavi to understand why architecture changed, trace decision intent, and speed up context transfer across engineers.',
  },
  {
    q: 'What does Guardian do?',
    a: 'Guardian is a GitHub Action that reviews each new pull request against the decisions KAVI remembers. It comments when a change contradicts a past decision, skips files that usually change together, or keeps an open promise.',
  },
  {
    q: 'Can I ask about the past?',
    a: 'Yes. With Time-Travel you pick a date and KAVI answers as of that day, using only pull requests merged by then and the code from that commit.',
  },
  {
    q: 'Is KAVI free?',
    a: 'KAVI runs entirely on free tiers: the Gemini API, Neon, Render, Vercel and GitHub Actions. There is nothing to pay to run it.',
  },
  {
    q: 'How long does a sync take?',
    a: 'The first sync reads every pull request once. After that, syncs are incremental: only new or updated pull requests are analysed, so they usually finish in seconds.',
  },
]

// ─── Word reveal hook ─────────────────────────────────────────────────────────

/**
 * Reveals the words in a block once it scrolls into view. Each word carries its index (--wi) and
 * CSS staggers the transition, so revealing is one class change: one style pass, not one per word.
 */
function useWordReveal(ref: React.RefObject<HTMLElement | null>) {
  useEffect(() => {
    const el = ref.current
    if (!el || !el.querySelector('.word')) return
    el.querySelectorAll<HTMLElement>('.word').forEach((word, i) => word.style.setProperty('--wi', String(i)))
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return
        el.classList.add('is-revealed')
        observer.disconnect()
      },
      { threshold: 0.15 }
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [ref])
}

function Words({ text }: { text: string }) {
  return (
    <>
      {text.split(' ').map((word, i) => (
        <span
          key={i}
          className="word inline-block whitespace-nowrap"
        >
          {word}
        </span>
      ))}
    </>
  )
}

// ─── FAQ accordion ────────────────────────────────────────────────────────────

function FAQItem({ q, a }: { q: string; a: string }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="kfaq-item">
      <button
        type="button"
        className="kfaq-btn"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
      >
        <span className="kfaq-q">{q}</span>
        <span className="kfaq-icon" style={{ transform: open ? 'rotate(45deg)' : 'rotate(0deg)' }}>
          <svg width="20" height="20" viewBox="0 0 20 20" fill="none" aria-hidden>
            <path d="M10.625 2H9.375V9.375H2V10.625H9.375V18H10.625V10.625H18V9.375H10.625V2Z" fill="var(--kv-ink)"/>
          </svg>
        </span>
      </button>
      <div
        className="kfaq-body"
        style={{ maxHeight: open ? '200px' : '0px', opacity: open ? 1 : 0 }}
      >
        <p className="kfaq-a">{a}</p>
      </div>
    </div>
  )
}

// ─── Page ─────────────────────────────────────────────────────────────────────

export function LandingPage() {
  const navigate = useNavigate()
  const api = useApiClient()
  const { isAuthenticated, isLoading: authLoading } = useAuth()
  const [isReady, setIsReady] = useState(false)
  const footerRef = useRef<HTMLDivElement>(null)
  // The header's scrolled/away looks are class toggles on these nodes, not React state: a state
  // change here would re-render the whole landing page in the middle of a scroll.
  const headerRef = useRef<HTMLElement>(null)
  const headerInnerRef = useRef<HTMLDivElement>(null)
  const scrolledRef = useRef(false)

  const { data: githubStatus, loading: statusLoading } = useAsync(
    () => (isAuthenticated ? getGitHubStatus(api) : Promise.resolve(null)),
    [api, isAuthenticated]
  )
  const hasGithub = Boolean(githubStatus?.connected)

  const aboutRef = useRef<HTMLDivElement>(null)
  const featRef  = useRef<HTMLDivElement>(null)
  const outRef   = useRef<HTMLDivElement>(null)
  useWordReveal(aboutRef)
  useWordReveal(featRef)
  useWordReveal(outRef)

  const updateHeader = (scrollY: number) => {
    const nextScrolled = scrollY > 48
    if (nextScrolled === scrolledRef.current) return
    scrolledRef.current = nextScrolled
    headerInnerRef.current?.classList.toggle('on', nextScrolled)
  }

  // Watch only the top strip of the screen (where the header floats): once the footer covers it,
  // the header slides away; scrolling back up brings it back.
  useEffect(() => {
    const el = footerRef.current
    if (!el) return
    let observer: IntersectionObserver | null = null
    const watch = () => {
      observer?.disconnect()
      observer = new IntersectionObserver(([entry]) => headerRef.current?.classList.toggle('away', entry.isIntersecting), {
        rootMargin: `0px 0px -${Math.max(0, window.innerHeight - 96)}px 0px`,
      })
      observer.observe(el)
    }
    watch()
    window.addEventListener('resize', watch)
    return () => { observer?.disconnect(); window.removeEventListener('resize', watch) }
  }, [])

  // Looping CSS animations (bouncing dots, the glass sheen, the footer's live dot) keep ticking even
  // when their section is far off screen, costing style work on every scrolled frame. Pause them
  // whenever their section is out of view.
  useEffect(() => {
    const sections = document.querySelectorAll<HTMLElement>('#main-content section, .k-footer-frame')
    const observer = new IntersectionObserver(
      (entries) => entries.forEach((entry) => entry.target.classList.toggle('is-offscreen', !entry.isIntersecting)),
      { rootMargin: '120px 0px' }
    )
    sections.forEach((section) => observer.observe(section))
    return () => observer.disconnect()
  }, [])

  // The opening zoom waits until the hero's landscape for the current theme has downloaded and
  // decoded, and until the tab is actually visible. On a first visit the images arrive from the
  // network a moment after the page; starting earlier zooms in an empty card and the hills pop in.
  // Capped so a slow connection still opens, and never sooner than the original 300 ms beat.
  useEffect(() => {
    let cancelled = false
    let timer = 0
    const started = performance.now()
    const art = document.documentElement.getAttribute('data-theme') === 'dark' ? 'night' : 'day'
    const images = [...document.querySelectorAll<HTMLImageElement>(`.k-hero-card .px-img-${art}`)]
    const decoded = Promise.all(images.map((img) => img.decode().catch(() => undefined)))
    const capped = new Promise((resolve) => { timer = window.setTimeout(resolve, 2500) })
    const visible = new Promise<void>((resolve) => {
      if (document.visibilityState === 'visible') return resolve()
      const onVisible = () => {
        if (document.visibilityState !== 'visible') return
        document.removeEventListener('visibilitychange', onVisible)
        resolve()
      }
      document.addEventListener('visibilitychange', onVisible)
    })
    void Promise.all([Promise.race([decoded, capped]), visible]).then(() => {
      const wait = Math.max(0, 300 - (performance.now() - started))
      timer = window.setTimeout(() => requestAnimationFrame(() => { if (!cancelled) setIsReady(true) }), wait)
    })
    return () => { cancelled = true; clearTimeout(timer) }
  }, [])

  useEffect(() => {
    let cleanup: (() => void) | undefined
    ;(async () => {
      try {
        const { default: Lenis } = await import('lenis')
        const lenis = new Lenis({ lerp: 0.1, smoothWheel: true, autoRaf: false })
        document.documentElement.classList.add('lenis')
        lenis.on('scroll', (event: { scroll: number }) => updateHeader(event.scroll))
        updateHeader(window.scrollY)
        const step = ({ timestamp }: { timestamp: number }) => lenis.raf(timestamp)
        frame.update(step, true)
        cleanup = () => { cancelFrame(step); lenis.destroy(); document.documentElement.classList.remove('lenis') }
      } catch {
        const onScroll = () => updateHeader(window.scrollY)
        onScroll()
        window.addEventListener('scroll', onScroll, { passive: true })
        cleanup = () => window.removeEventListener('scroll', onScroll)
      }
    })()
    return () => cleanup?.()
  }, [])

  const handleStart = () => {
    const hasAuthSession = Boolean(firebaseAuth.currentUser) || isAuthenticated
    if (!hasAuthSession || authLoading) {
      navigate('/login?returnTo=%2Fconnect-github')
      return
    }
    navigate(hasGithub ? '/repositories' : '/connect-github')
  }

  const scrollTo = (id: string) => {
    const el = document.getElementById(id)
    if (!el) return
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 96, behavior: 'smooth' })
  }


  return (
    <>
      {/* Global rules: they must only apply while this page is mounted. */}
      <style>{`
        html.lenis, html.lenis body { height: auto; }

        *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

        body {
          font-family: 'Gabarito', -apple-system, BlinkMacSystemFont, sans-serif;
          background: var(--kv-surface); min-height: 100vh; overflow-x: hidden;
        }

        :focus-visible { outline: 2px solid var(--kv-ink); outline-offset: 2px; }

        @media (prefers-reduced-motion: reduce) {
          *, *::before, *::after { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }
        }
      `}</style>

      <header ref={headerRef} className={`k-header ${isReady ? 'ready' : ''}`}>
        <div ref={headerInnerRef} className="k-header-inner">
          <a href="/" className="k-logo" aria-label="Kavi">
            <KaviMark size={28} />
          </a>
          <nav className="k-nav" aria-label="Main navigation">
            {[['About','about'],["What's new",'new'],['How it works','how'],['Impact','impact'],['Security','trust'],['FAQ','faq']].map(([l,id]) => (
              <button key={id} type="button" className="k-nav-link font-archivo" onClick={() => scrollTo(id)}>{l}</button>
            ))}
          </nav>
          <div className="k-header-right">
            <ThemeToggle className="k-theme-btn" />
            <button onClick={handleStart} disabled={statusLoading} className="k-btn-dark font-archivo">
              Get started <ArrowRight size={14} />
            </button>
          </div>
        </div>
      </header>

      <div className="k-page">
        <a href="#main-content" className="skip-nav">Skip to main content</a>

        <main id="main-content">

          <section aria-labelledby="hero-heading" className="k-hero">
            <div className={`k-hero-card ${isReady ? 'expanded' : ''}`}>
              <ParallaxHero>
              <div className="k-hero-center">
                {/* The scene carries the visual title; the heading stays for screen readers and search. */}
                <h1 id="hero-heading" className="sr-only">KAVI: your codebase has memory now</h1>
                <button type="button" className="k-hero-new font-archivo" onClick={() => scrollTo('new')}>
                  <span className="k-hero-new-tag">New in 2.0</span>
                  Why-Lens, Guardian and Time-Travel <ArrowRight size={14} />
                </button>
              </div>
              </ParallaxHero>
            </div>
          </section>

          <MemoryWindow />

          <section id="about" aria-labelledby="about-heading" className="k-sec">
            <div className="k-inner">
              <div className="k-about-card" style={{ overflow: 'hidden', position: 'relative', minHeight: 760 }}>

                {/* ── Scattered ghost PR cards ── */}
                {[
                  { num: 88,  title: 'Refactor auth middleware',     author: 'priya',   top: '8%',  left: '3%',   rotate: '-4deg',  opacity: 0.55 },
                  { num: 91,  title: 'Add rate limiting to /api',    author: 'tom_p',   top: '18%', left: '72%',  rotate: '3deg',   opacity: 0.45 },
                  { num: 94,  title: 'Migrate DB to Postgres 15',    author: 'sarah_k', top: '55%', left: '5%',   rotate: '-2deg',  opacity: 0.50 },
                  { num: 97,  title: 'Switch to GraphQL layer',      author: 'ravi_m',  top: '70%', left: '68%',  rotate: '5deg',   opacity: 0.40 },
                  { num: 101, title: 'Add feature flags system',     author: 'marcus',  top: '5%',  left: '42%',  rotate: '2deg',   opacity: 0.35 },
                  { num: 103, title: 'Remove legacy endpoints',      author: 'priya',   top: '78%', left: '38%',  rotate: '-3deg',  opacity: 0.48 },
                  { num: 107, title: 'Add CDN caching layer',        author: 'ravi_m',  top: '40%', left: '78%',  rotate: '4deg',   opacity: 0.42 },
                  { num: 112, title: 'Deprecate v1 payments API',    author: 'tom_p',   top: '85%', left: '10%',  rotate: '-5deg',  opacity: 0.38 },
                  { num: 118, title: 'Refactor search indexing',     author: 'sarah_k', top: '32%', left: '-2%',  rotate: '3deg',   opacity: 0.52 },
                  { num: 122, title: 'Add OpenTelemetry traces',     author: 'marcus',  top: '62%', left: '55%',  rotate: '-2deg',  opacity: 0.44 },
                ].map((pr) => (
                  <div
                    key={pr.num}
                    className="k-about-ghost-card"
                    style={{
                      position: 'absolute',
                      top: pr.top,
                      left: pr.left,
                      width: 180,
                      background: 'var(--kv-surface)',
                      borderRadius: 14,
                      padding: '10px 13px',
                      opacity: pr.opacity,
                      transform: `rotate(${pr.rotate})`,
                      pointerEvents: 'none',
                      boxShadow: '0 4px 16px rgb(var(--kv-ink-rgb) / 0.10)',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 5, marginBottom: 5 }}>
                      <div style={{ width: 16, height: 16, borderRadius: 5, background: 'var(--kv-solid)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                        <svg width="9" height="9" viewBox="0 0 16 16" fill="none"><circle cx="4" cy="3" r="1.5" stroke="var(--kv-on-solid)" strokeWidth="1.4"/><circle cx="4" cy="13" r="1.5" stroke="var(--kv-on-solid)" strokeWidth="1.4"/><circle cx="12" cy="13" r="1.5" stroke="var(--kv-on-solid)" strokeWidth="1.4"/><path d="M4 4.5v7M4 11.5c2 0 5.5-.8 5.5-4" stroke="var(--kv-on-solid)" strokeWidth="1.4" strokeLinecap="round"/></svg>
                      </div>
                      <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 700, color: '#C2522B' }}>PR #{pr.num}</span>
                    </div>
                    <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 12, fontWeight: 600, color: 'var(--kv-ink)', lineHeight: 1.3, marginBottom: 5 }}>{pr.title}</p>
                    <p style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, color: 'rgb(var(--kv-ink-rgb) / 0.5)' }}>@{pr.author}</p>
                    <div style={{ marginTop: 7, height: 3, borderRadius: 9999, background: '#F0EDE8' }}>
                      <div style={{ height: 3, borderRadius: 9999, background: 'rgb(var(--kv-ink-rgb) / 0.2)', width: `${50 + (pr.num % 5) * 8}%` }} />
                    </div>
                  </div>
                ))}

                {/* Radial vignette to fade cards near centre */}
                <div style={{
                  position: 'absolute', inset: 0, pointerEvents: 'none',
                  background: 'radial-gradient(ellipse 55% 60% at 50% 50%, var(--kv-peach) 38%, transparent 75%)',
                  zIndex: 1,
                }} />

                {/* ── Centre text ── */}
                <div className="k-about-inner" ref={aboutRef as React.RefObject<HTMLDivElement>} style={{ position: 'relative', zIndex: 2 }}>
                  <h2 id="about-heading" className="k-eyebrow">Why Kavi?</h2>
                  <p className="k-body-xl font-archivo">
                    <Words text="Engineering teams make decisions in pull-request threads. But those threads disappear into noise the moment a PR is merged." />
                  </p>
                  <p className="k-body-xl font-archivo">
                    <Words text="Oddly, though, nobody built a way to query them. Until now." />
                  </p>
                  <div style={{ margin: '4px 0' }}>
                    <span style={{ display: 'inline-flex', color: 'var(--kv-ink)' }}><KaviMark size={30} /></span>
                  </div>
                  <p className="k-body-xl font-archivo">
                    <Words text="With Kavi, we're changing that." />
                  </p>
                </div>
              </div>
            </div>
          </section>

          <ScrollAssemble />

          <section aria-label="Key features" className="k-sec">
            <div className="k-inner">
              <div className="k-feat-grid" ref={featRef as React.RefObject<HTMLDivElement>}>
                <div className="k-feat-card" style={{ background: 'var(--kv-sand)' }}>
                  <div className="k-feat-text">
                    <h2 className="k-feat-h2 font-archivo">
                      {['The','antidote','to','context','rot'].map((w, i) => (
                        <span key={i} className="word inline-block">{w}</span>
                      ))}
                    </h2>
                    <p className="k-feat-p font-archivo">Kavi brings architecture decisions back to the surface — not summaries, but the actual reasoning that happened in review threads.</p>
                  </div>

                  {/* Mock PR thread */}
                  <div style={{ flex: 1, padding: '0 28px 28px', display: 'flex', flexDirection: 'column', gap: 10, overflow: 'hidden', justifyContent: 'flex-end' }}>

                    {/* PR header pill */}
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, background: 'var(--kv-surface)', borderRadius: 9999, padding: '5px 12px 5px 8px', boxShadow: '0 1px 4px rgb(var(--kv-ink-rgb) / 0.08)' }}>
                        <div style={{ width: 18, height: 18, background: '#6E5BC2', borderRadius: '50%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                          <svg width="10" height="10" viewBox="0 0 16 16" fill="none"><circle cx="4" cy="3" r="2" stroke="var(--kv-on-solid)" strokeWidth="1.5"/><circle cx="4" cy="13" r="2" stroke="var(--kv-on-solid)" strokeWidth="1.5"/><circle cx="12" cy="13" r="2" stroke="var(--kv-on-solid)" strokeWidth="1.5"/><path d="M4 5v6M4 11c2 0 6-.5 6-4" stroke="var(--kv-on-solid)" strokeWidth="1.5" strokeLinecap="round"/></svg>
                        </div>
                        <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 12, fontWeight: 600, color: 'var(--kv-ink)' }}>PR #341</span>
                        <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 12, color: 'rgb(var(--kv-ink-rgb) / 0.5)' }}>Migrate auth to JWT tokens</span>
                      </div>
                      <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 600, color: '#2D6A2D', background: '#D4EDDA', borderRadius: 9999, padding: '3px 10px' }}>Merged</span>
                    </div>

                    {/* Comment 1 */}
                    <div style={{ background: 'var(--kv-surface)', borderRadius: 16, padding: '12px 14px', boxShadow: '0 1px 4px rgb(var(--kv-ink-rgb) / 0.07)' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                        <div style={{ width: 26, height: 26, borderRadius: '50%', background: 'var(--kv-peach)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 700, color: '#C2522B', flexShrink: 0 }}>S</div>
                        <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 13, fontWeight: 600, color: 'var(--kv-ink)' }}>sarah_k</span>
                        <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 11, color: 'rgb(var(--kv-ink-rgb) / 0.4)', marginLeft: 'auto' }}>14 Mar</span>
                      </div>
                      <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, color: 'var(--kv-ink-2)', lineHeight: 1.55 }}>
                        Why are we moving away from session cookies? Concerned about token storage on mobile clients.
                      </p>
                    </div>

                    {/* Comment 2 — decision */}
                    <div style={{ background: 'var(--kv-surface)', borderRadius: 16, padding: '12px 14px', boxShadow: '0 1px 4px rgb(var(--kv-ink-rgb) / 0.07)', borderLeft: '3px solid #6E5BC2' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                        <div style={{ width: 26, height: 26, borderRadius: '50%', background: 'var(--kv-lilac)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 700, color: '#6E5BC2', flexShrink: 0 }}>R</div>
                        <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 13, fontWeight: 600, color: 'var(--kv-ink)' }}>ravi_m</span>
                        <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 11, color: 'rgb(var(--kv-ink-rgb) / 0.4)', marginLeft: 'auto' }}>14 Mar</span>
                      </div>
                      <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, color: 'var(--kv-ink-2)', lineHeight: 1.55 }}>
                        Good catch. We decided on <strong style={{ color: 'var(--kv-ink)' }}>httpOnly cookies for JWT</strong> — no JS access. The mobile SDK handles refresh automatically. Tradeoff documented in the ADR linked below.
                      </p>
                    </div>

                    {/* Comment 3 — resolution */}
                    <div style={{ background: 'var(--kv-surface)', borderRadius: 16, padding: '12px 14px', boxShadow: '0 1px 4px rgb(var(--kv-ink-rgb) / 0.07)' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                        <div style={{ width: 26, height: 26, borderRadius: '50%', background: 'var(--kv-sage)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 700, color: '#2D6A2D', flexShrink: 0 }}>T</div>
                        <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 13, fontWeight: 600, color: 'var(--kv-ink)' }}>tom_p</span>
                        <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 11, color: 'rgb(var(--kv-ink-rgb) / 0.4)', marginLeft: 'auto' }}>15 Mar</span>
                      </div>
                      <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, color: 'var(--kv-ink-2)', lineHeight: 1.55 }}>
                        Approved. This is exactly the reasoning we needed documented. ✓
                      </p>
                    </div>

                    {/* Kavi indexed badge */}
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, alignSelf: 'flex-start', background: 'rgb(var(--kv-ink-rgb) / 0.08)', borderRadius: 9999, padding: '5px 12px' }}>
                      <div style={{ width: 14, height: 14, background: 'var(--kv-solid)', borderRadius: 4, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                        <svg width="8" height="8" viewBox="0 0 10 10" fill="none"><path d="M2 5.5L4 7.5L8 3" stroke="var(--kv-on-solid)" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg>
                      </div>
                      <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 600, color: 'rgb(var(--kv-ink-rgb) / 0.6)', letterSpacing: '0.06em' }}>INDEXED BY KAVI</span>
                    </div>

                  </div>
                </div>

                <div className="k-feat-card" style={{ background: 'var(--kv-lilac)' }}>
                  <div className="k-feat-text">
                    <h2 className="k-feat-h2 font-archivo">
                      {['Ask','in','plain','language'].map((w, i) => (
                        <span key={i} className="word inline-block">{w}</span>
                      ))}
                    </h2>
                    <p className="k-feat-p font-archivo">Every response cites the pull request, the author, and the date. Fully traceable, never hallucinated.</p>
                  </div>

                  {/* Mock chat UI */}
                  <div style={{ flex: 1, padding: '0 28px 28px', display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', gap: 10, overflow: 'hidden' }}>
                    {/* User message */}
                    <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                      <div style={{
                        background: 'var(--kv-solid)', color: 'var(--kv-on-solid)',
                        borderRadius: '18px 18px 4px 18px',
                        padding: '10px 16px',
                        fontFamily: "'Archivo', sans-serif", fontSize: 14, lineHeight: 1.5,
                        maxWidth: '80%',
                        boxShadow: '0 4px 14px rgb(var(--kv-ink-rgb) / 0.18)',
                      }}>
                        Why did we switch from REST to GraphQL in the API layer?
                      </div>
                    </div>

                    {/* Assistant message */}
                    <div style={{ display: 'flex', justifyContent: 'flex-start' }}>
                      <div style={{
                        background: 'var(--kv-surface)',
                        borderRadius: '18px 18px 18px 4px',
                        padding: '14px 16px',
                        fontFamily: "'Archivo', sans-serif", fontSize: 14, lineHeight: 1.6,
                        maxWidth: '88%',
                        boxShadow: '0 2px 8px rgb(var(--kv-ink-rgb) / 0.08)',
                        display: 'flex', flexDirection: 'column', gap: 10,
                      }}>
                        <p style={{ color: 'var(--kv-ink)' }}>
                          The switch was driven by frontend over-fetching issues. PR #214 by <strong>@ravi</strong> documents that mobile clients were downloading 4× more data than needed with the REST endpoints.
                        </p>
                        {/* Citation pill */}
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                          {[['PR #214', '#E8E3F8'], ['@ravi', '#E8E3F8'], ['Mar 2024', '#E8E3F8']].map(([label, bg]) => (
                            <span key={label} style={{
                              fontFamily: "'Gabarito', sans-serif", fontSize: 12, fontWeight: 600,
                              background: bg, color: '#5B4FCF',
                              borderRadius: 9999, padding: '3px 10px',
                            }}>{label}</span>
                          ))}
                        </div>
                      </div>
                    </div>

                    {/* Second user message */}
                    <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                      <div style={{
                        background: 'var(--kv-solid)', color: 'var(--kv-on-solid)',
                        borderRadius: '18px 18px 4px 18px',
                        padding: '10px 16px',
                        fontFamily: "'Archivo', sans-serif", fontSize: 14, lineHeight: 1.5,
                        maxWidth: '72%',
                        boxShadow: '0 4px 14px rgb(var(--kv-ink-rgb) / 0.18)',
                      }}>
                        Which files were most affected?
                      </div>
                    </div>

                    {/* Typing indicator */}
                    <div style={{ display: 'flex', justifyContent: 'flex-start' }}>
                      <div style={{
                        background: 'var(--kv-surface)', borderRadius: '18px 18px 18px 4px',
                        padding: '12px 16px',
                        display: 'flex', alignItems: 'center', gap: 5,
                        boxShadow: '0 2px 8px rgb(var(--kv-ink-rgb) / 0.08)',
                      }}>
                        {[0, 0.18, 0.36].map((delay, i) => (
                          <span key={i} style={{
                            width: 7, height: 7, borderRadius: '50%',
                            background: 'rgb(var(--kv-ink-rgb) / 0.3)',
                            display: 'inline-block',
                            animation: `kavi-dot-bounce 1.1s ${delay}s ease-in-out infinite`,
                          }} />
                        ))}
                      </div>
                    </div>

                    {/* Fake input bar */}
                    <div style={{
                      display: 'flex', alignItems: 'center', gap: 10,
                      background: 'var(--kv-surface)', borderRadius: 14,
                      padding: '10px 12px 10px 16px',
                      boxShadow: '0 2px 8px rgb(var(--kv-ink-rgb) / 0.08)',
                      marginTop: 4,
                    }}>
                      <span style={{ flex: 1, fontFamily: "'Archivo', sans-serif", fontSize: 13, color: 'rgb(var(--kv-ink-rgb) / 0.35)' }}>
                        Ask about architecture, PR history…
                      </span>
                      <div style={{ width: 30, height: 30, background: 'var(--kv-solid)', borderRadius: 9, display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none">
                          <path d="M22 2L11 13" stroke="var(--kv-on-solid)" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"/>
                          <path d="M22 2L15 22L11 13L2 9L22 2Z" stroke="var(--kv-on-solid)" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"/>
                        </svg>
                      </div>
                    </div>
                  </div>

                </div>
              </div>
            </div>
          </section>

          <section id="new" aria-label="What's new in KAVI 2.0" className="k-sec">
            <div className="k-inner">
              <MemoryTimeline />
            </div>
          </section>

          <section id="how" aria-labelledby="how-heading" className="k-sec" style={{ paddingTop: 16 }}>
            <div className="k-inner">
              <div className="k-how-card">
                <div>
                  <p className="k-eyebrow" style={{ marginBottom: 16 }}>How Kavi works</p>
                  <h2 id="how-heading" className="k-how-h2 font-archivo">A flowing memory layer,<br />not a static wiki.</h2>
                  <div className="k-steps">
                    {FLOW_STEPS.map((step, i) => (
                      <div key={i} className="k-step">
                        <span className="k-step-num">0{i + 1}</span>
                        <span style={{ color: 'var(--kv-ink)', marginTop: 1 }}>{step.icon}</span>
                        <div>
                          <p className="k-step-title font-archivo">{step.title}</p>
                          <p className="k-step-body font-archivo">{step.body}</p>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 12, width: '100%' }}>

                  {/* Step 1 — Repos connected */}
                  <div style={{ background: 'var(--kv-surface)', borderRadius: 18, padding: '14px 16px', boxShadow: '0 2px 8px rgb(var(--kv-ink-rgb) / 0.07)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <div style={{ width: 28, height: 28, background: 'var(--kv-solid)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                          <svg width="14" height="14" viewBox="0 0 16 16" fill="none"><circle cx="4" cy="3" r="1.5" stroke="var(--kv-on-solid)" strokeWidth="1.3"/><circle cx="4" cy="13" r="1.5" stroke="var(--kv-on-solid)" strokeWidth="1.3"/><circle cx="12" cy="13" r="1.5" stroke="var(--kv-on-solid)" strokeWidth="1.3"/><path d="M4 4.5v7M4 11.5c2 0 5.5-.8 5.5-4" stroke="var(--kv-on-solid)" strokeWidth="1.3" strokeLinecap="round"/></svg>
                        </div>
                        <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, fontWeight: 600, color: 'var(--kv-ink)' }}>Repositories connected</span>
                      </div>
                      <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 600, color: '#2D6A2D', background: '#D4EDDA', borderRadius: 9999, padding: '3px 10px' }}>✓ Live</span>
                    </div>
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      {['api-service', 'frontend', 'auth-core'].map((repo) => (
                        <span key={repo} style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 500, color: 'rgb(var(--kv-ink-rgb) / 0.6)', background: 'var(--kv-mist)', borderRadius: 9999, padding: '3px 10px', border: '1px solid var(--kv-line)' }}>{repo}</span>
                      ))}
                    </div>
                  </div>

                  {/* Step 2 — Indexing progress */}
                  <div style={{ background: 'var(--kv-surface)', borderRadius: 18, padding: '14px 16px', boxShadow: '0 2px 8px rgb(var(--kv-ink-rgb) / 0.07)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <div style={{ width: 28, height: 28, background: 'var(--kv-solid)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                          <svg width="14" height="14" viewBox="0 0 16 16" fill="none"><rect x="2" y="2" width="12" height="12" rx="2" stroke="var(--kv-on-solid)" strokeWidth="1.3"/><path d="M5 8h6M5 5.5h3M5 10.5h4" stroke="var(--kv-on-solid)" strokeWidth="1.3" strokeLinecap="round"/></svg>
                        </div>
                        <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, fontWeight: 600, color: 'var(--kv-ink)' }}>Decision memory indexed</span>
                      </div>
                      <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 600, color: 'var(--kv-ink)' }}>1,842 PRs</span>
                    </div>
                    {/* Progress bars */}
                    {[['Intent & summaries', '94%'], ['File-level impact', '88%'], ['Architecture context', '76%']].map(([label, pct]) => (
                      <div key={label as string} style={{ marginBottom: 7 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 3 }}>
                          <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, color: 'rgb(var(--kv-ink-rgb) / 0.5)' }}>{label}</span>
                          <span style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 600, color: 'rgb(var(--kv-ink-rgb) / 0.5)' }}>{pct}</span>
                        </div>
                        <div style={{ height: 5, borderRadius: 9999, background: 'var(--kv-mist)' }}>
                          <div style={{ height: 5, borderRadius: 9999, background: 'var(--kv-solid)', width: pct as string, opacity: 0.75 }} />
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Step 3 — Query result */}
                  <div style={{ background: 'var(--kv-surface)', borderRadius: 18, padding: '14px 16px', boxShadow: '0 2px 8px rgb(var(--kv-ink-rgb) / 0.07)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
                      <div style={{ width: 28, height: 28, background: 'var(--kv-solid)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                        <svg width="14" height="14" viewBox="0 0 16 16" fill="none"><path d="M2 4h12M2 8h8M2 12h5" stroke="var(--kv-on-solid)" strokeWidth="1.3" strokeLinecap="round"/></svg>
                      </div>
                      <span style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, fontWeight: 600, color: 'var(--kv-ink)' }}>Grounded answer</span>
                    </div>
                    <div style={{ background: 'var(--kv-mist)', borderRadius: 10, padding: '8px 12px', marginBottom: 8 }}>
                      <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 12, color: 'rgb(var(--kv-ink-rgb) / 0.5)', marginBottom: 2 }}>Query</p>
                      <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 13, color: 'var(--kv-ink)', fontWeight: 500 }}>Why was the rate limiter added to /checkout?</p>
                    </div>
                    <p style={{ fontFamily: "'Archivo', sans-serif", fontSize: 12, color: 'var(--kv-ink-2)', lineHeight: 1.55, marginBottom: 8 }}>
                      Added in PR #189 after a payment spike caused 3rd-party timeouts. Decision by <strong style={{ color: 'var(--kv-ink)' }}>@priya</strong>.
                    </p>
                    <div style={{ display: 'flex', gap: 5 }}>
                      {['PR #189', '@priya', 'Nov 2023'].map((tag) => (
                        <span key={tag} style={{ fontFamily: "'Gabarito', sans-serif", fontSize: 11, fontWeight: 600, background: 'var(--kv-sand)', color: '#6B5A3E', borderRadius: 9999, padding: '3px 9px' }}>{tag}</span>
                      ))}
                    </div>
                  </div>

                </div>
              </div>
            </div>
          </section>

          <section id="impact" aria-labelledby="impact-heading" className="k-sec" style={{ paddingTop: 16 }}>
            <div className="k-inner">
              <div className="k-out-card" ref={outRef as React.RefObject<HTMLDivElement>}>
                <p className="k-eyebrow" style={{ marginBottom: 12 }}>Impact moments</p>
                <h2 id="impact-heading" className="k-sec-h2 font-archivo">
                  <Words text="Where teams feel Kavi immediately." />
                </h2>
                <ol style={{ listStyle: 'none', padding: 0, marginTop: 16 }}>
                  {OUTCOMES.map(item => (
                    <li key={item.id} className="k-out-item">
                      <span className="k-out-num font-archivo">{item.id}</span>
                      <div>
                        <p className="k-out-title font-archivo">{item.title}</p>
                        <p className="k-out-body font-archivo">{item.body}</p>
                      </div>
                      <span className="k-out-tag">{item.tag}</span>
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          </section>

          <section id="trust" aria-labelledby="trust-heading" className="k-sec" style={{ paddingTop: 16 }}>
            <div className="k-inner">
              <div className="k-trust-card">
                <div className="k-trust-header">
                  <p className="k-eyebrow" style={{ marginBottom: 12 }}>Trust & security</p>
                  <h2 id="trust-heading" className="k-sec-h2 font-archivo" style={{ fontSize: 'clamp(28px, 3.5vw, 48px)' }}>
                    Production-ready by design.
                  </h2>
                </div>
                <div className="k-trust-grid">
                  {TRUST.map(item => (
                    <div key={item.title} className="k-trust-item">
                      <div className="k-trust-icon">{item.icon}</div>
                      <p className="k-trust-title font-archivo">{item.title}</p>
                      <p className="k-trust-body font-archivo">{item.body}</p>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </section>

          <section aria-labelledby="reviews-heading" className="k-sec" style={{ paddingTop: 16 }}>
            <div className="k-inner">
              <div className="k-testi-card">
                <div className="k-testi-header">
                  <p className="k-eyebrow">Love from engineering teams</p>
                  <h2 id="reviews-heading" className="k-sec-h2 font-archivo">What engineers are saying</h2>
                </div>
                <div className="k-testi-grid">
                  {TESTIMONIALS.map(t => (
                    <div key={t.author} className="k-testi-item">
                      <p className="k-testi-q font-archivo">"{t.quote}"</p>
                      <p className="k-testi-author font-archivo">{t.author}</p>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </section>

          <section aria-label="Get started" className="k-sec" style={{ paddingTop: 16 }}>
            <div className="k-inner">
              <div className="k-cta-card">
                <div>
                  <h2 className="k-cta-h2 font-archivo">Turn PR history into<br />engineering memory.</h2>
                </div>
                <div>
                  <button onClick={handleStart} className="k-btn-white font-archivo">Launch Kavi <ArrowRight size={14}/></button>
                </div>
              </div>
            </div>
          </section>

          <section id="faq" aria-labelledby="faq-heading" className="k-sec" style={{ paddingTop: 16 }}>
            <div className="k-inner">
              <div className="k-faq-card">
                <div className="k-faq-header">
                  <p className="k-eyebrow">FAQ</p>
                  <h2 id="faq-heading" className="k-sec-h2 font-archivo">Frequently asked questions</h2>
                </div>
                <div>
                  {FAQ_ITEMS.map(item => <FAQItem key={item.q} q={item.q} a={item.a} />)}
                </div>
              </div>
            </div>
          </section>

        </main>

        <div className="k-footer-frame" ref={footerRef}>
          <KaviFooter onStart={handleStart} onAnchor={scrollTo} onRoute={(path) => navigate(path)} />
        </div>

      </div>
    </>
  )
}
