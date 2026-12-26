import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import TradingWorkspacePage from "../TradingWorkspacePage";
import { WorkspaceSectionNav } from "../../components/layout/ShellHeader";
const stockState = vi.hoisted(() => ({ loading: false }));
const api = vi.hoisted(() => ({
  list: vi.fn(),
  stopDefinition: vi.fn(),
  deleteDefinition: vi.fn(),
  deletePortfolio: vi.fn(),
  detail: vi.fn(),
  control: vi.fn(),
  create: vi.fn(),
  definitions: vi.fn(),
  saveDefinition: vi.fn(),
  createValidation: vi.fn(),
  agentOptions: vi.fn(),
  previewUniverse: vi.fn(),
  holdings: vi.fn(),
  runtimeStatus: vi.fn(),
}));
vi.mock("../../api/portfolios", () => ({
  portfoliosApi: api,
  simulationOverviewApi: {get: vi.fn().mockResolvedValue({items:[],runtime:{configured:false,available:false}}), evolution: vi.fn().mockResolvedValue({supported:false,items:[]})},
  sourceRuntimeApi: {
    capabilities: vi.fn().mockResolvedValue({configured:false,available:false}),
    plans: vi.fn().mockResolvedValue([]),
  },
}));
vi.mock("../../hooks/useStockIndex", () => ({
  useStockIndex: () => ({
    loading: stockState.loading,
    fallback: false,
    index: [
      {
        canonicalCode: "NVDA",
        displayCode: "NVDA",
        nameZh: "英伟达",
        aliases: ["英伟达公司"],
        market: "US",
        assetType: "stock",
        active: true,
      },
      {
        canonicalCode: "AAPL",
        displayCode: "AAPL",
        nameZh: "苹果",
        market: "US",
        assetType: "stock",
        active: true,
      },
    ],
  }),
}));
const config = {
  name: "动量试验",
  template: "agent",
  engine: "agent",
  skillSnapshot: { name: "价格策略", digest: "test" },
  market: "CN",
  symbols: ["600519"],
  initialCash: 100000,
  maxPositions: 3,
  maxWeight: 0.25,
  riskFreeRate: 0,
  benchmarkName: "沪深300 ETF",
};
const detail = {
  id: 1,
  name: "动量试验",
  config,
  mode: "paper",
  status: "paused",
  versionId: 2,
  market: "CN",
  lastDate: "2026-09-10",
  metrics: { dailyReturn: 0, cumulativeReturn: 0, sharpe: null },
  days: [
    {
      date: "2026-09-10",
      equity: 100000,
      cash: 90000,
      marketValue: 10000,
      dailyReturn: 0,
      benchmarkReturn: 0,
      holdings: [
        {
          code: "600519",
          quantity: 100,
          averageCost: 100,
          price: 100,
          marketValue: 10000,
          unrealizedPnl: 0,
        },
      ],
      opinions: [
        {
          code: "600519",
          stance: "bullish",
          reason: "突破过去高点，拟继续持有",
          held: true,
        },
      ],
      trades: [],
    },
  ],
};
beforeEach(() => {
  vi.clearAllMocks();
  stockState.loading = false;
  api.list.mockResolvedValue([detail]);
  api.definitions.mockResolvedValue([]);
  api.agentOptions.mockResolvedValue({skills:[{id:"price",name:"价格策略",description:"依据日线"}],accounts:[],defaultPrompt:"交易"});
  api.detail.mockResolvedValue(detail);
  api.runtimeStatus.mockResolvedValue({configured:false,available:false});
});

function TradingRouteContext() {
  const location = useLocation();
  return <output data-testid="trading-route-context">{location.pathname}{location.search}</output>;
}

