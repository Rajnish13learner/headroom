import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useEffect, type ReactNode } from 'react'
import { api, tokenStore, workspaceStore, type Org, type User } from './api/client'

type SignupInput = {
  organizationName: string
  workspace?: string
  name: string
  email: string
  password: string
  timezone?: string
  industryPreset?: string
}

type AuthCtx = {
  user: User | null
  org: Org | null
  loading: boolean
  login: (workspace: string, email: string, password: string) => Promise<User>
  signup: (input: SignupInput) => Promise<User>
  acceptInvitation: (token: string, password: string) => Promise<User>
  logout: () => void
}

const Ctx = createContext<AuthCtx | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const me = useQuery({
    queryKey: ['me'],
    queryFn: () => api<User>('/auth/me'),
    enabled: !!tokenStore.get(),
    retry: false,
  })

  // Drop every cached query except `me` - clearing `me` too would detach its observer and
  // the UI would never see the new user. Doing this on *every* identity change is what
  // keeps one tenant's data from being served out of cache to the next sign-in.
  const resetCache = useCallback(
    () => qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'me' }),
    [qc],
  )

  const logout = useCallback(() => {
    tokenStore.clear()
    resetCache()
    qc.setQueryData(['me'], null)
  }, [qc, resetCache])

  useEffect(() => {
    window.addEventListener('auth:expired', logout)
    return () => window.removeEventListener('auth:expired', logout)
  }, [logout])

  const adopt = useCallback(
    (res: { accessToken: string; user: User }) => {
      tokenStore.set(res.accessToken)
      if (res.user.organization) workspaceStore.set(res.user.organization.slug)
      resetCache()
      qc.setQueryData(['me'], res.user)
      return res.user
    },
    [qc, resetCache],
  )

  const login = async (workspace: string, email: string, password: string) =>
    adopt(
      await api<{ accessToken: string; user: User }>('/auth/login', {
        body: { workspace: workspace.trim().toLowerCase(), email, password },
      }),
    )

  const signup = async (input: SignupInput) =>
    adopt(await api<{ accessToken: string; user: User }>('/auth/signup', { body: input }))

  const acceptInvitation = async (token: string, password: string) =>
    adopt(
      await api<{ accessToken: string; user: User }>('/auth/accept-invitation', {
        body: { token, password },
      }),
    )

  const user = tokenStore.get() ? (me.data ?? null) : null
  return (
    <Ctx.Provider
      value={{
        user,
        org: user?.organization ?? null,
        loading: !!tokenStore.get() && me.isLoading,
        login,
        signup,
        acceptInvitation,
        logout,
      }}
    >
      {children}
    </Ctx.Provider>
  )
}

export function useAuth() {
  const c = useContext(Ctx)
  if (!c) throw new Error('useAuth outside AuthProvider')
  return c
}
