import { cn } from '@/lib/utils'

interface StatusDotProps {
  tone: 'live' | 'off' | 'warn'
  label?: string
  className?: string
}

/** The signature detail: a small signal dot wherever something is live, signed in or reachable. */
export function StatusDot({ tone, label, className }: StatusDotProps) {
  return (
    <span className={cn('inline-flex items-center gap-2 text-[13px] text-subtle', className)}>
      <span
        aria-hidden="true"
        className={cn(
          'size-1.5 shrink-0 rounded-full',
          tone === 'live' && 'bg-signal',
          tone === 'warn' && 'bg-warn',
          tone === 'off' && 'bg-muted-foreground/60',
        )}
      />
      {label ? <span>{label}</span> : null}
    </span>
  )
}
