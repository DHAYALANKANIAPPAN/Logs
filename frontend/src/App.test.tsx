import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi, beforeEach } from 'vitest'

import { App } from './App'
import { TOKEN_KEY } from './api'

vi.stubEnv('VITE_USE_MOCK', 'true')

const sourceFiles = import.meta.glob(
  ['./**/*.ts', './**/*.tsx', './**/*.json', './**/*.css', '!./**/*.test.ts', '!./**/*.test.tsx'],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

function renderApp() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  )
}

describe('Autoheal SaaS Console', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('has no chaos, simulate, or scenario traces anywhere in frontend/src', () => {
    const entries = Object.entries(sourceFiles)
    expect(entries.length).toBeGreaterThan(5)
    for (const [, raw] of entries) {
      const content = raw.toLowerCase()
      expect(content).not.toContain('chaos')
      expect(content).not.toContain('simulate')
      expect(content).not.toContain('scenario')
    }
  })

  it('creates a workspace, shows admin token once, and connects Docker, K8s, and VM apps', async () => {
    const user = userEvent.setup()
    renderApp()

    expect(screen.getByRole('heading', { name: 'Create workspace' })).toBeInTheDocument()
    await user.type(screen.getByPlaceholderText('acme-prod'), 'acme-prod')
    await user.click(screen.getAllByRole('button', { name: 'Create workspace' })[1])

    expect(await screen.findByText('Workspace created')).toBeInTheDocument()
    expect(screen.getByText('ah_mock0001_workspace_secret')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Continue to dashboard' }))

    expect(await screen.findByRole('heading', { name: 'Overview' })).toBeInTheDocument()
    expect(localStorage.getItem(TOKEN_KEY)).toBe('ah_mock0001_workspace_secret')
    expect(screen.queryByText('ah_mock0001_workspace_secret')).not.toBeInTheDocument()
    expect(screen.queryByText(/chaos/i)).not.toBeInTheDocument()

    // Navigate to Apps and open Connect app modal
    await user.click(screen.getByRole('link', { name: 'Apps' }))
    await user.click(screen.getByRole('button', { name: 'Connect app' }))
    const steps = screen.getByRole('list', { name: 'Onboarding steps' })
    expect(steps.querySelector('[aria-current="step"]')).toHaveTextContent('Details')

    // Inline validation check
    await user.type(screen.getByLabelText('App name'), 'bad app!')
    await user.click(screen.getByRole('button', { name: 'Generate connector' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/must start with a letter/i)

    // Connect Docker app
    const nameInput = screen.getByLabelText('App name')
    await user.clear(nameInput)
    await user.type(nameInput, 'billing-docker')
    await user.type(screen.getByLabelText('Container name'), 'billing-docker')
    await user.click(screen.getByRole('button', { name: 'Generate connector' }))

    expect(await screen.findByText(/docker compose -f autoheal-connector\.yml up -d/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Check connection' }))
    expect(await screen.findByText(/billing-docker is connected/i)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Open app' }))
    expect(await screen.findByRole('heading', { name: 'billing-docker' })).toBeInTheDocument()

    // Connect Kubernetes app
    await user.click(screen.getByRole('button', { name: 'Back to apps' }))
    await user.click(screen.getByRole('button', { name: 'Connect app' }))
    await user.type(screen.getByLabelText('App name'), 'checkout-k8s')
    await user.click(screen.getByRole('button', { name: /Kubernetes/i }))
    await user.type(screen.getByLabelText('Deployment workload'), 'checkout')
    await user.click(screen.getByRole('button', { name: 'Generate connector' }))
    await waitFor(() => expect(screen.getByText(/kubectl get deploy -n demo checkout/)).toBeInTheDocument())
    await user.click(screen.getByRole('button', { name: 'Close' }))

    // Connect VM app
    await user.click(screen.getByRole('button', { name: 'Connect app' }))
    await user.type(screen.getByLabelText('App name'), 'worker-vm')
    await user.click(screen.getByRole('button', { name: /Linux server/i }))
    await user.type(screen.getByLabelText('Systemd unit'), 'worker.service')
    await user.click(screen.getByRole('button', { name: 'Generate connector' }))
    await waitFor(() => expect(screen.getByText(/sudo bash install-autoheal-connector\.sh/)).toBeInTheDocument())
  }, 15000)
})
