import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AnalysisReport } from '../../../types/analysis';
import MarketIntelligenceSection from '../MarketIntelligenceSection';

const api = vi.hoisted(() => ({
  getDetail: vi.fn(),
  getList: vi.fn(),
  listDataSources: vi.fn(),
  getMarketDashboard: vi.fn(),
  updateMarketDashboard: vi.fn(),
  listWorkspaceTasks: vi.fn(),
  createMarketSubscription: vi.fn(),
  deleteMarketSubscription: vi.fn(),
  getCapabilities: vi.fn(),
  listItems: vi.fn(),
  listSources: vi.fn(),
  getTasks: vi.fn(),
  getStatus: vi.fn(),
  getMarketSnapshot: vi.fn(),
  triggerMarketReview: vi.fn(),
}));

vi.mock('../../../api/history', () => ({
  historyApi: { getDetail: api.getDetail, getList: api.getList },
}));

vi.mock('../../../api/workspace', () => ({
  workspaceApi: {
    listDataSources: api.listDataSources,
    getMarketDashboard: api.getMarketDashboard,
    updateMarketDashboard: api.updateMarketDashboard,
    listTasks: api.listWorkspaceTasks,
    createMarketSubscription: api.createMarketSubscription,
    deleteMarketSubscription: api.deleteMarketSubscription,
    getCapabilities: api.getCapabilities,
  },
}));

vi.mock('../../../api/intelligence', () => ({
  intelligenceApi: { listItems: api.listItems, listSources: api.listSources },
}));

vi.mock('../../../api/analysis', () => ({
  analysisApi: {
    getTasks: api.getTasks,
    getStatus: api.getStatus,
    getMarketSnapshot: api.getMarketSnapshot,
    triggerMarketReview: api.triggerMarketReview,
  },
}));

const renderPage = () => render(
  <MemoryRouter>
    <MarketIntelligenceSection />
  </MemoryRouter>,
);

const report: AnalysisReport = {
  meta: {
    queryId: 'market-review-5',
    stockCode: 'market_review_cn',
    stockName: 'A 股市场',
    reportType: 'market_review',
    createdAt: new Date().toISOString(),
  },
  summary: {
    analysisSummary: '市场整体走强，成长板块领涨。',
    operationAdvice: '关注结构性机会',
    trendPrediction: '震荡偏强',
    sentimentScore: 72,
  },
  details: {
    contextSnapshot: {
      marketReviewPayload: {
        kind: 'market_review',
        region: 'cn',
        marketScope: 'A 股市场',
        generatedAt: new Date().toISOString(),
        indices: [
          { code: '000001', name: '上证指数', current: 3689.12, changePct: 1.41 },
          { code: '399001', name: '深证成指', current: 11820.3, changePct: -0.62 },
          { code: 'FLAT', name: '平盘指数', current: 100, changePct: 0 },
          { code: 'MISSING', name: '缺失指数', current: 99 },
        ],
        macroIndicators: [
          {
            key: 'us_10y',
            name: '美国 10 年期国债收益率',
            current: 4.125,
            changePct: 0.42,
            unit: '%',
            asOf: new Date().toISOString(),
            source: 'Yahoo Finance',
          },
          {
            key: 'dxy',
            name: 'DXY 美元指数',
            current: 98.62,
            changePct: -0.15,
            unit: '点',
            asOf: new Date().toISOString(),
            source: 'Yahoo Finance',
          },
        ],
        breadth: {
          upCount: 4335,
          downCount: 1063,
          flatCount: 140,
          limitUpCount: 106,
          limitDownCount: 1,
          totalAmount: 24021,
          turnoverUnit: '亿元',
        },
        sectors: {
          top: [{ name: '半导体', changePct: 4.2 }],
          bottom: [{ name: '银行', changePct: -0.8 }],
        },
        sections: [{ key: 'overview', title: 'Overview', markdown: '> **市场整体走强，成长板块领涨。**' }],
      },
    },
  },
};

