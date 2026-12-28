import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import HoldingEntryForm from './HoldingEntryForm';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';

const mocks = vi.hoisted(() => ({ getAccounts: vi.fn(), createTrade: vi.fn(), createAccount: vi.fn(), index: vi.fn(), setBackend: vi.fn() }));
vi.mock('../../api/portfolioResearch', () => ({ portfolioResearchApi: mocks }));
vi.mock('../../api/portfolio', () => ({ portfolioApi: mocks }));
vi.mock('../../hooks/useStockIndex', () => ({ useStockIndex: () => ({ index: mocks.index() }) }));
const index = [
  { market: 'CN', canonicalCode: '600519.SH', displayCode: '600519', nameZh: '贵州茅台', nameEn: 'Kweichow Moutai' },
  { market: 'HK', canonicalCode: '00700.HK', displayCode: '00700', nameZh: '腾讯控股', nameEn: 'Tencent' },
  { market: 'US', canonicalCode: 'AAPL.US', displayCode: 'AAPL', nameZh: '苹果', nameEn: 'Apple' },
];

async function enter(market: string, symbol: string, sell = false) {
  render(<UiLanguageProvider><HoldingEntryForm onSaved={vi.fn()} /></UiLanguageProvider>);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Save record' })).toBeEnabled());
  fireEvent.change(screen.getByLabelText('Stock market'), { target: { value: market } });
  if (sell) fireEvent.change(screen.getByLabelText('Record type'), { target: { value: 'sell' } });
  fireEvent.change(screen.getByLabelText(/^Stock code or name/), { target: { value: symbol } });
  fireEvent.change(screen.getByLabelText('Shares'), { target: { value: '10' } });
  fireEvent.change(screen.getByLabelText(/Price \/ opening cost per share/), { target: { value: '100' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save record' }));
}

describe('holding stock code contract', () => {
  beforeEach(() => {
    vi.resetAllMocks(); localStorage.setItem('dsa.uiLanguage', 'en');
    mocks.index.mockReturnValue(index);
    mocks.getAccounts.mockResolvedValue({ accounts: [{ id: 1, name: 'Test', baseCurrency: 'CNY' }] });
    mocks.createTrade.mockResolvedValue({ id: 1 });
    mocks.setBackend.mockResolvedValue({});
  });
  it.each([
    ['cn', '600519.SH', '600519'], ['cn', '600519', '600519'], ['cn', '贵州茅台', '600519'],
    ['cn', 'kweichow moutai', '600519'], ['cn', 'sh600519', '600519'], ['cn', '920748.BJ', '920748'],
    ['hk', '00700.HK', 'HK00700'], ['hk', '腾讯控股', 'HK00700'], ['hk', '700', 'HK00700'],
    ['us', 'AAPL.US', 'AAPL'], ['us', 'apple', 'AAPL'], ['us', 'BRK.B', 'BRK.B'],
  ])('normalizes %s input %s to %s', async (market, input, symbol) => {
    await enter(market, input);
    await waitFor(() => expect(mocks.createTrade).toHaveBeenCalledWith(expect.objectContaining({ market, symbol })));
    expect(mocks.createAccount).not.toHaveBeenCalled();
  });
  it('shows the affected later sale and its exact shortfall without floating point noise', async () => {
    mocks.createTrade.mockRejectedValue({ response: { status: 409, data: {
      error: 'portfolio_oversell', message: 'Oversell detected',
      detail: { trade_date: '2026-01-08', requested_quantity: 15.3, available_quantity: 10.1 },
    } } });
    await enter('cn', '600519', true);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'On 2026-01-08, this entry would leave 10.1 available for a sale of 15.3, a shortfall of 5.2.',
    );
    expect(screen.getByLabelText('Shares')).toHaveValue(10);
    expect(mocks.createTrade).toHaveBeenCalledTimes(1);
  });
  it('keeps the generic error for an incomplete or inconsistent conflict', async () => {
    mocks.createTrade.mockRejectedValue({ response: { status: 409, data: {
      error: 'portfolio_oversell', message: 'Oversell detected',
      detail: { trade_date: '2026-02-30', requested_quantity: 1, available_quantity: 2 },
    } } });
    await enter('cn', '600519', true);
    const alert = await screen.findByRole('alert');
    expect(alert).not.toHaveTextContent('2026-02-30');
    expect(alert).not.toHaveTextContent('shortfall');
  });
  it('accepts qualified codes before the index loads', async () => {
    mocks.index.mockReturnValue([]); await enter('cn', '000001.SZ');
    await waitFor(() => expect(mocks.createTrade).toHaveBeenCalledWith(expect.objectContaining({ symbol: '000001' })));
  });
  it('shows the base quantity and quote price for spot pairs without changing the recorded trade', async () => {
    render(<UiLanguageProvider><HoldingEntryForm onSaved={vi.fn()} /></UiLanguageProvider>);
    const save = screen.getByRole('button', { name: 'Save record' });
    await waitFor(() => expect(save).toBeEnabled());
    const market = screen.getByLabelText('Stock market');
    fireEvent.change(market, { target: { value: 'crypto' } });
    const symbol = screen.getByLabelText('Spot pair');
    expect(screen.getByLabelText('Quantity')).toBeVisible();
    expect(screen.queryByLabelText('Shares')).toBeNull();
    fireEvent.change(symbol, { target: { value: 'btcusdt' } });
    expect(screen.getByLabelText('Quantity · BTC')).toBeVisible();
    fireEvent.change(symbol, { target: { value: 'ethusdt' } });
    expect(screen.queryByLabelText('Quantity · BTC')).toBeNull();
    fireEvent.change(screen.getByLabelText('Quantity · ETH'), { target: { value: '0.00000001' } });
    fireEvent.change(screen.getByLabelText('Unit price / opening cost · USDT/ETH'), { target: { value: '100' } });
    fireEvent.click(save);
    await waitFor(() => expect(mocks.createTrade).toHaveBeenCalledWith(expect.objectContaining({
      accountId: 1, symbol: 'ETHUSDT', market: 'crypto', currency: 'USDT', quantity: 0.00000001, price: 100,
    })));
    expect(mocks.createTrade).toHaveBeenCalledOnce();
    fireEvent.change(market, { target: { value: 'cn' } });
    expect(screen.getByLabelText('Shares')).toBeVisible();
    expect(screen.getByLabelText('Price / opening cost per share · CNY')).toBeVisible();
  });
  it('blocks future holdings before creating an account or posting a trade and allows a corrected date', async () => {
    mocks.getAccounts.mockResolvedValue({ accounts: [] });
    mocks.createAccount.mockResolvedValue({ id: 3, name: 'Test', baseCurrency: 'CNY' });
    render(<UiLanguageProvider><HoldingEntryForm asOf="2026-12-26" onSaved={vi.fn()} /></UiLanguageProvider>);
    const save = screen.getByRole('button', { name: 'Save record' });
    await waitFor(() => expect(save).toBeEnabled());
    const name = screen.getByLabelText('Account name');
    expect(name).toHaveAttribute('maxlength', '64');
    fireEvent.change(name, { target: { value: '   ' } });
    expect(save).toBeDisabled();
    fireEvent.change(name, { target: { value: 'Test' } });
    fireEvent.change(screen.getByLabelText(/^Stock code or name/), { target: { value: '600519' } });
    fireEvent.change(screen.getByLabelText('Shares'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText(/Price \/ opening cost per share/), { target: { value: '100' } });
    const date = screen.getByLabelText('Record date');
    expect(date).toHaveAttribute('max', '2026-12-26');
    fireEvent.change(date, { target: { value: '2026-12-28' } });
    expect(screen.getByRole('alert')).toHaveTextContent('future date');
    expect(save).toBeDisabled();
    fireEvent.submit(save.closest('form')!);
    expect(mocks.createAccount).not.toHaveBeenCalled();
    expect(mocks.createTrade).not.toHaveBeenCalled();
    expect(mocks.setBackend).not.toHaveBeenCalled();
    fireEvent.change(date, { target: { value: '2026-12-26' } });
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.click(save);
    await waitFor(() => expect(mocks.setBackend).toHaveBeenCalledWith(3, '600519', 'llm'));
    expect(mocks.createTrade).toHaveBeenCalledWith(expect.objectContaining({ accountId: 3, tradeDate: '2026-12-26' }));
  });
  it.each([['cn', '00700.HK'], ['hk', '600519.SH'], ['us', 'HK00700'], ['cn', 'unknown stock']])('keeps market validation for %s / %s', async (market, symbol) => {
    await enter(market, symbol);
    expect(await screen.findByRole('alert')).toHaveTextContent('Enter a stock code matching the market');
    expect(mocks.createTrade).not.toHaveBeenCalled(); expect(mocks.createAccount).not.toHaveBeenCalled();
  });
  it('retries the model preference without recording the holding twice', async () => {
    mocks.setBackend.mockRejectedValueOnce(new Error('configuration unavailable')).mockResolvedValueOnce({});
    await enter('cn', '600519');
    await screen.findByText(/The transaction is saved/);
    fireEvent.change(screen.getByLabelText('Analysis model'), { target: { value: 'jev' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save record' }));
    await waitFor(() => expect(mocks.setBackend).toHaveBeenLastCalledWith(1, '600519', 'jev'));
    expect(mocks.createTrade).toHaveBeenCalledTimes(1);
  });

});
