import { Suspense, lazy, useCallback, useEffect, useState, type FormEvent } from 'react'
import { ArrowRight, Eye, EyeOff, LogOut } from 'lucide-react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { api, ApiError, errorMessage, type Account } from './api'
import { StudentApp } from './StudentApp'
import { Brand } from './ui'

const AdminApp = lazy(() => import('./admin/AdminApp'))

function Login({ onLogin, expired }: { onLogin: (account: Account) => void; expired: boolean }) {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [passwordVisible, setPasswordVisible] = useState(false)

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    const fields = new FormData(event.currentTarget)
    setError('')
    setPending(true)
    try {
      const account = await api<Account>('/auth/login', {
        method: 'POST',
        body: JSON.stringify({
          username: String(fields.get('username')).trim(),
          password: fields.get('password'),
        }),
      })
      onLogin(account)
    } catch (cause) {
      setError(errorMessage(cause, 'Could not connect. Try signing in again.'))
    } finally {
      setPending(false)
    }
  }

  return (
    <main className="login-layout">
      <section className="login-banner">
        <Brand />
        <div className="login-banner-copy">
          <h1>Your campus,<br />one question away.</h1>
          <p>Class schedules, exam seating and official notices in one place.</p>
        </div>
        <div className="login-pattern" aria-hidden="true" />
      </section>
      <section className="login-panel" aria-labelledby="sign-in-title">
        <form className="login-form" onSubmit={signIn}>
          <h2 id="sign-in-title">Sign in to EduRAG</h2>
          <p className="muted mb-7">Use your college roll number or admin username.</p>
          {expired && <p className="notice mb-5" role="status">Your session expired. Sign in again to continue.</p>}
          <label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} required />
          <label htmlFor="password">Password</label>
          <div className="password-field">
            <input id="password" name="password" type={passwordVisible ? 'text' : 'password'} autoComplete="current-password" required />
            <button type="button" className="icon-button" aria-label={passwordVisible ? 'Hide password' : 'Show password'} onClick={() => setPasswordVisible(!passwordVisible)}>
              {passwordVisible ? <EyeOff size={18} /> : <Eye size={18} />}
            </button>
          </div>
          {error && <p className="error-box mt-4" role="alert">{error}</p>}
          <button className="button button-primary mt-6 w-full" type="submit" disabled={pending}>
            {pending ? 'Signing in…' : 'Sign in'} <ArrowRight size={17} aria-hidden="true" />
          </button>
        </form>
      </section>
    </main>
  )
}

export function App() {
  const [account, setAccount] = useState<Account | null>(null)
  const [checking, setChecking] = useState(true)
  const [checkError, setCheckError] = useState('')
  const [checkAttempt, setCheckAttempt] = useState(0)
  const [expired, setExpired] = useState(false)
  const [signingOut, setSigningOut] = useState(false)
  const [signOutError, setSignOutError] = useState('')
  const location = useLocation()

  useEffect(() => {
    const controller = new AbortController()
    api<Account>('/auth/me', { signal: controller.signal })
      .then(setAccount)
      .catch((error) => {
        if (!controller.signal.aborted && !(error instanceof ApiError && error.status === 401)) {
          setCheckError(errorMessage(error, 'Could not connect to EduRAG.'))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setChecking(false)
      })
    return () => controller.abort()
  }, [checkAttempt])

  const expireSession = useCallback(() => {
    setExpired(true)
    setSignOutError('')
    setAccount(null)
  }, [])

  useEffect(() => {
    if (!account) return
    let controller: AbortController | undefined
    function checkSession() {
      controller?.abort()
      const request = new AbortController()
      controller = request
      api<Account>('/auth/me', { signal: request.signal }).then((current) => {
        if (!request.signal.aborted && (current.id !== account?.id || current.role !== account?.role)) {
          setAccount(current)
        }
      }).catch((error) => {
        if (!request.signal.aborted && error instanceof ApiError && error.status === 401) expireSession()
      })
    }
    window.addEventListener('focus', checkSession)
    return () => {
      window.removeEventListener('focus', checkSession)
      controller?.abort()
    }
  }, [account, expireSession])

  async function signOut() {
    if (signingOut) return
    setSignOutError('')
    setSigningOut(true)
    try {
      await api('/auth/logout', { method: 'POST' })
      setAccount(null)
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) setAccount(null)
      else setSignOutError(errorMessage(error, 'Could not sign out. Try again.'))
    } finally {
      setSigningOut(false)
    }
  }

  if (checking) return <main className="app-status" role="status"><Brand /><p>Checking your session…</p></main>
  if (checkError) return (
    <main className="app-status">
      <Brand />
      <p role="alert">{checkError}</p>
      <button className="button button-secondary" onClick={() => {
        setCheckError('')
        setChecking(true)
        setCheckAttempt(checkAttempt + 1)
      }}>Try again</button>
    </main>
  )

  if (!account) {
    if (location.pathname !== '/login') return <Navigate to="/login" replace />
    return <Login expired={expired} onLogin={(next) => { setExpired(false); setAccount(next) }} />
  }

  if (account.role === 'admin') {
    return (
      <Routes>
        <Route path="/admin/*" element={
          <>
            <header className="admin-shell-bar">
              <Brand />
              <div className="flex items-center gap-3">
                <span className="admin-account">{account.name}</span>
                <button className="button button-secondary" onClick={signOut} disabled={signingOut}><LogOut size={16} /> {signingOut ? 'Signing out…' : 'Sign out'}</button>
              </div>
            </header>
            {signOutError && <p className="error-box m-4" role="alert">{signOutError}</p>}
            <Suspense fallback={<main className="app-status" role="status">Loading the admin workspace…</main>}><AdminApp /></Suspense>
          </>
        } />
        <Route path="*" element={<Navigate to="/admin" replace />} />
      </Routes>
    )
  }

  return <StudentApp key={account.id} account={account} onExpired={expireSession} onSignOut={signOut} signingOut={signingOut} signOutError={signOutError} />
}
