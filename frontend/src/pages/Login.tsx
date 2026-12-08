import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Check, Loader2, SquareStack } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { api, ApiError, workspaceStore, type DemoAccount } from '../api/client'
import { useAuth } from '../auth'
import { Button, FieldError, Label } from '../components/ui'

const ROLE_LABEL = { EMPLOYEE: 'Employee', MANAGER: 'Manager', HOD: 'Dept head', HR_ADMIN: 'HR' } as const

type Mode = 'signin' | 'signup' | 'invite'

export default function Login() {
  const { login, signup, acceptInvitation } = useAuth()
  const nav = useNavigate()
  const [params] = useSearchParams()
  const inviteToken = params.get('invite')

  const [mode, setMode] = useState<Mode>(inviteToken ? 'invite' : 'signin')
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<string>()
  const [fields, setFields] = useState<Record<string, string>>({})

  // Sign-in
  const [workspace, setWorkspace] = useState(workspaceStore.get())
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  // Sign-up
  const [company, setCompany] = useState('')
  const [adminName, setAdminName] = useState('')

  const demo = useQuery({
    queryKey: ['demo'],
    queryFn: () => api<DemoAccount[]>('/auth/demo-accounts'),
    retry: false,
    enabled: mode === 'signin',
  })

  // The workspace name, resolved as it is typed, so people know they are in the right place
  // before they type a password.
  const ws = useQuery({
    queryKey: ['workspace', workspace],
    queryFn: () => api<{ slug: string; name: string }>(`/auth/workspace/${workspace}`),
    enabled: mode === 'signin' && workspace.trim().length >= 3,
    retry: false,
    staleTime: 60_000,
  })

  useEffect(() => {
    setErr(undefined)
    setFields({})
  }, [mode])

  const run = async (key: string, fn: () => Promise<{ isApprover: boolean }>) => {
    setBusy(key)
    setErr(undefined)
    setFields({})
    try {
      const u = await fn()
      nav(u.isApprover ? '/approvals' : '/', { replace: true })
    } catch (x) {
      if (x instanceof ApiError) {
        setErr(x.message)
        setFields(x.fields)
      } else setErr('Something went wrong. Please try again.')
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="grid min-h-dvh lg:grid-cols-[1fr_520px]">
      <aside className="relative hidden overflow-hidden bg-ink p-12 text-white lg:flex lg:flex-col lg:justify-center lg:gap-10">
        <div className="absolute top-12 left-12 flex items-center gap-2 text-[15px] font-bold">
          <SquareStack className="size-5 text-accent" aria-hidden /> Headroom
        </div>
        <div>
          <p className="max-w-md text-[40px] leading-[1.08] font-bold text-balance">
            Know who&rsquo;s covered before you say yes.
          </p>
          <p className="mt-4 max-w-md text-[15px] text-white/70">
            Leave and absence management with your own policy, your own approval chain, and the
            one thing most tools leave out: whether the team can actually spare the person.
          </p>
        </div>
        {/* The product's own artefact as the visual: a request clearing its approval legs. */}
        <figure aria-label="Example leave request" className="max-w-md rounded-[var(--radius-card)] bg-white/[0.06] p-5 ring-1 ring-white/10">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[13px] text-white/60">#0042 &middot; Operations</span>
            <span className="rounded-full bg-[#15803d]/25 px-2.5 py-1 text-[12px] font-semibold text-[#86efac]">Approved</span>
          </div>
          <div className="mt-3 flex items-center gap-3 font-mono text-[22px] font-semibold tnum">
            16 DEC <span className="h-px w-8 bg-white/30" aria-hidden /> 20 DEC
          </div>
          <ol className="mt-4 flex items-center gap-2 text-[12px] text-white/70">
            <li className="flex items-center gap-1.5">
              <span className="grid size-5 place-items-center rounded-full bg-white/90 text-ink"><Check className="size-3" strokeWidth={3} aria-hidden /></span>
              Applied
            </li>
            <li aria-hidden className="h-px w-6 bg-white/25" />
            <li className="flex items-center gap-1.5"><span className="grid size-5 place-items-center rounded-full bg-[#15803d] text-[10px] font-bold">1</span>Manager</li>
            <li aria-hidden className="h-px w-6 bg-white/25" />
            <li className="flex items-center gap-1.5"><span className="grid size-5 place-items-center rounded-full bg-[#15803d] text-[10px] font-bold">2</span>Dept head</li>
          </ol>
          <p className="mt-4 text-[12px] text-white/50">4 of 6 on duty that week &middot; above the minimum</p>
        </figure>
      </aside>

      <main className="flex max-h-dvh justify-center overflow-y-auto p-5 sm:p-10">
        <div className="my-auto w-full max-w-[420px] py-2">
          <div className="mb-8 flex items-center gap-2 text-[15px] font-bold lg:hidden">
            <SquareStack className="size-5 text-accent" aria-hidden /> Headroom
          </div>

          {mode === 'invite' ? (
            <AcceptInvite
              token={inviteToken ?? ''}
              busy={busy === 'invite'}
              err={err}
              fields={fields}
              onSubmit={(pw) => run('invite', () => acceptInvitation(inviteToken ?? '', pw))}
            />
          ) : mode === 'signup' ? (
            <>
              <h1 className="text-[22px] font-bold">Create a workspace</h1>
              <p className="mt-1 text-[13px] text-ink-3">
                You&rsquo;ll be its first HR administrator, and can invite your team straight after.
              </p>
              <form
                className="mt-6 space-y-3"
                noValidate
                onSubmit={(e) => {
                  e.preventDefault()
                  run('signup', () =>
                    signup({ organizationName: company, name: adminName, email, password }),
                  )
                }}
              >
                <Field id="company" label="Company name" error={fields.name}>
                  <input id="company" className="field" autoComplete="organization" value={company} onChange={(e) => setCompany(e.target.value)} aria-invalid={!!fields.name} />
                </Field>
                <Field id="su-name" label="Your name" error={fields.name}>
                  <input id="su-name" className="field" autoComplete="name" value={adminName} onChange={(e) => setAdminName(e.target.value)} />
                </Field>
                <Field id="su-email" label="Work email" error={fields.email}>
                  <input id="su-email" className="field" type="email" autoComplete="username" autoCapitalize="none" inputMode="email" spellCheck={false} value={email} onChange={(e) => setEmail(e.target.value)} aria-invalid={!!fields.email} />
                </Field>
                <Field id="su-pw" label="Password" error={fields.password} hint="At least 10 characters.">
                  <input id="su-pw" className="field" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={!!fields.password} />
                </Field>
                <FieldError id="signup-err">{!Object.keys(fields).length ? err : undefined}</FieldError>
                <Button type="submit" variant="primary" className="w-full" loading={busy === 'signup'}>
                  Create workspace
                </Button>
              </form>
              <p className="mt-6 text-center text-[13px] text-ink-3">
                Already have one?{' '}
                <button className="font-semibold text-accent-deep hover:underline" onClick={() => setMode('signin')}>Sign in</button>
              </p>
            </>
          ) : (
            <>
              <h1 className="text-[22px] font-bold">Sign in</h1>
              <p className="mt-1 text-[13px] text-ink-3">Enter your workspace, then your details.</p>

              {demo.data && demo.data.length > 0 && (
                <>
                  <ul className="mt-5 space-y-1.5">
                    {demo.data.map((a) => (
                      <li key={a.email}>
                        <button
                          onClick={() => run(a.email, () => login(a.workspace, a.email, a.password))}
                          disabled={!!busy}
                          className="press group flex w-full items-center gap-3 rounded-[var(--radius-card)] bg-surface px-4 py-2.5 text-left shadow-lift hover:shadow-float disabled:opacity-60"
                        >
                          <span className="grid size-9 shrink-0 place-items-center rounded-full bg-inset text-[13px] font-bold text-ink">
                            {a.name.split(' ').map((n) => n[0]).join('')}
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="flex items-center gap-2 text-[14px] font-semibold text-ink">
                              {a.name}
                              <span className="rounded bg-accent-wash px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-accent-deep uppercase">{ROLE_LABEL[a.role]}</span>
                            </span>
                            <span className="block truncate text-[12px] text-ink-3">{a.blurb}</span>
                          </span>
                          <ArrowRight className="size-4 text-ink-4 transition-transform group-hover:translate-x-0.5 group-hover:text-ink" aria-hidden />
                        </button>
                      </li>
                    ))}
                  </ul>
                  <p className="mt-3 text-[12px] text-ink-3">
                    Demo accounts in the <span className="font-mono">northwind</span> workspace. A second
                    workspace, <span className="font-mono">meridian</span>, runs different policy and
                    cannot see any of this one&rsquo;s data.
                  </p>
                </>
              )}

              <form
                className="mt-6 space-y-3"
                noValidate
                onSubmit={(e) => {
                  e.preventDefault()
                  if (!workspace || !email || !password) {
                    setErr('Enter your workspace, email and password.')
                    return
                  }
                  run(email, () => login(workspace, email, password))
                }}
              >
                <Field
                  id="workspace"
                  label="Workspace"
                  error={fields.workspace}
                  hint={
                    ws.data ? `Signing in to ${ws.data.name}` : ws.isError ? 'No workspace at that address.' : undefined
                  }
                >
                  <div className="relative">
                    <input id="workspace" name="workspace" className="field font-mono" autoCapitalize="none" spellCheck={false} placeholder="your-company" value={workspace} onChange={(e) => setWorkspace(e.target.value.toLowerCase())} />
                    {ws.isFetching && <Loader2 className="absolute top-1/2 right-3 size-4 -translate-y-1/2 animate-spin text-ink-4" aria-hidden />}
                  </div>
                </Field>
                <Field id="email" label="Email" error={fields.email}>
                  <input id="email" name="email" className="field" type="email" autoComplete="username" autoCapitalize="none" inputMode="email" spellCheck={false} value={email} onChange={(e) => setEmail(e.target.value)} />
                </Field>
                <Field id="password" label="Password" error={fields.password}>
                  <input id="password" name="password" className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
                </Field>
                <FieldError id="login-err">{err}</FieldError>
                <Button type="submit" variant="primary" className="w-full" loading={busy === email}>Sign in</Button>
              </form>
              <p className="mt-6 text-center text-[13px] text-ink-3">
                New here?{' '}
                <button className="font-semibold text-accent-deep hover:underline" onClick={() => setMode('signup')}>Create a workspace</button>
              </p>
            </>
          )}
        </div>
      </main>
    </div>
  )
}

function Field({
  id,
  label,
  error,
  hint,
  children,
}: {
  id: string
  label: string
  error?: string
  hint?: string
  children: React.ReactNode
}) {
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      {children}
      {error ? (
        <FieldError id={`${id}-err`}>{error}</FieldError>
      ) : hint ? (
        <p className="mt-1 text-[12px] text-ink-3">{hint}</p>
      ) : null}
    </div>
  )
}

