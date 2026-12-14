import { History, LayoutDashboard, LogOut, MessageCircle, Plus, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { matchPath, NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError, errorMessage, type Account, type ChatSummary, type Quota } from './api'
import { ChatPage } from './ChatPage'
import { Dashboard } from './Dashboard'
import { Brand, Modal, readableDate } from './ui'

export type StudentAccess = <T>(path: string, options?: RequestInit) => Promise<T>

interface StudentProps {
  account: Account
  onExpired: () => void
  onSignOut: () => void
  signingOut: boolean
  signOutError: string
}

export function StudentApp({ account, onExpired, onSignOut, signingOut, signOutError }: StudentProps) {
  const [history, setHistory] = useState<ChatSummary[]>([])
  const [historyError, setHistoryError] = useState('')
  const [historyLoading, setHistoryLoading] = useState(true)
  const [quota, setQuota] = useState<Quota>()
  const [quotaBlocked, setQuotaBlocked] = useState(false)
  const [revision, setRevision] = useState(0)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [removeTarget, setRemoveTarget] = useState<ChatSummary>()
  const [removing, setRemoving] = useState(false)
  const [removeError, setRemoveError] = useState('')
  const location = useLocation()
  const navigate = useNavigate()
  const quotaReached = quotaBlocked || (quota !== undefined && quota.remaining <= 0)
  const refreshData = useCallback(() => setRevision((value) => value + 1), [])
  const access = useCallback<StudentAccess>(async (path, options) => {
    try {
      return await api(path, options)
    } catch (error) {
      if (!options?.signal?.aborted && error instanceof ApiError && error.status === 401) onExpired()
      throw error
    }
  }, [onExpired])

  useEffect(() => {
    window.addEventListener('focus', refreshData)
    return () => window.removeEventListener('focus', refreshData)
  }, [refreshData])

  useEffect(() => {
    const controller = new AbortController()
    const options = { signal: controller.signal }
    access<{ chats: ChatSummary[] }>('/student/chats', options).then(({ chats }) => {
      if (!options.signal.aborted) {
        setHistory(chats)
        setHistoryError('')
      }
    }).catch((error) => {
      if (!options.signal.aborted) setHistoryError(errorMessage(error, 'Could not load chat history.'))
    }).finally(() => {
      if (!options.signal.aborted) setHistoryLoading(false)
    })

    access<Quota>('/daily-quota', options).then((next) => {
      if (!options.signal.aborted) {
        setQuota(next)
        setQuotaBlocked(false)
      }
    }).catch(() => {
      if (!options.signal.aborted) setQuota(undefined)
    })
    return () => controller.abort()
  }, [access, location.pathname, revision])

  function newChat(prompt?: string) {
    setHistoryOpen(false)
    navigate('/chat', { state: { newChat: true, prompt } })
  }

  async function removeChat() {
    if (!removeTarget || removing) return
    setRemoving(true)
    setRemoveError('')
    try {
      await access(`/student/chats/${encodeURIComponent(removeTarget.session_id)}`, { method: 'DELETE' })
      setHistory((chats) => chats.filter((chat) => chat.session_id !== removeTarget.session_id))
      setRemoveTarget(undefined)
      if (matchPath('/chat/:sessionId', location.pathname)?.params.sessionId === removeTarget.session_id) {
        navigate('/chat', { replace: true })
      }
      refreshData()
    } catch (error) {
      setRemoveError(errorMessage(error, 'Could not remove this chat. Try again.'))
    } finally {
      setRemoving(false)
    }
  }

  function historyList() {
    return (
      <>
        {historyError && (
          <div className="history-error" role="alert">
            <p>{historyError}</p>
            <button type="button" className="text-button" onClick={refreshData}>Retry</button>
          </div>
        )}
        {!history.length && !historyError && <p className="history-empty">{historyLoading ? 'Loading chats…' : 'No conversations yet.'}</p>}
        <ul aria-label="Chat history" className="history-list">
          {history.map((chat) => (
            <li key={chat.session_id}>
              <NavLink to={`/chat/${encodeURIComponent(chat.session_id)}`} title={chat.title} onClick={() => setHistoryOpen(false)}>
                <MessageCircle size={15} aria-hidden="true" />
                <span><strong>{chat.title}</strong><small>{readableDate(chat.updated_at, false)}</small></span>
              </NavLink>
              <button type="button" className="icon-button history-remove" aria-label={`Remove chat: ${chat.title}`} title="Remove chat" onClick={() => {
                setHistoryOpen(false)
                setRemoveError('')
                setRemoveTarget(chat)
              }}><Trash2 size={16} aria-hidden="true" /></button>
            </li>
          ))}
        </ul>
      </>
    )
  }

  const onChat = location.pathname.startsWith('/chat')

  return (
    <div className="student-layout">
      <aside className="student-sidebar" aria-label="Student workspace">
        <Brand />
        <button type="button" className="button button-primary new-chat" onClick={() => newChat()}><Plus size={18} /> New chat</button>
        <nav aria-label="Student pages">
          <NavLink end to="/"><LayoutDashboard size={18} /> Dashboard</NavLink>
          <NavLink to="/chat"><MessageCircle size={18} /> Chat</NavLink>
        </nav>
        <div className="history-section">
          <h2><History size={15} /> Chat history</h2>
          {historyList()}
        </div>
        <div className="student-profile">
          <span className="avatar" aria-hidden="true">{account.name.trim().slice(0, 1).toUpperCase() || 'S'}</span>
          <div className="profile-name"><strong>{account.name}</strong><span>{account.username}</span></div>
          <button type="button" className="icon-button" aria-label="Sign out" title="Sign out" onClick={onSignOut} disabled={signingOut}><LogOut size={18} /></button>
        </div>
      </aside>
      <div className="student-workspace">
        <header className="student-topbar">
          <span className="desktop-page-name">{onChat ? 'Chat' : 'Dashboard'}</span>
          <div className="mobile-brand"><Brand /></div>
          <div className="topbar-actions">
            <button type="button" className="icon-button mobile-only" aria-label="Chat history" title="Chat history" onClick={() => setHistoryOpen(true)}><History size={20} /></button>
            <div className="quota" aria-label={quota ? `${quota.remaining} of ${quota.max_quota} daily questions remaining` : 'Daily question quota unavailable'}>
              <span className={`quota-dot${quotaReached ? ' quota-dot-empty' : ''}`} aria-hidden="true" />
              {quotaReached ? 'Daily limit reached' : quota ? `${quota.remaining} of ${quota.max_quota} left today` : 'Quota unavailable'}
            </div>
          </div>
        </header>
        {signOutError && <p className="error-box shell-error" role="alert">{signOutError}</p>}
        <Routes>
          <Route index element={<Dashboard account={account} access={access} onAsk={newChat} quotaReached={quotaReached} />} />
          <Route path="/chat/:sessionId?" element={<ChatPage access={access} onExpired={onExpired} quotaReached={quotaReached} onQuotaReached={() => setQuotaBlocked(true)} refreshData={refreshData} />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        <nav className="mobile-nav" aria-label="Student pages">
          <NavLink end to="/"><LayoutDashboard size={19} /> Dashboard</NavLink>
          <NavLink to="/chat"><MessageCircle size={19} /> Chat</NavLink>
          <button type="button" onClick={() => newChat()}><Plus size={20} /> New chat</button>
        </nav>
      </div>
      {historyOpen && (
        <Modal title="Chat history" className="history-modal" onClose={() => setHistoryOpen(false)}>
          {historyList()}
          <div className="mobile-profile">
            <span><strong>{account.name}</strong><small>{account.username}</small></span>
            <button className="button button-secondary" type="button" onClick={onSignOut} disabled={signingOut}><LogOut size={16} /> Sign out</button>
            {signOutError && <p className="error-box" role="alert">{signOutError}</p>}
          </div>
        </Modal>
      )}
      {removeTarget && (
        <Modal title="Remove this chat?" onClose={() => { if (!removing) setRemoveTarget(undefined) }}>
          <p className="modal-chat-title">{removeTarget.title}</p>
          <p className="muted">This conversation will disappear from your history. The college keeps a separate, restricted audit record.</p>
          {removeError && <p className="error-box mt-4" role="alert">{removeError}</p>}
          <div className="modal-actions">
            <button type="button" className="button button-secondary" onClick={() => setRemoveTarget(undefined)} disabled={removing}>Cancel</button>
            <button type="button" className="button button-danger" onClick={removeChat} disabled={removing}>{removing ? 'Removing…' : 'Remove chat'}</button>
          </div>
        </Modal>
      )}
    </div>
  )
}
