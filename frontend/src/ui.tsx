import { BookOpen, X } from 'lucide-react'
import { useEffect, useRef, type ReactNode } from 'react'

export function Brand() {
  return <span className="brand"><span className="brand-mark"><BookOpen size={19} aria-hidden="true" /></span>EduRAG</span>
}

export function readableDate(value: string, withYear = true) {
  const date = new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T00:00:00Z` : value)
  if (!Number.isFinite(date.getTime())) return value
  return new Intl.DateTimeFormat('en-IN', {
    day: 'numeric', month: 'short', year: withYear ? 'numeric' : undefined, timeZone: 'Asia/Kolkata',
  }).format(date)
}

export function Modal({ title, children, onClose, className = '' }: {
  title: string
  children: ReactNode
  onClose: () => void
  className?: string
}) {
  const ref = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  return (
    <dialog ref={ref} className={`modal ${className}`} aria-label={title} onCancel={(event) => {
      event.preventDefault()
      onClose()
    }} onClick={(event) => {
      if (event.currentTarget === event.target) onClose()
    }}>
      <div className="modal-body">
        <div className="modal-heading">
          <h2>{title}</h2>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}><X size={19} /></button>
        </div>
        {children}
      </div>
    </dialog>
  )
}
