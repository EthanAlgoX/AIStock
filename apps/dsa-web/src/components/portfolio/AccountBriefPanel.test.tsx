import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import AccountBriefPanel from './AccountBriefPanel';

const api = vi.hoisted(() => ({ read: vi.fn(), save: vi.fn(), draft: vi.fn(), confirm: vi.fn() }));
const getAccounts = vi.hoisted(() => vi.fn());
vi.mock('../../api/portfolioDaily', () => ({ portfolioDailyApi: api }));
vi.mock('../../api/portfolio', () => ({ portfolioApi: { getAccounts } }));

const plan = { enabled: false, notify: false, run_at: '17:30', timezone: 'America/New_York', revision: 1 };
const view = { plan, current: {
  as_of: '2026-01-05', coverage: { current: 0, missing: 1, stale: 0 },
  totals: { USD: { cost: 100, market_value: null, unrealized: null } },
  positions: [{ symbol: 'AAPL', market: 'us', currency: 'USD', quantity: 1, price: null, state: 'missing', change_pct: null }],
} };
const draft = { id: 'd', account_id: 1, symbol: 'AAPL', side: 'buy', quantity: 1, price: 100,
  currency: 'USD', trade_date: '2026-01-05', can_confirm: true };
const saved = vi.fn();
const mount = async () => {
  render(<UiLanguageProvider><AccountBriefPanel onSaved={saved} /></UiLanguageProvider>);
  await screen.findByText('AAPL');
};
const preview = async () => {
  fireEvent.change(screen.getByLabelText('Fill description'), { target: { value: '2026-01-05 BUY AAPL 1 @ 100' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview draft' }));
};

describe('account facts and confirmed fills', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    localStorage.setItem('dsa.uiLanguage', 'en');
    getAccounts.mockResolvedValue({ accounts: [
      { id: 1, name: 'Primary', baseCurrency: 'USD' }, { id: 2, name: 'Other', baseCurrency: 'USD' },
    ] });
    api.read.mockResolvedValue(view);
    api.save.mockResolvedValue({ ...plan, enabled: true, notify: true, revision: 2 });
    api.draft.mockResolvedValue(draft);
    api.confirm.mockResolvedValue({ id: 1, replayed: false });
  });

  it('drops a draft on account removal and waits for an explicit new selection', async () => {
    await mount();
    await preview();
    await screen.findByRole('button', { name: 'Confirm ledger entry' });
    getAccounts.mockResolvedValue({ accounts: [{ id: 2, name: 'Other', baseCurrency: 'USD' }] });
    fireEvent.focus(window);
    await screen.findByText('Account unavailable. Choose another account.');
    expect(screen.getByRole('combobox')).toHaveValue('');
    expect(screen.queryByRole('button', { name: 'Confirm ledger entry' })).not.toBeInTheDocument();
    expect(api.read).not.toHaveBeenCalledWith(2);
    expect(api.confirm).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
    await waitFor(() => expect(api.read).toHaveBeenCalledWith(2));
    expect(screen.getByLabelText('Fill description')).toHaveValue('');
  });

  it('explains incomplete totals and saves only an explicitly enabled schedule', async () => {
    await mount();
    expect(screen.getByText(/Totals for value/)).toBeVisible();
    expect(screen.getByText(/Unrealized P&L —/)).toBeVisible();
    const notify = screen.getByLabelText(/Send coverage/);
    expect(notify).toBeDisabled();
    fireEvent.click(screen.getByLabelText('Save a daily brief'));
    fireEvent.click(notify);
    fireEvent.click(screen.getByRole('button', { name: 'Save daily schedule' }));
    await screen.findByText('Daily schedule saved.');
    expect(api.save).toHaveBeenCalledWith(1, { ...plan, enabled: true, notify: true });
    expect(api.confirm).not.toHaveBeenCalled();
  });

  it.each([
    ['partial_unknown', 'Some channels accepted, others unconfirmed'],
    ['unknown', 'Delivery unconfirmed'],
    ['partial', 'Some channels failed'],
  ])('describes the saved report receipt %s', async (delivery, label) => {
    api.read.mockResolvedValue({ ...view, latest: { report: view.current, delivery } });
    render(<UiLanguageProvider><AccountBriefPanel onSaved={saved} /></UiLanguageProvider>);
    expect(await screen.findByText(/Last saved/)).toHaveTextContent(label);
  });

  it('requires a separate human confirmation and reloads ledger state', async () => {
    await mount();
    await preview();
    const confirm = await screen.findByRole('button', { name: 'Confirm ledger entry' });
    expect(api.confirm).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await screen.findByText('Fill recorded.');
    expect(api.confirm).toHaveBeenCalledWith(1, 'd');
    expect(api.read).toHaveBeenCalledTimes(2);
    expect(saved).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button', { name: 'Confirm ledger entry' })).not.toBeInTheDocument();
  });

  it('discards the previous draft on an account change and blocks incomplete entries', async () => {
    await mount();
    await preview();
    await screen.findByRole('button', { name: 'Confirm ledger entry' });
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
    await waitFor(() => expect(api.read).toHaveBeenCalledWith(2));
    await screen.findByText('AAPL');
    expect(screen.queryByRole('button', { name: 'Confirm ledger entry' })).not.toBeInTheDocument();
    api.draft.mockResolvedValue({ ...draft, account_id: 2, side: 'holding', can_confirm: false });
    await preview();
    await screen.findByText(/Draft only/);
    expect(screen.queryByRole('button', { name: 'Confirm ledger entry' })).not.toBeInTheDocument();
    expect(api.confirm).not.toHaveBeenCalled();
  });

  it('keeps rejected fill text editable without offering a lost-receipt retry', async () => {
    api.draft.mockResolvedValue({ ...draft, side: 'sell' });
    api.confirm.mockRejectedValueOnce({ response: { status: 409, data: { error: 'portfolio_conflict', detail: {
      error: 'portfolio_oversell', trade_date: '2026-01-08', available_quantity: 10, requested_quantity: 15,
    } } } });
    await mount();
    await preview();
    const input = screen.getByLabelText('Fill description') as HTMLInputElement;
    const text = input.value;
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm ledger entry' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('a shortfall of 5');
    expect(input).toHaveValue(text);
    expect(screen.queryByRole('button', { name: 'Retry the same draft' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Preview draft' })).toBeEnabled();
    expect(saved).not.toHaveBeenCalled();
  });
  it('recovers a lost confirmation receipt by retrying the same draft', async () => {
    api.confirm.mockRejectedValueOnce(new Error('connection interrupted')).mockResolvedValueOnce({ id: 1, replayed: true });
    await mount();
    await preview();
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm ledger entry' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Retry the same draft' }));
    await screen.findByText('Already recorded. No duplicate entry was made.');
    expect(api.confirm.mock.calls).toEqual([[1, 'd'], [1, 'd']]);
    expect(api.draft).toHaveBeenCalledOnce();
    expect(saved).toHaveBeenCalledOnce();
  });

  it('shows holding differences as a read-only comparison', async () => {
    api.draft.mockResolvedValue({ ...draft, can_confirm: false, side: 'holding', trade_date: null,
      comparison: { as_of: '2026-01-05', ledger_quantity: 5, ledger_avg_cost: 90, quantity_delta: -4, cost_delta: 10, matches: false },
    });
    await mount();
    fireEvent.change(screen.getByLabelText('Fill description'), { target: { value: 'HOLD AAPL 1 COST 100 USD' } });
    fireEvent.click(screen.getByRole('button', { name: 'Preview draft' }));
    await screen.findByText('Holding differs from the ledger');
    expect(screen.getByText(/Statement minus ledger · quantity -4/)).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Confirm ledger entry' })).not.toBeInTheDocument();
    expect(api.confirm).not.toHaveBeenCalled();
  });
});
