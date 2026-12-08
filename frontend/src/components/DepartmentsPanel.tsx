import { Building2, Plus } from 'lucide-react'
import { useState } from 'react'
import {
  useDeleteDepartment,
  useDepartments,
  useDirectory,
  useSaveDepartment,
} from '../api/hooks'
import { Button, ConfirmButton, Empty, ErrorNote, FieldError, Label, Skeleton } from './ui'

export function DepartmentsPanel() {
  const departments = useDepartments()
  const directory = useDirectory()
  const save = useSaveDepartment()
  const remove = useDeleteDepartment()
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const fields = (save.error as { fields?: Record<string, string> } | null)?.fields ?? {}

  if (departments.isLoading) return <Skeleton rows={3} />
  if (departments.error) return <ErrorNote error={departments.error} />

  // Only people who can actually hold a second sign-off are offered as department heads.
  const heads = (directory.data ?? []).filter((p) => p.role !== 'EMPLOYEE')

  return (
    <div>
      <div className="flex items-center gap-3 border-b border-rule px-4 py-3">
        <p className="text-[13px] text-ink-3">
          A department&rsquo;s head gives the second sign-off when a request escalates.
        </p>
        <Button className="ml-auto" variant="primary" onClick={() => setAdding((v) => !v)}>
          <Plus className="size-4" aria-hidden /> Add department
        </Button>
      </div>

      {adding && (
        <form
          className="flex flex-wrap items-end gap-3 border-b border-rule bg-inset/40 px-5 py-4"
          noValidate
          onSubmit={async (e) => {
            e.preventDefault()
            await save.mutateAsync({ name })
            setName('')
            setAdding(false)
          }}
        >
          <div className="min-w-[220px] flex-1">
            <Label htmlFor="d-name">Department name</Label>
            <input id="d-name" className="field" value={name} onChange={(e) => setName(e.target.value)} aria-invalid={!!fields.name} />
            <FieldError id="d-name-err">{fields.name}</FieldError>
          </div>
          <Button type="submit" variant="primary" loading={save.isPending}>Create</Button>
          <Button type="button" onClick={() => { setAdding(false); setName('') }}>Cancel</Button>
        </form>
      )}

      {!departments.data?.length ? (
        <Empty icon={<Building2 className="size-5" />} title="No departments yet">
          Add one for each team that has its own head.
        </Empty>
      ) : (
        <div className="divide-y divide-rule">
          {departments.data.map((d) => (
            <div key={d.id} className="flex flex-wrap items-center gap-3 px-5 py-3">
              <div className="min-w-[160px] flex-1">
                <div className="text-[14px] font-semibold">{d.name}</div>
                <div className="text-[12px] text-ink-3 tnum">
                  {d.memberCount} {d.memberCount === 1 ? 'person' : 'people'}
                </div>
              </div>
              <div className="min-w-[220px]">
                <Label htmlFor={`hod-${d.id}`}>Department head</Label>
                <select
                  id={`hod-${d.id}`}
                  className="field"
                  value={d.hodId ?? ''}
                  onChange={(e) =>
                    save.mutate(
                      e.target.value
                        ? { id: d.id, hodId: Number(e.target.value) }
                        : { id: d.id, clearHod: true },
                    )
                  }
                >
                  <option value="">Nobody (escalates to HR)</option>
                  {heads.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}{p.title ? ` · ${p.title}` : ''}</option>
                  ))}
                </select>
              </div>
              {/* A department with people in it is not deletable: say why, rather than
                  offering a button that refuses. */}
              {d.memberCount ? (
                <p className="max-w-[160px] text-[12px] text-ink-3">
                  Move its {d.memberCount === 1 ? 'one person' : `${d.memberCount} people`}{' '}
                  elsewhere to remove this.
                </p>
              ) : (
                <ConfirmButton
                  label="Remove"
                  confirmLabel="Confirm remove"
                  variant="secondary"
                  loading={remove.isPending}
                  onConfirm={() => remove.mutate(d.id)}
                />
              )}
            </div>
          ))}
        </div>
      )}
      <div className="px-5 pb-4">
        <ErrorNote error={remove.error} />
      </div>
    </div>
  )
}
