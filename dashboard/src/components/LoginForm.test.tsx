import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { LoginForm } from './LoginForm'

describe('LoginForm', () => {
  it('submits the entered token and clears the field', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined)
    render(<LoginForm pending={false} error={null} onSubmit={onSubmit} />)
    const input = screen.getByLabelText(/local proxy token/i)
    await userEvent.type(input, 'my-secret-token')
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(onSubmit).toHaveBeenCalledWith('my-secret-token')
    expect(input).toHaveValue('')
  })

  it('shows the error message when sign-in fails', () => {
    render(<LoginForm pending={false} error="invalid token" onSubmit={vi.fn()} />)
    expect(screen.getByRole('alert')).toHaveTextContent('invalid token')
  })

  it('disables the submit button while pending or empty', () => {
    render(<LoginForm pending={true} error={null} onSubmit={vi.fn()} />)
    expect(screen.getByRole('button', { name: /signing in/i })).toBeDisabled()
  })
})
