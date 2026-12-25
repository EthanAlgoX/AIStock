import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { PortfolioDetailWorkspace } from '../PortfolioDetailWorkspace';
import type { Portfolio } from '../../../api/portfolios';
import { portfolioTiming } from '../../../utils/portfolioTiming';
const portfolio={id:-1,name:'Hourly fixture',mode:'paper',market:'CRYPTO',status:'running',config:{externalRuntime:true,initialCash:10000},timing:{signalTimeframe:'1h',valuation:'live_quote',execution:'quote_simulation',timezone:'UTC',granularity:'observation'},metrics:{cumulativeReturn:.01,sharpe:9,annualizedReturn:10},days:[],externalEvidence:{positions:{},decisions:[{timestamp:'2026-09-26T01:02:00Z',symbol:'TEST',action:'HOLD',reason:'saved decision'}]}} as unknown as Portfolio;
const props={onPanel:vi.fn(),onSelect:vi.fn(),onAdopt:vi.fn(),onBacktest:vi.fn()};
it('separates hourly signals from live quote valuation and does not infer annual metrics',()=>{
 render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={portfolio} panel={null}/></MemoryRouter>);
 expect(screen.getByText('小时级决策')).toBeVisible();expect(screen.getByText('实时报价估值')).toBeVisible();
 expect(screen.getByRole('tab',{name:'表现'})).toHaveAttribute('aria-selected','true');
 expect(screen.queryByText('1000%')).toBeNull();expect(screen.queryByText('9')).toBeNull();
 expect(screen.queryByText('saved decision')).toBeNull();
 fireEvent.click(screen.getByRole('tab',{name:'决策记录'}));expect(props.onPanel).toHaveBeenCalledWith('decisions');
});
it('uses timestamped source decisions rather than a daily selector',()=>{
 render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={portfolio} panel="decisions"/></MemoryRouter>);
 expect(screen.getByText('saved decision')).toBeVisible();expect(screen.queryByLabelText('查看日期')).toBeNull();
 expect(screen.getByText(/HOLD 或许可指令不等于成交/)).toBeVisible();
});
it('does not guess unknown private timing and retains the native daily contract',()=>{
 expect(portfolioTiming({...portfolio,timing:undefined})).toBeNull();
 expect(portfolioTiming({...portfolio,timing:undefined,config:{...portfolio.config,externalRuntime:false}})?.granularity).toBe('trading_day');
});

it('keeps source round trips separate from individual timestamped fills',()=>{
 const backtest={...portfolio,mode:'backtest' as const,externalEvidence:{...portfolio.externalEvidence!,trades:[
 {symbol:'PAIR',entry:'2026-01-01T01:00Z',exit:'2026-01-02T03:00Z',qty:1,pnl:2},
 {symbol:'FILL',timestamp:'2026-01-01T02:00Z',side:'buy',qty:3,price:4,fee:0.1}]}};
 render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={backtest} panel="executions"/></MemoryRouter>);
 expect(screen.getByText('2026-01-01T02:00Z')).toBeVisible();
 expect(screen.getByText('2026-01-02T03:00Z')).toBeVisible();
 expect(screen.getByRole('columnheader',{name:'入场时间'})).toBeVisible();
 expect(screen.getByRole('columnheader',{name:'成交时间（UTC）'})).toBeVisible();
});


it.each(['paper','backtest'] as const)('describes the authoritative proxied source ledger for frozen-contract %s records',mode=>{
 render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={{...portfolio,mode,config:{...portfolio.config,evaluationKind:'source_frozen_contract'}}} panel="evidence"/></MemoryRouter>);
 expect(screen.getByText('由来源运行引擎维护账本，主站读取版本、资金、持仓和运行记录，不复制或替换来源账户。')).toBeVisible();
 expect(screen.queryByText(/已导入来源账户/)).not.toBeInTheDocument();
});

it('preserves the imported-account explanation for legacy external paper records',()=>{
 render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={portfolio} panel="evidence"/></MemoryRouter>);
 expect(screen.getByText('已导入来源账户的前向记录，服务器独立续跑；与原站后续结果可能不同。')).toBeVisible();
 expect(screen.queryByText(/由来源运行引擎维护账本/)).not.toBeInTheDocument();
});

