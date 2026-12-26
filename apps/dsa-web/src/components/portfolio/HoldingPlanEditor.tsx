import ResearchBackendSelect from './ResearchBackendSelect';
import { useEffect, useState } from 'react';
import { portfolioResearchApi, type HoldingItem, type HoldingPlan, type HoldingRules, type WatchItem } from '../../api/portfolioResearch';
import { workspaceApi, type WorkspaceCapabilityCatalog } from '../../api/workspace';
import { loadResearchStrategies } from '../../api/researchStrategies';
import ResearchStrategySelector, { type ResearchStrategyOption } from '../agent/ResearchStrategySelector';
import ChoiceList from '../common/ChoiceList';
import { ExpertAvatar } from '../common/ExpertAvatar';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { getParsedApiError } from '../../api/error';

export default function HoldingPlanEditor({ item, watch, onSaved }: { item?: HoldingItem; watch?: WatchItem; onSaved: () => void }) {
  const isWatch = !!watch;
  const accountId = item?.accountId;
  const symbol = watch?.symbol || item!.position.symbol;
  const market = watch?.market || item!.position.market;
  const { localize: l, translate: tx } = useUiLanguage();
  const [plan, setPlan] = useState<HoldingPlan>();
  const [catalog, setCatalog] = useState<WorkspaceCapabilityCatalog>();
  const [options, setOptions] = useState<ResearchStrategyOption[]>([]);
  const [custom, setCustom] = useState(false);
  const [intervalDays, setIntervalDays] = useState('1');
  const [runAt, setRunAt] = useState('');
  const [dailyNotify, setDailyNotify] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let mounted = true;
    void (async () => {
      const next = isWatch ? await portfolioResearchApi.watchPlan(symbol) : await portfolioResearchApi.plan(accountId!, symbol);
      if (!mounted) return;
      const [caps, choices] = await Promise.all([workspaceApi.getCapabilities(), loadResearchStrategies('research')]);
      if (mounted) { setPlan(next); setCatalog(caps); setOptions(choices.filter(o => o.market.toUpperCase() === market.toUpperCase())); setIntervalDays(String(next.schedule?.intervalDays || 1)); setRunAt(next.schedule?.runAt || next.runAt); setDailyNotify(Boolean(next.task.config.portfolioDailyNotify)); setCustom(next.task.capabilities.skillIds.length > 0); setError(''); }
    })().catch(err => { if (mounted) setError(getParsedApiError(err).message); });
    return () => { mounted = false; };
  }, [isWatch, accountId, symbol, market, retry]);
  if (!plan || !catalog) return <div className="mt-5 border-t border-border py-5" role="status">{error || l('正在读取研究配置…', 'Loading research settings…')}{error && <button className="ml-3 text-primary underline" onClick={() => setRetry(retry + 1)}>{l('重试', 'Retry')}</button>}</div>;
  const bindings = plan.task.capabilities;
  const rules = plan.task.config.portfolioRules as HoldingRules | undefined;
  const interval = Number(intervalDays);
  const invalidInterval = !Number.isInteger(interval) || interval < 1 || interval > 365;
  const invalidTime = !/^([01]\d|2[0-3]):[0-5]\d$/.test(runAt);
  const invalidRules = !!rules && Object.values(rules).some(v => !Number.isFinite(v) || v < 0.1 || v > 100);
  const canSave = !busy && !invalidInterval && !invalidTime && !invalidRules;
  const toggle = (field: 'skillIds' | 'expertIds', id: string) => {
    setError('');
    const values = bindings[field].map(String);
    const next = values.includes(id) ? values.filter(v => v !== id) : [...values, id];
    setPlan({ ...plan, task: { ...plan.task, capabilities: { ...bindings, [field]: field === 'expertIds' ? next.map(Number) : next } } });
  };
  // Pausing must not persist, or depend on the validity of, any draft edits.
  const pause = async () => {
    if (!plan.schedule?.enabled || busy) return;
    setBusy(true); setError('');
    try {
      const schedule = await workspaceApi.updateSchedule(plan.schedule.id, { enabled: false });
      setPlan({ ...plan, schedule });
      onSaved();
    } catch (err) {
      setError(getParsedApiError(err).message);
    } finally {
      setBusy(false);
    }
  };
  const save = async () => {
    if (!canSave) return;
    setBusy(true); setError('');
    try {
      const payload = { decisionBackend: (plan.task.config.decisionBackend || 'llm') as 'llm' | 'jev', strategyVersionId: Number(plan.task.config.strategyVersionId), capabilities: bindings, dailyEnabled: true, dailyNotify, intervalDays: interval, runAt };
      const saved = isWatch ? await portfolioResearchApi.configureWatch(symbol, payload) : await portfolioResearchApi.configure(accountId!, symbol, { ...payload, rules: rules! });
      setPlan(saved);
      onSaved();
    }
    catch (err) { setError(getParsedApiError(err).message); }
    finally { setBusy(false); }
  };
  return <div className="mt-6 border-t border-border bg-hover/20 p-4 md:p-6">
    <h4 className="font-semibold">{l('跟踪周期与研究策略', 'Tracking schedule & research strategy')}</h4>
    <p className="mt-2 text-sm leading-6 text-secondary-text">{isWatch ? l('默认综合研究，额外专家为零。关注研究不读取持仓数据，也不输出持仓操作建议。', 'Balanced research by default, with no extra experts. Watch research does not read holdings or give holding actions.') : l('默认综合研究，额外专家为零。复用个股研究流程，这里只显示短简报；自定义不会变成自动下单。', 'Balanced research by default, with no extra experts. The full stock research pipeline produces a short brief here. Customization never enables order execution.')}</p>
    <fieldset disabled={busy} onChange={() => setError('')} className="mt-5 grid gap-6 md:grid-cols-2">
      <ResearchBackendSelect value={plan.task.config.decisionBackend === 'jev' ? 'jev' : 'llm'} watch={isWatch} onChange={decisionBackend => setPlan({ ...plan, task: { ...plan.task, config: { ...plan.task.config, decisionBackend } } })} />
      <fieldset disabled={plan.task.config.decisionBackend === 'jev'} className="contents">
      <div><ResearchStrategySelector label={l('研究策略', 'Research strategy')} options={options} versionId={String(plan.task.config.strategyVersionId)} custom={custom} onChange={(version, useCustom) => { setError(''); setCustom(useCustom); setPlan({ ...plan, task: { ...plan.task, config: { ...plan.task.config, strategyVersionId: Number(version) }, capabilities: { ...bindings, skillIds: [] } } }); }} skills={catalog.skills.filter(s => s.enabled)} selectedSkillIds={bindings.skillIds} onToggleSkill={id => toggle('skillIds', id)} loading={false} skillsLoading={false} skillsError="" /></div>
      <ChoiceList label={l('补充专家（可选）', 'Additional experts (optional)')} multiple limit={3} selectedIds={bindings.expertIds.map(String)} onSelect={id => toggle('expertIds', id)} placeholder={l('主 Agent 独立研究', 'Main Agent only')} items={catalog.experts.filter(e => e.enabled).map(e => ({ id: String(e.id), name: tx(e.name), description: tx(e.description || ''), leading: <ExpertAvatar id={e.id} name={tx(e.name)} avatar={e.avatar} size={24} /> }))} />
      </fieldset>
      <div className="space-y-3">
        <label className="block text-sm">{l('每隔几天运行', 'Run every (days)')}<input type="number" min="1" max="365" step="1" value={intervalDays} aria-invalid={invalidInterval} aria-describedby="tracking-interval-help" onChange={e => setIntervalDays(e.target.value)} className="ml-3 w-24 rounded-lg border border-border bg-background p-2" required /></label>
        <p id="tracking-interval-help" role={invalidInterval ? 'alert' : undefined} className={invalidInterval ? 'text-sm text-danger' : 'text-xs text-secondary-text'}>
          {invalidInterval ? l('请输入 1 至 365 之间的整数。', 'Enter a whole number between 1 and 365.')
            : l('填写 1–365 的整数：1 为每天，2 为每两天。保存并开启后可在任务与运行中查看。', 'Enter an integer from 1–365: 1 runs daily, 2 every two days. Saving enables the schedule shown in Tasks & Runs.')}
        </p>
        <label className="block text-sm">{l('运行时间（市场当地时间）', 'Run time (market local time)')}<input type="time" value={runAt} aria-invalid={invalidTime} aria-describedby={invalidTime ? 'tracking-time-error' : undefined} onChange={e => setRunAt(e.target.value)} className="ml-3 rounded-lg border border-border bg-background p-2" required /></label>
        {invalidTime && <p id="tracking-time-error" role="alert" className="text-sm text-danger">{l('请选择有效的运行时间。', 'Choose a valid run time.')}</p>}
        <label className="flex min-h-11 items-start gap-3 text-sm leading-6"><input type="checkbox" className="mt-1 size-4 accent-primary" checked={dailyNotify} onChange={event => setDailyNotify(event.target.checked)} /><span>{isWatch ? l('完成后推送关注股票每日研究', 'Send the completed watch research') : l('完成后推送持仓每日研究', 'Send the completed holding research')}<small className="mt-1 block text-xs text-secondary-text">{l('仅在定时研究成功完成后，发送到“通知与告警”已配置的报告渠道；手动运行不会发送。', 'Only sends after a successful scheduled run through report channels configured in Notifications & Alerts; manual runs do not send.')}</small></span></label>
        <p className="text-xs leading-6 text-secondary-text">{plan.timezone} · {l('保存只会开启按周期、按设定时间运行的自动研究，不会立即执行；临时研究请点击持仓卡片上的“研究这只持仓”。自动研究会调用模型，服务需保持运行；如需暂停，可使用下方“暂停自动跟踪”。', 'Saving only enables research at the configured time and cadence; it does not run immediately. Use “Research this holding” on the holding card for a one-time run. Scheduled research may call models, so keep the service running. Use “Pause tracking” below when you need to stop it.')}</p></div>
      {!isWatch && rules && <div><p className="mb-3 text-sm font-medium">{l('风险复核阈值（不是买卖指令）', 'Review thresholds (not trade instructions)')}</p><div className="grid grid-cols-3 gap-3">{(['lossPct', 'profitPct', 'dailyMovePct'] as const).map(field => <label key={field} className="text-xs text-secondary-text">{{ lossPct: l('成本亏损 %', 'Cost loss %'), profitPct: l('成本盈利 %', 'Cost gain %'), dailyMovePct: l('日涨跌幅 %', 'Daily move %') }[field]}<input type="number" min="0.1" max="100" step="0.1" value={rules[field]} onChange={e => setPlan({ ...plan, task: { ...plan.task, config: { ...plan.task.config, portfolioRules: { ...rules, [field]: Number(e.target.value) } } } })} className="mt-2 h-11 w-full rounded-lg border border-border bg-background px-2 text-sm text-foreground" /></label>)}</div>
        {invalidRules && <p role="alert" className="mt-1 text-sm text-danger">{l('阈值应为 0.1% 至 100%。', 'Thresholds must be between 0.1% and 100%.')}</p>}
      </div>}
    </fieldset>
    {error && <p role="alert" className="mt-4 text-sm text-danger">{error}</p>}
    <div className="mt-5 flex flex-wrap gap-3">
      <button className="btn-primary" type="button" disabled={!canSave} onClick={() => void save()}>{busy ? l('正在保存…', 'Saving…') : l('保存并开启自动跟踪', 'Save & enable tracking')}</button>
      {plan.schedule?.enabled && <button className="btn-secondary" type="button" disabled={busy} onClick={() => void pause()}>{l('暂停自动跟踪', 'Pause tracking')}</button>}
    </div>
  </div>;
}