it.each([
  ["来源策略研究", "/trading?view=source", "QuantEvo 策略研究与模拟"],
  ["策略管理", "/trading?view=manage", "我的策略"],
  ["模拟总览", "/trading", "正在模拟的策略收益"],
])("leaves the creation form when navigating to %s, including the current overview URL", async (section, url, heading) => {
  render(<MemoryRouter initialEntries={["/trading"]}><WorkspaceSectionNav /><TradingWorkspacePage /><TradingRouteContext /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", {name:"配置策略"}));
  await screen.findByRole("option", {name:"价格策略"});
  fireEvent.change(screen.getByLabelText("策略名称"), {target:{value:"尚未提交的草稿"}});
  expect(screen.getByRole("heading", {name:"配置策略方法与范围"})).toBeVisible();
  expect(screen.getByTestId("trading-route-context")).toHaveTextContent(/^\/trading$/);

  fireEvent.click(screen.getByRole("link", {name:section}));
  await waitFor(() => expect(screen.queryByRole("heading", {name:"配置策略方法与范围"})).not.toBeInTheDocument());
  expect(await screen.findByRole("heading", {name:heading})).toBeVisible();
  expect(screen.getByTestId("trading-route-context")).toHaveTextContent(url);
  expect(screen.getByRole("link", {name:section})).toHaveAttribute("aria-current", "page");
  expect(api.saveDefinition).not.toHaveBeenCalled();
  expect(api.createValidation).not.toHaveBeenCalled();
  expect(api.control).not.toHaveBeenCalled();
});

it('uses the selected account owner instead of an unrelated strategy in the URL', async () => {
  api.definitions.mockResolvedValue([{id:7,name:'Actual account strategy',config},{id:9,name:'Unrelated URL strategy',config}]);
  api.detail.mockResolvedValue({...detail,definitionId:7});
  api.list.mockResolvedValue([{...detail,definitionId:7}]);
  render(<MemoryRouter initialEntries={['/trading?portfolio=1&strategy=9']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByText(/策略配置与验证账户/)).toHaveTextContent('Actual account strategy');
  expect(screen.queryByRole('heading',{name:'Unrelated URL strategy',hidden:true})).not.toBeInTheDocument();
});

it('keeps the strategy catalog and runtime status available when a selected account returns 404', async () => {
  api.definitions.mockResolvedValue([{id:7,name:'Available strategy',config}]);
  api.runtimeStatus.mockResolvedValue({configured:true,available:true});
  api.detail.mockRejectedValue({isAxiosError:true,response:{status:404,data:{detail:'Account not found'}}});
  render(<MemoryRouter initialEntries={['/trading?portfolio=404']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  await screen.findByRole('alert');
  expect(screen.getByRole('button',{name:/Available strategy/,hidden:true})).toBeInTheDocument();
  expect(screen.getByRole('link',{name:'来源策略研究'})).toBeVisible();
  expect(screen.queryByRole('button',{name:'持续运行'})).not.toBeInTheDocument();
});
it("shows real zero metrics, daily opinions and current positions without invented trades", async () => {
  render(
    <MemoryRouter initialEntries={["/trading?portfolio=1"]}>
      <WorkspaceSectionNav /><TradingWorkspacePage />
    </MemoryRouter>,
  );
  await screen.findByText("累计收益");
  expect(screen.getAllByText("0%").length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("tab", { name: "决策记录" }));
  screen.getAllByText("突破过去高点，拟继续持有").forEach(element => expect(element).toBeVisible());
  fireEvent.click(screen.getByRole("tab", { name: "成交与持仓" }));
  expect(screen.getByRole("cell", { name: "600519" })).toBeVisible();
  expect(screen.getByRole("link", { name: "历史研究提案" })).toHaveAttribute(
    "href",
    "/trading?view=reports",
  );
});
it.each([
  ["历史回测", "backtest", "run"],
  ["运行一次", "paper", "run"],
  ["持续模拟", "paper", "start"],
])(
  "launches %s only after confirming validation parameters",
  async (label, mode, action) => {
    api.definitions.mockResolvedValue([{ id: 7, name: "已保存规则", config }]);
    api.createValidation.mockResolvedValue({
      ...detail,
      id: 8,
      definitionId: 7,
      mode,
    });
    api.control.mockResolvedValue({ ...detail, id: 8, definitionId: 7, mode });
    render(
      <MemoryRouter initialEntries={["/trading?strategy=7"]}>
        <WorkspaceSectionNav /><TradingWorkspacePage />
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: "已保存规则" });
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(api.createValidation).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("验证初始资金"), {
      target: { value: "200000" },
    });
    if (mode === "backtest") {
      expect(screen.getByText('选择过去的日期区间（跨度最多两年），按历史日线验证规则。')).toBeVisible();
      fireEvent.change(screen.getByLabelText("回测开始"), {
        target: { value: "2025-02-10" },
      });
      fireEvent.change(screen.getByLabelText("回测结束"), {
        target: { value: "2025-02-14" },
      });
    }
    fireEvent.click(screen.getByRole("button", { name: "确认并开始验证" }));
    await waitFor(() =>
      expect(api.createValidation).toHaveBeenCalledWith(7, {
        mode,
        initialCash: 200000,
        historyMode: "ai_replay",
        universeHistory: "frozen",
        startDate: mode === "backtest" ? "2025-02-10" : null,
        endDate: mode === "backtest" ? "2025-02-14" : null,
      }),
    );
    await waitFor(() => expect(api.control).toHaveBeenCalledWith(8, action));
  },
);

it("validates date order and duration beside the controls and clears errors on correction", async () => {
  api.definitions.mockResolvedValue([{ id: 7, name: "已保存规则", config }]);
  render(<MemoryRouter initialEntries={["/trading?strategy=7"]}><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "历史回测" }));
  const form = within(screen.getByRole("form", {name: "验证参数"}));
  const submit = form.getByRole("button", {name: "确认并开始验证"});
  const start = form.getByLabelText("回测开始");
  const end = form.getByLabelText("回测结束");
  fireEvent.change(start, {target: {value: "2025-02-14"}});
  fireEvent.change(end, {target: {value: "2025-02-10"}});
  fireEvent.click(submit);
  expect(form.getByRole("alert")).toHaveTextContent("回测结束日期必须晚于开始日期");
  fireEvent.change(start, {target: {value: "2020-02-10"}});
  expect(form.queryByRole("alert")).toBeNull();
  fireEvent.click(submit);
  expect(form.getByRole("alert")).toHaveTextContent("730 天");
  fireEvent.change(end, {target: {value: "2099-01-01"}});
  fireEvent.click(submit);
  expect(form.getByRole("alert")).toHaveTextContent("不能晚于所选市场的今天");
  expect(api.createValidation).not.toHaveBeenCalled();
  fireEvent.change(end, {target: {value: "2020-02-14"}});
  api.createValidation.mockRejectedValueOnce(new Error("日历服务不可用"));
  fireEvent.click(submit);
  expect(await form.findByRole("alert")).toHaveTextContent("日历服务不可用");
  fireEvent.change(end, {target: {value: "2020-02-15"}});
  expect(form.queryByRole("alert")).toBeNull();
});

it("continues the existing simulation when switching to continuous mode", async () => {
  api.definitions.mockResolvedValue([{ id: 7, name: "已保存规则", config }]);
  api.list.mockResolvedValue([{ ...detail, definitionId: 7 }]);
  api.control.mockResolvedValue({ ...detail, definitionId: 7 });
  render(
    <MemoryRouter initialEntries={["/trading?strategy=7"]}>
      <WorkspaceSectionNav /><TradingWorkspacePage />
    </MemoryRouter>,
  );
  await screen.findByRole("heading", { name: "已保存规则" });
  fireEvent.click(screen.getByRole("button", { name: "持续模拟" }));
  await waitFor(() => expect(api.control).toHaveBeenCalledWith(1, "start"));
  expect(api.createValidation).not.toHaveBeenCalled();
});

it("saves the selected Agent Skill and approved universe without launching", async () => {
  api.previewUniverse.mockResolvedValue({id:9,market:"US",candidates:[{code:"NVDA",reason:"用户指定"}],scope:{mode:"fixed",symbols:["NVDA"]},source:"specified",observedAt:"2026-09-10"});
  api.saveDefinition.mockResolvedValue({id:2,name:"Agent试验",config:{...config,engine:"agent"}});
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", {name:"配置策略"}));
  await screen.findByRole("option", {name:"价格策略"});
  fireEvent.change(screen.getByLabelText("策略 Skill"), {target:{value:"price"}});
  fireEvent.change(screen.getByLabelText("交易决策模型"), {target:{value:"jev"}});
  fireEvent.change(screen.getByLabelText("每次调仓比例（账户权益 %）"), {target:{value:"10"}});
  fireEvent.change(screen.getByLabelText("判断问题"), {target:{value:"判断区间方向"}});
  fireEvent.change(screen.getByLabelText("买入判定条件"), {target:{value:"放量且区间偏低"}});
  fireEvent.change(screen.getByLabelText("行情观察天数"), {target:{value:"7"}});
  fireEvent.change(screen.getByLabelText("补充背景材料"), {target:{value:"偏好低换手"}});
  expect(screen.queryByText('交易 System Prompt')).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("策略名称"), {target:{value:"Agent试验"}});
  fireEvent.change(screen.getByLabelText("股票池（名称或代码，最多 12 只）"), {target:{value:"英伟达"}});
  fireEvent.change(screen.getByLabelText("范围来源"), {target:{value:"fixed"}});
  fireEvent.click(screen.getByRole("button", {name:"预览股票范围"}));
  await screen.findByLabelText("范围预览");
  fireEvent.click(screen.getByRole("button", {name:"保存策略"}));
  await waitFor(() => expect(api.saveDefinition).toHaveBeenCalledWith(expect.objectContaining({engine:"agent",decisionBackend:"jev",jevWeightStep:0.1,jevTask:{question:"判断区间方向",criteria:{buy:"放量且区间偏低"},lookbackDays:7,background:"偏好低换手"},skillId:"price",universePreviewId:9,market:"US",symbols:["NVDA"]})));
  expect(api.createValidation).not.toHaveBeenCalled();
});