describe('MarketIntelligenceSection', () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.localStorage.setItem('dsa.uiLanguage', 'zh');
    window.localStorage.setItem('dsa.market-intelligence-market.v1', 'cn');
    Object.values(api).forEach((mock) => mock.mockReset());
    api.getList.mockResolvedValue({
      total: 1,
      page: 1,
      limit: 50,
      items: [{
        id: 5,
        queryId: 'market-review-5',
        stockCode: 'market_review_cn',
        reportType: 'market_review',
        region: 'cn',
        createdAt: new Date().toISOString(),
      }],
    });
    api.getDetail.mockResolvedValue(report);
    api.listDataSources.mockResolvedValue([
      {
        sourceId: 'market:akshare',
        name: 'AkShare 行情',
        description: 'A 股行情和板块数据',
        kind: 'kline',
        connectionKey: 'akshare',
        required: false,
        builtIn: true,
        selectable: true,
        availability: 'configured',
        selectionMode: 'provider',
        markets: ['cn'],
      },
      {
        sourceId: 'market:yfinance',
        name: 'YFinance 行情',
        kind: 'kline',
        connectionKey: 'yfinance',
        required: false,
        builtIn: true,
        selectable: true,
        availability: 'configured',
        selectionMode: 'provider',
        markets: ['hk', 'us'],
      },
    ]);
    api.getMarketDashboard.mockImplementation((market: string) => Promise.resolve({
      market,
      widgetIds: ['overview', 'subscriptions', 'macro', 'indices', 'breadth', 'sectors', 'news'],
      newsSourceIds: [],
      newsKeywords: [],
      subscriptions: [],
    }));
    api.updateMarketDashboard.mockImplementation((market: string, value: Record<string, unknown>) => Promise.resolve({ market, ...value, subscriptions: [] }));
    api.listWorkspaceTasks.mockResolvedValue([]);
    api.createMarketSubscription.mockResolvedValue({});
    api.deleteMarketSubscription.mockResolvedValue(undefined);
    api.getCapabilities.mockResolvedValue({
      skills: [], tools: [], mcpServers: [], dataSources: [], experts: [], expertTeams: [],
      defaults: {
        chat: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        research: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        screening: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        trading: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        expert_review: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        market_analysis: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
        industry_analysis: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
      },
    });
    api.listItems.mockImplementation(({ market }: { market: string }) => Promise.resolve({
      items: market === 'cn' ? [{
        id: 7,
        sourceId: 3,
        sourceName: '财联社热门',
        sourceType: 'newsnow',
        title: '半导体产业链出现新催化',
        summary: '这是一条由情报服务保存的测试契约数据。',
        url: 'https://example.com/news/7',
        publishedAt: new Date().toISOString(),
        fetchedAt: new Date().toISOString(),
        scopeType: 'market',
        market: 'cn',
      }] : [],
      total: market === 'cn' ? 1 : 0,
      page: 1,
      pageSize: 50,
    }));
    api.listSources.mockImplementation(({ market }: { market: string }) => Promise.resolve({
      items: market === 'cn' ? [{
        id: 3,
        name: '财联社热门',
        sourceType: 'newsnow',
        url: 'newsnow://cls-hot',
        enabled: true,
        scopeType: 'market',
        market: 'cn',
        lastStatus: 'success',
        lastFetchedAt: new Date().toISOString(),
      }] : [],
      total: market === 'cn' ? 1 : 0,
      page: 1,
      pageSize: 100,
    }));
    api.getTasks.mockResolvedValue({ total: 0, pending: 0, processing: 0, tasks: [] });
    api.getStatus.mockResolvedValue({ taskId: 'task-market', status: 'processing', progress: 15 });
    api.getMarketSnapshot.mockImplementation((market: 'cn' | 'hk' | 'us') => Promise.resolve({
      version: 1,
      kind: 'market_snapshot',
      region: market,
      marketScope: market.toUpperCase(),
      generatedAt: new Date().toISOString(),
      date: '2026-09-04',
      indices: [],
      macroIndicators: [],
      analysisSkills: ['global-macro-review', `${market}-macro-review`],
      sectors: { top: [], bottom: [] },
      dataQuality: 'unavailable',
      warnings: ['main_indices_unavailable', 'macro_indicators_unavailable'],
    }));
    api.triggerMarketReview.mockResolvedValue({
      status: 'accepted',
      message: 'accepted',
      sendNotification: false,
      region: 'cn',
      taskId: 'task-market',
    });
  });

  it('renders saved market evidence, real intelligence items, and truthful source states', async () => {
    renderPage();

    expect(await screen.findByText('市场整体走强，成长板块领涨。')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: '市场雷达' })).toBeInTheDocument();
    expect(screen.getByText('上证指数')).toBeInTheDocument();
    expect(screen.getByText('+1.41%')).toBeInTheDocument();
    expect(screen.getByText('-0.62%')).toBeInTheDocument();
    expect(screen.getByText('0.00%')).toHaveClass('text-muted-text');
    expect(within(screen.getByLabelText('指数表现')).getByText('—')).toHaveClass('text-muted-text');
    expect(screen.getByText('4,335')).toBeInTheDocument();
    expect(screen.getByText('半导体')).toBeInTheDocument();
    expect(screen.getByText('半导体产业链出现新催化')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '宏观监控' })).toBeInTheDocument();
    expect(screen.getByText('信用周期 → 财政力度 → 房地产 → 国内流动性 → 经济修复')).toBeInTheDocument();
    expect(screen.getByText('4.125 %')).toBeInTheDocument();
    expect(screen.getByText('98.62 点')).toBeInTheDocument();
    expect(screen.getAllByText('待接入').length).toBeGreaterThan(0);
    expect(screen.getAllByText('AkShare 行情').length).toBeGreaterThan(0);
    expect(screen.getAllByText('最近同步成功').length).toBeGreaterThan(0);
  });

  it('distinguishes missing summary text from a missing artifact and preserves zero coverage', async () => {
    const base = { enabled: true, task: { kind: "screening" }, schedules: [] };
    const artifact = { type: "CandidateList", runId: "formal", createdAt: "2026-09-03T10:30:00Z" };
    api.getMarketDashboard.mockResolvedValue({
      market: "CN", widgetIds: ["subscriptions"], newsSourceIds: [], newsKeywords: [],
      subscriptions: [
        { ...base, id: "empty", title: "尚无结果", latestArtifact: null },
        { ...base, id: "legacy", title: "历史报告", latestArtifact: artifact },
        { ...base, id: "zero", title: "零候选", latestArtifact: { ...artifact,
          summary: { text: "  ", candidateCount: 0, scannedCount: 0, universeSize: 1200, asOf: "2026-09-02" } } },
        { ...base, id: "partial", title: "部分覆盖", latestArtifact: { ...artifact,
          summary: { text: "有效摘要", scannedCount: 83 } } },
      ],
    });
    renderPage();
    const empty = within((await screen.findByText("尚无结果")).closest("article")!);
    expect(empty.getByText("任务尚未产生可展示的成功成果。")).toBeVisible();
    const legacy = within(screen.getByText("历史报告").closest("article")!);
    expect(legacy.getByText("已有成果，暂无文字摘要。请查看完整成果。")).toBeVisible();
    expect(legacy.getByRole("link", { name: "查看完整成果" })).toHaveAttribute("href", "/runs/formal");
    const zero = within(screen.getByText("零候选").closest("article")!);
    for (const value of ["候选数量 0", "已扫描 0", "股票池规模 1,200", "2026-09-02"]) {
      expect(zero.getByText(value)).toBeVisible();
    }
    const partial = within(screen.getByText("部分覆盖").closest("article")!);
    expect(partial.getByText("有效摘要")).toBeVisible();
    expect(partial.getByText("已扫描 83")).toBeVisible();
    expect(partial.queryByText(/股票池规模|候选数量|数据时点/)).toBeNull();
  });

  it('keeps same-name tasks distinct when adding and removing subscriptions', async () => {
    const tasks = ['ac123456aa', 'bc123456bb', 'cc123456cc', 'dc123456dd'].map(id => ({
      id, name: '收盘复盘', market: 'CN', kind: 'research', enabled: true, createdAt: '2026-01-02T08:00:00Z',
    }));
    api.listWorkspaceTasks.mockResolvedValue(tasks);
    api.getMarketDashboard.mockResolvedValue({
      market: 'CN', widgetIds: ['subscriptions'], newsSourceIds: [], newsKeywords: [],
      subscriptions: tasks.slice(0, 2).map(task => ({
        id: 'sub-' + task.id, title: task.name, task, taskId: task.id, enabled: true, schedules: [],
      })),
    });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: '管理订阅' }));
    const first = await screen.findByRole('option', { name: /收盘复盘.*#cc123456.*创建时间/ });
    const second = screen.getByRole('option', { name: /收盘复盘.*#dc123456.*创建时间/ });
    expect(first).toHaveAttribute('value', 'cc123456cc');
    expect(second).toHaveAttribute('value', 'dc123456dd');
    fireEvent.change(second.closest('select')!, { target: { value: 'dc123456dd' } });
    fireEvent.click(screen.getByRole('button', { name: '添加订阅' }));
    await waitFor(() => expect(api.createMarketSubscription).toHaveBeenCalledWith({
      taskId: 'dc123456dd', title: '收盘复盘', market: 'CN',
    }));
    const remove = screen.getByRole('button', { name: /移除订阅 收盘复盘.*#bc123456/ });
    await waitFor(() => expect(remove).toBeEnabled());
    fireEvent.click(remove);
    await waitFor(() => expect(api.deleteMarketSubscription).toHaveBeenCalledWith('sub-bc123456bb'));
  });

  it('distinguishes manual and paused subscriptions from pending schedules and allows direct management', async () => {
    const base = { enabled: true, task: { kind: 'research' }, latestArtifact: null };
    api.getMarketDashboard.mockResolvedValue({
      market: 'CN', widgetIds: ['subscriptions'], newsSourceIds: [], newsKeywords: [],
      subscriptions: [
        { ...base, id: 'legacy', title: '旧订阅', schedules: [] },
        { ...base, id: 'paused', title: '暂停的分析', schedules: [{ enabled: false }] },
        { ...base, id: 'scheduled', title: '每日分析', schedules: [{ enabled: true }] },
      ],
    });
    renderPage();
    const manual = within((await screen.findByText('旧订阅')).closest('article')!);
    expect(manual.getByText('仅手动运行')).toBeVisible();
    expect(screen.getByText('计划已暂停')).toBeVisible();
    expect(screen.getAllByText('等待首次运行')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: '管理订阅' }));
    const remove = await screen.findByRole('button', { name: '移除订阅 旧订阅' });
    fireEvent.click(remove);
    await waitFor(() => expect(screen.queryByText('旧订阅')).not.toBeInTheDocument());
    expect(api.deleteMarketSubscription).toHaveBeenCalledWith('legacy');
    expect(screen.getAllByText('暂停的分析')).toHaveLength(2);
  });

  it('shows an honest market-specific empty state and can reload persisted data', async () => {
    api.getList.mockResolvedValue({ total: 0, page: 1, limit: 50, items: [] });
    renderPage();

    expect(await screen.findByText('暂无 A 股 市场复盘')).toBeInTheDocument();
    expect(api.getDetail).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '刷新数据' }));
    await waitFor(() => expect(api.getList).toHaveBeenCalledTimes(2));
  });

  it('keeps independent source and intelligence evidence visible when history fails', async () => {
    api.getList.mockRejectedValue(new Error('history unavailable'));
    renderPage();

    expect(await screen.findByText('暂时无法读取市场复盘')).toBeInTheDocument();
    expect(screen.getByText('半导体产业链出现新催化')).toBeInTheDocument();
    expect(screen.getAllByText('AkShare 行情').length).toBeGreaterThan(0);
    expect(screen.getAllByText('最近同步成功').length).toBeGreaterThan(0);
  });

  it('lets users configure visible data modules and persists that layout', async () => {
    renderPage();
    expect(await screen.findByText('市场整体走强，成长板块领涨。')).toBeInTheDocument();

    const editButton = screen.getByRole('button', { name: '编辑展示' });
    fireEvent.click(editButton);
    fireEvent.click(screen.getByRole('checkbox', { name: '显示 市场宽度' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '显示 市场资讯' }));
    fireEvent.click(screen.getByRole('button', { name: '保存看板' }));

    await waitFor(() => expect(editButton).toHaveFocus());
    expect(screen.queryByRole('heading', { name: '市场宽度' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '最新市场资讯' })).not.toBeInTheDocument();
    expect(api.updateMarketDashboard).toHaveBeenCalledWith('CN', expect.objectContaining({
      widgetIds: expect.not.arrayContaining(['breadth', 'news']),
    }));
  });

  it.each(['zh', 'en', 'ja', 'ko', 'zh-TW'])('uses %s for new market reviews', async (language) => {
    window.localStorage.setItem('dsa.uiLanguage', language);
    window.localStorage.setItem('dsa.market-intelligence-market.v1', 'jp');
    renderPage();
    await waitFor(() => expect(api.getMarketSnapshot).toHaveBeenCalledWith('jp', false));
    const { translateWorkspaceText } = await import('../../../i18n/translateWorkspaceText');
    const group = screen.getByRole('group', { name: translateWorkspaceText('选择市场', language as import('../../../i18n/uiText').UiLanguage) });
    expect(within(group).getAllByRole('button')).toHaveLength(13);
    fireEvent.click(screen.getByRole('button', { name: translateWorkspaceText('生成最新复盘', language as import('../../../i18n/uiText').UiLanguage) }));
    await waitFor(() => expect(api.triggerMarketReview).toHaveBeenCalledWith({
      sendNotification: false, regions: ['jp'], reportLanguage: language,
    }));
  });

  it.each([
    ['台股', 'tw'], ['日股', 'jp'], ['韩股', 'kr'], ['英国股票', 'gb'],
    ['加拿大股票', 'ca'], ['澳大利亚股票', 'au'], ['印度股票', 'in'],
    ['德国股票', 'de'], ['法国股票', 'fr'], ['加密货币', 'crypto'],
  ])('loads the %s dashboard without falling back to China', async (label, region) => {
    renderPage();
    await screen.findByText('市场整体走强，成长板块领涨。');
    fireEvent.click(screen.getByRole('button', { name: label }));
    await waitFor(() => expect(api.getMarketSnapshot).toHaveBeenCalledWith(region, false));
    await waitFor(() => expect(api.getMarketDashboard).toHaveBeenCalledWith(region.toUpperCase()));
    expect(screen.queryByText('市场整体走强，成长板块领涨。')).not.toBeInTheDocument();
    const review = screen.getByRole('button', { name: '生成最新复盘' });
    expect(review).toBeEnabled();
    fireEvent.click(review);
    await waitFor(() => expect(api.triggerMarketReview).toHaveBeenCalledWith({
      sendNotification: false, regions: [region], reportLanguage: 'zh',
    }));
  });

  it('starts a real market review task without sending notifications and polls progress', async () => {
    renderPage();
    await screen.findByText('市场整体走强，成长板块领涨。');

    fireEvent.click(screen.getByRole('button', { name: '生成最新复盘' }));

    await waitFor(() => expect(api.triggerMarketReview).toHaveBeenCalledWith({
      sendNotification: false,
      regions: ['cn'],
      reportLanguage: 'zh',
    }));
    await waitFor(() => expect(api.getStatus).toHaveBeenCalledWith('task-market'));
    expect(await screen.findByText(/正在生成 A 股 最新复盘/)).toBeInTheDocument();
  });

  it.each(['switch', 'default', 'invalid preference'])('loads live US data via %s without reusing an unrelated saved summary', async (entry) => {
    api.getMarketSnapshot.mockImplementation((market: 'cn' | 'hk' | 'us') => Promise.resolve(market === 'us' ? {
      version: 1,
      kind: 'market_snapshot',
      region: 'us',
      marketScope: '美股',
      generatedAt: new Date().toISOString(),
      date: '2026-09-04',
      indices: [{ code: 'SPX', name: '标普 500', current: 6501.2, changePct: 0.63 }],
      macroIndicators: [{ key: 'vix', name: 'VIX', current: 16.82, changePct: -2.1, source: 'Yahoo Finance' }],
      analysisSkills: ['global-macro-review', 'us-macro-review'],
      sectors: { top: [], bottom: [] },
      dataQuality: 'ok',
      warnings: [],
    } : {
      version: 1,
      kind: 'market_snapshot',
      region: market,
      marketScope: market.toUpperCase(),
      generatedAt: new Date().toISOString(),
      date: '2026-09-04',
      indices: [],
      macroIndicators: [],
      analysisSkills: ['global-macro-review'],
      sectors: { top: [], bottom: [] },
      dataQuality: 'unavailable',
      warnings: [],
    }));
    if (entry === 'default') window.localStorage.removeItem('dsa.market-intelligence-market.v1');
    if (entry === 'invalid preference') window.localStorage.setItem('dsa.market-intelligence-market.v1', 'unknown');
    renderPage();
    if (entry === 'switch') {
      await screen.findByText('市场整体走强，成长板块领涨。');
      fireEvent.click(screen.getByRole('button', { name: '美股' }));
    }

    expect(await screen.findByText('标普 500')).toBeInTheDocument();
    expect(api.getMarketSnapshot).toHaveBeenCalledWith('us', false);
    expect(api.getMarketDashboard).toHaveBeenCalledWith('US');
    const marketButtons = within(screen.getByRole('group', { name: '选择市场' })).getAllByRole('button');
    expect(marketButtons.map((button) => button.textContent)).toEqual([
      '美股', '港股', 'A 股', '加密货币', '台股', '日股', '韩股', '英国股票',
      '加拿大股票', '澳大利亚股票', '印度股票', '德国股票', '法国股票',
    ]);
    expect(screen.getByRole('button', { name: '美股' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('6,501.2')).toBeInTheDocument();
    expect(screen.getByText('实时市场快照')).toBeInTheDocument();
    expect(screen.queryByText('市场整体走强，成长板块领涨。')).not.toBeInTheDocument();
    expect(screen.getByText('通胀 → Fed → 美债实际利率 → 估值；增长 → 企业盈利 → 股价')).toBeInTheDocument();
    expect(screen.getByText('us-macro-review')).toBeInTheDocument();
    if (entry === 'switch') expect(window.localStorage.getItem('dsa.market-intelligence-market.v1')).toBe('us');
  });

  it('keeps a macro-only payload visible and excludes invalid observations from snapshot coverage', async () => {
    api.getDetail.mockResolvedValue({
      ...report,
      details: {
        contextSnapshot: {
          marketReviewPayload: {
            kind: 'market_review',
            region: 'cn',
            generatedAt: new Date().toISOString(),
            macroIndicators: [
              {
                key: 'dxy',
                name: 'DXY 美元指数',
                current: 101.25,
                changePct: 0.32,
                unit: '点',
                asOf: '2026-09-03T16:00:00Z',
                source: 'Yahoo Finance',
              },
              { key: 'vix', name: 'VIX', source: 'Yahoo Finance' },
            ],
          },
        },
      },
    });

    renderPage();

    expect(await screen.findByText('101.25 点')).toBeInTheDocument();
    expect(screen.getByText('真实快照 1/15')).toBeInTheDocument();
    expect(screen.getByText(/Yahoo Finance ·/)).toBeInTheDocument();
  });
});
