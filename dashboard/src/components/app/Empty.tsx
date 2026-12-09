import type { ReactNode } from 'react'

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-8 text-center text-[13px] text-muted-foreground">{children}</p>
}
