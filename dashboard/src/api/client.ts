import type {
  ConfigPatch,
  ConfigUpdateResponse,
  EvolutionResponse,
  IntegrationsStatus,
  RouterConfig,
  StatsResponse,
} from './types'
import { ApiError } from './types'

// Thin fetch wrapper matching the server's actual contract: JSON body,
// cookie session, no-store, 401 means "sign in again". Never caches.
async function call<T>(path: string, body?: unknown): Promise<T> {
  const init: RequestInit = {
    method: body === undefined ? 'GET' : 'POST',
    cache: 'no-store',
    credentials: 'same-origin',
  }
  if (body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(body)
  }
  let response: Response
  try {
    response = await fetch(path, init)
  } catch {
    throw new ApiError(0, 'Could not reach the local router. Is it running?')
  }
  let data: unknown = null
  try {
    data = await response.json()
  } catch {
    // Non-JSON body; fall through with status-derived message.
  }
  if (!response.ok) {
    const message =
      data && typeof data === 'object' && 'error' in data
        ? (data as { error?: { message?: string } }).error?.message
        : undefined
    throw new ApiError(response.status, message || `Request failed (HTTP ${response.status})`)
  }
  return data as T
}

export const api = {
  session(token: string): Promise<Record<string, never>> {
    return call('/api/session', { token })
  },
  logout(): Promise<{ status: string }> {
    return call('/api/logout', {})
  },
  stats(): Promise<StatsResponse> {
    return call('/api/stats')
  },
  config(): Promise<RouterConfig> {
    return call('/api/config')
  },
  updateConfig(patch: ConfigPatch): Promise<ConfigUpdateResponse> {
    return call('/api/config', patch)
  },
  integrationsStatus(): Promise<IntegrationsStatus> {
    return call('/api/integrations/status')
  },
  evolution(): Promise<EvolutionResponse> {
    return call('/api/evolution')
  },
  setOpenRouterKey(apiKey: string): Promise<{ status: string; verified: boolean }> {
    return call('/api/integrations/openrouter', { api_key: apiKey })
  },
  removeOpenRouterKey(): Promise<{ status: string; note: string }> {
    return call('/api/integrations/openrouter', { remove: true })
  },
  verifyOpenRouterKey(): Promise<{ verified: boolean }> {
    return call('/api/integrations/openrouter/verify', {})
  },
  connectOpenAiCodex(): Promise<{ status: string; note: string }> {
    return call('/api/integrations/openai-codex/connect', {})
  },
  connectClaudeSubscription(): Promise<{ status: string; note: string }> {
    return call('/api/integrations/claude-subscription/connect', {})
  },
}

export { ApiError }
