import { useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from '../api/client'
import type { IntegrationsStatus } from '../api/types'

interface IntegrationsPanelProps {
  integrations: IntegrationsStatus | null
  onChanged: () => Promise<void>
}

const LABELS: Record<keyof IntegrationsStatus, string> = {
  openrouter: 'OpenRouter',
  'openai-codex': 'ChatGPT / Codex',
  'claude-subscription': 'Claude subscription',
  'hermes-gateway': 'Hermes gateway',
  opencode: 'OpenCode',
}

export function IntegrationsPanel({ integrations, onChanged }: IntegrationsPanelProps) {
  const [apiKey, setApiKey] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const run = async (fn: () => Promise<{ note?: string; status?: string }>) => {
    setBusy(true)
    setMessage(null)
    try {
      const result = await fn()
      setMessage(result.note ?? 'Done.')
      await onChanged()
    } catch (err) {
      setMessage(err instanceof ApiError ? err.message : 'Action failed')
    } finally {
      setBusy(false)
    }
  }

  const handleSaveKey = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const key = apiKey
    setApiKey('')
    void run(async () => {
      await api.setOpenRouterKey(key)
      return { note: 'Key verified and saved. No restart needed.' }
    })
  }

  return (
    <section className="panel" aria-label="Integrations">
      <h3>Integrations</h3>
      <ul className="integration-list">
        {integrations
          ? (Object.keys(LABELS) as (keyof IntegrationsStatus)[]).map((key) => {
              const info = integrations[key]
              return (
                <li key={key} className="integration-row">
                  <div className="integration-row__head">
                    <strong>{LABELS[key]}</strong>
                    <span className={info.verified ? 'pill pill--ok' : 'pill'}>{info.state}</span>
                  </div>
                  <p className="text-secondary">
                    {(info.access_mode || 'system')} ·{' '}
                    {info.routed ? 'Can be routed' : 'Not inference-verified / read-only'}
                  </p>
                  <p className="text-muted">{info.note}</p>
                </li>
              )
            })
          : (
            <p className="empty-state">Sign in to see integration status.</p>
          )}
      </ul>

      <form onSubmit={handleSaveKey} className="integration-form">
        <label htmlFor="openrouter-key">OpenRouter API key</label>
        <input
          id="openrouter-key"
          type="password"
          autoComplete="off"
          required
          placeholder="sk-or-…"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
        />
        <div className="button-row">
          <button type="submit" disabled={busy || apiKey.length === 0}>
            Verify and save
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void run(async () => ({ ...(await api.verifyOpenRouterKey()), note: 'Key verified by the provider. Inference is not yet tested.' }))}
          >
            Verify current key
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void run(() => api.removeOpenRouterKey())}
          >
            Remove key
          </button>
        </div>
      </form>

      <div className="button-row">
        <button type="button" disabled={busy} onClick={() => void run(() => api.connectOpenAiCodex())}>
          Connect ChatGPT / Codex
        </button>
        <button type="button" disabled={busy} onClick={() => void run(() => api.connectClaudeSubscription())}>
          Connect Claude (native login)
        </button>
      </div>

      {message ? (
        <p role="status" className="integration-message">
          {message}
        </p>
      ) : null}
    </section>
  )
}
