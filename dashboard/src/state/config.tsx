import { useCallback, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { api } from '@/api/client'
import type { RouterConfig } from '@/api/types'
import { ConfigContext } from './config-context'
import type { ConfigValue } from './config-context'
import { useSession } from './session-context'
import { usePolling } from './usePolling'

export function ConfigProvider({ children }: { children: ReactNode }) {
  const session = useSession()
  const signedIn = session.status === 'signed_in'
  const [override, setOverride] = useState<RouterConfig | null>(null)
  const fetchConfig = useCallback(async () => {
    const next = await api.config()
    setOverride(null)
    return next
  }, [])
  const poll = usePolling<RouterConfig>(fetchConfig, 30_000, !signedIn, session.expire, signedIn)
  const value = useMemo<ConfigValue>(
    () => ({
      config: override ?? poll.data,
      error: poll.error,
      loading: poll.loading,
      refresh: poll.refresh,
      replace: setOverride,
    }),
    [override, poll.data, poll.error, poll.loading, poll.refresh],
  )
  return <ConfigContext.Provider value={value}>{children}</ConfigContext.Provider>
}
