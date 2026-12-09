import { useState } from 'react'
import { Input } from '@/components/ui/input'

interface NumberInputProps {
  id?: string
  value: number | undefined
  onChange: (value: number | undefined) => void
  min?: number
  max?: number
  step?: number
  integer?: boolean
  placeholder?: string
  'aria-describedby'?: string
  'aria-label'?: string
  suffix?: string
}

/** Numeric field that keeps the text while typing and reports undefined when empty. */
export function NumberInput({ value, onChange, integer, suffix, ...rest }: NumberInputProps) {
  const [text, setText] = useState(value === undefined ? '' : String(value))
  const [prev, setPrev] = useState(value)
  if (value !== prev) {
    setPrev(value)
    if (Number(text) !== value) setText(value === undefined ? '' : String(value))
  }
  const invalid = text !== '' && (!Number.isFinite(Number(text)) || (integer && !Number.isInteger(Number(text))))
  return (
    <div className="relative">
      <Input
        {...rest}
        inputMode={integer ? 'numeric' : 'decimal'}
        className="tabular font-mono pr-12"
        value={text}
        aria-invalid={invalid || undefined}
        onChange={(event) => {
          const next = event.target.value.trim()
          setText(event.target.value)
          if (next === '') onChange(undefined)
          else if (Number.isFinite(Number(next))) onChange(Number(next))
        }}
      />
      {suffix ? (
        <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-[12px] text-muted-foreground">
          {suffix}
        </span>
      ) : null}
    </div>
  )
}
