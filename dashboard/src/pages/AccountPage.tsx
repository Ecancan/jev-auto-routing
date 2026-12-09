import { useState } from 'react'
import type { FormEvent } from 'react'
import { toast } from 'sonner'
import { api, ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Field } from '@/components/app/Field'
import { PageHeader } from '@/components/app/PageHeader'
import { Panel } from '@/components/app/Panel'
import { formatRelative } from '@/lib/format'
import { useSession } from '@/state/session-context'

export function AccountPage() {
  const session = useSession()
  const user = session.user
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const short = next.length > 0 && next.length < 8
  const mismatch = confirm.length > 0 && confirm !== next

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setPending(true)
    setError(null)
    try {
      const result = await api.changePassword(current, next)
      session.setUser(result.user)
      setCurrent('')
      setNext('')
      setConfirm('')
      toast.success('Password changed. Other sessions of this account were signed out')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not change the password')
    } finally {
      setPending(false)
    }
  }

  return (
    <>
      <PageHeader title="Account" description={user?.email} />
      <div className="grid gap-3 xl:grid-cols-[minmax(0,560px)_1fr]">
        <Panel
          title="Change password"
          description={
            user?.must_change_password
              ? 'This account still uses its initial password'
              : user?.password_changed_at
                ? `Last changed ${formatRelative(user.password_changed_at)}`
                : undefined
          }
        >
          <form onSubmit={submit} className="grid gap-4" noValidate>
            <input type="email" autoComplete="username" value={user?.email ?? ''} readOnly hidden />
            <Field label="Current password">
              {(id) => <Input id={id} type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />}
            </Field>
            <Field label="New password" hint="At least 8 characters" error={short ? 'Too short' : null}>
              {(id, describedBy) => (
                <Input id={id} type="password" autoComplete="new-password" aria-describedby={describedBy} aria-invalid={short || undefined} value={next} onChange={(e) => setNext(e.target.value)} />
              )}
            </Field>
            <Field label="Repeat new password" error={mismatch ? 'Does not match' : error}>
              {(id, describedBy) => (
                <Input id={id} type="password" autoComplete="new-password" aria-describedby={describedBy} aria-invalid={mismatch || undefined} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
              )}
            </Field>
            <div>
              <Button type="submit" disabled={pending || !current || next.length < 8 || next !== confirm}>
                {pending ? 'Saving' : 'Change password'}
              </Button>
            </div>
          </form>
        </Panel>
      </div>
    </>
  )
}
