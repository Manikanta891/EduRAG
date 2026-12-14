import { BadgeCheck, CalendarDays, Clock, MapPin, NotebookTabs } from 'lucide-react'
import { useId, useState } from 'react'
import type { SeatData, Timetable } from './api'
import { readableDate } from './ui'

export function SeatCards({ data }: { data: SeatData }) {
  if (data.status !== 'assigned') {
    return (
      <div className="record-empty">
        <span className="record-icon"><MapPin size={17} /></span>
        <div>
          <h4>{data.status === 'exam_scheduled' ? 'Exam scheduled' : 'No published seat'}</h4>
          <p>{data.status === 'exam_scheduled' ? 'An exam is scheduled for your cohort. Your seat assignment is pending publication.' : 'There is no published exam seat for your account.'}</p>
        </div>
      </div>
    )
  }

  return (
    <div className="record-stack">
      {data.seats.map((seat, index) => (
        <article className="seat-card" key={`${seat.exam_date}-${seat.course_code}-${seat.desk_id}-${index}`}>
          <div className="seat-card-heading">
            <span className="record-icon"><MapPin size={18} /></span>
            <div>
              <h4>{seat.exam_name}</h4>
              <p>{[seat.course_code, readableDate(seat.exam_date)].filter(Boolean).join(' · ')}</p>
            </div>
            <span className="verified"><BadgeCheck size={15} /> Verified</span>
          </div>
          <dl className="seat-details">
            <div><dt>Room</dt><dd>{seat.hall_room_number}</dd></div>
            <div><dt>Desk</dt><dd>{seat.desk_id}</dd></div>
            {seat.block_name && <div><dt>Block</dt><dd>{seat.block_name}</dd></div>}
            {seat.reporting_time && <div><dt>Report at</dt><dd>{seat.reporting_time}</dd></div>}
          </dl>
        </article>
      ))}
    </div>
  )
}

const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

export function TimetableCard({ data }: { data: Timetable }) {
  const [selected, setSelected] = useState('')
  const day = selected || data.today
  const pickerId = useId()
  const classes = data.classes.filter((period) => period.day_of_week.toLowerCase() === day.toLowerCase())
  return (
    <div className="timetable-card">
      <div className="timetable-toolbar">
        <span className="verified"><BadgeCheck size={15} /> Verified</span>
        <div className="day-picker">
          <label htmlFor={pickerId}>Day</label>
          <select id={pickerId} value={day} onChange={(event) => setSelected(event.target.value)}>
            {days.map((option) => <option key={option} value={option}>{option}{option === data.today ? ' (today)' : ''}</option>)}
          </select>
        </div>
      </div>
      {classes.length ? (
        <ul className="period-list">
          {classes.map((period, index) => (
            <li key={`${period.period_slot}-${period.course_code}-${index}`}>
              <span className="period-course"><NotebookTabs size={16} /> {period.course_title ? `${period.course_code} · ${period.course_title}` : period.course_code}</span>
              <span className="period-time"><Clock size={14} /> {period.period_slot}</span>
              {period.room_number && <span className="period-room"><MapPin size={14} /> {period.room_number}</span>}
              {(period.faculty_name || period.faculty_id) && <span className="period-faculty">{period.faculty_name ?? `Faculty ${period.faculty_id}`}</span>}
            </li>
          ))}
        </ul>
      ) : <p className="timetable-empty"><CalendarDays size={17} /> No classes scheduled for {day}.</p>}
    </div>
  )
}
