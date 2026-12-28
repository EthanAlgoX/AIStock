import { useCallback, useEffect, useRef, useState } from 'react';
import { getOversellDetail, getParsedApiError } from '../../api/error';
import { portfolioApi } from '../../api/portfolio';
import { portfolioDailyApi, type DailyBrief, type DailyView, type TradeDraft } from '../../api/portfolioDaily';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { PortfolioAccountItem } from '../../types/portfolio';

const number = (value: number | null) => value == null ? '—' : value.toLocaleString(undefined, { maximumFractionDigits: 8 });
const field = 'min-h-11 rounded-md border border-border bg-transparent px-3';

function DailyActivity({ report }: { report: DailyBrief }) {
  const { localize: l } = useUiLanguage();
  const title = l('当日资金与成交', 'Daily transfers and trades');
  const rows = Object.entries(report.activity ?? {});
  return <section aria-label={title} className="space-y-2 border-t border-border pt-3">
    <h4 className="font-medium">{title} · {report.as_of} · {report.timezone}</h4>
    {!report.activity
      ? <p>{l('这份历史日报未记录当日资金与成交。', 'This saved brief predates the activity breakdown.')}</p>
      : !rows.length && <p>{l('当日无出入金或成交。', 'No transfers or trades on this date.')}</p>}
    {rows.map(([currency, item]) => <div key={currency} role="group" aria-label={currency}
      className="flex flex-wrap gap-x-4 gap-y-1 tabular-nums">
      <strong>{currency}</strong>
      <span>{l('入金', 'Deposits')} {number(item.deposits)}</span>
      <span>{l('出金', 'Withdrawals')} {number(item.withdrawals)}</span>
      <span>{l('净入金', 'Net deposits')} {number(item.net_deposits)}</span>
      <span>{l('买入成交额', 'Gross buys')} {number(item.buy_amount)}</span>
      <span>{l('卖出成交额', 'Gross sells')} {number(item.sell_amount)}</span>
      <span>{l('手续费', 'Fees')} {number(item.fees)}</span>
      <span>{l('税费', 'Taxes')} {number(item.taxes)}</span>
    </div>)}
    {rows.length > 0 && <p className="text-xs text-secondary-text">
      {l('按原币种汇总。净入金等于入金减出金。买入费用已计入成本，卖出费用已从所得中扣除。',
        'Amounts stay in their original currencies. Net deposits equal deposits less withdrawals. Trade amounts are gross. The ledger already accounts for fees and taxes.')}
    </p>}
  </section>;
}

function Summary({ report }: { report: DailyBrief }) {
  const { localize: l } = useUiLanguage();
  const coverage = report.coverage;
  return <div className="space-y-3 text-sm">
    <p>{report.as_of} · {l('当日收盘价', 'Same-day close')} {coverage.current}/{report.positions.length} · {l('历史价格', 'Older price')} {coverage.stale} · {l('缺行情', 'Missing')} {coverage.missing}</p>
    {Object.entries(report.totals).map(([currency, total]) => <p key={currency} className="flex flex-wrap gap-x-4 gap-y-1 tabular-nums">
      <strong>{currency}</strong>
      <span>{l('持仓成本', 'Cost')} {number(total.cost)}</span>
      <span>{l('估算市值', 'Est. value')} {number(total.market_value)}</span>
      <span>{l('浮动盈亏', 'Unrealized P&L')} {number(total.unrealized)}</span>
    </p>)}
    {coverage.missing > 0 && <p className="text-warning">{l('缺少价格的币种暂不合计市值和盈亏。', 'Totals for value and P&L are withheld for currencies with missing prices.')}</p>}
    <DailyActivity report={report} />
    <p className="text-xs text-secondary-text">{l('变动为最近两条缓存收盘价之差的百分比，可能跨多日，未校正拆股。', 'Changes compare the last two cached closes. They may span multiple days and do not adjust for splits.')}</p>
    {report.positions.map(p => <div key={p.market + p.symbol + p.currency} className="flex flex-wrap gap-x-4 gap-y-1 border-t border-border pt-2 tabular-nums">
      <strong>{p.symbol}</strong><span>{number(p.quantity)} {l('股', 'units')}</span><span>{p.currency} {number(p.price)}</span>
      <span className={p.state === 'current' ? 'text-secondary-text' : 'text-warning'}>
        {p.previous_date && p.previous_date + ' → '}{p.price_date || l('缺行情', 'Missing price')}
        {p.change_pct != null && ' · ' + number(p.change_pct) + '%'}
      </span>
    </div>)}
    {!report.positions.length && <p>{l('此账户尚无持仓。', 'No open positions in this account.')}</p>}
  </div>;
}

