/** Flat mark: one request line forking into two routes. */
export function Mark({ className = 'size-5' }: { className?: string }) {
  return (
    <svg viewBox="0 0 20 20" className={className} aria-hidden="true" fill="none">
      <rect width="20" height="20" rx="5" fill="var(--secondary)" />
      <path d="M4 10h4.5c1.5 0 2.2-4 4-4H16M8.5 10c1.5 0 2.2 4 4 4H16" stroke="var(--signal)" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}
