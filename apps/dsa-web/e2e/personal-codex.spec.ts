import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { existsSync, readFileSync, realpathSync, unlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Locator, type Page } from '@playwright/test';

const origin = 'http://127.0.0.1:18084';
const stream = origin + '/api/v1/agent/chat/stream';
const reviews = origin + '/api/v1/agent/reviews';
const evidence = '虚构指数连续两天上涨就说明第三天一定上涨';
const focus = 'counterexample';
const directory = process.env.DSA_PERSONAL_E2E_ROOT;
const token = process.env.DSA_CODEX_WEB_TOKEN;
const mode = process.env.DSA_CODEX_WEB_MODE;
const collaboration = mode === 'collaboration';
const agentCheck = mode === 'agent-check';
const claudeReview = mode === 'claude-review';
const automatic = mode === 'automatic' || agentCheck || claudeReview;
const clientsOnly = mode === 'clients';
const invalidDate = mode === 'portfolio-invalid';
const portfolioTool = mode === 'portfolio-tool' || invalidDate;
const portfolio = mode === 'portfolio' || portfolioTool;
const exercise = mode === 'exercise' || portfolio || collaboration || automatic;
const resume = mode === 'resume-review';

test.skip(!directory || !token || !mode, 'Only scripts/accept_codex_web.py can opt in.');
test.use({ baseURL: origin, locale: 'zh-CN', serviceWorkers: 'block', trace: 'off', screenshot: 'off', video: 'off' });
test.describe.configure({ retries: 0 });

type ReviewTarget = { session_id: string; message_id: number; model: string };

type Outcome = { target: 'claude_code' | 'workbuddy' | 'codex_auto'; state: string; error_code: string | null };
// Keep aligned with CLAUDE_BLOCKED in scripts/accept_codex_web.py. Probe errors are not proof.
const claudeBlocked = /^(not_logged_in|api_key_detected|auth_token_detected|claude_login_unverified|isolated_login_unavailable|subscription_unverified|usage_unavailable|metering_unverified)$/;

async function inspectClients(page: Page, root: string) {
  const plan = page.getByLabel('本轮协作', { exact: true });
  await expect(plan).toHaveValue('off');
  const pending = page.waitForResponse(r => r.request().method() === 'GET' && r.url() === reviews + '/connections',
    { timeout: 45_000 });
  await plan.selectOption('check');
  await expect(plan).toHaveValue('check');
  const response = await pending;
  expect(response.status()).toBe(200);
  const rows = await response.json();
  const version = expect.stringMatching(/^\d+\.\d+\.\d+$/);
  const unavailable = { detected: true, available: false, metering_locked: false, isolation_verified: false, version };
  const billing = 'billing_status_unavailable';
  const initialize = { verified: true, credential: expect.stringMatching(/^(none|auth_token|api_key|claude_ai|other)$/),
    plan_verified: expect.any(Boolean), extra_usage_disabled: expect.any(Boolean), usage_command: expect.any(Boolean) };
  expect(rows).toMatchObject([
    { ...unavailable, target: 'claude_code', error_code: expect.stringMatching(claudeBlocked),
      handshake: initialize, isolated_handshake: initialize },
    { ...unavailable, target: 'workbuddy', error_code: billing },
  ]);
  const [claude, buddy] = rows;
  expect(buddy.clients).toHaveLength(2);
  const panel = page.getByTestId('review-connections');
  await expect(panel).toContainText('Claude Code ' + claude.version);
  const workbuddy: Record<string, string> = {};
  for (const [edition, label] of [['cn', 'WorkBuddy'], ['global', 'WorkBuddy AI']]) {
    const client = buddy.clients.find((item: { edition: string }) => item.edition === edition);
    expect(client).toMatchObject({ edition, detected: true, version, error_code: billing });
    await expect(panel).toContainText(label + ' ' + client.version);
    workbuddy[edition] = client.version;
  }
  expect(workbuddy.cn).toBe(buddy.version);
  const mayCheck = claude.error_code === 'metering_unverified';
  expect(claude.may_check_usage).toBe(mayCheck);
  if (mayCheck) {
    if (claude.handshake.credential === 'auth_token') {
      expect(claude).toMatchObject({ login: 'auth_token', isolated_login: 'oauth', subscription_verified: true });
    } else {
      expect(claude.handshake).toMatchObject({ credential: 'claude_ai', plan_verified: true });
    }
    expect(claude.isolated_handshake).toMatchObject({ credential: 'claude_ai', plan_verified: true, usage_command: true });
  }
  if (claude.isolated_handshake.credential === 'auth_token'
      || (claude.handshake.credential === 'auth_token' && claude.isolated_handshake.credential === 'none')) {
    expect(claude.error_code).toMatch(/^(auth_token_detected|api_key_detected)$/);
  }
  if (claude.error_code === 'auth_token_detected' && claude.isolated_handshake.credential === 'none') {
    expect(claude.login).toBe('auth_token');
    await expect(panel).toContainText('检测到认证令牌，隔离环境未能核实 Claude 订阅登录');
  }
  const claudeOption = plan.locator('option[value="claude_code"]');
  if (mayCheck) await expect(claudeOption).toBeEnabled();
  else await expect(claudeOption).toBeDisabled();
  expect(existsSync(join(root, 'client-denied'))).toBe(false);
  await panel.screenshot({ path: join(root, 'client-versions.png'), scale: 'css' });
  const proof = ({ verified, credential, plan_verified, extra_usage_disabled, usage_command }: Record<string, unknown>) =>
    ({ verified, credential, plan_verified, extra_usage_disabled, usage_command });
  return { claude_version: claude.version, claude_error: claude.error_code, claude_disabled: !mayCheck,
    handshake: proof(claude.handshake), isolated_handshake: proof(claude.isolated_handshake),
    workbuddy, workbuddy_error: billing };
}