it('keeps the native account evidence explanation independent of a source contract marker',()=>{
 render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={{...portfolio,timing:undefined,config:{...portfolio.config,externalRuntime:false,evaluationKind:'source_frozen_contract'},externalEvidence:undefined}} panel="evidence"/></MemoryRouter>);
 expect(screen.getByRole('heading',{name:'运行说明'})).toBeVisible();
 expect(screen.getByText(/这是日线模拟/)).toBeVisible();
 expect(screen.queryByText(/由来源运行引擎维护账本/)).not.toBeInTheDocument();
 expect(screen.queryByText(/已导入来源账户/)).not.toBeInTheDocument();
});

const replay = {
  ...portfolio, mode: "backtest", status: "ready", externalEvidence: undefined, timing: undefined,
  config: { ...portfolio.config, externalRuntime: false },
  evaluation: {
    protocolId: "daily", sampleHash: null, cohortKey: "a", firstDate: null, lastDate: null,
    samples: 0, complete: false, capitalMode: "single", markPrice: "close", filledOrders: 0, rejectedOrders: 0,
    feesPaid: 0, slippagePaid: 0, averageExposure: null, benchmarkPriceReturn: null, excessVsBenchmark: null,
  },
} satisfies Portfolio;

it.each([
  ["awaiting_market_close", "下一交易日尚未收盘，收盘后可继续回放。", "2026-09-30"],
  ["remaining_sessions", "仍有交易日待记账，可继续回放。", "2026-09-30"],
  ["calendar_unavailable", "交易日历暂不可用，无法确认剩余交易日。", null],
  ["no_sessions", "所选区间内没有交易日。", null],
] as const)("explains %s without inventing a final trading day", (pendingReason, reason, expectedLastDate) => {
  const evaluation = { ...replay.evaluation, expectedLastDate, pendingReason };
  render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={{ ...replay, evaluation }} panel="executions" /></MemoryRouter>);
  const message = screen.getByText(new RegExp(reason));
  expect(message).toBeVisible();
  if (expectedLastDate) expect(message).toHaveTextContent(`预期最后交易日 ${expectedLastDate}`);
  else expect(message).not.toHaveTextContent("预期最后交易日");
});

it("shows only historical buys flagged for review by the account ledger", () => {
  const historicalReview = [{ code: "TEST", date: "2026-09-03", signalDate: "2026-09-02", quantity: 200 }];
  const view = render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={{ ...replay, historicalReview }} panel="executions" /></MemoryRouter>);
  expect(screen.getByRole("heading", { name: "历史成交待复核 · 1" })).toBeVisible();
  expect(screen.getByText(/原记录未改。/)).toBeVisible();
  expect(screen.getByRole("listitem")).toHaveTextContent("2026-09-03 · TEST · 买入数量 200 · 信号日 2026-09-02");
  view.rerender(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={{ ...replay, historicalReview: [] }} panel="executions" /></MemoryRouter>);
  expect(screen.queryByText(/历史成交待复核/)).not.toBeInTheDocument();
});

it("shows capped target holdings separately from fills and preserves a zero allowance", () => {
  const portfolio: Portfolio = { ...replay, days: [{
    date: "2026-09-03", equity: 10000, cash: 10000, marketValue: 0, dailyReturn: 0, benchmarkReturn: null,
    trades: [], holdings: [], opinions: [],
    executionConstraints: [{
      code: "TEST", signalDate: "2026-09-02", requestedQuantity: 200, allowedQuantity: 0,
      heldQuantity: 0, maxQuantity: 0, reasonCode: "reduce_only", reason: "Reduce only",
    }],
  }] };
  render(<MemoryRouter><PortfolioDetailWorkspace {...props} portfolio={portfolio} panel="executions" /></MemoryRouter>);
  expect(screen.getByRole("listitem")).toHaveTextContent("2026-09-03 · TEST · 目标持仓量 200 · 允许持仓量 0");
  expect(screen.getByText("信号日已退出候选池，持仓只减不增。")).toBeVisible();
  expect(screen.getByText("模拟账本尚无已确认成交。")).toBeVisible();
  expect(screen.queryByText("未成交与拒单")).not.toBeInTheDocument();
});
