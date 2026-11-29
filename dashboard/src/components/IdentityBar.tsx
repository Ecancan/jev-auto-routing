import type { Identity, LatestSuccess } from '../api/types'
import { formatTimestamp } from '../lib/format'
import { StatusDot } from './StatusDot'

interface IdentityBarProps {
  identity: Identity | null
  latestSuccess: LatestSuccess | null
  live: boolean
}

export function IdentityBar({ identity, latestSuccess, live }: IdentityBarProps) {
  return (
    <section className="panel identity-bar" aria-label="Router identity">
      <div className="identity-bar__field">
        <span className="field-label">Machine / hostname</span>
        <strong>{identity ? `${identity.machine} / ${identity.hostname}` : '—'}</strong>
      </div>
      <div className="identity-bar__field">
        <span className="field-label">Routing mode</span>
        <strong>{identity?.routing_mode ?? '—'}</strong>
      </div>
      <div className="identity-bar__field">
        <span className="field-label">Visible model</span>
        <strong>auto</strong>
      </div>
      <div className="identity-bar__field">
        <span className="field-label">Last successful inference</span>
        <strong>
          {latestSuccess ? `${latestSuccess.provider} / ${latestSuccess.model} · ${formatTimestamp(latestSuccess.ts)}` : 'None yet'}
        </strong>
      </div>
      <div className="identity-bar__status">
        <StatusDot live={live} label={live ? 'Connected' : 'Disconnected'} />
      </div>
    </section>
  )
}