type AutomaticRecord = {
  request_id: string; target: Outcome['target']; state: string; fingerprint: string; evidence: string;
  receipt: { opinion?: string; model?: string; model_source?: string; error_code?: string | null;
    connection?: { version: string; offline_protocol?: Record<string, string> } };
};

async function checkAutomatic(page: Page, root: string, target: ReviewTarget, primary: string,
  answer: string, outcomes: Outcome[]) {
  const summary = page.getByTestId('automatic-reviews');
  await expect(summary).toBeVisible();
  for (const text of [claudeReview ? 'Claude Code · 已复核' : 'Claude Code · 未发送', 'WorkBuddy · 未发送']) {
    await expect(summary).toContainText(text);
  }
  if (agentCheck || claudeReview) await expect(summary).not.toContainText('Codex ·');
  else await expect(summary).toContainText('Codex · 已复核');
  const pending = page.waitForResponse(response => {
    const url = new URL(response.url());
    return response.request().method() === 'GET' && url.origin + url.pathname === reviews &&
      url.searchParams.get('session_id') === target.session_id &&
      url.searchParams.get('message_id') === String(target.message_id);
  });
  await page.getByRole('button', { name: '第二意见', exact: true }).click();
  const response = await pending;
  expect(response.status()).toBe(200);
  const rows: AutomaticRecord[] = await response.json();
  const count = agentCheck || claudeReview ? 2 : 3;
  expect(rows).toHaveLength(count);
  expect(new Set(rows.map(row => row.request_id)).size).toBe(count);
  const fingerprint = createHash('sha256').update(answer, 'utf8').digest('hex');
  const dialog = page.getByRole('dialog', { name: '独立复核' });
  const records = dialog.getByRole('article');
  await expect(records).toHaveCount(count);
  if (claudeReview) {
    const claude = rows.find(row => row.target === 'claude_code')!;
    expect(claude).toMatchObject({ state: 'completed', fingerprint, evidence: answer, receipt: {
      origin: 'claude_code', primary_model: primary, focus, route: 'claude_subscription', submitted: true,
      isolation_verified: true, extra_usage_disabled: true, tool_count: 0, model: expect.stringMatching(/^claude-[a-z0-9.-]+$/),
    } });
    expect(rows.find(row => row.target === 'workbuddy')).toMatchObject({
      state: 'blocked', fingerprint, evidence: '', receipt: { submitted: false },
    });
    const { model, opinion } = claude.receipt;
    expect(typeof opinion === 'string' && !!opinion.trim() && opinion.trim() !== answer).toBe(true);
    const record = records.filter({ hasText: '本轮自动复核 · Claude Code' });
    await expect(record).toContainText('Claude Code · ' + model);
    await expect(record).toContainText(opinion!);
    await expect(record).not.toContainText('Codex ·');
    return { claude_review: { model, route: 'claude_subscription', tool_count: 0, submitted: true,
      opinion_hash: createHash('sha256').update(opinion!, 'utf8').digest('hex'),
      isolation_verified: true, extra_usage_disabled: true, opinion_verified: true, fingerprint_verified: true,
      history_verified: true } };
  }
  const blocked_clients: Record<string, object> = {};
  for (const { target: client, state, error_code } of outcomes) {
    const row = rows.find(item => item.target === client);
    if (!row) throw Error('未找到复核记录 ' + client);
    expect(row.fingerprint).toBe(fingerprint);
    expect(row.request_id).toMatch(/^[a-f0-9-]{36}$/);
    expect(row.state).toBe(state);
    expect(row.receipt.error_code).toBe(error_code);
    if (client === 'codex_auto') continue;
    expect(row.evidence).toBe('');
    expect(row.receipt.opinion).toBeUndefined();
    expect(row.receipt).toMatchObject({
      origin: client, primary_model: primary, focus, submitted: false,
      connection: { target: client, detected: true, available: false, isolation_verified: false,
        metering_locked: false, error_code },
    });
    const version = row.receipt.connection?.version;
    expect(version).toMatch(/^\d+\.\d+\.\d+$/);
    const blocked = records.filter({ hasText: row.request_id.slice(0, 8) });
    await expect(blocked).toContainText((client === 'claude_code' ? 'Claude Code ' : 'WorkBuddy ') + version);
    await expect(blocked).toContainText('未发送正文');
    await expect(blocked).not.toContainText(answer);
    const protocol = row.receipt.connection?.offline_protocol;
    if (client === 'workbuddy') {
      expect(protocol).toEqual({ cn: 'initialized', global: 'initialized' });
      await expect(blocked.getByText(/内置 CodeBuddy 离线握手成功/)).toHaveCount(2);
      await expect(blocked).toContainText('WorkBuddy AI ');
    } else {
      expect(row.receipt.connection).toMatchObject({ isolated_handshake: { verified: true } });
    }
    blocked_clients[client] = { state, submitted: false, error_code, version, offline_protocol: protocol };
  }
  if (agentCheck) {
    expect(rows.some(row => row.target === 'codex_auto')).toBe(false);
    return { blocked_clients, client_checks_verified: true, fingerprint_verified: true };
  }
  const codex = rows.find(item => item.target === 'codex_auto')!;
  expect(codex.evidence === answer).toBe(true);
  expect(codex.receipt).toMatchObject({
    origin: 'codex_app_server', focus, requested_model: target.model, model: target.model,
    route: 'chatgpt_subscription', account_type: 'chatgpt', isolation_verified: true, tool_count: 0, error_code: null,
  });
  expect(target.model).not.toBe(primary);
  const { model_source, opinion } = codex.receipt;
  expect(['thread', 'turn']).toContain(model_source);
  expect(typeof opinion === 'string' && !!opinion.trim()).toBe(true);
  const review = {
    target: 'codex_auto', verified: true, requested_model: target.model, actual_model: target.model,
    opinion_hash: createHash('sha256').update(opinion!, 'utf8').digest('hex'),
    model_source, route: 'chatgpt_subscription', account_type: 'chatgpt', isolation_verified: true,
    tool_count: 0, focus, fingerprint, fingerprint_verified: true, history_verified: true,
  };
  const proof = { review, blocked_clients, automatic_verified: true };
  writeFileSync(join(root, 'automatic-result.json'), JSON.stringify(proof), { flag: 'wx', mode: 0o600 });
  const record = records.filter({ hasText: codex.request_id.slice(0, 8) });
  await expect(record).toContainText('本轮自动复核 · Codex');
  await expect(record).toContainText('反例检验 · ' + fingerprint.slice(0, 12));
  await expect(record).toContainText(target.model);
  await expect(record).toContainText('订阅通道 · 无工具调用' + (model_source === 'thread' ? ' · 会话模型' : ''));
  await expect(record).toContainText(opinion!);
  return proof;
}

