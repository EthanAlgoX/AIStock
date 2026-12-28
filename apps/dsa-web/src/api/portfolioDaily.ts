import apiClient from './index';

export type DailyPlan = {
  enabled: boolean; notify: boolean; run_at: string; timezone: string; revision: number;
};
export type DailyBrief = {
  account_id: number; as_of: string; timezone: string;
  coverage: { current: number; stale: number; missing: number };
  positions: Array<{
    symbol: string; market: string; currency: string; quantity: number; avg_cost: number;
    price: number | null; price_date: string | null; previous_date: string | null;
    change_pct: number | null; state: 'missing' | 'stale' | 'current';
  }>;
  totals: Record<string, { cost: number; market_value: number | null; unrealized: number | null }>;
  // Older saved briefs predate the per-currency activity breakdown.
  activity?: Record<string, {
    deposits: number; withdrawals: number; net_deposits: number;
    buy_amount: number; sell_amount: number; fees: number; taxes: number;
  }>;
};
export type DailyView = {
  current: DailyBrief; plan: DailyPlan;
  latest: { report: DailyBrief; created_at: string; delivery: string } | null;
};
export type TradeDraft = {
  id: string; account_id: number; symbol: string; side: 'buy' | 'sell' | 'holding';
  quantity: number; price: number; fee?: number; tax?: number; currency: string; trade_date: string | null;
  can_confirm: boolean; expires_at: string;
  comparison: { as_of: string; ledger_quantity: number; ledger_avg_cost: number | null;
    quantity_delta: number; cost_delta: number | null; matches: boolean } | null;
};

const account = (id: number) => `/api/v1/portfolio/accounts/${id}`;

export const portfolioDailyApi = {
  async read(id: number) {
    return (await apiClient.get<DailyView>(`${account(id)}/daily-brief`)).data;
  },
  async save(id: number, { enabled, notify, run_at, revision }: DailyPlan) {
    return (await apiClient.put<DailyPlan>(`${account(id)}/daily-plan`, { enabled, notify, run_at, revision })).data;
  },
  async draft(id: number, text: string) {
    return (await apiClient.post<TradeDraft>(`${account(id)}/trade-drafts`, { text })).data;
  },
  async confirm(id: number, draft: string) {
    return (await apiClient.post<{ id: number; replayed: boolean }>(
      `${account(id)}/trade-drafts/${encodeURIComponent(draft)}/confirm`, { confirmed: true },
    )).data;
  },
};
