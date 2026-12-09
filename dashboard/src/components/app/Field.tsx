import { useId } from 'react'
import type { ReactNode } from 'react'
import { Label } from '@/components/ui/label'
import { cn } from '@/lib/utils'

interface FieldProps {
  label: string
  hint?: ReactNode
  error?: string | null
  children: (id: string, describedBy: string | undefined) => ReactNode
  className?: string
}

/** Label, control, hint and error in one column. Render-prop hands the control its ids. */
export function Field({ label, hint, error, children, className }: FieldProps) {
  const id = useId()
  const hintId = hint ? `${id}-hint` : undefined
  const errorId = error ? `${id}-error` : undefined
  const describedBy = [hintId, errorId].filter(Boolean).join(' ') || undefined
  return (
    <div className={cn('grid content-start gap-2', className)}>
      <Label htmlFor={id} className="text-[13px] font-normal text-subtle">
        {label}
      </Label>
      {children(id, describedBy)}
      {hint ? (
        <p id={hintId} className="text-[12px] leading-4 text-muted-foreground">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} role="alert" className="text-[12px] leading-4 text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  )
}

interface ToggleRowProps {
  title: string
  description?: ReactNode
  control: ReactNode
}

/** A setting that is a single switch: text on the left, switch on the right. */
export function ToggleRow({ title, description, control }: ToggleRowProps) {
  return (
    <div className="flex items-start justify-between gap-6 py-3">
      <div className="min-w-0 space-y-1">
        <p className="leading-5">{title}</p>
        {description ? <p className="text-[13px] text-muted-foreground">{description}</p> : null}
      </div>
      <div className="pt-0.5">{control}</div>
    </div>
  )
}