function AccountDetails({ account, onSaved, reconcile, refreshAccounts }: {
  account: PortfolioAccountItem; onSaved: () => void; reconcile?: boolean; refreshAccounts: () => Promise<void>;
}) {
  const entry = useRef<HTMLFieldSetElement>(null);
  const directed = useRef(false);
  const { localize: l, translate: tx } = useUiLanguage();
  const [view, setView] = useState<DailyView>();
  const [text, setText] = useState('');
  const [draft, setDraft] = useState<TradeDraft>();
  const [unconfirmed, setUnconfirmed] = useState(false);
  const [busy, setBusy] = useState(true);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const id = account.id;
  const delivery: Record<string, string> = {
    accepted: l('渠道已受理', 'Accepted by channel'), partial: l('部分渠道失败', 'Some channels failed'),
    partial_unknown: l('部分渠道已受理，另有回执待核实', 'Some channels accepted, others unconfirmed'),
    saved: l('仅站内保存', 'Saved locally'), failed: l('发送失败', 'Delivery failed'),
    sending: l('投递中', 'Sending'), unknown: l('投递结果待核实', 'Delivery unconfirmed'),
    no_channel: l('未配置报告渠道', 'No report channel'), superseded: l('输入或授权变更，未发送', 'Inputs or permissions changed. Not sent.'),
  };
  useEffect(() => {
    let live = true;
    void portfolioDailyApi.read(id).then(result => { if (live) setView(result); })
      .catch(err => { if (live) setError(getParsedApiError(err).message); })
      .finally(() => { if (live) setBusy(false); });
    return () => { live = false; };
  }, [id]);
  useEffect(() => {
    if (reconcile && !busy && !directed.current) {
      entry.current?.scrollIntoView?.({ block: 'center' });
      directed.current = true;
    }
  }, [reconcile, busy]);
  const act = async (operation: () => Promise<void>) => {
    setError(''); setNotice(''); setBusy(true);
    try {
      await operation();
    } catch (err) {
      const sale = getOversellDetail(err);
      if (sale) {
        // A rejected sale is definitive. Keep the text editable, but do not
        // offer the lost-response retry action for an invalid draft.
        setUnconfirmed(false);
        setDraft(undefined);
        setError(tx('未保存。按本次录入计算，{0} 可用数量为 {1}，卖出数量为 {2}，还差 {3}。请核对日期和数量。',
          sale.date, sale.available, sale.requested, sale.shortfall));
      } else {
        setError(getParsedApiError(err).message);
      }
    } finally { setBusy(false); }
  };
  return <div className="space-y-4 text-sm">
    <button disabled={busy} className="min-h-11 text-primary" onClick={() => void act(async () => {
      const [current] = await Promise.all([portfolioDailyApi.read(id), refreshAccounts()]);
      setView(current);
    })}>{l('重读账本与缓存', 'Reload ledger and cached prices')}</button>
    {view && <>
      <Summary report={view.current} />
      <fieldset disabled={busy} className="flex flex-wrap items-center gap-3 border-y border-border py-3">
        <label><input type="checkbox" checked={view.plan.enabled} onChange={e => setView({ ...view, plan: {
          ...view.plan, enabled: e.target.checked, notify: e.target.checked && view.plan.notify,
        } })} /> {l('每天保存日报', 'Save a daily brief')}</label>
        <label>{view.plan.timezone} <input className={field} type="time" value={view.plan.run_at} onChange={e => setView({
          ...view, plan: { ...view.plan, run_at: e.target.value },
        })} /></label>
        <label><input type="checkbox" disabled={!view.plan.enabled} checked={view.plan.notify}
          onChange={e => setView({ ...view, plan: { ...view.plan, notify: e.target.checked } })} /> {l('通过报告渠道推送覆盖统计', 'Send coverage counts via report channels')}</label>
        <button className="btn-secondary" disabled={!view.plan.run_at} onClick={() => void act(async () => {
          const plan = await portfolioDailyApi.save(id, view.plan);
          setView({ ...view, plan }); setNotice(l('日报计划已保存。', 'Daily schedule saved.'));
        })}>{l('保存日报计划', 'Save daily schedule')}</button>
      </fieldset>
      {view.latest && <details><summary className="cursor-pointer">{l('最近保存', 'Last saved')} · {view.latest.report.as_of} · {delivery[view.latest.delivery] || delivery.unknown}</summary>
        <div className="mt-3"><Summary report={view.latest.report} /></div>
      </details>}
    </>}
    <fieldset id="reconcile" ref={entry} disabled={busy} className="space-y-3">
      <legend className="font-medium">{l('持仓对账与成交记账', 'Reconcile a holding or record a fill')}</legend>
      <p className="text-xs text-secondary-text">{l('每次一笔。例如「今天以每股 120 元买入 600519 10 股，手续费 2 元，税费 1 元」。今天和昨天按证券市场时区计算，未填费用按零记。', 'One fill at a time. Append “FEE 2 USD TAX 1 USD” for charges. Omitted fees and taxes default to zero.')}</p>
      <p className="text-xs text-secondary-text">{l('只对账可输入「我持有 600519 10 股 成本 100 元」。在开头加日期可核对当日持仓，省略日期则核对当前持仓。对账不会修改账本。', 'Enter “HOLD AAPL 10 COST 100 USD” to check current holdings. Add a date at the start to check holdings as of that day. This leaves the ledger unchanged.')}</p>
      <div className="flex flex-wrap gap-2">
        <input className={field + ' min-w-0 grow'} maxLength={240} aria-label={l('成交描述', 'Fill description')}
          placeholder={l('2026-01-05 买入 600519 10 股 成交价 100 元', '2026-01-05 BUY AAPL 10 @ 100 USD')}
          value={text} onChange={e => { setText(e.target.value); setDraft(undefined); setUnconfirmed(false); setNotice(''); setError(''); }} />
        <button className="btn-secondary" disabled={!text.trim() || !!draft} onClick={() => void act(async () => {
          setDraft(await portfolioDailyApi.draft(id, text));
        })}>{l('预览草稿', 'Preview draft')}</button>
      </div>
      {draft && <div className="space-y-2 border-l-2 border-primary pl-3">
        <p>{account.name} · {draft.trade_date || draft.comparison?.as_of || l('缺日期', 'Missing date')} · {draft.symbol} · {draft.side === 'buy' ? l('买入', 'Buy') : draft.side === 'sell' ? l('卖出', 'Sell') : l('持有', 'Holding')} {number(draft.quantity)} × {number(draft.price)} {draft.currency}</p>
        {draft.side !== 'holding' && <p className="text-sm tabular-nums">
          {l('手续费', 'Fee')} {number(draft.fee ?? 0)} {draft.currency} · {l('税费', 'Tax')} {number(draft.tax ?? 0)} {draft.currency}
        </p>}
        {draft.comparison && <div className="space-y-1">
          <strong>{draft.comparison.matches ? l('持仓与账本一致', 'Holding matches the ledger') : l('持仓与账本有差异', 'Holding differs from the ledger')}</strong>
          <p>{draft.trade_date ? l('当日账本', 'Ledger as of') : l('当前账本', 'Current ledger')} · {draft.comparison.as_of} · {number(draft.comparison.ledger_quantity)} × {number(draft.comparison.ledger_avg_cost)} {draft.currency}</p>
          <p>{l('输入减账本 · 数量差', 'Statement minus ledger · quantity')} {number(draft.comparison.quantity_delta)} · {l('单位成本差', 'Unit cost difference')} {number(draft.comparison.cost_delta)} {draft.currency}</p>
          <p>{l('仅作核对，未记账。有差异时请检查交易流水、费用和拆股。', 'No entry created. Check trades, fees and splits for differences.')}</p>
        </div>}
        {draft.can_confirm ? <>
          <p>{l('仅记录这笔成交，不会下单。请在 15 分钟内核对并确认。', 'Ledger entry only. No order will be placed. Review and confirm within 15 minutes.')}</p>
          <button className="btn-primary" onClick={() => void act(async () => {
            setUnconfirmed(true);
            const result = await portfolioDailyApi.confirm(id, draft.id);
            setUnconfirmed(false); setDraft(undefined); setText('');
            setNotice(result.replayed ? l('这笔成交已记账，未重复写入。', 'Already recorded. No duplicate entry was made.') : l('成交已记账。', 'Fill recorded.'));
            onSaved();
            setView(await portfolioDailyApi.read(id));
          })}>{unconfirmed && !busy ? l('用同一草稿重试确认', 'Retry the same draft') : l('确认记入账本', 'Confirm ledger entry')}</button>
        </> : !draft.comparison && <p className="text-warning">{l('仅保留草稿。请补充实际成交日期、买卖方向和成交价后重新预览。', 'Draft only. Enter the actual trade date, side and fill price before previewing again.')}</p>}
      </div>}
    </fieldset>
    {notice && <p role="status">{notice}</p>}{error && <p role="alert" className="text-danger">{error}</p>}
  </div>;
}