function AcceptInvite({
  token,
  busy,
  err,
  fields,
  onSubmit,
}: {
  token: string
  busy: boolean
  err?: string
  fields: Record<string, string>
  onSubmit: (password: string) => void
}) {
  const [pw, setPw] = useState('')
  const [confirm, setConfirm] = useState('')
  const mismatch = !!confirm && pw !== confirm
  return (
    <>
      <h1 className="text-[22px] font-bold">Set your password</h1>
      <p className="mt-1 text-[13px] text-ink-3">
        You&rsquo;ve been invited to a Headroom workspace. Choose a password to finish setting up
        your account.
      </p>
      <form
        className="mt-6 space-y-3"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          if (!mismatch) onSubmit(pw)
        }}
      >
        <Field id="inv-pw" label="Password" error={fields.password} hint="At least 10 characters.">
          <input id="inv-pw" className="field" type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} aria-invalid={!!fields.password} />
        </Field>
        <Field id="inv-confirm" label="Confirm password" error={mismatch ? "Both passwords need to match." : undefined}>
          <input id="inv-confirm" className="field" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={mismatch} />
        </Field>
        <FieldError id="invite-err">{!Object.keys(fields).length ? err : undefined}</FieldError>
        <Button type="submit" variant="primary" className="w-full" loading={busy} disabled={!token || mismatch || pw.length < 10}>
          Set password and sign in
        </Button>
      </form>
    </>
  )
}
