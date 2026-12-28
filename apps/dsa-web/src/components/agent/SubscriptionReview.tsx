import { useEffect, useState } from 'react';
import { agentApi, type AgentModel, type AutomaticOutcome, type ReviewConnection } from '../../api/agent';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

const names = { claude_code: 'Claude Code', workbuddy: 'WorkBuddy', codex_auto: 'Codex' };

export function BlockReason({ code }: { code?: string | null }) {
  const { localize: l } = useUiLanguage();
  const reasons: Record<string, string> = {
    unsupported_platform: l('本机暂不支持检查', 'Unsupported host'),
    unsupported_version: l('Claude Code 版本过旧，订阅核验需要 2.1.295 或更高版本',
      'Subscription checks require Claude Code 2.1.295 or later'),
    not_installed: l('未发现受支持的安装', 'Supported installation not found'),
    untrusted_installation: l('未通过签名校验', 'Signature unverified'),
    probe_timeout: l('检查超时', 'Check timed out'),
    not_logged_in: l('未检测到登录', 'No login detected'),
    api_key_detected: l('检测到 API 密钥配置', 'API key configured'),
    auth_token_detected: l('检测到认证令牌，无法确认 Claude 订阅登录', 'Auth token detected. Claude subscription login unverified'),
    claude_login_unverified: l('无法确认 Claude 订阅登录', 'Claude subscription login unverified'),
    usage_unavailable: l('无法核实套餐额度或额外用量状态', 'Plan limits or extra usage status unavailable'),
    extra_usage_enabled: l('已开启额外用量，已停止复核', 'Extra usage enabled. Review stopped'),
    quota_exhausted: l('订阅额度已用尽', 'Subscription limit reached'),
    check_only: l('仅检查状态，未选择自动复核', 'Status check only. Automatic review was not selected'),
    isolation_unverified: l('无法确认工具隔离', 'Tool isolation unverified'),
    probe_failed: l('客户端检查失败', 'Client check failed'),
    runtime_unavailable: l('复核服务不可用', 'Review service unavailable'),
    unverified_review: l('复核回执未通过核验，结果未采用', 'Review receipt unverified. The result was discarded'),
    isolated_login_unavailable: l('隔离后无法确认登录', 'No verified login in isolation'),
    subscription_unverified: l('无法确认订阅', 'Unverified subscription'),
    metering_unverified: l('无法排除额外计费', 'Overages cannot be ruled out'),
    billing_status_unavailable: l('客户端未提供可核验的订阅计费状态', 'Subscription billing status unavailable'),
    excerpt_required: l('主答为空或超过 2000 字', 'Answer missing or longer than 2,000 characters'),
    model_unavailable: l('指定模型不可用', 'Model unavailable'),
  };
  return <>{reasons[code || ''] || l('未能完成检查', 'Check unavailable')}</>;
}

export function ConnectionStatus({ row }: { row: ReviewConnection }) {
  const { localize: l } = useUiLanguage();
  if (row.target === 'workbuddy' && row.clients?.length) {
    return <>{row.clients.map(client => <div key={client.edition}>
      <span className="text-foreground">{client.edition === 'global' ? 'WorkBuddy AI' : 'WorkBuddy'} {client.version}</span>
      {row.offline_protocol?.[client.edition] && <span>{' · '}
        {row.offline_protocol[client.edition] === 'initialized'
          ? l('内置 CodeBuddy 离线握手成功，未发送正文', 'Bundled CodeBuddy handshake verified offline. No prompt sent')
          : l('未能验证内置 CodeBuddy 离线连接', 'Bundled CodeBuddy offline connection unverified')}
      </span>}
      {' · '}<BlockReason code={client.error_code} />
    </div>)}</>;
  }
  const configuredToken = row.target === 'claude_code' && row.handshake?.credential === 'auth_token';
  if (row.target === 'claude_code' && row.native_credential === 'api_key') {
    return <div>
      <span className="text-foreground">{names[row.target]} {row.version}</span>
      {' · '}{l('本机登录检测到 API 密钥，已停用订阅复核', 'Local login reports an API key. Subscription review disabled.')}
    </div>;
  }
  const missingLogin = row.target === 'claude_code' && row.error_code === 'auth_token_detected'
    && configuredToken && row.isolated_handshake?.credential === 'none';
  return <div>
    <span className="text-foreground">{names[row.target]} {row.version}</span>
    {' · '}{row.target === 'claude_code' && row.may_check_usage === true
      ? <>{configuredToken && l('已排除常规配置中的令牌。', 'Configured token excluded. ')}
          {row.usage_verified === true
            ? l('检查时套餐有余量，额外用量已关闭。发送前会重新核验。', 'Plan quota available and extra usage off at check time. Checked again before sending.')
            : l('已确认隔离登录，发送前仍需核实套餐额度和额外用量', 'Isolated login verified. Plan limits and extra usage must still be checked before sending')}</>
      : missingLogin
        ? l('检测到认证令牌，隔离环境未能核实 Claude 订阅登录', 'Auth token detected. Claude subscription login unverified in isolation')
        : <BlockReason code={row.error_code} />}
  </div>;
}