it("saves a scope-only strategy with an empty optional pool while the name catalog is loading", async () => {
  stockState.loading = true;
  api.previewUniverse.mockResolvedValue({id:10,market:"CN",candidates:[{code:"688981",reason:"半导体行业"}],scope:{mode:"custom",symbols:[],query:"",industries:["半导体"]},source:"fixture",observedAt:"2026-09-11"});
  api.saveDefinition.mockResolvedValue({id:3,name:"行业策略",config:{...config,engine:"agent"}});
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", {name:"配置策略"}));
  await screen.findByRole("option", {name:"价格策略"});
  const poolInput = screen.getByLabelText("股票池（名称或代码，最多 12 只）");
  expect(poolInput).not.toBeRequired();
  expect(poolInput).toHaveValue("");
  expect(screen.getByLabelText("范围来源")).toHaveValue("fixed");
  fireEvent.change(screen.getByLabelText("范围来源"), {target:{value:"custom"}});
  fireEvent.click(screen.getByRole("checkbox", {name:"半导体"}));
  fireEvent.change(screen.getByLabelText("策略 Skill"), {target:{value:"price"}});
  fireEvent.change(screen.getByLabelText("策略名称"), {target:{value:"行业策略"}});
  fireEvent.click(screen.getByRole("button", {name:"预览股票范围"}));
  await screen.findByLabelText("范围预览");
  expect(api.previewUniverse).toHaveBeenCalledWith("CN", expect.objectContaining({mode:"custom",symbols:[],query:"",industries:["半导体"],candidateRanking:"volume_volatility"}));
  fireEvent.click(screen.getByRole("button", {name:"保存策略"}));
  await waitFor(() => expect(api.saveDefinition).toHaveBeenCalledWith(expect.objectContaining({engine:"agent",universePreviewId:10,symbols:["688981"]})));
  expect(api.createValidation).not.toHaveBeenCalled();
});


it("does not widen a holdings scope when its optional stock restriction has no intersection", async () => {
  api.agentOptions.mockResolvedValue({skills:[{id:"price",name:"价格策略"}],accounts:[{id:1,name:"美股持仓",market:"US"}],defaultPrompt:"交易"});
  api.holdings.mockResolvedValue([{symbol:"NVDA",quantity:1}]);
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", {name:"配置策略"}));
  await screen.findByRole("option", {name:"价格策略"});
  fireEvent.change(screen.getByLabelText("范围来源"), {target:{value:"holdings"}});
  fireEvent.change(screen.getByLabelText("持仓账户"), {target:{value:"1"}});
  fireEvent.click(await screen.findByRole("checkbox", {name:/NVDA/}));
  fireEvent.change(screen.getByLabelText("股票池（名称或代码，最多 12 只）"), {target:{value:"苹果"}});
  fireEvent.click(screen.getByRole("button", {name:"预览股票范围"}));
  await screen.findByText(/填写的股票与所选持仓没有交集/);
  expect(api.previewUniverse).not.toHaveBeenCalled();
});

it('imports an assistant skill into the existing configuration without starting a run', async () => {
  const { strategyDraftsApi } = await import('../../api/strategyDrafts');
  const sync = vi.spyOn(strategyDraftsApi, 'sync').mockResolvedValue({
    sessionId: 'draft', kind: 'trading', revision: 1, validated: true, skillId: 'price', error: null,
    draft: { name: '对话网格', scope: '中市值以上、成交活跃且波动较大' },
  });
  render(<MemoryRouter initialEntries={['/trading?sourceSession=draft']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByDisplayValue('对话网格')).toBeInTheDocument();
  expect(await screen.findByDisplayValue('中市值以上、成交活跃且波动较大')).toBeInTheDocument();
  expect(screen.getByDisplayValue('按行业与条件筛选')).toBeInTheDocument();
  expect(api.saveDefinition).not.toHaveBeenCalled();
  expect(api.createValidation).not.toHaveBeenCalled();
  expect(api.control).not.toHaveBeenCalled();
  sync.mockRestore();
});

it("configures JEV separately from report generation and shows allocation sizing", async () => {
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "配置策略" }));
  const select = await screen.findByLabelText("交易决策模型");
  expect(select).toHaveValue("rules");
  fireEvent.change(select, { target: { value: "jev" } });
  expect(screen.getByLabelText("每次调仓比例（账户权益 %）")).toHaveValue(5);
  fireEvent.change(screen.getByLabelText("每次调仓比例（账户权益 %）"), { target: { value: "10" } });
  expect(screen.getByLabelText("每次调仓比例（账户权益 %）")).toHaveValue(10);
  expect(await screen.findByText("请先在设置 → AI 模型中配置 JEV API Key。")).toBeVisible();
});

it("renders JEV categories and probabilities without a fabricated explanation", async () => {
  const jev = { ...structuredClone(detail), days: [{ ...structuredClone(detail.days[0]), opinions: [] as import("../../api/portfolios").Opinion[] }] };
  jev.days![0].opinions = [{code:"600519", stance:"neutral", held:true, reason:"not a model explanation",
    decisionBackend:"jev", decision:"hold", confidence:0.8, targetWeight:0.1,
    probabilities:{buy:0.1,sell:0.05,hold:0.85}}];
  api.list.mockResolvedValue([jev]);
  api.detail.mockResolvedValue(jev);
  render(<MemoryRouter initialEntries={["/trading?portfolio=1"]}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("tab", {name:"决策记录"}));
  expect(await screen.findByText(/85.0%/)).toBeVisible();
  expect(screen.getByText(/仅决策结果，无模型解释/)).toBeVisible();
  expect(screen.queryByText("not a model explanation")).not.toBeInTheDocument();
});