export default function AccountBriefPanel({ onSaved, reconcile }: { onSaved: () => void; reconcile?: boolean }) {
  const { localize: l } = useUiLanguage();
  const [accounts, setAccounts] = useState<PortfolioAccountItem[]>();
  const [id, setId] = useState<number>();
  const [error, setError] = useState('');
  const generation = useRef(0);
  const invalidatePreviousRead = useCallback(() => ++generation.current, []);
  const refreshAccounts = useCallback(async () => {
    const request = invalidatePreviousRead();
    try {
      const { accounts: updated } = await portfolioApi.getAccounts();
      if (request !== generation.current) return;
      setAccounts(updated);
      setError('');
      // Never transfer a draft or a selection to a different account on refresh.
      setId(selected => selected ?? updated[0]?.id);
    } catch (err) {
      if (request === generation.current) setError(getParsedApiError(err).message);
    }
  }, [invalidatePreviousRead]);
  useEffect(() => {
    const refresh = () => { void refreshAccounts(); };
    refresh();
    window.addEventListener('focus', refresh);
    return () => {
      invalidatePreviousRead();
      window.removeEventListener('focus', refresh);
    };
  }, [refreshAccounts, invalidatePreviousRead]);
  const account = accounts?.find(a => a.id === id);
  return <section id="daily-brief" className="mb-5 space-y-3 rounded-lg border border-border p-4" aria-label={l('账户日报', 'Account brief')}>
    {error && <p role="alert">{error}</p>}
    {accounts?.length ? <label className="text-sm">{l('账户', 'Account')} <select className={field}
      value={account?.id ?? ''} onChange={e => setId(Number(e.target.value))}>
      {!account && <option value="" disabled>{l('原账户已不可用，请重新选择', 'Account unavailable. Choose another account.')}</option>}
      {accounts.map(a => <option key={a.id} value={a.id}>{a.name} · {a.baseCurrency}</option>)}
    </select></label> : !error && <p>{accounts ? l('请先在账户与交易流水创建账户。', 'Create an account in Accounts & transactions first.') : l('正在读取账户…', 'Loading accounts…')}</p>}
    {(!account || error) && <button className="min-h-11 text-primary" onClick={() => void refreshAccounts()}>
      {l('刷新账户', 'Refresh accounts')}
    </button>}
    <span className="block text-xs text-secondary-text">{l('仅用账本与本地缓存，不调用模型。', 'Uses only your ledger and cached prices. No model calls.')}</span>
    {account && <AccountDetails reconcile={reconcile} key={account.id} account={account} onSaved={onSaved} refreshAccounts={refreshAccounts} />}
  </section>;
}
