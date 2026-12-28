import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import HoldingsPage from '../HoldingsPage';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import type { HoldingsDashboard } from '../../api/portfolioResearch';

const api = vi.hoisted(() => ({ dashboard: vi.fn(), run: vi.fn() }));
vi.mock('../../api/portfolioResearch', () => ({ portfolioResearchApi: api }));
vi.mock('../../components/portfolio/HoldingPlanEditor', () => ({ default: () => <div>Plan editor</div> }));
vi.mock('../../components/portfolio/HoldingEntryForm', () => ({ default: () => <div>Entry form</div> }));
const data: HoldingsDashboard = { asOf: '2026-09-08', rules: { lossPct: 10, profitPct: 20, dailyMovePct: 5 }, watches: [],
  items: [{
  accountId: 1, accountName: 'Test account', stockName: 'Apple Inc.', taskId: 'task', supported: true, alerts: ['loss_review'], schedule: null,
  position: { symbol: 'AAPL', market: 'us', currency: 'USD', quantity: 10, avg_cost: 100, last_price: 89, unrealized_pnl_pct: -11, price_available: true, price_stale: false, price_date: '2026-09-08', price_source: 'history_close' },
  run: { id: 'run', status: 'completed', createdAt: '2026-09-08T08:00:00Z', error: null, currentSession: true },
  brief: { name: 'Apple', summary: 'Review the trend before reducing exposure.', action: 'hold', advice: 'Observe', trend: 'Sideways', changePct: -4, strategy: null },
}] };
const mount = () => render(<UiLanguageProvider><MemoryRouter><HoldingsPage /></MemoryRouter></UiLanguageProvider>);

