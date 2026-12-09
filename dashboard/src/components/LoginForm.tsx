import { useId, useState } from 'react'
import type { FormEvent } from 'react'

interface LoginFormProps {
  pending: boolean
  error: string | null
  onSubmit: (token: string) => Promise<void>
}

/** Local-token sign-in. The token never touches storage; it is cleared from the field on submit. */
export function LoginForm({ pending, error, onSubmit }: LoginFormProps) {
  const [token, setToken] = useState('')
  const fieldId = useId()

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const value = token
    setToken('')
    try {
      await onSubmit(value)
    } catch {
      // Error surfaced via `error` prop; nothing further to do here.
    }
  }

  return (
    <section className="panel login-panel" aria-labelledby={`${fieldId}-heading`}>
      <h2 id={`${fieldId}-heading`}>Local management session</h2>
      <p className="text-secondary">
        Enter the value from this machine's Hermes <code>routewise-token</code> file. It is never sent anywhere but
        this request, and the dashboard never stores it.
      </p>
      <form onSubmit={handleSubmit}>
        <label htmlFor={fieldId}>Local proxy token</label>
        <input
          id={fieldId}
          type="password"
          autoComplete="off"
          required
          value={token}
          onChange={(e) => setToken(e.target.value)}
          aria-describedby={error ? `${fieldId}-error` : undefined}
          aria-invalid={error ? true : undefined}
        />
        <button type="submit" disabled={pending || token.length === 0}>
          {pending ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
      {error ? (
        <p id={`${fieldId}-error`} role="alert" className="form-error">
          {error}
        </p>
      ) : null}
    </section>
  )
}
