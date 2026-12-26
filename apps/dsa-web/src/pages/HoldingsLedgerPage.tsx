import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { portfolioApi } from '../api/portfolio';
import type { PortfolioTradeListItem } from '../types/portfolio';
import { AppPage, PageHeader } from '../components/common';
import HoldingEntryForm from '../components/portfolio/HoldingEntryForm';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { useUiLiteral } from '../hooks/useUiLiteral';
import { getParsedApiError } from '../api/error';

export default function HoldingsLedgerPage() {
  const { localize: l, t } = useUiLanguage();
  const tx = useUiLiteral();
  const [entryOpen, setEntryOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const requestKey = `${page}:${revision}`;
  const [result, setResult] = useState<{ key: string; items: PortfolioTradeListItem[]; total: number; error?: string }>();
  const current = result?.key === requestKey ? result : undefined;
  const loading = !current;
  const items = current?.items || [];
  const error = current?.error || '';
  const total = current?.total ?? result?.total ?? 0;
  const columns: { label: string; value: (trade: PortfolioTradeListItem) => string | number }[] = [
    { label: l('日期', 'Date'), value: row => row.tradeDate },
    { label: l('账户', 'Account'), value: row => `#${row.accountId}` },
    { label: l('股票', 'Stock'), value: row => row.symbol },
    { label: l('方向', 'Side'), value: row => row.side === 'buy' ? l('买入', 'Buy') : l('卖出', 'Sell') },
    { label: l('股数', 'Shares'), value: row => row.quantity },
    { label: l('价格', 'Price'), value: row => `${row.price} ${row.currency}` },
  ];

  useEffect(() => {
    let mounted = true;
    void portfolioApi.listTrades({ page, pageSize: 20 })
      .then(data => { if (mounted) setResult({ key: requestKey, ...data }); })
      .catch(err => { if (mounted) setResult(previous => ({ key: requestKey, items: [], total: previous?.total ?? 0, error: getParsedApiError(err).message })); });
    return () => { mounted = false; };
  }, [page, requestKey]);

  return <AppPage className="space-y-6">
    <PageHeader title={l('持仓账本', 'Holdings ledger')}
      description={l('记录实际发生的买卖。卖出后，持仓数量与成本会重新计算。', 'Record actual buys and sells. Remaining quantities and costs are recalculated from the ledger.')}
      actions={<><Link to="/portfolio" className="btn-secondary">{l('返回持仓简报', 'Back to holding briefs')}</Link><button className="btn-primary" aria-expanded={entryOpen} aria-controls="transaction-entry" onClick={() => setEntryOpen(value => !value)}>{tx(entryOpen ? '收起交易录入' : '展开录入交易')}</button></>} />

    <div id="transaction-entry" hidden={!entryOpen}><HoldingEntryForm onSaved={() => { setEntryOpen(false); setRevision(value => value + 1); }} /></div>

    <section className="min-w-0 border-y border-border" aria-labelledby="transaction-ledger-title" aria-busy={loading}>
      <h2 id="transaction-ledger-title" className="py-4 text-lg font-semibold">{l('交易记录', 'Transactions')}</h2>
      {error && <p role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-3 text-sm text-danger">{error}<button className="btn-secondary" onClick={() => setRevision(value => value + 1)}>{t('common.retry')}</button></p>}
      {loading ? <p role="status" className="py-10 text-sm text-secondary-text">{t('common.loading')}</p> : <>
        <div className="max-w-full overflow-x-auto">
          <table className="w-full text-left text-sm max-sm:block">
            <thead className="max-sm:sr-only">
              <tr className="border-b border-border">
                {columns.map(({ label }) => <th key={label} scope="col" className="whitespace-nowrap px-3 py-3 font-medium">{label}</th>)}
              </tr>
            </thead>
            <tbody className="max-sm:block">
              {items.map(row => (
                <tr key={row.id} className="border-b border-border/60 last:border-0 max-sm:grid max-sm:grid-cols-2 max-sm:gap-3 max-sm:py-4">
                  {columns.map(({ label, value }) => (
                    <td key={label} className="min-w-0 tabular-nums [overflow-wrap:anywhere] sm:whitespace-nowrap sm:px-3 sm:py-4">
                      <span aria-hidden="true" className="mb-1 block text-xs text-secondary-text sm:hidden">{label}</span>
                      {value(row)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!items.length && !error && <p className="py-8 text-sm text-secondary-text">{l('暂无交易记录', 'No transactions yet')}</p>}
      </>}
    </section>
    <nav aria-label={l('交易记录', 'Transactions')} className="flex flex-wrap items-center justify-between gap-3 text-sm">
      <button className="btn-secondary" disabled={loading || page <= 1} onClick={() => setPage(value => value - 1)}>{l('上一页', 'Previous')}</button>
      <span>{page} / {loading || error ? '—' : Math.max(1, Math.ceil(total / 20))}</span>
      <button className="btn-secondary" disabled={loading || page * 20 >= total} onClick={() => setPage(value => value + 1)}>{l('下一页', 'Next')}</button>
    </nav>
  </AppPage>;
}