it('resets the confirmed universe when starting another strategy from an open form', async () => {
  api.previewUniverse.mockResolvedValue({id:10,market:'CN',candidates:[{code:'688981',reason:'半导体行业'}],scope:{mode:'custom',symbols:[],query:''},source:'fixture',observedAt:'2026-09-11'});
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  await screen.findByRole('option', {name:'价格策略'});
  fireEvent.change(screen.getByLabelText('范围来源'), {target:{value:'custom'}});
  fireEvent.click(screen.getByRole('button', {name:'预览股票范围'}));
  await screen.findByLabelText('范围预览');
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  expect(screen.getByLabelText('范围来源')).toHaveValue('fixed');
  expect(screen.queryByLabelText('范围预览')).not.toBeInTheDocument();
  await screen.findByRole('option', {name:'价格策略'});
  fireEvent.change(screen.getByLabelText('策略名称'), {target:{value:'新策略'}});
  fireEvent.change(screen.getByLabelText('策略 Skill'), {target:{value:'price'}});
  fireEvent.click(screen.getByRole('button', {name:'保存策略'}));
  expect(await screen.findByText('请先预览并确认股票范围。')).toBeVisible();
  expect(api.saveDefinition).not.toHaveBeenCalled();
});

it('ignores a preview response from a discarded strategy form', async () => {
  let resolve!: (value: unknown) => void;
  api.previewUniverse.mockReturnValue(new Promise((done) => { resolve = done; }));
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  await screen.findByRole('option', {name:'价格策略'});
  fireEvent.change(screen.getByLabelText('范围来源'), {target:{value:'custom'}});
  fireEvent.click(screen.getByRole('button', {name:'预览股票范围'}));
  fireEvent.click(screen.getByRole('button', {name:'取消'}));
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  await act(async () => resolve({id:10,market:'CN',candidates:[{code:'688981'}],scope:{mode:'custom'},source:'fixture'}));
  expect(screen.queryByLabelText('范围预览')).not.toBeInTheDocument();
  await screen.findByRole('option', {name:'价格策略'});
  fireEvent.change(screen.getByLabelText('策略名称'), {target:{value:'新策略'}});
  fireEvent.change(screen.getByLabelText('策略 Skill'), {target:{value:'price'}});
  fireEvent.click(screen.getByRole('button', {name:'保存策略'}));
  expect(await screen.findByText('请先预览并确认股票范围。')).toBeVisible();
  expect(api.saveDefinition).not.toHaveBeenCalled();
});

it('invalidates the previous approval when previewing again fails', async () => {
  api.previewUniverse.mockResolvedValueOnce({id:10,market:'CN',candidates:[{code:'688981',reason:'半导体行业'}],scope:{mode:'custom'},source:'fixture'});
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  await screen.findByRole('option', {name:'价格策略'});
  fireEvent.change(screen.getByLabelText('范围来源'), {target:{value:'custom'}});
  fireEvent.click(screen.getByRole('button', {name:'预览股票范围'}));
  await screen.findByLabelText('范围预览');
  api.previewUniverse.mockRejectedValueOnce(new Error('offline'));
  fireEvent.click(screen.getByRole('button', {name:'预览股票范围'}));
  await waitFor(() => expect(screen.getByRole('button', {name:'预览股票范围'})).toBeEnabled());
  expect(screen.queryByLabelText('范围预览')).not.toBeInTheDocument();
  await screen.findByRole('option', {name:'价格策略'});
  fireEvent.change(screen.getByLabelText('策略名称'), {target:{value:'新策略'}});
  fireEvent.change(screen.getByLabelText('策略 Skill'), {target:{value:'price'}});
  fireEvent.click(screen.getByRole('button', {name:'保存策略'}));
  expect(await screen.findByText('请先预览并确认股票范围。')).toBeVisible();
  expect(api.saveDefinition).not.toHaveBeenCalled();
});

it("defaults new strategies to the grid skill and restores it when starting a fresh form", async () => {
  api.agentOptions.mockResolvedValue({skills:[
    {id:"price",name:"价格策略",description:"依据日线"},
    {id:"high_volume_volatility_grid",name:"高量高波动网格",description:"每日收盘网格"},
  ],accounts:[],defaultPrompt:"交易"});
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", {name:"配置策略"}));
  await screen.findByRole("option", {name:"高量高波动网格"});
  await waitFor(() => expect(screen.getByLabelText("策略 Skill")).toHaveValue("high_volume_volatility_grid"));
  expect(screen.getByLabelText("观察周期（交易日）")).toHaveValue(5);
  expect(screen.getByLabelText("最低成交量倍数")).toHaveValue(1.3);
  expect(screen.getByLabelText(/最低区间波动率/)).toHaveValue(0.05);
  expect(screen.getByLabelText("网格档数")).toHaveValue(5);
  fireEvent.change(screen.getByLabelText("策略 Skill"), {target:{value:"price"}});
  expect(screen.getByLabelText("策略 Skill")).toHaveValue("price");
  fireEvent.click(screen.getByRole("button", {name:"配置策略"}));
  await waitFor(() => expect(screen.getByLabelText("策略 Skill")).toHaveValue("high_volume_volatility_grid"));
  expect(api.saveDefinition).not.toHaveBeenCalled();
  expect(api.createValidation).not.toHaveBeenCalled();
});

it('explains empty JEV fields and restores only JEV task defaults', async () => {
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: '配置策略' }));
  await screen.findByRole('option', { name: '价格策略' });
  fireEvent.change(screen.getByLabelText('策略 Skill'), { target: { value: 'price' } });
  fireEvent.change(screen.getByLabelText('交易决策模型'), { target: { value: 'jev' } });
  const labels = ['判断问题', '买入判定条件', '卖出判定条件', '不动判定条件', '补充背景材料'];
  for (const label of labels) {
    const field = screen.getByLabelText(label);
    expect(field).toHaveValue('');
    expect(field).not.toBeRequired();
    expect(field.getAttribute('placeholder')).toBeTruthy();
    expect(field).toHaveAccessibleDescription();
    fireEvent.change(field, { target: { value: '自定义内容' } });
  }
  const days = screen.getByLabelText('行情观察天数');
  const step = screen.getByLabelText('每次调仓比例（账户权益 %）');
  expect(days).toHaveValue(21);
  expect(step).toHaveValue(5);
  fireEvent.change(days, { target: { value: '7' } });
  fireEvent.change(step, { target: { value: '10' } });
  fireEvent.change(days, { target: { value: '' } });
  fireEvent.change(step, { target: { value: '' } });
  expect(days).toHaveValue(21);
  expect(step).toHaveValue(5);
  fireEvent.change(days, { target: { value: '7' } });
  fireEvent.change(step, { target: { value: '10' } });
  fireEvent.change(screen.getByLabelText('自定义交易指令'), { target: { value: '保留指令' } });
  fireEvent.click(screen.getByRole('button', { name: '恢复 JEV 默认设置' }));
  for (const label of labels) expect(screen.getByLabelText(label)).toHaveValue('');
  expect(days).toHaveValue(21);
  expect(step).toHaveValue(5);
  expect(screen.getByLabelText('策略 Skill')).toHaveValue('price');
  expect(screen.getByLabelText('自定义交易指令')).toHaveValue('保留指令');
  fireEvent.change(screen.getByLabelText('自定义交易指令'), { target: { value: '' } });
  api.previewUniverse.mockResolvedValue({id:11,market:'US',candidates:[{code:'NVDA'}],scope:{mode:'fixed',symbols:['NVDA']},source:'fixture'});
  api.saveDefinition.mockResolvedValue({id:4,name:'默认 JEV',config});
  fireEvent.change(screen.getByLabelText('策略名称'), { target: { value: '默认 JEV' } });
  fireEvent.change(screen.getByLabelText('股票池（名称或代码，最多 12 只）'), { target: { value: 'NVDA' } });
  fireEvent.click(screen.getByRole('button', { name: '预览股票范围' }));
  await screen.findByLabelText('范围预览');
  fireEvent.click(screen.getByRole('button', { name: '保存策略' }));
  await waitFor(() => expect(api.saveDefinition).toHaveBeenCalledWith(expect.objectContaining({
    decisionBackend:'jev', jevTask:{}, jevWeightStep:0.05, systemPrompt:'', skillId:'price',
  })));
});


