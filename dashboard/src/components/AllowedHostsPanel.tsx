import { useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from '../api/client'
import type { RouterConfig } from '../api/types'
import { parseHosts, validateHosts } from './allowedHosts'

interface AllowedHostsPanelProps {
  config: RouterConfig | null
  onSaved: (config: RouterConfig) => void
}

export function AllowedHostsPanel({ config, onSaved }: AllowedHostsPanelProps) {
  const saved = config?.allowed_hosts ?? []
  const [text, setText] = useState(saved.join('\n'))
  const [prevSaved, setPrevSaved] = useState(saved.join('\n'))
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)

  const savedKey = saved.join('\n')
  if (savedKey !== prevSaved) {
    setPrevSaved(savedKey)
    if (!dirty) setText(savedKey)
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const hosts = parseHosts(text)
    const problem = validateHosts(hosts)
    if (problem) {
      setMessage({ kind: 'error', text: problem })
      return
    }
    setSaving(true)
    setMessage(null)
    try {
      const result = await api.updateConfig({ allowed_hosts: hosts })
      onSaved(result.config)
      setText((result.config.allowed_hosts ?? []).join('\n'))
      setDirty(false)
      setMessage({ kind: 'ok', text: 'Allowed hosts saved.' })
    } catch (err) {
      setMessage({ kind: 'error', text: err instanceof ApiError ? err.message : 'Save failed' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="panel routes-form" onSubmit={handleSubmit} aria-label="Allowed hosts" noValidate>
      <h3>Allowed hosts</h3>
      <p>
        Extra DNS names this dashboard may be reached on, for example a Tailscale Service such as
        <code> jev-mac.your-tailnet.ts.net</code>. One name per line, exact match only, served over HTTPS.
        Loopback addresses always work. This list can only be changed from this machine at
        <code> http://127.0.0.1</code>.
      </p>
      <div className="field">
        <label htmlFor="allowed-hosts">Allowed host names</label>
        <textarea
          id="allowed-hosts"
          rows={4}
          value={text}
          spellCheck={false}
          onChange={(e) => {
            setText(e.target.value)
            setDirty(true)
          }}
        />
      </div>
      {message && (
        <p role={message.kind === 'error' ? 'alert' : 'status'} className={message.kind === 'error' ? 'form-error' : undefined}>
          {message.text}
        </p>
      )}
      <button type="submit" disabled={saving || !dirty}>
        {saving ? 'Saving…' : 'Save allowed hosts'}
      </button>
    </form>
  )
}
