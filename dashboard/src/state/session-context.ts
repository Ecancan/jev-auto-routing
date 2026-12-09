import { createContext, useContext } from 'react'
import type { DashboardUser } from '@/api/types'

export type AuthStatus = 'checking' | 'signed_out' | 'signed_in'

interface SessionValue {
  status: AuthStatus
  user: DashboardUser | null
  signIn: (email: string, password: string) => Promise<void>
  signOut: () => Promise<void>
  setUser: (user: DashboardUser) => void
  /** Called by any request that got a 401 so the UI falls back to the sign-in screen. */
  expire: () => void
}

export const SessionContext = createContext<SessionValue | null>(null)

export function useSession(): SessionValue {
  const value = useContext(SessionContext)
  if (!value) throw new Error('useSession must be used inside SessionProvider')
  return value
}
