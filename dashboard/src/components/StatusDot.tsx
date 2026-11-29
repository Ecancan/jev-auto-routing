interface StatusDotProps {
  live: boolean
  label: string
}

/** The signature detail: a small live-connection dot, on everywhere the feed is read. */
export function StatusDot({ live, label }: StatusDotProps) {
  return (
    <span className="status-dot-wrap">
      <span
        className={live ? 'status-dot status-dot--live' : 'status-dot status-dot--off'}
        aria-hidden="true"
      />
      <span className="status-dot-label">{label}</span>
    </span>
  )
}
