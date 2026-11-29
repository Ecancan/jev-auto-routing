import { useCallback, useState } from 'react'
import { api, ApiError } from '../api/client'

export type AuthStatus = 'unknown' | 'signed_out' | 'signed_in'

export interface SessionState {
  status: AuthStatus
  error: string | null
  pending: boolean
  signIn: (token: string) => Promise<void>
  signOut: () => Promise<void>
  markSignedOut: () => void
  markSignedIn: () => void
}

/**
 * Local-token sign-in. The token is only ever held in the form field and the
 * single fetch body; it is never written to localStorage/sessionStorage, and
 * the server exchanges it for an HttpOnly cookie session.
 */
export function useSession(): SessionState {
  const [status, setStatus] = useState<AuthStatus>('unknown')
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)

  const signIn = useCallback(async (token: string) => {
    setPending(true)
    setError(null)
    try {
      await api.session(token)
      setStatus('signed_in')
    } catch (err) {
      setStatus('signed_out')
      setError(err instanceof ApiError ? err.message : 'Sign-in failed')
      throw err
    } finally {
      setPending(false)
    }
  }, [])

  const signOut = useCallback(async () => {
    setPending(true)
    try {
      await api.logout()
    } catch {
      // Sign-out proceeds locally even if the request failed.
    } finally {
      setStatus('signed_out')
      setPending(false)
    }
  }, [])

  const markSignedOut = useCallback(() => setStatus('signed_out'), [])
  const markSignedIn = useCallback(() => setStatus('signed_in'), [])

  return { status, error, pending, signIn, signOut, markSignedOut, markSignedIn }
}
