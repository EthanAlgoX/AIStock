import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import HoldingsPage from '../../pages/HoldingsPage';
import OwnerOverview from './OwnerOverview';

const api = vi.hoisted(() => ({
  auth: vi.fn(), inbox: vi.fn(), accounts: vi.fn(), status: vi.fn(), read: vi.fn(), runs: vi.fn(),
}));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: api.auth }));
vi.mock('../../api', () => ({ default: { get: api.inbox } }));
vi.mock('../../api/portfolio', () => ({ portfolioApi: { getAccounts: api.accounts } }));
vi.mock('../../api/portfolioDaily', () => ({ portfolioDailyApi: { read: api.read } }));
vi.mock('../../api/alerts', () => ({ alertsApi: { status: api.status } }));
vi.mock('../../api/workspace', () => ({ workspaceApi: { runHistory: api.runs } }));
vi.mock('../../api/portfolioResearch', () => ({ portfolioResearchApi: { dashboard: async () => ({ items: [], watches: [] }) } }));

function Home() {
  return <UiLanguageProvider><MemoryRouter><Routes>
    <Route path="/" element={<OwnerOverview />} />
    <Route path="/portfolio" element={<HoldingsPage />} />
  </Routes></MemoryRouter></UiLanguageProvider>;
}

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.setItem('dsa.uiLanguage', 'en');
  api.auth.mockReturnValue({ deploymentMode: 'local', role: null });
  api.inbox.mockResolvedValue({ data: { items: [{ read: false, content: 'secret-body' }, { read: true }] } });
  api.status.mockResolvedValue({ coverageGaps: [{}, {}] });
  api.runs.mockResolvedValue({ total: 42 });
  api.accounts.mockResolvedValue({ accounts: [{ id: 3, name: 'secret-account', baseCurrency: 'CNY' }] });
  api.read.mockResolvedValue({
    plan: { enabled: true, run_at: '16:30', timezone: 'Asia/Shanghai' },
    current: { coverage: {}, positions: [], totals: {} },
  });
});

it.each([
  { deploymentMode: 'server', role: 'member', loggedIn: true },
  { deploymentMode: 'local', role: 'member', loggedIn: true },
  { deploymentMode: 'server', role: 'admin', loggedIn: false },
  { deploymentMode: 'legacy', role: 'admin', loggedIn: true },
  { deploymentMode: 'local', isLoading: true },
  {},
])('issues no private requests when the owner is not confirmed (%j)', auth => {
  api.auth.mockReturnValue(auth);
  const view = render(<Home />);
  expect(view.container).toBeEmptyDOMElement();
  for (const call of [api.inbox, api.status, api.runs, api.accounts, api.read]) expect(call).not.toHaveBeenCalled();
});

it('removes owner-only data on an identity change and exposes only current counts', async () => {
  api.auth.mockReturnValue({ deploymentMode: 'server', role: 'admin', loggedIn: true });
  const view = render(<Home />);
  expect(await screen.findByText('Unread in last 10 · 1')).toBeVisible();
  expect(screen.getByRole('link', { name: /Inbox/ })).toHaveAttribute('href', '/alerts');
  expect(screen.getByRole('link', { name: /Recent · 2/ })).toHaveAttribute('href', '/alerts#coverage');
  expect(screen.getByRole('link', { name: /Total · 42/ })).toHaveAttribute('href', '/runs');
  expect(view.container.textContent).not.toContain('secret-');
  api.auth.mockReturnValue({ deploymentMode: 'server', role: 'member', loggedIn: true });
  view.rerender(<Home />);
  expect(view.container).toBeEmptyDOMElement();
});

it.each([['Reconcile', '#reconcile'], ['Daily brief', '#daily-brief']])('opens the right account tool from %s', async (name, hash) => {
  const view = render(<Home />);
  expect(await screen.findByText('16:30')).toBeVisible();
  const link = screen.getByRole('link', { name: new RegExp(name) });
  expect(link).toHaveAttribute('href', '/portfolio' + hash);
  fireEvent.click(link);
  expect(await screen.findByLabelText('Fill description')).toBeVisible();
  expect(view.container.querySelector(hash)).toBeVisible();
});

it('keeps partial results and never attributes one account schedule to multiple accounts', async () => {
  api.accounts.mockResolvedValue({ accounts: [{ id: 1 }, { id: 2 }] });
  api.inbox.mockRejectedValue(new Error('unavailable'));
  render(<Home />);
  expect(await screen.findByText('Choose account')).toBeVisible();
  expect(screen.getByText('Unavailable')).toBeVisible();
  expect(screen.getByText('Accounts · 2')).toBeVisible();
  expect(api.read).not.toHaveBeenCalled();
});