it('stops all validations from the saved strategy and confirms deletion', async () => {
  api.definitions.mockResolvedValue([{id:7,name:'待删除策略',config}]);
  api.list.mockResolvedValue([{...detail,definitionId:7,status:'running'}]);
  api.stopDefinition.mockResolvedValue({id:7});
  api.deleteDefinition.mockResolvedValue({deleted:true});
  render(<MemoryRouter initialEntries={['/trading?strategy=7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  await screen.findByRole('heading', {name:'待删除策略'});
  fireEvent.click(screen.getByRole('button', {name:'停止运行'}));
  await waitFor(() => expect(api.stopDefinition).toHaveBeenCalledWith(7));
  await waitFor(() => expect(screen.getByRole('button', {name:'删除策略'})).toBeEnabled());
  fireEvent.click(screen.getByRole('button', {name:'删除策略'}));
  expect(screen.getByRole('dialog')).toHaveTextContent('所有回测和模拟');
  expect(api.deleteDefinition).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', {name:'取消'}));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', {name:'删除策略'}));
  api.definitions.mockResolvedValue([]);
  api.list.mockResolvedValue([]);
  fireEvent.click(screen.getByRole('button', {name:'停止并删除'}));
  await waitFor(() => expect(api.deleteDefinition).toHaveBeenCalledWith(7));
  expect(await screen.findByText('当前筛选下没有正在模拟的策略。')).toBeVisible();
});

it('keeps a failed delete visible for retry without removing the strategy', async () => {
  api.definitions.mockResolvedValue([{id:7,name:'失败重试策略',config}]);
  api.deleteDefinition.mockRejectedValue(new Error('服务暂不可用'));
  render(<MemoryRouter initialEntries={['/trading?strategy=7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', {name:'删除策略'}));
  fireEvent.click(screen.getByRole('button', {name:'停止并删除'}));
  await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('服务暂不可用'));
  expect(screen.getByRole('heading', {name:'失败重试策略'})).toBeVisible();
  expect(screen.getByRole('button', {name:'停止并删除'})).toBeEnabled();
});

it('can delete a strategy before its first validation', async () => {
  api.definitions.mockResolvedValue([{id:7,name:'未运行策略',config}]);
  api.list.mockResolvedValue([]);
  render(<MemoryRouter initialEntries={['/trading?strategy=7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByRole('button', {name:'删除策略'})).toBeEnabled();
  expect(screen.getByRole('button', {name:'停止运行'})).toBeDisabled();
});

it('stops and removes an independent validation', async () => {
  api.detail.mockResolvedValue({...detail,status:'running'});
  api.control.mockResolvedValue({...detail,status:'stopped'});
  api.deletePortfolio.mockResolvedValue({deleted:true});
  render(<MemoryRouter initialEntries={['/trading?portfolio=1']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', {name:'停止运行'}));
  await waitFor(() => expect(api.control).toHaveBeenCalledWith(1, 'stop'));
  await waitFor(() => expect(screen.getByRole('button', {name:'删除验证记录'})).toBeEnabled());
  fireEvent.click(screen.getByRole('button', {name:'删除验证记录'}));
  expect(screen.getByRole('dialog')).toHaveTextContent('删除后将停止并移除此验证记录');
  expect(screen.getByRole('dialog')).toHaveTextContent('已发出的模型请求可能仍会计费，但不会继续记账。');
  expect(screen.queryByRole('button', {name:'隐藏验证记录'})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', {name:'停止并删除'}));
  await waitFor(() => expect(api.deletePortfolio).toHaveBeenCalledWith(1));
});

it('hides a source backtest with explicit continuing-task audit terms instead of stopping it', async () => {
  const sourceBacktest = {...detail,id:-44,name:'Frozen source result',mode:'backtest',status:'running',config:{...config,engine:undefined,externalRuntime:true}};
  api.detail.mockResolvedValue(sourceBacktest);
  api.deletePortfolio.mockResolvedValue({deleted:true});
  render(<MemoryRouter initialEntries={['/trading?portfolio=-44']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', {name:'隐藏验证记录'}));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByRole('heading', {name:'隐藏验证记录 · Frozen source result'})).toBeVisible();
  expect(dialog).toHaveTextContent('仅隐藏此验证记录，来源任务继续执行。原始结果和历史账本保留供审计，界面无法恢复。');
  expect(dialog).not.toHaveTextContent('已发出的模型请求');
  expect(dialog).not.toHaveTextContent('不会继续记账');
  expect(within(dialog).queryByRole('button', {name:'停止并删除'})).not.toBeInTheDocument();
  expect(api.deletePortfolio).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole('button', {name:'隐藏验证记录'}));
  await waitFor(() => expect(api.deletePortfolio).toHaveBeenCalledWith(-44));
  expect(api.control).not.toHaveBeenCalled();
});

it('edits all paused strategy settings in place and requires a fresh preview', async () => {
  const savedConfig = {...config,market:'US',symbols:['NVDA'],skillId:'price',definitionRevision:3,
    initialCash:230000,maxPositions:4,maxWeight:0.4,lotSize:1,commissionRate:0.002,sellTaxRate:0.003,slippageRate:0.004,riskFreeRate:0.02,
    gridLookbackDays:9,gridMinVolumeRatio:2,gridMinRange:0.12,gridLevels:7,
    decisionBackend:'jev',jevWeightStep:0.15,jevTask:{question:'原问题',criteria:{buy:'买入',sell:'卖出',hold:'等待'},background:'原背景',lookbackDays:8},
    scopeRefresh:'weekly',runTokenBudget:180000,systemPrompt:'原指令',
    universe:{id:2,market:'US',scope:{mode:'fixed',symbols:['NVDA'],query:'',maxCandidates:8},candidates:[{code:'NVDA'}]}};
  api.definitions.mockResolvedValue([{id:7,name:config.name,config:savedConfig}]);
  api.list.mockResolvedValue([{...detail,definitionId:7,config:savedConfig}]);
  api.previewUniverse.mockResolvedValue({...savedConfig.universe,id:9});
  api.saveDefinition.mockResolvedValue({id:7,name:config.name,config:{...savedConfig,definitionRevision:4}});
  render(<MemoryRouter initialEntries={['/trading?strategy=7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:'修改配置'}));
  await screen.findByRole('option',{name:'价格策略'});
  expect(screen.getByLabelText('判断问题')).toHaveValue('原问题');
  expect(screen.getByLabelText('补充背景材料')).toHaveValue('原背景');
  fireEvent.change(screen.getByLabelText('判断问题'),{target:{value:'新问题'}});
  fireEvent.click(screen.getByRole('button',{name:'保存修改'}));
  expect(await screen.findByText('请先预览并确认股票范围。')).toBeVisible();
  expect(api.saveDefinition).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'预览股票范围'}));
  await screen.findByLabelText('范围预览');
  fireEvent.click(screen.getByRole('button',{name:'保存修改'}));
  await waitFor(() => expect(api.saveDefinition).toHaveBeenCalledWith(expect.objectContaining({
    ...savedConfig,universePreviewId:9,jevTask:{...savedConfig.jevTask,question:'新问题'},
  }),{id:7,revision:3}));
  expect(api.control).not.toHaveBeenCalled();
});

it('blocks editing active strategies and never resumes an obsolete account', async () => {
  api.definitions.mockResolvedValue([{id:7,name:config.name,config:{...config,definitionRevision:2}}]);
  api.list.mockResolvedValue([{...detail,definitionId:7,status:'running'}]);
  const view=render(<MemoryRouter initialEntries={['/trading?strategy=7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByRole('button',{name:'修改配置'})).toBeDisabled();
  view.unmount();
  api.list.mockResolvedValue([{...detail,definitionId:7,status:'stopped'}]);
  render(<MemoryRouter initialEntries={['/trading?strategy=7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:'运行一次'}));
  expect(await screen.findByLabelText('验证初始资金')).toBeVisible();
  expect(api.control).not.toHaveBeenCalled();
});

it('labels an interrupted historical validation separately from a ready run', async () => {
  const interrupted = { ...structuredClone(detail), mode: 'backtest', status: 'ready', error: 'timeout' };
  api.list.mockResolvedValue([interrupted]);
  api.detail.mockResolvedValue(interrupted);
  render(<MemoryRouter initialEntries={['/trading?portfolio=1']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByText(/不代表完整回测/)).toBeVisible();
  expect(screen.getAllByText(/历史验证中断/).length).toBeGreaterThan(0);
  expect(screen.getByRole('alert')).toHaveTextContent('timeout');
  expect(screen.getByRole('button', { name: '运行回测' })).toBeEnabled();
});

it('explains the missing calendar for a legacy failure without changing the saved error or completion state', async () => {
  const interrupted = { ...structuredClone(detail), days: [], mode: 'backtest', status: 'ready', error: "name 'xcals' is not defined" };
  api.list.mockResolvedValue([interrupted]);
  api.detail.mockResolvedValue(interrupted);
  render(<MemoryRouter initialEntries={['/trading?portfolio=1']}><TradingWorkspacePage /></MemoryRouter>);
  const notice = await screen.findByRole('alert');
  expect(notice).toHaveTextContent('交易日历未安装');
  expect(notice).toHaveTextContent('exchange-calendars>=4.13.0');
  expect(notice).toHaveTextContent('重启服务后重试');
  expect(notice).not.toHaveTextContent('xcals');
  expect(screen.getByText(/历史验证已中断/)).toBeVisible();
  expect(interrupted.error).toBe("name 'xcals' is not defined");
});

it('saves crypto through the same strategy form, preview and definition API', async () => {
  api.agentOptions.mockResolvedValue({skills:[{id:'crypto_rotation',name:'高量高波动轮换'},{id:'crypto_equal_weight',name:'等权再平衡'},{id:'crypto_btc_hold',name:'半仓比特币'}],accounts:[]});
  api.previewUniverse.mockResolvedValue({id:81,market:'CRYPTO',candidates:[{code:'BTCUSDT',reason:'Binance Spot'}],scope:{mode:'fixed',symbols:['BTCUSDT']},source:'Binance Spot',observedAt:'2026-09-25'});
  api.saveDefinition.mockResolvedValue({id:82,name:'Crypto rotation',config:{...config,market:'CRYPTO',symbols:['BTCUSDT']}});
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  fireEvent.change(screen.getByLabelText('市场'), {target:{value:'CRYPTO'}});
  await screen.findByRole('option', {name:'高量高波动轮换'});
  expect(screen.getByLabelText('交易决策模型')).toBeDisabled();
  expect(screen.getByLabelText('最小模拟数量')).toHaveValue(0.00000001);
  fireEvent.change(screen.getByLabelText('策略名称'), {target:{value:'Crypto rotation'}});
  fireEvent.change(screen.getByLabelText('标的池（交易对，最多 12 个）'), {target:{value:'BTCUSDT'}});
  fireEvent.change(screen.getByLabelText('调仓间隔（日）'), {target:{value:'3'}});
  fireEvent.click(screen.getByRole('button', {name:'预览交易对'}));
  await screen.findByLabelText('范围预览');
  fireEvent.click(screen.getByRole('button', {name:'保存策略'}));
  await waitFor(() => expect(api.saveDefinition).toHaveBeenCalledWith(expect.objectContaining({market:'CRYPTO',engine:'agent',decisionBackend:'rules',skillId:'crypto_rotation',lotSize:1e-8,cryptoRebalanceDays:3,universePreviewId:81,symbols:['BTCUSDT']})));
  expect(api.createValidation).not.toHaveBeenCalled();
});

it('requires an explicit crypto market change before previewing typed pairs', async () => {
  render(<MemoryRouter><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', {name:'配置策略'}));
  fireEvent.change(screen.getByLabelText('股票池（名称或代码，最多 12 只）'), {target:{value:'BTCUSDT'}});
  fireEvent.click(screen.getByRole('button', {name:'预览股票范围'}));
  expect(await screen.findByRole('alert')).toHaveTextContent('请先将市场切换');
  expect(api.previewUniverse).not.toHaveBeenCalled();
});

it('keeps private versions out of the native editor and uses frozen replay terms', async () => {
  const external = {...config, engine:undefined, externalRuntime:true, sourceStartDate:'2026-08-01', sourceEndDate:'2026-08-31', initialCash:10000};
  api.definitions.mockResolvedValue([{id:-1,name:'Private fixture',config:external}]);
  api.list.mockResolvedValue([]);
  render(<MemoryRouter initialEntries={['/trading?strategy=-1']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  await screen.findByRole('heading',{name:'Private fixture'});
  expect(screen.queryByRole('button',{name:'修改配置'})).not.toBeInTheDocument();
  expect(screen.queryByRole('button',{name:'复制策略'})).not.toBeInTheDocument();
  expect(screen.queryByRole('button',{name:'运行一次'})).not.toBeInTheDocument();
  expect(screen.queryByText('已下线固定规则')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button',{name:'历史回测'}));
  expect(screen.getByDisplayValue('2026-08-01')).toHaveAttribute('readonly');
  expect(screen.getByDisplayValue('2026-08-31')).toHaveAttribute('readonly');
  expect(screen.getByDisplayValue('10000')).toHaveAttribute('readonly');
  expect(screen.queryByText(/每次最多处理20个交易日/)).not.toBeInTheDocument();
  expect(screen.queryByText('选择过去的日期区间（跨度最多两年），按历史日线验证规则。')).not.toBeInTheDocument();
  expect(screen.getAllByText('来源版本只读。历史回测按冻结样本重新计算，模拟账户独立续跑。')).toHaveLength(2);
});

it.each([
  [[], '来源策略 · CRYPTO'],
  [['BTCUSDT'], '来源策略 · BTCUSDT · CRYPTO'],
])('shows only supplied source symbols and market for symbols=%j', async (symbols, summary) => {
  const external = { ...config, engine: undefined, externalRuntime: true, decisionBackend: undefined, market: 'CRYPTO', symbols };
  api.definitions.mockResolvedValue([{ id: -22, name: 'Source fixture', config: external }]);
  api.list.mockResolvedValue([]);
  render(<MemoryRouter initialEntries={['/trading?strategy=-22']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  const description = await screen.findByText(summary);
  expect(description).toBeVisible();
  expect(description).not.toHaveTextContent('LLM');
  expect(description).not.toHaveTextContent(/·\s*·/);
});

it.each([
  [undefined, 'running', '暂停交易', 'pause'],
  [undefined, 'paused', '持续运行', 'start'],
  ['agent', 'running', '暂停交易', 'pause'],
  ['agent', 'paused', '持续运行', 'start'],
])('controls source paper accounts with engine=%s and status=%s', async (engine, status, label, action) => {
  const external = { ...config, engine, externalRuntime: true, definitionRevision: 1 };
  const sourceAccount = { ...detail, id: -33, definitionId: -22, status, config: external };
  api.definitions.mockResolvedValue([{ id: -22, name: 'Source strategy', config: { ...external, definitionRevision: 2 } }]);
  api.list.mockResolvedValue([sourceAccount]);
  api.detail.mockResolvedValue(sourceAccount);
  api.control.mockResolvedValue({ ...sourceAccount, status: action === 'pause' ? 'paused' : 'running' });
  render(<MemoryRouter initialEntries={['/trading?portfolio=-33']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  const button = await screen.findByRole('button', { name: label });
  expect(button).toBeEnabled();
  expect(screen.queryByRole('button', { name: '继续运行一次', hidden: true })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '运行一次', hidden: true })).not.toBeInTheDocument();
  expect(screen.queryByText('这是旧版配置的历史记录，请从策略页运行最新配置。')).not.toBeInTheDocument();
  fireEvent.click(button);
  await waitFor(() => expect(api.control).toHaveBeenCalledWith(-33, action));
  expect(api.control).not.toHaveBeenCalledWith(-33, 'run');
});

it('resumes an existing source account from configuration without claiming a single-run operation', async () => {
  const external = { ...config, engine: undefined, externalRuntime: true, definitionRevision: 1 };
  const sourceAccount = { ...detail, id: -33, definitionId: -22, config: external };
  api.definitions.mockResolvedValue([{ id: -22, name: 'Source strategy', config: { ...external, definitionRevision: 2 } }]);
  api.list.mockResolvedValue([sourceAccount]);
  api.detail.mockResolvedValue(sourceAccount);
  api.control.mockResolvedValue({ ...sourceAccount, status: 'running' });
  render(<MemoryRouter initialEntries={['/trading?strategy=-22']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByRole('button', { name: '历史回测' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: '运行一次' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '持续模拟' }));
  await waitFor(() => expect(api.control).toHaveBeenCalledWith(-33, 'start'));
  expect(api.createValidation).not.toHaveBeenCalled();
});

it('resumes the selected source account before its summary appears in the account list', async () => {
  const external = { ...config, engine: undefined, externalRuntime: true };
  const sourceAccount = { ...detail, id: -33, definitionId: -22, config: external };
  api.definitions.mockResolvedValue([{ id: -22, name: 'Source strategy', config: external }]);
  api.list.mockResolvedValue([]);
  api.detail.mockResolvedValue(sourceAccount);
  api.control.mockResolvedValue({ ...sourceAccount, status: 'running' });
  render(<MemoryRouter initialEntries={['/trading?portfolio=-33']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  await screen.findByText(/策略配置与验证账户/);
  fireEvent.click(screen.getByRole('button', { name: '持续模拟', hidden: true }));
  await waitFor(() => expect(api.control).toHaveBeenCalledWith(-33, 'start'));
  expect(api.createValidation).not.toHaveBeenCalled();
});

it.each([undefined, 'agent'])('recomputes source backtests with engine=%s through frozen validation instead of account control', async (engine) => {
  const external = { ...config, engine, externalRuntime: true, sourceStartDate: '2026-08-01', sourceEndDate: '2026-08-31' };
  const sourceBacktest = { ...detail, id: -44, definitionId: -22, mode: 'backtest', status: 'completed', config: external };
  api.definitions.mockResolvedValue([{ id: -22, name: 'Source strategy', config: external }]);
  api.list.mockResolvedValue([sourceBacktest]);
  api.detail.mockResolvedValue(sourceBacktest);
  api.createValidation.mockResolvedValue({ ...sourceBacktest, id: -45 });
  render(<MemoryRouter initialEntries={['/trading?portfolio=-44']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  await screen.findByText(/策略配置与验证账户/);
  expect(screen.queryByRole('button', { name: '运行回测', hidden: true })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '持续运行', hidden: true })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '历史回测', hidden: true }));
  expect(await screen.findByDisplayValue('2026-08-01')).toHaveAttribute('readonly');
  expect(screen.getByDisplayValue('2026-08-31')).toHaveAttribute('readonly');
  fireEvent.click(screen.getByRole('button', { name: '确认并开始验证' }));
  await waitFor(() => expect(api.createValidation).toHaveBeenCalledWith(-22, {
    mode: 'backtest', initialCash: 100000, startDate: '2026-08-01', endDate: '2026-08-31',
  }));
  await waitFor(() => expect(api.detail).toHaveBeenCalledWith(-45));
  expect(api.control).not.toHaveBeenCalled();
});

it('resolves the owning private definition from a newly adopted account before the list includes it', async () => {
  const external = { ...config, externalRuntime: true, sourceStartDate: '2026-08-01', sourceEndDate: '2026-08-31' };
  api.definitions.mockResolvedValue([{ id: -22, name: 'Candidate source definition', config: external }]);
  api.list.mockResolvedValue([]);
  api.detail.mockResolvedValue({ ...detail, id: -33, definitionId: -22, config: external });
  render(<MemoryRouter initialEntries={['/trading?portfolio=-33']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByText(/策略配置与验证账户/)).toHaveTextContent('Candidate source definition');
  expect(screen.getByRole('button', { name: '历史回测', hidden: true })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '修改配置', hidden: true })).toBeNull();
});

it('never labels a live JEV account as retrospective model replay', async () => {
  api.detail.mockResolvedValue({...detail,id:-1006,config:{...config,externalRuntime:true,decisionBackend:'jev',evaluationKind:'model_replay'},executionLedger:[]});
  render(<MemoryRouter initialEntries={['/trading?portfolio=-1006']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByText(/实时行情模拟/)).toBeVisible();
  expect(screen.getByText('来源尚未提供完整周期合同，保留原始时间，不按日线解释。')).toBeVisible();
  expect(screen.queryByText('模型历史回放，不代表历史时点预测')).toBeNull();
});

it("links to saved strategies without validation records directly from the overview", async () => {
  api.definitions.mockResolvedValue([
    { id: 7, name: "已验证策略", config },
    { id: 8, name: "新建未运行策略", config },
  ]);
  api.list.mockResolvedValue([{ ...detail, definitionId: 7 }]);
  render(<MemoryRouter initialEntries={["/trading"]}><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("link", { name: /查看未运行的策略 · 1/ }));
  expect(screen.getByRole("button", { name: /新建未运行策略/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /已验证策略/ })).toBeNull();
  fireEvent.click(screen.getByRole("link", { name: "查看全部策略" }));
  expect(screen.getByRole("button", { name: /已验证策略/ })).toBeVisible();
});

it('keeps the overview free of a second strategy detail section',async()=>{
 render(<MemoryRouter initialEntries={["/trading"]}><WorkspaceSectionNav /><TradingWorkspacePage/></MemoryRouter>);
 await screen.findByText('当前筛选下没有正在模拟的策略。');
 expect(screen.queryByText('策略详情、回测与自进化')).toBeNull();
 expect(screen.queryByText('我的策略')).toBeNull();
 fireEvent.click(screen.getByRole('link',{name:'策略管理'}));
 expect(await screen.findByText('我的策略')).toBeVisible();
});


it('hides only the managed source version and stops its paper accounts while keeping native historical tasks', async () => {
  api.definitions.mockResolvedValue([{id:-7,name:'来源冻结版本',config:{...config,externalRuntime:true,evaluationKind:'source_frozen_contract'}}]);
  api.list.mockResolvedValue([]);
  api.deleteDefinition.mockResolvedValue({deleted:true});
  render(<MemoryRouter initialEntries={['/trading?strategy=-7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:'隐藏来源版本'}));
  const dialog=screen.getByRole('dialog');
  expect(dialog).toHaveTextContent('隐藏来源版本 · 来源冻结版本');
  expect(dialog).toHaveTextContent('仅从管理策略隐藏此来源版本，并停止其运行或暂停中的模拟账户。来源原始版本和账本保留，历史回测与研究任务继续执行；来源工作区仍可查阅此版本。');
  expect(dialog).not.toHaveTextContent('所有回测和模拟');
  expect(dialog).not.toHaveTextContent('已发出的模型请求');
  api.definitions.mockResolvedValue([]);
  fireEvent.click(within(dialog).getByRole('button',{name:'隐藏来源版本'}));
  await waitFor(()=>expect(api.deleteDefinition).toHaveBeenCalledWith(-7));
});


it('does not imply source paper stop cancels research plans or model calls', async () => {
  api.detail.mockResolvedValue({...detail,id:-44,status:'stopped',config:{...config,externalRuntime:true}});
  render(<MemoryRouter initialEntries={['/trading?portfolio=-44']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  expect(await screen.findByText('来源模拟账户已停止，历史账本保留供审计。')).toBeVisible();
  expect(screen.queryByText(/待执行计划已取消/)).not.toBeInTheDocument();
});


it('keeps legacy external-runtime deletion terms when no frozen-source contract is declared', async () => {
  api.definitions.mockResolvedValue([{id:-7,name:'旧来源适配器',config:{...config,externalRuntime:true}}]);
  api.list.mockResolvedValue([]);
  render(<MemoryRouter initialEntries={['/trading?strategy=-7']}><WorkspaceSectionNav /><TradingWorkspacePage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:'删除策略'}));
  const dialog=screen.getByRole('dialog');
  expect(dialog).toHaveTextContent('删除策略 · 旧来源适配器');
  expect(dialog).toHaveTextContent('删除后将停止该策略的所有回测和模拟');
  expect(dialog).not.toHaveTextContent('来源工作区仍可查阅');
  expect(within(dialog).getByRole('button',{name:'停止并删除'})).toBeVisible();
  expect(screen.queryByRole('button',{name:'隐藏来源版本'})).not.toBeInTheDocument();
});

it("checks the idle account summary before refreshing its ledger and suspends hidden polling", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const completed = { ...detail, mode: "backtest", status: "completed", busy: false };
  api.detail.mockResolvedValue(completed);
  api.list.mockResolvedValue([completed]);
  const view = render(<MemoryRouter initialEntries={["/trading?portfolio=1"]}><TradingWorkspacePage /></MemoryRouter>);
  try {
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(api.list).toHaveBeenCalledTimes(3);
    expect(api.detail).toHaveBeenCalledTimes(1);
    api.list.mockResolvedValue([{ ...completed, busy: true }]);
    api.detail.mockResolvedValue({ ...completed, busy: true });
    await act(async () => { await vi.advanceTimersByTimeAsync(35000); });
    expect(api.detail).toHaveBeenCalledTimes(3);
    expect(api.definitions).toHaveBeenCalledTimes(4);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => { await vi.advanceTimersByTimeAsync(120000); });
    expect(api.list).toHaveBeenCalledTimes(5);
    hidden.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(api.list).toHaveBeenCalledTimes(6);
    expect(api.detail).toHaveBeenCalledTimes(4);
  } finally {
    view.unmount();
    hidden.mockRestore();
    vi.useRealTimers();
  }
});