describe('holdings research desk', () => {
  beforeEach(() => { vi.resetAllMocks(); localStorage.setItem('dsa.uiLanguage', 'en'); api.dashboard.mockResolvedValue(data); api.run.mockResolvedValue({ id: 'new' }); });
  it('separates stale positions from actionable risks even with old alert labels', async () => {
    const current = data.items[0];
    api.dashboard.mockResolvedValue({ ...data, items: [
      current,
      { ...current, accountId: 2, accountName: 'Other', stockName: 'Stale example',
        position: { ...current.position, symbol: 'MSFT', price_stale: true } },
    ] });
    mount();
    const pending = await screen.findByRole('button', { name: '1 awaiting price verification' });
    fireEvent.click(pending);
    expect(screen.getByRole('combobox', { name: 'Filter holdings' })).toHaveValue('unpriced');
    expect(screen.getByRole('heading', { name: 'Stale example' })).toBeVisible();
    expect(screen.getByText('Price unverified · no action')).toBeVisible();
    expect(screen.queryByText('Loss threshold · review reduction')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Apple Inc.' })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: 'Filter holdings' }), { target: { value: 'risk' } });
    expect(screen.queryByRole('heading', { name: 'Stale example' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Apple Inc.' })).toBeVisible();
  });
  it('leads with short research and keeps settings closed, with English-only chrome', async () => {
    const view = mount();
    await screen.findByText('Review the trend before reducing exposure.');
    expect(screen.getByText('Loss threshold · review reduction')).toBeVisible();
    expect(screen.queryByText('Plan editor')).not.toBeInTheDocument();
    expect(view.container.textContent).not.toMatch(/[\u3400-\u9fff]/);
    fireEvent.click(screen.getByRole('button', { name: 'Tracking schedule & strategy' }));
    expect(screen.getByText('Plan editor')).toBeVisible();
    expect(screen.getByRole('link', { name: 'Full research & progress' })).toHaveAttribute('href', '/stock-research?run=run');
    expect(screen.getByRole('heading', { name: 'Apple Inc.' })).toBeVisible();
    expect(screen.getByText('AAPL · US · USD')).toBeVisible();
  });
  it.each([
    ['position_changed', 'Your position changed.'],
    ['method_changed', 'Your research method changed.'],
    ['session_changed', 'The trading session changed.'],
    ['unverified_snapshot', 'The previous research inputs could not be verified.'],
  ])('hides stale results and allows a replacement for %s', async (staleReason, message) => {
    api.dashboard.mockResolvedValue({ ...data, items: [{ ...data.items[0], run: {
      ...data.items[0].run, status: 'running', currentSession: false, staleReason,
    } }] });
    mount();
    expect(await screen.findByText('Historical research · update needed')).toBeVisible();
    expect(screen.getByText((text) => text.startsWith(message))).toBeVisible();
    expect(screen.queryByText('Review the trend before reducing exposure.')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Research holding' })).toBeEnabled();
    expect(screen.getByRole('link', { name: 'Full research & progress' })).toHaveAttribute('href', '/stock-research?run=run');
  });
  it('restores background state after mounting and prevents duplicate submission', async () => {
    api.dashboard.mockResolvedValue({ ...data, items: [{ ...data.items[0], run: { ...data.items[0].run, status: 'running' }, brief: null }] });
    mount();
    expect(await screen.findByRole('button', { name: 'Researching' })).toBeDisabled();
    expect(screen.getByText(/Fetching evidence and researching in the background/)).toBeVisible();
    expect(api.run).not.toHaveBeenCalled();
  });
  it('offers filter recovery rather than onboarding when holdings already exist', async () => {
    mount(); await screen.findByText('Apple Inc.');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search holdings' }), {target: {value: 'missing-stock'}});
    expect(screen.getByText('No matching holdings')).toBeVisible();
    expect(screen.queryByText('Start with what you own')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', {name: 'Clear filters'}));
    expect(screen.getByText('Apple Inc.')).toBeVisible();
    expect(api.run).not.toHaveBeenCalled();
  });
  it('filters holdings by the displayed name as well as report name', async () => {
    mount(); await screen.findByText('Apple Inc.');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search holdings' }), { target: { value: '  Apple Inc.  ' } });
    expect(screen.getByRole('heading', { name: 'Apple Inc.' })).toBeVisible();
  });
  it('separates watch filters from holding filters and restores each selection', async () => {
    api.dashboard.mockResolvedValue({ ...data, watches: [{ symbol: '600000', market: 'cn', stockName: 'Example bank', taskId: 'watch', supported: true, schedule: null, run: null, brief: null }] });
    mount(); await screen.findByText('Apple Inc.');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search holdings' }), { target: { value: 'Apple' } });
    fireEvent.change(screen.getByRole('combobox', { name: 'Filter holdings' }), { target: { value: 'us' } });
    fireEvent.click(screen.getByRole('button', { name: 'Watch stock briefs 1' }));
    expect(screen.getByRole('heading', { name: 'Example bank' })).toBeVisible();
    expect(screen.queryByRole('heading', { name: 'Apple Inc.' })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: 'Filter watch stocks' }), { target: { value: 'us' } });
    expect(screen.getByText('No matching watch stocks')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(screen.getByRole('heading', { name: 'Example bank' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Holding briefs 1' }));
    expect(screen.getByRole('searchbox', { name: 'Search holdings' })).toHaveValue('Apple');
    expect(screen.getByRole('combobox', { name: 'Filter holdings' })).toHaveValue('us');
    expect(screen.getByRole('heading', { name: 'Apple Inc.' })).toBeVisible();
    expect(api.run).not.toHaveBeenCalled();
  });
  it.each([['BTCUSDT', 'BTC'], ['1000SATSUSDT', '1000SATS']])(
    'uses the actual base asset for %s when there is no verified name', async (symbol, base) => {
      const item = { ...data.items[0], stockName: null, brief: null, position: {
        ...data.items[0].position, market: 'crypto', currency: 'USDT', symbol,
        quantity: 0.00000001, avg_cost: 0.00001234, last_price: 0.00001341,
      } };
      api.dashboard.mockResolvedValue({ ...data, items: [data.items[0], item] });
      mount();
      expect(await screen.findByRole('heading', { name: base + '/USDT' })).toBeVisible();
      expect(screen.getByText('Test account · 0.00000001 ' + base)).toBeVisible();
      expect(screen.getAllByText('0.00001234')[0]).toBeVisible();
      expect(screen.getAllByText('0.00001341')[0]).toBeVisible();
      expect(screen.getByText('Test account · 10 shares')).toBeVisible();
      expect(screen.queryByText('Name pending identification')).toBeNull();
      fireEvent.change(screen.getByLabelText('Search holdings'), { target: { value: base + '/USDT' } });
      expect(screen.getByRole('heading', { name: base + '/USDT' })).toBeVisible();
      expect(screen.queryByText('Test account · 10 shares')).toBeNull();
    },
  );
  it.each([['BTCUSD', 'USD'], ['BTCUSDT', 'CNY'], ['?USDT', 'USDT']])(
    'does not guess a spot unit for an unsupported or mismatched %s / %s', async (symbol, currency) => {
      api.dashboard.mockResolvedValue({ ...data, items: [{ ...data.items[0], stockName: null, brief: null,
        position: { ...data.items[0].position, market: 'crypto', symbol, currency },
      }] });
      mount();
      expect(await screen.findByText('Test account · 10 units')).toBeVisible();
      expect(screen.queryByText('Test account · 10 BTC')).toBeNull();
    },
  );
  it('offers crypto in both market filters and narrows each list independently', async () => {
    const crypto = { ...data.items[0], stockName: 'Bitcoin', position: {
      ...data.items[0].position, symbol: 'BTCUSDT', market: 'crypto', currency: 'USDT',
    } };
    const watch = { taskId: 'watch', supported: true, schedule: null, run: null, brief: null };
    api.dashboard.mockResolvedValue({ ...data, items: [...data.items, crypto], watches: [
      { ...watch, symbol: 'AAPL', market: 'us', stockName: 'Apple' },
      { ...watch, symbol: 'ETHUSDT', market: 'crypto', stockName: 'Ethereum' },
    ] });
    mount();
    await screen.findByText('Bitcoin');
    fireEvent.change(screen.getByLabelText('Filter holdings'), { target: { value: 'crypto' } });
    expect(screen.getByText('Bitcoin')).toBeVisible();
    expect(screen.queryByText('Apple Inc.')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Watch stock briefs 2' }));
    expect(screen.getByText('Apple')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Filter watch stocks'), { target: { value: 'crypto' } });
    expect(screen.getByText('Ethereum')).toBeVisible();
    expect(screen.queryByText('Apple')).not.toBeInTheDocument();
  });
  it('polls promptly while only a watch stock is running', async () => {
    vi.useFakeTimers();
    try {
      api.dashboard.mockResolvedValue({ ...data, items: [], watches: [{ symbol: 'AAPL', market: 'us', stockName: 'Apple', taskId: 'watch', supported: true, schedule: null, run: { ...data.items[0].run!, status: 'running' }, brief: null }] });
      mount();
      await act(async () => { await Promise.resolve(); });
      expect(api.dashboard).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
      expect(api.dashboard).toHaveBeenCalledTimes(2);
    } finally { vi.useRealTimers(); }
  });
  it('offers watch onboarding without asking for holding cost', async () => {
    mount(); await screen.findByText('Apple Inc.');
    fireEvent.click(screen.getByRole('button', { name: 'Watch stock briefs 0' }));
    expect(screen.getByText('Start with a stock you follow')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Add your first watch stock' })).toBeVisible();
    expect(screen.queryByText('Start with what you own')).not.toBeInTheDocument();
  });
  it('refreshes quotes explicitly and does not immediately overwrite them with a cached read', async () => {
    mount(); await screen.findByText('Apple Inc.');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh prices' }));
    await waitFor(() => expect(api.dashboard).toHaveBeenLastCalledWith(true));
    expect(api.dashboard).toHaveBeenCalledTimes(2);
  });
  it('does not hide research errors behind configuration', async () => {
    api.dashboard.mockResolvedValue({ ...data, items: [{ ...data.items[0], run: { ...data.items[0].run, status: 'failed', error: 'No market data' }, brief: null }] });
    mount();
    expect(await screen.findByRole('alert')).toHaveTextContent('No market data');
  });
  it('submits a holding by account and stock, not just a stock symbol', async () => {
    mount(); await screen.findByText('Apple Inc.');
    fireEvent.click(screen.getByRole('button', { name: 'Research holding' }));
    await waitFor(() => expect(api.run).toHaveBeenCalledWith(1, 'AAPL'));
  });
  it('shows a separately aggregated recommendation trajectory without changing the report summary', async () => {
    api.dashboard.mockResolvedValue({ ...data, items: [{ ...data.items[0], brief: {
      ...data.items[0].brief!, holdingRecommendation: { category: 'reduce', label: 'Reduce exposure', score: 40, basis: 'Risk limits weakened.', source: 'current_independent_report' },
      recommendationHistory: [
        { session: '2026-09-05', createdAt: '2026-09-05T08:00:00Z', category: 'hold_positive', label: 'Hold positive', score: 60 },
        { session: '2026-09-08', createdAt: '2026-09-08T08:00:00Z', category: 'reduce', label: 'Reduce exposure', score: 40 },
      ], recommendationTrend: { direction: 'falling', change: -20, sessions: 2 },
    } }] });
    mount();
    expect(await screen.findByText('Model view · Reduce exposure（40）')).toBeVisible();
    expect(screen.getByText('Holding recommendation trajectory')).toBeVisible();
    expect(screen.getByText('Aggregates completed independent reports; never used as input to the next run.')).toBeVisible();
    expect(screen.getByText('Review the trend before reducing exposure.')).toBeVisible();
  });
});

it('shows JEV confidence without the old report or full-research link', async () => {
  localStorage.setItem('dsa.uiLanguage', 'en');
  api.dashboard.mockResolvedValue({ ...data, items: [{ ...data.items[0], decisionBackend: 'jev',
    decision: { backend: 'jev', symbol: 'AAPL', scope: 'holding', category: 'hold', confidence: 0.73, model: 'jev-test', asOf: '2026-09-21' } }] });
  mount();
  expect(await screen.findByText('73.0%')).toBeVisible();
  expect(screen.queryByText('Review the trend before reducing exposure.')).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Full research & progress' })).not.toBeInTheDocument();
});
