/* Signature components: a leave request is a "ticket" - dates read like a route on a
   departure board, and the approval chain is a set of legs that light up as they clear. */
import clsx from 'clsx'
import {
  Ban,
  CalendarRange,
  Flag,
  CheckCircle2,
  CircleDot,
  Clock3,
  MessageCircleQuestion,
  Paperclip,
  Plane,
  Sparkles,
  XCircle,
} from 'lucide-react'
import type { LeaveDetail, LeaveStatus, LeaveSummary } from '../api/client'

export const STATUS: Record<
  LeaveStatus,
  { label: string; short: string; cls: string; icon: typeof Clock3 }
> = {
  PENDING_MANAGER: { label: 'Awaiting manager', short: 'Manager', cls: 'bg-awaiting-wash text-awaiting', icon: Clock3 },
  PENDING_HOD: { label: 'Awaiting HOD', short: 'HOD', cls: 'bg-review-wash text-review', icon: Clock3 },
  INFO_REQUESTED: { label: 'Info requested', short: 'Info', cls: 'bg-asked-wash text-asked', icon: MessageCircleQuestion },
  APPROVED: { label: 'Approved', short: 'Approved', cls: 'bg-granted-wash text-granted', icon: CheckCircle2 },
  REJECTED: { label: 'Rejected', short: 'Rejected', cls: 'bg-declined-wash text-declined', icon: XCircle },
  CANCELLED: { label: 'Withdrawn', short: 'Withdrawn', cls: 'bg-closed-wash text-closed', icon: Ban },
}

export function StatusBadge({ status, className }: { status: LeaveStatus; className?: string }) {
  const s = STATUS[status]
  const Icon = s.icon
  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-semibold whitespace-nowrap',
        s.cls,
        className,
      )}
    >
      <Icon className="size-3.5" aria-hidden />
      {s.label}
    </span>
  )
}

const fmt = (iso: string) =>
  new Date(iso + 'T00:00:00').toLocaleDateString('en-GB', { day: '2-digit', month: 'short' }).toUpperCase()
const weekday = (iso: string) =>
  new Date(iso + 'T00:00:00').toLocaleDateString('en-GB', { weekday: 'short' })

/** "12 NOV → 16 NOV" in departure-board mono, with weekdays beneath. */
export function DateRoute({ from, to, size = 'md' }: { from: string; to: string; size?: 'md' | 'lg' }) {
  const big = size === 'lg'
  return (
    <div className="flex items-center gap-2.5">
      <div>
        <div className={clsx('font-mono font-semibold tracking-tight whitespace-nowrap text-ink tnum', big ? 'text-[22px]' : 'text-[15px]')}>
          {fmt(from)}
        </div>
        <div className="text-[11px] text-ink-3">{weekday(from)}</div>
      </div>
      {from !== to && (
        <>
          <div className="flex items-center gap-1 self-start pt-[0.45em] text-ink-4" aria-label="to">
            <span className={clsx('h-px bg-current', big ? 'w-8' : 'w-4')} />
            <Plane className={clsx(big ? 'size-4' : 'size-3')} aria-hidden />
          </div>
          <div>
            <div className={clsx('font-mono font-semibold tracking-tight whitespace-nowrap text-ink tnum', big ? 'text-[22px]' : 'text-[15px]')}>
              {fmt(to)}
            </div>
            <div className="text-[11px] text-ink-3">{weekday(to)}</div>
          </div>
        </>
      )}
    </div>
  )
}