export function SubscriptionReview({ value, models, onChange, disabled }: {
  value: string; models: AgentModel[]; onChange: (value: string) => void; disabled: boolean;
}) {
  const { localize: l } = useUiLanguage();
  const [connections, setConnections] = useState<ReviewConnection[]>();
  const [checkNumber, setCheckNumber] = useState(0);
  const active = value !== 'off';
  const claude = value === 'claude_code';
  const eligible = (value === 'check' || claude) &&
    connections?.some(row => row.target === 'claude_code' && row.may_check_usage === true);
  useEffect(() => {
    if (!active) return;
    let current = true;
    const request = checkNumber ? agentApi.checkReviewSubscriptions() : agentApi.reviewConnections();
    request.then(rows => {
      if (current) setConnections(Array.isArray(rows) ? rows : []);
    }).catch(() => { if (current) setConnections([]); });
    return () => { current = false; };
  }, [active, checkNumber]);

  return <>
    <select aria-label={l('本轮协作', 'Review this turn')} disabled={disabled}
      className="min-w-0 max-w-full rounded-md border border-border bg-background px-2 py-1 text-foreground"
      value={value} onChange={e => {
        const next = e.target.value;
        if (next === 'claude_code' && !eligible) return;
        if (next === 'off') {
          setConnections(undefined);
          setCheckNumber(0);
        }
        onChange(next);
      }}>
      <option value="off">{l('本轮协作关闭', 'No review')}</option>
      <option value="check">{l('仅检查 Claude Code 和 WorkBuddy', 'Check Claude Code and WorkBuddy only')}</option>
      <option value="claude_code" disabled={!eligible}>{l('仅 Claude Code 订阅复核一次', 'One Claude Code subscription review only')}</option>
      {models.map(({ model }) => <option key={model} value={'codex:' + model}>
        {l('检查两端 + Codex 复核一次', 'Check both + one Codex review')} · {model}
      </option>)}
    </select>
    {active && <>
      <p className="w-full leading-relaxed text-muted-text">
        {l('本轮不带历史、技能、工具和数据源。', 'No history, skills, tools or data sources. ')}
        {claude ? l('发送前核实 Claude 套餐额度及额外用量。额度用尽、开启额外用量或状态不明时，不调用主模型，不消耗主答额度。通过后仅向 Claude Code 发送一次不超过 2000 字的完整主答，超长跳过。WorkBuddy 不接收正文。',
          'Before calling the primary model, we check Claude plan limits and extra usage. If the limit is reached, extra usage is enabled or status is unclear, no primary quota is used. Claude Code receives only the full answer once, up to 2,000 characters. Longer answers are skipped. Nothing is sent to WorkBuddy.')
          : l('主答完成后自动检查 Claude Code 和 WorkBuddy 的本机连接。两端均不接收正文。发送问题会使用主模型订阅额度。',
            'After the primary answer, we check the local Claude Code and WorkBuddy clients. Neither receives your content. Sending your question uses primary subscription quota. ')}
        {value.startsWith('codex:') && l('另用订阅内的独立 Codex 会话复核完整主答，超过 2000 字会跳过。',
          'One extra Codex subscription turn reviews the full answer. Answers over 2,000 characters are skipped.')}
      </p>
      <div data-testid="review-connections" aria-live="polite" className="w-full space-y-1 text-muted-text">
        {!connections ? l('正在检查本机客户端…', 'Checking local clients…') :
          !connections.length ? l('客户端状态未知，无法选择 Claude Code 复核。', 'Client status unavailable. Claude Code review disabled.') :
            connections.map(row => <ConnectionStatus key={row.target} row={row} />)}
        {value === 'check' && <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1">
          <button type="button" className="text-primary hover:underline disabled:opacity-50"
            disabled={disabled || !connections}
            onClick={() => { setConnections(undefined); setCheckNumber(n => n + 1); }}>
            {l('重新核验订阅', 'Recheck subscriptions')}
          </button>
          <span>{l('只检查连接和可查询的套餐额度，不发送问题或调用模型。', 'Checks connections and available plan limits without sending your question or running a model.')}</span>
        </div>}
      </div>
    </>}
  </>;
}

export function ReviewOutcomes({ rows }: { rows: AutomaticOutcome[] }) {
  const { localize: l } = useUiLanguage();
  const states = {
    completed: l('已复核', 'Reviewed'), blocked: l('未发送', 'Not sent'),
    running: l('复核中', 'Reviewing'), cancelled: l('已撤回', 'Withdrawn'),
    failed: l('复核失败', 'Review failed'), unknown: l('结果未知', 'Unknown'),
    awaiting_import: l('待导入', 'Awaiting import'),
  };
  return <div data-testid="automatic-reviews" className="flex flex-wrap gap-x-3 gap-y-1 self-center text-xs text-muted-text">
    {rows.map(row => {
      const invalid = (row.state === 'failed' && row.error_code === 'unverified_review') ||
        (row.state === 'completed' && (row.target === 'workbuddy' || row.error_code !== null));
      return <span key={row.target}>{names[row.target]} · {invalid
        ? l('回执未核验', 'Unverified receipt') : states[row.state]}</span>;
    })}
  </div>;
}
