import { Building2, Globe2 } from 'lucide-react'
import { useState } from 'react'
import type { OrgSettings } from '../api/client'
import { useOrgOverview, useOrgSettings, useSaveOrgSettings, useTimezones } from '../api/hooks'
import { Button, ErrorNote, FieldError, Label, Skeleton } from './ui'

/** The platform's own ceilings, mirrored from the server so the UI can say *why* a value
 *  is refused before the request is sent. The server clamps regardless; this is courtesy. */
const LIMITS = {
  escalationThresholdDays: { min: 1, max: 365 },
  maxSpanDays: { min: 1, max: 365 },
  maxAdvanceDays: { min: 1, max: 1095 },
  maxUploadMb: { min: 1, max: 100 },
  maxDocuments: { min: 1, max: 20 },
} as const

type NumericKey = keyof typeof LIMITS

const FIELDS: { key: NumericKey; label: string; unit: string; help: string }[] = [
  {
    key: 'escalationThresholdDays',
    label: 'Escalation threshold',
    unit: 'days',
    help: 'Requests this long or longer need a second sign-off from the department head. Shorter ones stop at the manager.',
  },
  {
    key: 'maxSpanDays',
    label: 'Longest single request',
    unit: 'days',
    help: 'Anything longer has to be split, which keeps one request from covering a sabbatical.',
  },
  {
    key: 'maxAdvanceDays',
    label: 'Furthest ahead',
    unit: 'days',
    help: 'How far into the future someone may book.',
  },
  { key: 'maxUploadMb', label: 'Largest document', unit: 'MB', help: 'Per file.' },
  {
    key: 'maxDocuments',
    label: 'Documents per request',
    unit: 'files',
    help: 'How many supporting files one request may carry.',
  },
]

export function SettingsPanel() {
  const settings = useOrgSettings()
  const overview = useOrgOverview()
  const save = useSaveOrgSettings()
  const [form, setForm] = useState<OrgSettings | null>(null)
  const [basedOn, setBasedOn] = useState<OrgSettings | null>(null)
  const timezones = useTimezones(!!form)
  const fields = (save.error as { fields?: Record<string, string> } | null)?.fields ?? {}

  // Server state is the source of truth; the local copy exists only so the form is
  // editable. Re-based during render rather than in an effect - an effect would render
  // the stale copy first, and React's own guidance is to adjust state directly when it
  // derives from something that changed.
  if (settings.data && settings.data !== basedOn) {
    setBasedOn(settings.data)
    setForm(settings.data)
  }

  if (settings.isLoading || !form) return <Skeleton rows={5} />
  if (settings.error) return <ErrorNote error={settings.error} />

  const set = <K extends keyof OrgSettings>(k: K, v: OrgSettings[K]) =>
    setForm((f) => (f ? { ...f, [k]: v } : f))
  const dirty = JSON.stringify(form) !== JSON.stringify(settings.data)

  return (
    <form
      className="p-5"
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate(form)
      }}
    >
      {overview.data && (
        <dl className="mb-6 grid grid-cols-2 gap-3 sm:grid-cols-4">
          {[
            ['People', overview.data.activePeople],
            ['Invited, not yet signed in', overview.data.pendingInvitations],
            ['Departments', overview.data.departments],
            ['Requests all time', overview.data.leaveRequests],
          ].map(([label, n]) => (
            <div key={label as string} className="rounded-[var(--radius-card)] bg-inset px-4 py-3">
              <dt className="text-[12px] text-ink-3">{label}</dt>
              <dd className="mt-0.5 font-mono text-[22px] font-semibold tnum">{n as number}</dd>
            </div>
          ))}
        </dl>
      )}

      <section>
        <h3 className="flex items-center gap-2 text-[15px] font-bold">
          <Building2 className="size-4 text-ink-3" aria-hidden /> Workspace
        </h3>
        <div className="mt-3 grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="org-name">Company name</Label>
            <input id="org-name" className="field" value={form.name} onChange={(e) => set('name', e.target.value)} aria-invalid={!!fields.name} />
            <FieldError id="org-name-err">{fields.name}</FieldError>
          </div>
          <div>
            <Label htmlFor="org-slug" hint="Fixed — it's in everyone's sign-in.">Workspace address</Label>
            <input id="org-slug" className="field font-mono text-ink-3" value={form.slug} readOnly disabled />
          </div>
          <div className="sm:col-span-2">
            <Label htmlFor="org-tz" hint="Decides what counts as today when a request is dated.">
              Timezone
            </Label>
            <div className="flex items-center gap-2">
              <Globe2 className="size-4 shrink-0 text-ink-3" aria-hidden />
              <select id="org-tz" className="field" value={form.timezone} onChange={(e) => set('timezone', e.target.value)}>
                {/* The current value is listed even if the server's list hasn't arrived. */}
                {!timezones.data?.includes(form.timezone) && <option>{form.timezone}</option>}
                {timezones.data?.map((z) => <option key={z} value={z}>{z.replace(/_/g, ' ')}</option>)}
              </select>
            </div>
          </div>
        </div>
      </section>

      <section className="mt-7 border-t border-rule pt-5">
        <h3 className="text-[15px] font-bold">Leave policy</h3>
        <p className="mt-0.5 text-[13px] text-ink-3">
          Yours alone. Other companies on Headroom run their own numbers, and these apply the
          moment you save — requests already in flight keep the rules they were submitted under.
        </p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          {FIELDS.map((f) => (
            <div key={f.key}>
              <Label htmlFor={f.key} hint={f.help}>{f.label}</Label>
              <div className="flex items-center gap-2">
                <input
                  id={f.key}
                  className="field max-w-[110px] font-mono tnum"
                  type="number"
                  inputMode="numeric"
                  min={LIMITS[f.key].min}
                  max={LIMITS[f.key].max}
                  value={form[f.key]}
                  onChange={(e) => set(f.key, Number(e.target.value))}
                  aria-invalid={!!fields[f.key]}
                />
                <span className="text-[13px] text-ink-3">{f.unit}</span>
              </div>
              <FieldError id={`${f.key}-err`}>{fields[f.key]}</FieldError>
            </div>
          ))}

          <div className="sm:col-span-2">
            <Label htmlFor="ratio" hint="Below this, an approver is warned that the team is thin. It doesn't block them — judgement stays with the human.">
              Minimum of the team on duty
            </Label>
            <div className="flex items-center gap-3">
              <input
                id="ratio"
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={form.minTeamAvailableRatio}
                onChange={(e) => set('minTeamAvailableRatio', Number(e.target.value))}
                className="max-w-[280px] flex-1 accent-accent"
              />
              <output htmlFor="ratio" className="font-mono text-[15px] font-semibold tnum">
                {Math.round(form.minTeamAvailableRatio * 100)}%
              </output>
            </div>
          </div>
        </div>
      </section>

      {/* Field-level problems are shown against their field; this is for the rest. */}
      <ErrorNote error={Object.keys(fields).length ? null : save.error} />

      <div className="mt-6 flex items-center gap-3 border-t border-rule pt-5">
        <Button type="submit" variant="primary" loading={save.isPending} disabled={!dirty}>
          Save settings
        </Button>
        {dirty && (
          <Button type="button" onClick={() => setForm(settings.data ?? null)}>Discard changes</Button>
        )}
        {!dirty && !save.isPending && <span className="text-[13px] text-ink-3">No unsaved changes.</span>}
      </div>
    </form>
  )
}
