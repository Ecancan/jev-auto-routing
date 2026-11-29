import { useCallback, useEffect, useRef, useState } from 'react'

export interface PollResult<T> {
  data: T | null
  error: string | null
  loading: boolean
  refresh: () => Promise<void>
}

/**
 * Polls `fetcher` every `intervalMs`, pausing while `paused` is true so an
 * in-progress edit (e.g. the settings form) is never clobbered by a refresh.
 */
export function usePolling<T>(
  fetcher: () => Promise<T>,
  intervalMs: number,
  paused: boolean,
  onUnauthorized?: () => void,
): PollResult<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const fetcherRef = useRef(fetcher)
  const onUnauthorizedRef = useRef(onUnauthorized)
  useEffect(() => {
    fetcherRef.current = fetcher
    onUnauthorizedRef.current = onUnauthorized
  }, [fetcher, onUnauthorized])

  const refresh = useCallback(async () => {
    try {
      const result = await fetcherRef.current()
      setData(result)
      setError(null)
    } catch (err) {
      const status = (err as { status?: number } | undefined)?.status
      if (status === 401) {
        onUnauthorizedRef.current?.()
      }
      setError(err instanceof Error ? err.message : 'Request failed')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
    if (paused) return
    const id = window.setInterval(() => {
      void refresh()
    }, intervalMs)
    return () => window.clearInterval(id)
  }, [refresh, intervalMs, paused])

  return { data, error, loading, refresh }
}