/** Approval chain as legs of a route. Each leg: pending (outline), granted (green), etc. */
export function ApprovalLegs({ leave }: { leave: LeaveDetail }) {
  return (
    <ol className="flex flex-col gap-2.5 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-1 sm:gap-y-2">
      <li className="flex items-center gap-2 text-[13px] font-semibold text-ink">
        <span className="grid size-6 place-items-center rounded-full bg-ink text-[11px] text-white">
          <CircleDot className="size-3.5" aria-hidden />
        </span>
        Applied
      </li>
      {leave.steps.map((s) => {
        const tone =
          s.decision === 'APPROVED'
            ? 'bg-granted text-white'
            : s.decision === 'REJECTED'
              ? 'bg-declined text-white'
              : s.decision === 'INFO_REQUESTED'
                ? 'bg-asked text-white'
                : s.decision === 'SKIPPED'
                  ? 'bg-closed-wash text-closed'
                  : leave.currentLevel === s.level
                    ? 'bg-awaiting-wash text-awaiting ring-2 ring-awaiting/30'
                    : 'bg-inset text-ink-3'
        const role = s.approverRole === 'HR_ADMIN' ? 'HR' : s.approverRole === 'HOD' ? 'HOD' : 'Manager'
        return (
          <li key={s.level} className="flex items-center gap-1">
            <span className="mx-1 hidden h-px w-8 bg-rule-strong sm:block" aria-hidden />
            <span key={s.decision} className={clsx('settle grid size-6 place-items-center rounded-full text-[11px] font-bold', tone)}>
              {s.level}
            </span>
            <span className="ml-1 text-[13px] leading-tight">
              <span className="font-semibold text-ink">{s.approverName}</span>
              <span className="block text-[11px] text-ink-3">
                {s.actedByName ? `by ${s.actedByName} (delegate) · ` : ''}{role} · {s.decision === 'PENDING' ? (leave.currentLevel === s.level ? 'now' : 'next') : s.decision.toLowerCase().replace('_', ' ')}
              </span>
            </span>
          </li>
        )
      })}
    </ol>
  )
}

/** One row on the board. */
export function LeaveRow({
  leave,
  onOpen,
  showEmployee,
}: {
  leave: LeaveSummary
  onOpen: () => void
  showEmployee?: boolean
}) {
  return (
    <button
      onClick={onOpen}
      className="group grid w-full grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 px-4 py-3.5 text-left transition-colors duration-150 hover:bg-inset/60 focus-visible:bg-inset focus-visible:outline-none sm:grid-cols-[minmax(150px,auto)_1fr_auto] sm:px-5"
    >
      <DateRoute from={leave.fromDate} to={leave.toDate} />
      <div className="col-span-2 min-w-0 sm:col-span-1">
        {showEmployee && (
          <div className="truncate text-[14px] font-semibold text-ink" title={leave.employeeName}>
            {leave.employeeName}
            {leave.department && <span className="font-normal text-ink-3"> · {leave.department}</span>}
          </div>
        )}
        <div title={leave.reason} className={clsx('truncate', showEmployee ? 'text-[13px] text-ink-2' : 'text-[14px] text-ink')}>
          {leave.reason}
        </div>
        <div className="mt-0.5 flex items-center gap-3 text-[12px] text-ink-3">
          <span className="tnum font-mono">#{String(leave.id).padStart(4, '0')}</span>
          <span className="tnum whitespace-nowrap">
            {leave.totalDays} {leave.totalDays === 1 ? 'day' : 'days'}
          </span>
          {leave.attachmentCount > 0 && (
            <span className="inline-flex items-center gap-1">
              <Paperclip className="size-3" aria-hidden />
              {leave.attachmentCount}
            </span>
          )}
          {leave.blackoutName && (
            <span className="inline-flex items-center gap-1 text-review" title={leave.blackoutName}>
              <CalendarRange className="size-3" aria-hidden /> blackout
            </span>
          )}
          {leave.flaggedDocuments > 0 && (
            <span className="inline-flex items-center gap-1 font-semibold text-declined">
              <Flag className="size-3" aria-hidden /> doc flagged
            </span>
          )}
          {leave.channel === 'assistant' && (
            <span className="inline-flex items-center gap-1 text-accent-deep">
              <Sparkles className="size-3" aria-hidden /> via assistant
            </span>
          )}
        </div>
      </div>
      <StatusBadge status={leave.status} className="row-start-1 col-start-2 justify-self-end sm:col-start-3" />
    </button>
  )
}