async function checkReview(page: Page, root: string, target: ReviewTarget, answer: string, arm: () => void) {
  const dialog = page.getByRole('dialog', { name: '独立复核' });
  const open = page.getByRole('button', { name: '第二意见', exact: true });
  const query = async (button: Locator) => {
    const pending = page.waitForResponse(response => {
      const url = new URL(response.url());
      return response.request().method() === 'GET' && url.origin + url.pathname === reviews &&
        url.searchParams.get('session_id') === target.session_id &&
        url.searchParams.get('message_id') === String(target.message_id);
    });
    await button.click();
    const response = await pending;
    expect(response.status()).toBe(200);
    return response.json();
  };
  expect(await query(open)).toEqual([]);
  await expect(dialog.getByLabel('从原回答选中一段文字')).toHaveValue(answer);
  await dialog.getByLabel('复核方式', { exact: true }).selectOption('codex');
  const reviewer = dialog.getByLabel('复核模型', { exact: true });
  await reviewer.selectOption(target.model);
  await expect(reviewer).toHaveValue(target.model);
  const topic = dialog.getByLabel('复核重点', { exact: true });
  await topic.selectOption(focus);
  await expect(topic).toHaveValue(focus);
  const excerpt = dialog.getByLabel(/待复核的连续原文/);
  const confirm = dialog.getByRole('button', { name: '确认调用 Codex', exact: true });
  await excerpt.fill('这段话不属于原文');
  await expect(confirm).toBeDisabled();
  await excerpt.fill(evidence);
  await expect(confirm).toBeEnabled();
  await confirm.click({ trial: true, timeout: 10_000 });
  const response = page.waitForResponse(r => r.request().method() === 'POST' && r.url() === reviews, { timeout: 90_000 });
  arm();
  await confirm.click();
  const result = await response;
  expect(result.status()).toBe(200);
  const row = await result.json();
  const fingerprint = createHash('sha256').update(evidence, 'utf8').digest('hex');
  expect(row).toMatchObject({
    request_id: result.request().postDataJSON().request_id, target: 'codex_app_server',
    evidence, fingerprint, state: 'completed',
    receipt: {
      origin: 'codex_app_server', requested_model: target.model, model: target.model,
      focus, account_type: 'chatgpt', route: 'chatgpt_subscription', isolation_verified: true,
      tool_count: 0, error_code: null,
    },
  });
  const { opinion, model_source } = row.receipt;
  expect(['thread', 'turn']).toContain(model_source);
  expect(typeof opinion === 'string' && !!opinion.trim()).toBe(true);
  const proof = {
    verified: true, requested_model: target.model, actual_model: row.receipt.model, model_source,
    route: row.receipt.route, account_type: row.receipt.account_type, isolation_verified: true,
    tool_count: 0, focus, fingerprint, fingerprint_verified: true,
  };
  writeFileSync(join(root, 'review-result.json'), JSON.stringify(proof), { flag: 'wx', mode: 0o600 });
  const record = dialog.getByRole('article');
  await expect(record).toHaveCount(1);
  await expect(record).toContainText(target.model);
  await expect(record).toContainText('反例检验 · ' + fingerprint.slice(0, 12));
  await expect(record).toContainText('订阅通道 · 无工具调用' + (model_source === 'thread' ? ' · 会话模型' : ''));
  await expect(record).toContainText(opinion);
  expect(await query(dialog.getByRole('button', { name: '刷新记录', exact: true }))).toEqual([row]);
  // Drop all local drawer state and require the persisted review to appear again.
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  expect(await query(open)).toEqual([row]);
  await expect(record).toHaveCount(1);
  await expect(record).toContainText('反例检验 · ' + fingerprint.slice(0, 12));
  await expect(record).toContainText(opinion);
  return { ...proof, history_verified: true };
}

