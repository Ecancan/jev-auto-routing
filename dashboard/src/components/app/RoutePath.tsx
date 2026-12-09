import { cn } from '@/lib/utils'

interface RoutePathProps {
  provider: string
  model: string
  className?: string
}

/** `provider → model`, always mono: how a routed request is written everywhere on the panel. */
export function RoutePath({ provider, model, className }: RoutePathProps) {
  return (
    <span className={cn('inline-flex min-w-0 max-w-full items-baseline gap-1.5 overflow-hidden font-mono text-[13px]', className)} title={`${provider} → ${model}`}>
      <span className="shrink-0 text-muted-foreground">{provider}</span>
      <span aria-hidden="true" className="shrink-0 text-muted-foreground/70">
        →
      </span>
      <span className="min-w-0 truncate text-foreground">{model}</span>
    </span>
  )
}
