import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { api, ApiError } from '@/api/client'

import type { DashboardUser } from '@/api/types'
import { SessionContext } from './session-context'
import type { AuthStatus } from './session-context'

/**
 * Account session. The password only lives in the sign-in form and the one
 * request body; the server answers with an HttpOnly cookie and the user's
 * public profile. Nothing is written to localStorage.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>('checking')
  const [user, setUserState] = useState<DashboardUser | null>(null)

  useEffect(() => {
    let alive = true
    api
      .me()
      .then((me) => {
        if (!alive) return
        setUserState(me)
        setStatus('signed_in')
      })
      .catch(() => {
        if (alive) setStatus('signed_out')
      })
    return () => {
      alive = false
    }
  }, [])

  const signIn = useCallback(async (email: string, password: string) => {
    const me = await api.signIn(email, password)
    setUserState(me)
    setStatus('signed_in')
  }, [])

  const signOut = useCallback(async () => {
    try {
      await api.signOut()
    } catch (err) {
      if (!(err instanceof ApiError)) throw err
    } finally {
      setUserState(null)
      setStatus('signed_out')
    }
  }, [])

  const expire = useCallback(() => {
    setUserState(null)
    setStatus('signed_out')
  }, [])

  const setUser = useCallback((next: DashboardUser) => setUserState(next), [])

  const value = useMemo(
    () => ({ status, user, signIn, signOut, setUser, expire }),
    [status, user, signIn, signOut, setUser, expire],
  )
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
}