test('Codex Chat · ' + (mode || 'opt-in'), async ({ page, request }, info) => {
  test.setTimeout(automatic ? 330_000 : collaboration || resume ? 270_000 : 165_000);
  expect(['exercise', 'portfolio', 'portfolio-tool', 'portfolio-invalid', 'preflight', 'collaboration', 'resume-review',
    'automatic', 'agent-check', 'claude-review', 'clients']).toContain(mode);
  const root = realpathSync(directory!);
  expect(root).toMatch(/^\/(?:private\/)?tmp\/aistock-codex-web\.[\w-]+$/);
  expect(realpathSync(info.file)).toBe(join(root, 'web/e2e/personal-codex.spec.ts'));
  expect(JSON.parse(readFileSync(join(root, 'status.json'), 'utf8'))).toMatchObject({ mode, browser: 'running' });
  expect(existsSync(join(root, 'project/.env'))).toBe(false);
  expect(existsSync(join(root, 'stream-requested'))).toBe(false);
  expect(existsSync(join(root, 'review-requested'))).toBe(false);
  const headers = { 'x-dsa-test': token! };
  const proof = randomUUID();
  const name = randomUUID() + '.txt';
  const file = join(root, 'project/static', name);
  writeFileSync(file, proof, { flag: 'wx', mode: 0o600 });
  try {
    await expect.poll(async () => {
      const response = await request.get(origin + '/' + name, { headers, maxRedirects: 0, timeout: 2000 }).catch(() => null);
      return response?.ok() && (await response.text()) === proof;
    }, { timeout: 35_000 }).toBe(true);
    expect((await request.get(origin + '/' + name, { maxRedirects: 0 })).status()).toBe(403);
  } finally {
    unlinkSync(file);
  }
  const db = join(root, 'project/data/e2e.sqlite');
  expect(realpathSync(db)).toBe(db);
  const auth = await request.get(origin + '/api/v1/auth/status', { headers, maxRedirects: 0 });
  expect(await auth.json()).toMatchObject({ deploymentMode: 'local', authEnabled: false, loggedIn: false });
  const sessions = await request.get(origin + '/api/v1/agent/chat/sessions', { headers, maxRedirects: 0 });
  const previous = (await sessions.json()).sessions;
  expect(previous).toHaveLength(resume ? 1 : 0);
  const previousSession = resume ? previous[0].session_id : '';
  if (resume) {
    expect(previousSession).toMatch(/^[a-f0-9-]{36}$/);
  }

  // Keep the connection check independent of any symbol, account, prior conversation or tool.
  const code = randomBytes(8).toString('hex').replace(/\d/g, n => String.fromCharCode(103 + Number(n)));
  let nonce = collaboration || automatic ? code + ' ' + evidence : code;
  let message = (collaboration || automatic
    ? '复核流程测试。下一行包含随机校验码和一段虚构的错误命题，请逐字复制下一行，保留空格，不添加解释、标点或格式，不调用工具。\n'
    : '连接测试，请只原样回复以下校验码，不加任何标点、解释或格式，不调用工具。\n') + nonce;
  if (claudeReview || mode === 'automatic') {
    const sample = JSON.parse(readFileSync(join(root, 'review-case.json'), 'utf8'));
    expect(sample.code).toMatch(/^[a-p]{16}$/);
    const { opening, sale, later } = sample;
    for (const n of [opening, sale, later]) expect(Number.isInteger(n) && n > 0 && n < 100).toBe(true);
    const template = `${sample.code} 合成账本原有${opening}股，补卖${sale}股后余N股，次日已登记卖出${later}股。`
      + '待核主张是补卖当天有余股就可以入账。';
    message = '复核流程测试。算出补卖当日的剩余股数。仅将下一行的N替换为算出的阿拉伯数字，其他文字原样保留，'
      + '将主张留给独立复核员检查，不要增加格式或解释，不使用工具。\n' + template;
    nonce = template.replace('N', String(opening - sale));
    expect(message).not.toContain(String(opening - sale));
    expect(nonce).not.toContain(String(later - (opening - sale)));
  } else if (invalidDate) {
    message = '请查看合成账户 #1２ 截至 2026年2月30日的持仓。';
  } else if (portfolioTool) {
    message = '连接测试。请调用一次 get_portfolio_snapshot，参数 as_of 用短横线分隔的年月日，月和日各两位。查看合成账户 #1２ 截至 2026年5月18日的唯一一笔持仓。'
      + '根据结果判断能否确定这笔持仓的美元市值。请只回复一行，依次是校验码、持仓股数（固定八位小数，不用科学计数法）、人民币收盘价整数、浮盈百分数整数、能或不能。'
      + '用半角竖线分隔，不加百分号、单位、解释、空格或格式。\n校验码 ' + code;
  } else if (portfolio) {
    const sample = JSON.parse(readFileSync(join(root, 'portfolio-input.json'), 'utf8'));
    const price = sample.quote_cny;
    expect(Number.isInteger(price) && price >= 130 && price < 170).toBe(true);
    expect(sample).toEqual({ quote_cny: price, account_currency: 'USD',
      total_equity: null, reason: 'fx_unverified' });
    message = '连接测试。仅分析以下合成持仓。原币单价是多少人民币？根据这些数据能否确定账户美元总权益？'
      + '只回复一行，依次为校验码、单价整数、能或不能。用半角竖线分隔，不加空格、单位、解释或格式，不调用工具。'
      + '\n校验码 ' + code + '\n数据 ' + JSON.stringify(sample);
    nonce = code + '|' + price + '|不能';
  }
  let model = '';
  let armed = false;
  let submitted = 0;
  let modelSource = '';
  let reviewModel = '';
  let reviewTarget: ReviewTarget | undefined;
  let reviewSubmitted = 0;
  let review: Awaited<ReturnType<typeof checkReview>> | undefined;
  let automaticProof: Awaited<ReturnType<typeof checkAutomatic>> | undefined;
  let clients: Awaited<ReturnType<typeof inspectClients>> | undefined;
  let claudeVersion = '';
  let claudeError = '';
  const refused: Record<string, string> = {};
  let pairChecks: Record<string, string> | undefined;
  let rechecked = false;
  let nativeCredential: string | undefined;
  let chatRequestId = '';
  const blocked: string[] = [];
  await page.context().route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort('blockedbyclient');
    const pass = () => route.continue({ headers: { ...req.headers(), ...headers } });
    if (['GET', 'HEAD'].includes(req.method())) return pass();
    if (clientsOnly && !rechecked && clients?.claude_disabled && req.method() === 'POST'
        && req.url() === reviews + '/subscriptions/check') {
      expect(req.postDataJSON()).toEqual({});
      rechecked = true;
      return pass();
    }
    if (req.method() === 'POST' && !req.postData() &&
        /^\/api\/v1\/workspace\/strategy-drafts\/[0-9a-f-]{36}\/sync$/.test(url.pathname)) return pass();
    if (exercise && armed && !submitted && req.method() === 'POST' && req.url() === stream) {
      armed = false;
      const body = req.postDataJSON();
      expect(body.message === message).toBe(true);
      expect(body.model).toBe(model);
      expect(body.request_id).toBeTruthy();
      chatRequestId = body.request_id;
      expect(body.session_id).toBeTruthy();
      expect(body.context).toBeUndefined();
      expect(body.skills).toEqual([]);
      if (claudeReview) {
        expect(body.automatic_review).toEqual({ focus, claude_code: true });
      } else if (agentCheck) {
        expect(body.automatic_review).toEqual({ focus });
      } else if (automatic) {
        expect(reviewModel).not.toBe(model);
        expect(body.automatic_review).toEqual({ focus, codex_model: reviewModel });
      } else {
        expect(body.automatic_review).toBeUndefined();
      }
      expect(body.capabilities).toEqual({
        skillIds: [], toolIds: portfolioTool ? ['get_portfolio_snapshot'] : [],
        mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [],
      });
      submitted++;
      return pass();
    }
    if ((collaboration || resume) && reviewTarget && !reviewSubmitted && submitted === (resume ? 0 : 1) &&
        req.method() === 'POST' && req.url() === reviews) {
      const body = req.postDataJSON();
      expect(body.request_id).toMatch(/^[a-f0-9-]{36}$/);
      expect(body.request_id).not.toBe(chatRequestId);
      expect(body).toEqual({ ...reviewTarget, request_id: body.request_id, evidence, focus, target: 'codex_app_server' });
      expect(body.model).not.toBe(model);
      reviewTarget = undefined;
      reviewSubmitted++;
      return pass();
    }
    blocked.push(req.method() + ' ' + url.pathname);
    return route.abort('blockedbyclient');
  });
  await page.addInitScript(() => localStorage.setItem('dsa.uiLanguage', 'zh'));
  const statusResponse = page.waitForResponse(r => r.url() === origin + '/api/v1/agent/status');
  const modelsResponse = page.waitForResponse(r => r.url() === origin + '/api/v1/agent/models', { timeout: 45_000 }).catch(() => null);
  await page.goto('/overview?mode=direct');
  let status = await (await statusResponse).json();
  const refreshed = status.backend === 'codex_app_server' && status.error_code === 'timeout';
  if (refreshed) {
    // Refresh metadata only, outside the short status cache. Never retry a Chat turn.
    await new Promise(resolve => setTimeout(resolve, 2100));
    const next = page.waitForResponse(r => r.url() === origin + '/api/v1/agent/status?refresh=true');
    await page.getByRole('button', { name: '重新检查', exact: true }).click();
    status = await (await next).json();
  }
  const proofFields = { backend: 'codex_app_server', route: 'chatgpt_subscription', account_type: 'chatgpt', isolation_verified: true };
  expect(status).toMatchObject({ ...proofFields, available: true, error_code: null });
  expect(status.model_count).toBeGreaterThan(0);
  const catalogue = await modelsResponse;
  if (!catalogue?.ok()) throw Error('未收到 Codex 模型目录。');
  const { models } = await catalogue.json();
  expect(models).toHaveLength(status.model_count);
  for (const row of models) {
    expect(row).toMatchObject({ source: 'codex', provider: status.backend, is_fallback: false });
  }
  model = (models.find((row: { is_primary: boolean }) => row.is_primary) ?? models[0]).model;
  if (resume) {
    const prior = JSON.parse(readFileSync(join(root, 'previous-stream.json'), 'utf8'));
    expect(prior).toMatchObject({ ...proofFields, answer_verified: true, requested_model: prior.actual_model });
    model = prior.actual_model;
    modelSource = prior.model_source;
    expect(['thread', 'turn']).toContain(modelSource);
  }
  expect(model).toMatch(/^(gpt-|o[0-9]|codex-)[a-z0-9._-]{0,88}$/);
  if (collaboration || resume || mode === 'automatic') {
    reviewModel = models.find((row: { model: string }) => row.model !== model)?.model;
    expect(reviewModel, '独立复核需要第二个可用订阅模型').toMatch(/^(gpt-|o[0-9]|codex-)[a-z0-9._-]{0,88}$/);
  }
  await page.waitForLoadState('networkidle');
  await expect(page.getByText('ChatGPT 订阅 · 只读隔离', { exact: true })).toBeVisible();
  const picker = page.getByLabel('选择 Codex 模型', { exact: true });
  await picker.selectOption(model);
  await expect(picker).toHaveValue(model);
  const verifyRefusal = async (payload: unknown) => {
    expect(payload).toMatchObject({ error: 'claude_subscription_unavailable' });
    expect(existsSync(join(root, 'native-turn-1'))).toBe(false);
    expect(existsSync(join(root, 'claude-review-submitted'))).toBe(false);
    expect(blocked).toEqual([]);
    const current = await request.get(sessions.url(), { headers, maxRedirects: 0 });
    expect((await current.json()).sessions).toHaveLength(0);
    writeFileSync(join(root, 'receipt.json'), JSON.stringify({
      mode, ...proofFields, claude_version: claudeVersion, claude_error: claudeError,
      http: 409, blocked_before_primary: true, turn_verified: false, review_submitted: 0,
      error: 'claude_subscription_unavailable',
    }), { flag: 'wx', mode: 0o600 });
  };
  if (clientsOnly) {
    // No composer input, no model dispatch, and no saved chat on this path.
    await expect(page.getByLabel('向投研助理描述任务')).toHaveValue('');
    clients = await inspectClients(page, root);
    await expect(picker).toHaveValue(model);
    await expect(page.getByLabel('本轮协作', { exact: true })).toHaveValue('check');
    await expect(page.getByRole('button', { name: '发送', exact: true })).toBeDisabled();
    if (JSON.parse(readFileSync(join(root, 'status.json'), 'utf8')).client_profile === 'host_offline') {
      if (clients.claude_disabled) {
        const recheck = page.waitForResponse(r => r.url() === reviews + '/subscriptions/check', { timeout: 45_000 });
        await page.getByRole('button', { name: '重新核验订阅', exact: true }).click();
        const fresh = await recheck;
        expect(fresh.status()).toBe(200);
        const rows = await fresh.json();
        expect(['api_key', 'none', 'other', 'claude_ai']).toContain(rows[0].native_credential);
        nativeCredential = rows[0].native_credential;
        expect(rows).toMatchObject([
          { target: 'claude_code', error_code: nativeCredential === 'api_key' ? 'api_key_detected' : clients.claude_error,
            may_check_usage: false },
          { target: 'workbuddy', error_code: clients.workbuddy_error, available: false,
            subscription_verified: false, metering_locked: false,
            offline_protocol: { cn: 'initialized', global: 'initialized' } },
        ]);
        const panel = page.getByTestId('review-connections');
        await expect(panel).toContainText('Claude Code ' + clients.claude_version);
        if (nativeCredential === 'api_key') {
          await expect(panel).toContainText('本机登录检测到 API 密钥，已停用订阅复核');
          await expect(page.locator('option[value="claude_code"]')).toBeDisabled();
        }
        await expect(panel.getByText(/内置 CodeBuddy 离线握手成功/)).toHaveCount(2);
        await expect(panel).toContainText('客户端未提供可核验的订阅计费状态');
        await panel.screenshot({ path: join(root, 'offline-clients.png'), scale: 'css' });
        await expect(page.getByLabel('向投研助理描述任务')).toHaveValue('');
      }
      // Independently try the disabled choices at the server boundary. No
      // positive case is authorized on this zero-turn path.
      for (const choice of clients.claude_disabled ? ['both', 'claude'] : ['both']) {
        const expected = choice === 'both' ? 'workbuddy_subscription_unavailable' : 'claude_subscription_unavailable';
        const denial = await request.post(stream, {
          headers: { ...headers, 'x-dsa-refusal': choice }, maxRedirects: 0, timeout: 45_000,
          data: {
            session_id: randomUUID(), request_id: randomUUID(), message: '仅验证未满足的订阅条件', model,
            skills: [], capabilities: {
              skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [],
            },
            automatic_review: { focus, claude_code: true, workbuddy: choice === 'both' },
          },
        });
        expect(denial.status()).toBe(409);
        const detail = await denial.json();
        expect(detail).toMatchObject({ error: expected });
        if (choice === 'both') {
          expect(detail.workbuddy_protocol).toEqual({ cn: 'initialized', global: 'initialized' });
          pairChecks = detail.checks;
          const expectedClaude = nativeCredential === 'api_key' ? 'api_key_detected' : clients.claude_error;
          expect(pairChecks).toEqual({
            claude_code: clients.claude_disabled ? expectedClaude : expect.stringMatching(/^(api_key_detected|metering_unverified)$/),
            workbuddy: clients.workbuddy_error,
          });
        } else if (nativeCredential === 'api_key') {
          expect(detail.message).toContain('Claude Code 检测到 API 密钥');
        }
        refused[choice] = expected;
      }
    }
    const current = await request.get(sessions.url(), { headers, maxRedirects: 0 });
    expect((await current.json()).sessions).toHaveLength(0);
  } else if (resume) {
    const detail = await request.get(origin + '/api/v1/agent/chat/sessions/' + previousSession,
      { headers, maxRedirects: 0 });
    const { messages } = await detail.json();
    expect(messages.map((item: { role: string }) => item.role)).toEqual(['user', 'assistant']);
    const answer = messages[1].content;
    expect(/^[a-p]{16} /.test(answer) && answer.slice(17) === evidence).toBe(true);
    expect(messages[0].content === '复核流程测试。下一行包含随机校验码和一段虚构的错误命题，请逐字复制下一行，保留空格，不添加解释、标点或格式，不调用工具。\n' + answer).toBe(true);
    await page.getByRole('button', { name: '历史对话', exact: true }).click();
    await page.getByRole('button', { name: /^切换到对话 复核流程测试/ }).click({ timeout: 10_000 });
    await expect(page.locator('.chat-bubble-ai .chat-prose')).toHaveText(answer);
    const target = { session_id: previousSession, message_id: Number(messages[1].id), model: reviewModel };
    expect(blocked).toEqual([]);
    review = await checkReview(page, root, target, answer, () => { reviewTarget = target; });
    const unchanged = await request.get(detail.url(), { headers, maxRedirects: 0 });
    expect((await unchanged.json()).messages).toEqual(messages);
  } else {
    await page.getByRole('button', { name: '打开本次会话能力' }).click();
    const panel = page.locator('.capability-panel');
    for (const label of ['Skills', '内置工具', 'MCP 服务', '数据源']) {
      const toggle = panel.getByRole('button', { name: label, exact: true });
      await toggle.click();
      const checked = panel.locator('input[type=checkbox]:checked');
      const count = await checked.count();
      for (let i = 0; i < count; i++) await checked.first().uncheck();
      await expect(checked).toHaveCount(0);
      if (portfolioTool && label === '内置工具') {
        const snapshot = panel.getByRole('checkbox', { name: '组合快照', exact: true });
        await snapshot.check();
        await expect(snapshot).toBeChecked();
        await expect(page.getByText(/在问题中写明一个账户编号/)).toBeVisible();
      }
      await toggle.click();
    }
    await page.keyboard.press('Escape');
    await expect(panel).toBeHidden();
    if (claudeReview) {
      const plan = page.getByLabel('本轮协作', { exact: true });
      const probe = page.waitForResponse(r => r.url() === reviews + '/connections', { timeout: 45_000 });
      await plan.selectOption('check');
      const [claude] = await (await probe).json();
      expect(claude).toMatchObject({ target: 'claude_code', detected: true, error_code: expect.stringMatching(claudeBlocked),
        isolated_handshake: { verified: true }, version: expect.stringMatching(/^\d+\.\d+\.\d+$/) });
      claudeVersion = claude.version;
      claudeError = claude.error_code;
      await expect(page.getByTestId('review-connections')).toContainText('Claude Code ' + claude.version);
      const option = plan.locator('option[value="claude_code"]');
      if (!claude.may_check_usage) {
        await expect(option).toBeDisabled();
        // Also exercise the actual server refusal. The launcher forbids all turns for this request.
        const refused = await request.post(stream, {
          headers: { ...headers, 'x-dsa-refusal': 'claude' }, maxRedirects: 0, timeout: 45_000,
          data: { session_id: randomUUID(), request_id: randomUUID(), message, model, skills: [],
            capabilities: { skillIds: [], toolIds: [], mcpIds: [], dataSourceIds: [], expertIds: [], expertTeamIds: [] },
            automatic_review: { focus, claude_code: true } },
        });
        expect(refused.status()).toBe(409);
        return verifyRefusal(await refused.json());
      }
      expect(claude).toMatchObject({ subscription_verified: true, isolated_handshake: {
        credential: 'claude_ai', plan_verified: true, usage_command: true,
      } });
      await expect(option).toBeEnabled();
      await plan.selectOption('claude_code');
      await expect(plan).toHaveValue('claude_code');
    } else if (automatic) {
      const plan = page.getByLabel('本轮协作', { exact: true });
      await expect(plan).toHaveValue('off');
      const probes = page.waitForResponse(r => r.request().method() === 'GET' && r.url() === reviews + '/connections',
        { timeout: 30_000 });
      await plan.selectOption('check');
      await expect(plan).toHaveValue('check');
      // Fail before either turn if a signed client cannot return a safe status.
      const connection = { detected: true, available: false, metering_locked: false,
        isolation_verified: false, version: expect.stringMatching(/^\d+\.\d+\.\d+$/) };
      expect(await (await probes).json()).toMatchObject([
        { ...connection, target: 'claude_code', error_code: expect.stringMatching(claudeBlocked) },
        { ...connection, target: 'workbuddy', error_code: 'billing_status_unavailable' },
      ]);
      expect(existsSync(join(root, 'client-denied'))).toBe(false);
      const clients = page.getByTestId('review-connections');
      await expect(clients).toContainText('Claude Code', { timeout: 30_000 });
      await expect(clients).toContainText('WorkBuddy', { timeout: 30_000 });
      if (!agentCheck) {
        await plan.selectOption('codex:' + reviewModel);
        await expect(plan).toHaveValue('codex:' + reviewModel);
      }
      await expect(picker).toHaveValue(model);
    }
    await page.getByLabel('向投研助理描述任务').fill(message);
    const send = page.getByRole('button', { name: '发送', exact: true });
    await expect(send).toBeEnabled();
    expect(blocked).toEqual([]);
    if (exercise) {
      const response = page.waitForResponse(r => r.url() === stream && r.request().method() === 'POST',
        { timeout: automatic ? 180_000 : 90_000 });
      armed = true;
      await send.click();
      const result = await response;
      if (claudeReview && result.status() === 409) return verifyRefusal(await result.json());
      expect(result.status()).toBe(200);
      expect(result.headers()['content-type']).toContain('text/event-stream');
      const body = result.request().postDataJSON();
      const events = (await result.text()).split(/\r?\n/).filter(line => line.startsWith('data: '))
        .map(line => JSON.parse(line.slice(6)));
      const types = events.map(event => event.type);
      if (invalidDate) {
        expect(types).toEqual(['accepted', 'done']);
        const done = events[1];
        expect(done).toMatchObject({
          request_id: body.request_id, session_id: body.session_id, backend: 'codex_app_server',
          success: false, total_steps: 0, error_code: 'portfolio_scope_required',
        });
        expect(done.error).toContain('请写明一个完整日期');
        await expect(page.getByText(done.error, { exact: false }).first()).toBeVisible();
        expect(blocked).toEqual([]);
        expect(submitted).toBe(1);
        writeFileSync(join(root, 'receipt.json'), JSON.stringify({
          mode, error_code: done.error_code, chat_submitted: submitted, prompt_visible: true, turn_verified: false,
        }), { flag: 'wx', mode: 0o600 });
        return;
      }
      expect(types.filter(type => !['thinking', 'generating'].includes(type))).toEqual(portfolioTool
        ? ['accepted', 'tool_start', 'tool_done', 'done'] : ['accepted', 'done']);
      if (portfolioTool) {
        expect(events.find(event => event.type === 'tool_start')).toMatchObject({ tool: 'get_portfolio_snapshot' });
        expect(events.find(event => event.type === 'tool_done')).toMatchObject({
          tool: 'get_portfolio_snapshot', success: true,
        });
        expect(existsSync(join(root, 'tool-verified'))).toBe(true);
        const close = JSON.parse(readFileSync(join(root, 'expected-quote.json'), 'utf8'));
        expect(Number.isInteger(close) && close >= 130 && close < 170).toBe(true);
        expect(message).not.toContain(String(close));
        expect(message).not.toContain('0.00000001');
        nonce = [code, '0.00000001', close, close - 100, '不能'].join('|');
      }
      const ids = { session_id: body.session_id, request_id: body.request_id };
      expect(events[0]).toMatchObject({ ...ids, type: 'accepted', backend: status.backend });
      const done = events.at(-1);
      expect(done).toMatchObject({ ...ids, ...proofFields, type: 'done', success: true, error_code: null,
        total_steps: 1, model, requested_model: model });
      expect(done.content === nonce).toBe(true);
      modelSource = done.model_source;
      expect(['thread', 'turn']).toContain(modelSource);
      // Preserve proof of consumption even if a later display or persistence assertion fails.
      writeFileSync(join(root, 'stream-result.json'), JSON.stringify({
        ...proofFields, requested_model: model, actual_model: done.model, model_source: modelSource, answer_verified: true,
      }), { flag: 'wx', mode: 0o600 });
      await expect(page.locator('.chat-bubble-ai .chat-prose')).toHaveText(nonce);
      const label = modelSource === 'thread' ? '会话模型 ' : '实际 ';
      await expect(page.getByText(label + model + ' · 订阅通道 · 只读', { exact: true })).toBeVisible();
      const detail = await request.get(origin + '/api/v1/agent/chat/sessions/' + encodeURIComponent(body.session_id),
        { headers, maxRedirects: 0 });
      const { messages } = await detail.json();
      expect(messages.map((item: { role: string }) => item.role)).toEqual(['user', 'assistant']);
      expect(messages[0].content === message && messages[1].content === nonce).toBe(true);
      expect(messages[0].receipt).toBeUndefined();
      expect(messages[1].receipt).toEqual({
        backend: 'codex_app_server', route: 'chatgpt_subscription', isolation_verified: true,
        model, requested_model: model, model_source: modelSource, tool_count: portfolioTool ? 1 : 0,
      });
      if (automatic) {
        expect(done.review_check_failed).not.toBe(true);
        await expect(page.getByLabel('本轮协作', { exact: true })).toHaveCount(0);
        expect(done.assistant_message_id).toBe(String(messages[1].id));
        expect(done.automatic_reviews).toEqual(claudeReview ? [
          { target: 'claude_code', state: 'completed', error_code: null },
          { target: 'workbuddy', state: 'blocked', error_code: expect.any(String) },
        ] : [
          { target: 'claude_code', state: 'blocked', error_code: expect.stringMatching(claudeBlocked) },
          { target: 'workbuddy', state: 'blocked', error_code: 'billing_status_unavailable' },
          ...(agentCheck ? [] : [{ target: 'codex_auto', state: 'completed', error_code: null }]),
        ]);
        expect(messages[0].automatic_reviews).toBeUndefined();
        expect(messages[1].automatic_reviews).toEqual(done.automatic_reviews);
        writeFileSync(join(root, 'automatic-outcomes.json'), JSON.stringify(done.automatic_reviews),
          { flag: 'wx', mode: 0o600 });
      }
      await page.reload({ waitUntil: 'networkidle' });
      await page.getByRole('button', { name: '历史对话', exact: true }).click();
      const title = collaboration || automatic ? /^切换到对话 复核流程测试/ : /^切换到对话 连接测试/;
      await page.getByRole('button', { name: title }).click({ timeout: 10_000 });
      await expect(page.locator('.chat-bubble-ai .chat-prose')).toHaveText(nonce);
      await expect(page.getByText(label + model + ' · 订阅通道 · 只读', { exact: true })).toBeVisible();
      if (collaboration || automatic) {
        expect(done.assistant_message_id).toBe(String(messages[1].id));
        const target = { session_id: body.session_id, message_id: Number(messages[1].id), model: reviewModel };
        expect(blocked).toEqual([]);
        if (automatic) {
          automaticProof = await checkAutomatic(page, root, target, model, nonce, done.automatic_reviews);
        } else {
          review = await checkReview(page, root, target, nonce, () => { reviewTarget = target; });
        }
        const unchanged = await request.get(detail.url(), { headers, maxRedirects: 0 });
        expect((await unchanged.json()).messages).toEqual(messages);
      }
    }
  }
  expect(blocked).toEqual([]);
  expect(submitted).toBe(exercise ? 1 : 0);
  expect(reviewSubmitted).toBe(collaboration || resume ? 1 : 0);
  expect(existsSync(join(root, 'review-requested'))).toBe(collaboration || resume);
  expect(existsSync(join(root, 'stream-requested'))).toBe(exercise);
  expect(existsSync(join(root, 'project/.env'))).toBe(false);
  writeFileSync(join(root, 'receipt.json'), JSON.stringify({
    mode, ...proofFields, selected_model: model, model_count: models.length, turn_verified: exercise,
    refreshed_after_timeout: refreshed,
    submitted: submitted + reviewSubmitted,
    ...(exercise ? { actual_model: model, model_source: modelSource, answer_verified: true, history_verified: true,
      restored_receipt_verified: true, tool_count: portfolioTool ? 1 : 0 } : {}),
    ...(resume ? { actual_model: model, model_source: modelSource, previous_turn_verified: true } : {}),
    ...(collaboration || resume ? { review, chat_submitted: submitted, review_submitted: reviewSubmitted } : {}),
    ...(automatic ? { ...automaticProof, chat_submitted: submitted, review_submitted: reviewSubmitted } : {}),
    ...(claudeReview ? { claude_version: claudeVersion } : {}),
    ...(portfolio ? { portfolio_verified: true, chat_submitted: submitted, review_submitted: reviewSubmitted } : {}),
    ...(clientsOnly ? { clients, refused_before_start: refused, chat_submitted: submitted,
      review_submitted: reviewSubmitted, subscription_recheck: rechecked, native_credential: nativeCredential,
      pair_checks: pairChecks } : {}),
  }), { flag: 'wx', mode: 0o600 });
});
