import clsx from 'clsx'
import { Check, Copy, Mail, Pencil, Plus, UserRound, X } from 'lucide-react'
import { useMemo, useState } from 'react'
import { toast } from 'sonner'
import type { Person, Role } from '../api/client'
import {
  useAddPerson,
  useDepartments,
  usePeople,
  useResendInvitation,
  useUpdatePerson,
} from '../api/hooks'
import { useAuth } from '../auth'
import { Button, ConfirmButton, Empty, ErrorNote, FieldError, Label, Skeleton } from './ui'

const ROLES: { value: Role; label: string; hint: string }[] = [
  { value: 'EMPLOYEE', label: 'Employee', hint: 'Applies for leave.' },
  { value: 'MANAGER', label: 'Manager', hint: 'First approval for their reports.' },
  { value: 'HOD', label: 'Department head', hint: 'Second approval for their department.' },
  { value: 'HR_ADMIN', label: 'HR administrator', hint: 'Full access, including this page.' },
]
const ROLE_LABEL: Record<Role, string> = {
  EMPLOYEE: 'Employee',
  MANAGER: 'Manager',
  HOD: 'Dept head',
  HR_ADMIN: 'HR',
}

export function PeoplePanel() {
  const people = usePeople()
  const departments = useDepartments()
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState<Person | null>(null)
  const [query, setQuery] = useState('')

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return people.data ?? []
    return (people.data ?? []).filter((p) =>
      [p.name, p.email, p.title, p.department].some((v) => v?.toLowerCase().includes(q)),
    )
  }, [people.data, query])

  if (people.isLoading) return <Skeleton rows={5} />
  if (people.error) return <ErrorNote error={people.error} />

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 border-b border-rule px-4 py-3">
        <input
          className="field max-w-[260px] flex-1"
          placeholder="Search people"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search people"
        />
        <span className="text-[13px] text-ink-3 tnum">
          {shown.length} of {people.data?.length ?? 0}
        </span>
        <Button className="ml-auto" variant="primary" onClick={() => { setEditing(null); setAdding(true) }}>
          <Plus className="size-4" aria-hidden /> Add person
        </Button>
      </div>

      {(adding || editing) && (
        <PersonForm
          person={editing}
          departments={departments.data ?? []}
          people={people.data ?? []}
          onClose={() => { setAdding(false); setEditing(null) }}
        />
      )}

      {!shown.length ? (
        <Empty icon={<UserRound className="size-5" />} title="Nobody matches that search" />
      ) : (
        <div className="scroll-x">
          <table className="w-full min-w-[720px] text-left text-[13px]">
            <thead className="text-[11px] tracking-wide text-ink-3 uppercase">
              <tr>
                <th className="px-5 py-2.5 font-semibold">Name</th>
                <th className="py-2.5 font-semibold">Role</th>
                <th className="py-2.5 font-semibold">Department</th>
                <th className="py-2.5 font-semibold">Reports to</th>
                <th className="py-2.5 font-semibold">Status</th>
                <th className="px-5 py-2.5 font-semibold"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-rule">
              {shown.map((p) => (
                <PersonRow key={p.id} person={p} onEdit={() => { setAdding(false); setEditing(p) }} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function PersonRow({ person: p, onEdit }: { person: Person; onEdit: () => void }) {
  const { user } = useAuth()
  const update = useUpdatePerson()
  const resend = useResendInvitation()

  return (
    <tr className={clsx('hover:bg-inset/50', !p.isActive && 'opacity-55')}>
      <td className="px-5 py-2.5">
        <div className="font-semibold text-ink">
          {p.name}
          {p.id === user?.id && <span className="ml-1.5 text-[11px] font-normal text-ink-3">(you)</span>}
        </div>
        <div className="text-[12px] text-ink-3">{p.title || p.email}</div>
      </td>
      <td className="py-2.5">
        <span className="rounded bg-inset px-1.5 py-0.5 text-[11px] font-semibold text-ink-2">
          {ROLE_LABEL[p.role]}
        </span>
      </td>
      <td className="py-2.5 text-ink-2">{p.department ?? '—'}</td>
      <td className="py-2.5 text-ink-2">{p.managerName ?? '—'}</td>
      <td className="py-2.5">
        {!p.isActive ? (
          <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-closed">
            <X className="size-3.5" aria-hidden /> Deactivated
          </span>
        ) : p.hasPassword ? (
          <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-granted">
            <Check className="size-3.5" aria-hidden /> Active
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-awaiting">
            <Mail className="size-3.5" aria-hidden /> Invited
          </span>
        )}
      </td>
      <td className="px-5 py-2.5 text-right whitespace-nowrap">
        {!p.hasPassword && p.isActive && (
          <Button
            className="mr-1"
            loading={resend.isPending}
            onClick={async () => {
              const r = await resend.mutateAsync(p.id)
              await copyInviteLink(r.invitationToken)
            }}
          >
            <Copy className="size-3.5" aria-hidden /> Invite link
          </Button>
        )}
        <Button className="mr-1" onClick={onEdit}>
          <Pencil className="size-3.5" aria-hidden /> Edit
        </Button>
        {p.id !== user?.id &&
          (p.isActive ? (
            <ConfirmButton
              label="Deactivate"
              confirmLabel="Confirm"
              variant="secondary"
              loading={update.isPending}
              onConfirm={() => update.mutate({ id: p.id, isActive: false })}
            />
          ) : (
            <Button loading={update.isPending} onClick={() => update.mutate({ id: p.id, isActive: true })}>
              Reactivate
            </Button>
          ))}
      </td>
    </tr>
  )
}

/**
 * Until e-mail delivery exists (Phase 4), the invitation link is handed to the
 * administrator to pass on. Saying so plainly beats a "sent!" toast that sends nothing.
 */
async function copyInviteLink(token: string) {
  const link = `${window.location.origin}/login?invite=${encodeURIComponent(token)}`
  try {
    await navigator.clipboard.writeText(link)
    toast.success('Invitation link copied', { description: 'Send it to them yourself for now.' })
  } catch {
    toast.message('Invitation link', { description: link })
  }
}

function PersonForm({
  person,
  departments,
  people,
  onClose,
}: {
  person: Person | null
  departments: { id: number; name: string }[]
  people: Person[]
  onClose: () => void
}) {
  const add = useAddPerson()
  const update = useUpdatePerson()
  const busy = add.isPending || update.isPending
  const error = (add.error ?? update.error) as { fields?: Record<string, string> } | null
  const fields = error?.fields ?? {}

  const [form, setForm] = useState({
    name: person?.name ?? '',
    email: person?.email ?? '',
    role: (person?.role ?? 'EMPLOYEE') as Role,
    title: person?.title ?? '',
    employeeCode: person?.employeeCode ?? '',
    departmentId: person?.departmentId ?? null,
    managerId: person?.managerId ?? null,
  })
  const set = <K extends keyof typeof form>(k: K, v: (typeof form)[K]) =>
    setForm((f) => ({ ...f, [k]: v }))

  const managers = people.filter((p) => p.isActive && p.id !== person?.id)

  return (
    <form
      className="border-b border-rule bg-inset/40 px-5 py-4"
      noValidate
      onSubmit={async (e) => {
        e.preventDefault()
        const body = {
          name: form.name,
          email: form.email,
          role: form.role,
          title: form.title || null,
          employeeCode: form.employeeCode || null,
          departmentId: form.departmentId,
          managerId: form.managerId,
        }
        if (person) {
          await update.mutateAsync({ id: person.id, ...body })
          onClose()
        } else {
          const r = await add.mutateAsync(body)
          if (r.invitationToken) await copyInviteLink(r.invitationToken)
          onClose()
        }
      }}
    >
      <div className="flex items-center justify-between">
        <h3 className="text-[15px] font-bold">{person ? `Edit ${person.name}` : 'Add someone'}</h3>
        <Button onClick={onClose} type="button">Cancel</Button>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <div>
          <Label htmlFor="p-name">Name</Label>
          <input id="p-name" className="field" value={form.name} onChange={(e) => set('name', e.target.value)} aria-invalid={!!fields.name} />
          <FieldError id="p-name-err">{fields.name}</FieldError>
        </div>
        <div>
          <Label htmlFor="p-email">Work email</Label>
          <input id="p-email" className="field" type="email" autoCapitalize="none" spellCheck={false} value={form.email} onChange={(e) => set('email', e.target.value)} aria-invalid={!!fields.email} />
          <FieldError id="p-email-err">{fields.email}</FieldError>
        </div>
        <div>
          <Label htmlFor="p-title">Job title</Label>
          <input id="p-title" className="field" value={form.title} onChange={(e) => set('title', e.target.value)} />
        </div>
        <div>
          <Label htmlFor="p-code">Employee ID</Label>
          <input id="p-code" className="field font-mono" value={form.employeeCode} onChange={(e) => set('employeeCode', e.target.value)} />
        </div>
        <div className="sm:col-span-2">
          <Label htmlFor="p-role" hint={ROLES.find((r) => r.value === form.role)?.hint}>Role</Label>
          <select id="p-role" className="field" value={form.role} onChange={(e) => set('role', e.target.value as Role)}>
            {ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </div>
        <div>
          <Label htmlFor="p-dept">Department</Label>
          <select id="p-dept" className="field" value={form.departmentId ?? ''} onChange={(e) => set('departmentId', e.target.value ? Number(e.target.value) : null)}>
            <option value="">No department</option>
            {departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
          <FieldError id="p-dept-err">{fields.departmentId}</FieldError>
        </div>
        <div>
          <Label htmlFor="p-mgr" hint="Their first approver.">Reports to</Label>
          <select id="p-mgr" className="field" value={form.managerId ?? ''} onChange={(e) => set('managerId', e.target.value ? Number(e.target.value) : null)}>
            <option value="">Nobody (routes to HR)</option>
            {managers.map((m) => <option key={m.id} value={m.id}>{m.name}{m.title ? ` · ${m.title}` : ''}</option>)}
          </select>
          <FieldError id="p-mgr-err">{fields.managerId}</FieldError>
        </div>
      </div>

      {!Object.keys(fields).length && <ErrorNote error={add.error ?? update.error} />}

      <div className="mt-4 flex items-center gap-3">
        <Button type="submit" variant="primary" loading={busy}>
          {person ? 'Save changes' : 'Add and copy invite link'}
        </Button>
        {!person && (
          <p className="text-[12px] text-ink-3">
            They&rsquo;ll appear in the org chart straight away and can be named as a manager,
            but can&rsquo;t sign in until they set a password.
          </p>
        )}
      </div>
    </form>
  )
}
