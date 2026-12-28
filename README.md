<div align="center">

**English** · [简体中文](docs/README_ZH.md) · [繁體中文](docs/README_CHT.md) · [日本語](docs/README_JA.md) · [한국어](docs/README_KO.md)

</div>

# ![AI Stock · Personal Agent](docs/assets/readme/personal/cover.svg)

**AI Stock** is a personal research workspace for following stocks you own or watch. Record trades and set price alerts **without a model key**. Connect a model when you want to compare research or ask about a stock.

[Explore the demo](https://myaistock.top/try) · [Quick start](#quick-start) · [Check a holding](#check-a-holding) · [Set a price alert](#set-a-price-alert) · [Connect AI](#connect-ai) · [All guides](docs/INDEX_EN.md)

On `main`, you can record trades, review your ledger and set price thresholds. The **development preview** sections show features still in progress.

## See a report before installing

Open the [demo](https://myaistock.top/try) and choose **Stock research**. What would change the conclusion? Open **Roundtable** and select **Show next contribution** to compare cash flow with customer concentration. Both views use fictional examples. You can browse them without signing in or spending model credits.

<a href="docs/assets/readme/personal/study-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/personal/study-small-en.png">
    <img src="docs/assets/readme/personal/study-en.png" alt="Stock research demo showing a fictional price path and the evidence still needed to assess the company">
  </picture>
</a>

Have an account? [Open the hosted workspace](https://myaistock.top/). The [local demo](http://127.0.0.1:8000/try) shows the same examples after setup. Live trial accounts require server mode and a separate allowance. You can skip trial sign-in and use your own local ledger.

## Quick start

Use **Python 3.12**, **Node.js 22.x (22.12 or later)** and **npm 10+** for this walkthrough. These commands use a macOS or Linux shell. See [deployment options](docs/DEPLOY_EN.md) for other environments.

**1. Install the backend.** If you already have the source, start at the repository root and skip the first two lines. The configuration copy preserves an existing `.env`.

```bash
git clone https://github.com/EthanAlgoX/AIStock.git AI-Stock
cd AI-Stock
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
```

**2. Build the web app and start the local server.** Keep this terminal open.

```bash
(cd apps/dsa-web && npm ci && npm run build)
python main.py --serve-only --host 127.0.0.1 --port 8000
```

**3. Open [Portfolio](http://127.0.0.1:8000/portfolio).** Look for **Add holding**. The [home page](http://127.0.0.1:8000/) introduces the product. The [research assistant](http://127.0.0.1:8000/overview) may ask you to connect a model. You can skip that for the next two exercises.

<details>
<summary>Check the server or troubleshoot a blank page</summary>

Run this in a second terminal.

```bash
curl --fail http://127.0.0.1:8000/api/health
```

- Look for `"status":"ok"`. This checks the API only. If the page is blank, verify that the web build produced `static/index.html` at the repository root.
- If port 8000 is occupied, change `--port` and use the same port in the links above.
- Keep the default local admin interface on `127.0.0.1`. Read the [deployment guide](docs/DEPLOY_EN.md) before sharing a server. Keep your `.env` and database private.

</details>

## Check a holding

Try this with a **new sample account**. All quantities and prices below are invented. Saving an opening position adds a buy to the ledger. Use the second step to compare a statement without adding the same shares twice.

### 1. Record the position once

Open **Assets → Portfolio → Add holding**. Select **New account**, name it `Atlas`, and use **China A · CNY**. Enter `600519`, **10** shares at **100** each, dated **2026-01-05**. Leave **Buy / opening holding** selected and click **Save record**.

<a href="docs/assets/readme/personal/entry-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/personal/entry-small-en.png">
    <img src="docs/assets/readme/personal/entry-en.png" alt="Filled opening position form for Atlas with the stock, quantity, cost, record date and Save record button">
  </picture>
</a>

### 2. Reconcile the statement

> **Development preview** · On `main`, open [Accounts & transactions](http://127.0.0.1:8000/portfolio/ledger) to verify one buy of 10 shares at 100 CNY. The quick-entry and daily brief panel below is in development.

Open **[Account brief & quick entry](http://127.0.0.1:8000/portfolio#reconcile)**, select Atlas, paste the line below and choose **Preview draft**.

```text
2026-01-05 HOLD 600519 10 SHARES COST 100 CNY
```

<a href="docs/assets/readme/personal/compare-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/personal/compare-small-en.png">
    <img src="docs/assets/readme/personal/compare-en.png" alt="The preview says Holding matches the ledger and shows zero differences in quantity and unit cost">
  </picture>
</a>

**Expected result** — The ledger still has 10 shares at 100 CNY each. Change `10` to `12` and preview again to see a difference of **2 shares**. A dated `HOLD` compares the position on that date. A `BUY` or `SELL` requires a separate confirmation before it changes the ledger. Neither places a broker order.

To keep a daily record, select **Save a daily brief**, set the time in the account’s time zone and click **Save daily schedule**. The brief uses cached closes. If a price is missing, check coverage before interpreting a blank total. Keep the backend running for scheduled work.

## Set a price alert

> **Development preview** · On `main`, a rule can trigger on the first check if the price already meets the threshold. Configure a delivery channel to receive messages. The crossing option and in-app inbox shown below are in development.

On the holding, choose **Set price alerts → At or above (≥)**. Enter **135** and turn on **Only notify on a threshold crossing**. [See the filled rule](docs/assets/readme/personal/rule-en.png).

![Example prices in CNY. 132 sets a baseline, 134 stays below 135, 136 crosses the threshold, and 137 stays above it without a second crossing.](docs/assets/readme/personal/crossing.svg)

With this setting, the first valid quote sets a baseline. The move from 134 to 136 triggers the alert. A data gap resets the baseline. Saving the rule alone sends no test message.

**Check recipients first.** A holding alert can include its cost. An empty channel selection uses all eligible configured channels. On a fresh installation without external channels, alerts stay in the in-app inbox.

Choose **Add threshold alert**, then **Enable alert monitor**. The monitor covers all enabled rules and needs a running backend and valid quotes. Check [Alerts](http://127.0.0.1:8000/alerts) for triggers and delivery status. [Alert guide](docs/holding-price-alerts.md) · [Notifications](docs/notifications.md)

## Connect AI

> **Development preview** · For the experimental Codex chat available on `main`, see the [model guide](docs/LLM_CONFIG_GUIDE_EN.md). The connection screen, subscription checks, portfolio tool and second-model review below are in development.

Open **[Research assistant](http://127.0.0.1:8000/overview)**. Choose **Connect local Codex** for an existing ChatGPT subscription, or **Configure model** for a local model or another provider. Review the selected provider and what data the task will share before submitting. Market data, news and remote inference can use external services.

<a href="docs/assets/readme/personal/start-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/personal/start-small-en.png">
    <img src="docs/assets/readme/personal/start-en.png" alt="Research assistant setup with Connect local Codex, Configure model, inbox, reconciliation, daily brief and run history">
  </picture>
</a>

<details>
<summary>Use Codex with a ChatGPT subscription</summary>

Use a single-user installation on macOS, Linux or a backend running inside WSL. Install the Codex CLI on the backend host, sign in with ChatGPT and make sure `codex` is on its PATH. Save the backend choice and recheck the connection. The installation preview alone cannot confirm subscription access.

For file-based configuration, update these values in `.env` and restart the server.

```dotenv
AGENT_MODE=true
AGENT_ARCH=single
AGENT_BACKEND=codex_app_server
AGENT_ORCHESTRATOR_TIMEOUT_S=600
```

Starting the client alone does not verify subscription billing. Check your sign-in method and provider before sending a prompt. Other jobs have their own model settings.

</details>

<details>
<summary>Use a local model or a provider API</summary>

In **Workspace → Platform settings → Models & runtime**, configure a model with tool support, test the connection and save it. The [model guide](docs/LLM_CONFIG_GUIDE_EN.md) includes Ollama and provider settings. Provider API calls may incur charges.

</details>

### Ask about one account

With Codex selected, open the assistant’s capabilities and enable **Portfolio Snapshot** (`get_portfolio_snapshot`). Replace `#1` with the account number shown on the holding. The selected account’s positions and saved closing prices can be sent to the model.

> For account #1 as of 2026-01-05, list the shares and average cost. Which closing prices are missing? Leave any values you cannot verify blank.

Use one account number per message. The tool reads saved data using FIFO. For a standalone report, open **[Stock research](http://127.0.0.1:8000/stock-research)**, enter a ticker and run the research. Review source dates, counterarguments and missing evidence. Reopen the saved result in **[Tasks & runs](http://127.0.0.1:8000/runs)**. Chat history and research reports are stored separately.

**Collaboration status.** Roundtable participants are simulated research perspectives. A second Codex model can review a response. Automatic subscription-only analysis across Claude Code and WorkBuddy remains unverified. [Expert discussions](docs/expert-discussion.md)

## Explore the workspace

| Goal | Where to go |
| --- | --- |
| Check market context and data coverage | [Market radar](http://127.0.0.1:8000/market-intelligence) · [Markets](docs/international-markets_EN.md) · [Crypto spot](docs/crypto-spot_EN.md) |
| Rank candidates against a strategy | [Strategy screening](http://127.0.0.1:8000/screening) · [Screening guide](docs/screening-engine.md) |
| Compare simulated fills, costs and returns | [Trade simulation](http://127.0.0.1:8000/trading) · [Simulation guide](docs/strategy-portfolios_EN.md) |
| Inspect cash flows and trades | [Accounts & transactions](http://127.0.0.1:8000/portfolio/ledger) · [Holding research](docs/holdings-research.md) |
| Manage recurring work and permissions | [Scheduled tasks](http://127.0.0.1:8000/schedules) · [Capabilities](http://127.0.0.1:8000/capabilities) · [Architecture](docs/web-decision-workspace.md) |

On `main`, keep the desktop window open for background tasks.

> **Development preview** · The desktop app can keep the backend running with its window closed. Quitting the app or putting the host to sleep interrupts monitoring. A paired read-only inbox at `/device` requires an HTTPS server deployment and administrator pairing. The local walkthrough does not enable it.

<details>
<summary>Development, desktop builds and tests</summary>

Keep the backend on port 8000. In a second terminal, start the frontend from the repository root.

```bash
cd apps/dsa-web
npm run dev -- --host 127.0.0.1
```

Vite uses port 5173 by default. Set `DSA_WEB_API_PROXY_TARGET` if the backend address differs. [API reference](http://127.0.0.1:8000/docs) · [Testing](docs/testing.md) · [Desktop packaging](docs/desktop-package.md) · [Contributing](docs/CONTRIBUTING_EN.md) · [Changelog](docs/CHANGELOG.md)

</details>

[MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md). AI Stock is for research and paper trading. Simulations use virtual funds. Historical replays can reflect model training knowledge, and past results do not guarantee future returns.
