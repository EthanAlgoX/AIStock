<div align="center">

[English](../README.md) · **简体中文** · [繁體中文](README_CHT.md) · [日本語](README_JA.md) · [한국어](README_KO.md)

</div>

# ![AI Stock · 个人投研助手](assets/readme/personal/cover.svg)

**AI Stock** 把持仓账本、行情告警和个股研究放在同一个工作区。你可以先核对自己持有什么、成本多少，再针对一笔持仓向 AI 提问。**记账和设置价格告警都不需要模型密钥。**

[体验示例报告](https://myaistock.top/try) · [安装并启动](#安装并启动) · [核对第一笔持仓](#核对第一笔持仓) · [设置价格告警](#设置价格告警) · [接入投研助理](#接入投研助理) · [文档中心](INDEX.md)

当前 `main` 分支支持持仓录入、交易流水和价格阈值告警。标有 **开发预览** 的功能仍在开发中。

## 先看一份报告

打开[演示页](https://myaistock.top/try)，选择 **个股研究**。示例公司收入增长，为什么还要看现金流？切换到 **专家圆桌**，点击 **查看下一条发言**，看看客户集中度如何影响判断。浏览这些预设示例无需注册，也不消耗模型额度。

<a href="assets/readme/personal/study-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/study-small-zh.png">
    <img src="assets/readme/personal/study-zh.png" alt="个股研究示例，用虚构的价格走势展示结论、不同观点和下一步要核实的证据">
  </picture>
</a>

已有账号可以[进入在线工作区](https://myaistock.top/)。启动后也可以[在本机查看示例](http://127.0.0.1:8000/try)。演示不会读取个人持仓。页面下方的真实试用需要服务器模式和独立额度，本机记账无需登录试用账号。

## 安装并启动

本例使用 **Python 3.12**、**Node.js 22.x（22.12 起）** 和 **npm 10+**。以下命令适用于 macOS 和 Linux，其他环境见[部署指南](DEPLOY.md)。

**1. 安装后端依赖。** 已有项目的读者可在仓库根目录跳过前两行。最后一行会保留已有的 `.env` 配置。

```bash
git clone https://github.com/EthanAlgoX/AIStock.git AI-Stock
cd AI-Stock
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
```

**2. 构建网页，启动本地服务。** 使用期间请保持这个终端运行。

```bash
(cd apps/dsa-web && npm ci && npm run build)
python main.py --serve-only --host 127.0.0.1 --port 8000
```

**3. 打开[持仓管理](http://127.0.0.1:8000/portfolio)。** 初次访问可在顶部语言菜单切换到简体中文。看到 **录入持仓** 按钮就能开始。若进入[投研助理](http://127.0.0.1:8000/overview)看到连接模型的提示，先跳过即可。

<details>
<summary>页面打不开或一片空白，怎样检查？</summary>

另开一个终端运行下面的命令。

```bash
curl --fail http://127.0.0.1:8000/api/health
```

- 返回 `"status":"ok"` 说明后端可访问。若仍看不到页面，检查构建是否成功，仓库根目录下应有 `static/index.html`。
- 若 8000 端口被占用，更换启动参数 `--port`，同时修改浏览器地址和检查命令里的端口。
- 默认本机管理模式请保持监听 `127.0.0.1`。多人使用前先阅读[部署指南](DEPLOY.md)，保护好 `.env` 和数据库。

</details>

## 核对第一笔持仓

请用**新建的示例账户**练习，以下价格和数量都是虚构的。第一次录入会往账本里记一笔买入。以后核对同一笔持仓时，用对账功能就能避免重复记账。

### 1. 录入一次

进入 **资产跟踪 → 持仓管理 → 录入持仓**，选择 **新建账户**，名称填 `Atlas`，市场选 **A 股 · CNY**。输入代码 `600519`、股数 **10**、每股成本 **100**、记账日期 **2026-01-05**。记录类型保留 **买入 / 初始持仓**，点击 **保存记录**。

<a href="assets/readme/personal/entry-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/entry-small-zh.png">
    <img src="assets/readme/personal/entry-zh.png" alt="新建 Atlas 账户并填好股票代码、股数、每股成本和记账日期，左下方是保存记录按钮">
  </picture>
</a>

### 2. 用一句话对账

> **开发预览** · 使用 `main` 时，打开[账户与流水](http://127.0.0.1:8000/portfolio/ledger)，检查是否只有一笔买入，数量 10 股、单价 100 元。下方的一句话对账和日报面板仍在开发中。

展开 **[账户日报与一句话记账](http://127.0.0.1:8000/portfolio#reconcile)**，选择 Atlas，粘贴下面这句话，点击 **预览草稿**。

```text
2026-01-05 持有 600519 10 股 成本 100 元
```

<a href="assets/readme/personal/compare-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/compare-small-zh.png">
    <img src="assets/readme/personal/compare-zh.png" alt="预览显示持仓与账本一致，数量差和单位成本差均为零，账本没有新增交易">
  </picture>
</a>

**看到“持仓与账本一致”就成功了。** 把 10 股改成 12 股再预览一次，数量差会变成 **2 股**，账本仍然只有 10 股。写“持有”只做核对，带日期时按当日账本核对。写“买入”或“卖出”会生成成交草稿，核对后还要点击 **确认记入账本**。这些操作都不会向券商下单。

想每天留下记录，可以在同一面板勾选 **每天保存日报**，按账户时区选择时间，再点击 **保存日报计划**。日报使用账本和缓存收盘价。合计留空时先看缺价数量，不能当作零。计划执行期间需要保持后端运行。

## 设置价格告警

> **开发预览** · 当前 `main` 的普通阈值规则在首次检查时满足条件就可能触发，收取消息需配置通知渠道。下方的仅穿越提醒和站内收件箱仍在开发中。

在持仓卡片上点击 **设置价格告警**，选择 **达到上限（≥）**，阈值填 **135**，勾选 **仅在价格穿越阈值时提醒**。[查看填好的规则](assets/readme/personal/rule-zh.png)

![人民币价格依次为 132、134、136、137。首次有效报价建立基线，从 134 到 136 穿越 135 时提醒一次，137 没有再次穿越。](assets/readme/personal/crossing.svg)

第一笔有效报价 132 用来建立基线。价格从 134 升到 136 时，系统检测到一次穿越。继续升到 137 不会重复提醒。行情中断后会重新建立基线，单独保存规则不会发送测试消息。

**开启前先检查接收渠道。** 持仓告警可能包含成本。未单独勾选渠道时会沿用配置中所有适用的渠道。全新实例没有配置外部渠道时，告警会保存在站内收件箱。

点击 **添加此阈值告警**，再点击 **开启后台告警**。这个开关影响全部已启用的规则，需要后端持续运行并能获取有效行情。在[告警中心](http://127.0.0.1:8000/alerts)分别查看触发记录和投递结果。[价格告警说明](holding-price-alerts.md) · [通知配置](notifications.md)

## 接入投研助理

> **开发预览** · 当前 `main` 的实验性 Codex 对话配置见[模型指南](LLM_CONFIG_GUIDE.md)。下方的连接界面、订阅核验、持仓工具和第二模型复核仍在开发中。

打开[投研助理](http://127.0.0.1:8000/overview)。已有 ChatGPT 订阅可选择 **接入本机 Codex**。使用本地模型或其他供应商时，选择 **配置模型**。行情、新闻和远程推理可能访问外部服务，提交前请核对所选模型和将要共享的数据。

<a href="assets/readme/personal/start-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/start-small-zh.png">
    <img src="assets/readme/personal/start-zh.png" alt="投研助理首次连接页面，包含本机 Codex、模型配置、收件箱、持仓对账、日报与运行历史入口">
  </picture>
</a>

<details>
<summary>使用 ChatGPT 订阅接入 Codex</summary>

适用于 macOS、Linux 或后端完整运行在 WSL 的单用户环境。在后端所在电脑安装 Codex CLI，使用 ChatGPT 账号登录，确认后端能从 PATH 找到 `codex`。保存后端选择后重新检查连接。安装预览只能确认客户端可用。

如果直接编辑 `.env`，请更新以下配置并重启服务。

```dotenv
AGENT_MODE=true
AGENT_ARCH=single
AGENT_BACKEND=codex_app_server
AGENT_ORCHESTRATOR_TIMEOUT_S=600
```

安装客户端本身无法确认计费来源。发送问题前请先核对登录方式和供应商，其他任务有各自的模型配置。

</details>

<details>
<summary>使用本地模型或供应商 API</summary>

进入 **工作区设置 → 平台设置 → 模型与运行时**，配置支持工具调用的模型，测试连接后保存。[模型配置指南](LLM_CONFIG_GUIDE.md)包含 Ollama 和供应商设置。使用供应商 API 可能单独计费。

</details>

### 针对一个账户提问

选用 Codex 后，在助理的 **能力 → 内置工具** 中启用 **组合快照**（`get_portfolio_snapshot`）。把下面的 `#1` 换成持仓卡片显示的账户编号。该账户的持仓和已保存的收盘价可能会发送给模型。

> 请查看账户 #1 截至 2026-01-05 的持仓，列出股数和平均成本。哪些股票缺少收盘价？无法核实的金额请留空。

每条消息只写一个账户编号。工具按先进先出法读取已保存的数据。如果需要独立报告，进入[个股研究](http://127.0.0.1:8000/stock-research)，输入股票代码并启动研究。阅读时先看数据日期、反方证据和缺失项。已保存的报告可在[任务与运行](http://127.0.0.1:8000/runs)重开，普通对话保留在会话历史中。

**协作范围**　专家圆桌使用模拟的研究视角。可以选用另一个 Codex 模型复核主答。Claude Code 与 WorkBuddy 仅用订阅自动完成跨厂商分析仍未通过验收。[专家讨论](expert-discussion.md)

## 继续探索

| 想做什么 | 从哪里进入 |
| --- | --- |
| 查看市场背景与数据覆盖 | [市场雷达](http://127.0.0.1:8000/market-intelligence) · [海外市场](international-markets.md) · [加密现货](crypto-spot.md) |
| 按策略筛选并比较候选标的 | [策略选股](http://127.0.0.1:8000/screening) · [选股说明](screening-engine.md) |
| 观察模拟成交、费用和收益 | [交易推演](http://127.0.0.1:8000/trading) · [推演指南](strategy-portfolios.md) |
| 核对资金进出和交易记录 | [账户与流水](http://127.0.0.1:8000/portfolio/ledger) · [持仓研究](holdings-research.md) |
| 管理周期任务和工具权限 | [定时任务](http://127.0.0.1:8000/schedules) · [能力中心](http://127.0.0.1:8000/capabilities) · [工作区架构](web-decision-workspace.md) |

当前 `main` 的桌面应用需要保持窗口打开才能持续运行后台任务。

> **开发预览** · 桌面应用支持关窗后保持后台运行。退出应用或电脑休眠会中断监控。另一台设备可通过 `/device` 使用只读收件箱，需要 HTTPS 服务端部署和管理员配对。上面的本机启动方式没有开启设备配对。

<details>
<summary>前端开发、桌面打包和测试</summary>

保持后端运行，在另一个终端从仓库根目录启动前端。

```bash
cd apps/dsa-web
npm run dev -- --host 127.0.0.1
```

Vite 默认使用 5173 端口。后端地址有变化时设置 `DSA_WEB_API_PROXY_TARGET`。[API 文档](http://127.0.0.1:8000/docs) · [测试说明](testing.md) · [桌面打包](desktop-package.md) · [参与开发](CONTRIBUTING.md) · [更新日志](CHANGELOG.md)

</details>

[MIT 许可证](../LICENSE) · [第三方声明](../THIRD_PARTY_NOTICES.md)。AI Stock 用于投资研究和模拟交易。推演使用虚拟资金，历史回放可能受模型训练知识影响，过往结果不保证未来收益。
