<div align="center">

[English](../README.md) · [简体中文](README_ZH.md) · **繁體中文** · [日本語](README_JA.md) · [한국어](README_KO.md)

</div>

# ![AI Stock · Personal Agent](assets/readme/personal/cover.svg)

**AI Stock** 是你的個人投研工作台。你可以記錄持股、追蹤自選股、設定價格提醒，也能帶著某筆持倉向投研助理提問。**記帳和設定價格告警都不需要模型金鑰。**

[體驗示範](https://myaistock.top/try) · [快速開始](#快速開始) · [核對持倉](#核對持倉) · [設定價格告警](#設定價格告警) · [連接 AI](#連接-ai) · [所有指南](INDEX.md)

目前 `main` 分支支援持倉輸入、交易明細和價格門檻提醒。標有 **開發預覽** 的功能仍在開發中。

## 安裝前先看一份報告

開啟[線上示範](https://myaistock.top/try)，選擇「**個股研究**」。哪些新證據會改變報告的結論？切換到「**專家圓桌**」，點選「**檢視下一條發言**」，看看現金流與客戶集中度如何影響不同觀點。兩個畫面都採用虛構範例，免登入，也不消耗模型額度。

本文截圖使用簡體中文介面。

<a href="assets/readme/personal/study-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/study-small-zh.png">
    <img src="assets/readme/personal/study-zh.png" alt="個股研究示範，顯示虛構股價走勢和評估公司時仍需補充的證據">
  </picture>
</a>

已有帳號可以[開啟線上工作台](https://myaistock.top/)。安裝後也能[在本機瀏覽範例](http://127.0.0.1:8000/try)。同頁的即時試用需要伺服器模式和獨立額度，在本機記帳無須登入試用帳號。

## 快速開始

本例使用 **Python 3.12**、**Node.js 22.x（至少 22.12）** 和 **npm 10 以上版本**。以下指令適用於 macOS 或 Linux 終端機。其他環境請參閱[部署指南](DEPLOY.md)。

**1. 安裝後端。** 若已有原始碼，請從專案根目錄開始，略過前兩行。最後一行會保留現有的 `.env`。

```bash
git clone https://github.com/EthanAlgoX/AIStock.git AI-Stock
cd AI-Stock
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
```

**2. 建置網頁並啟動本機伺服器。** 請保持此終端機視窗開啟。

```bash
(cd apps/dsa-web && npm ci && npm run build)
python main.py --serve-only --host 127.0.0.1 --port 8000
```

**3. 開啟[持倉管理](http://127.0.0.1:8000/portfolio)**，找到「**錄入持倉**」。[首頁](http://127.0.0.1:8000/)有產品介紹。[投研助理](http://127.0.0.1:8000/overview)可能會提示你連接模型，接下來兩項練習都可以略過這一步。

<details>
<summary>檢查伺服器或排除網頁空白問題</summary>

另開一個終端機視窗，執行以下指令。

```bash
curl --fail http://127.0.0.1:8000/api/health
```

- 回應中有 `"status":"ok"` 代表 API 健康檢查通過。若網頁仍空白，請確認建置後專案根目錄下有 `static/index.html`。
- 若連接埠 8000 已被占用，請修改 `--port`，並將本文的本機網址改用相同連接埠。
- 預設的本機管理介面請維持綁定 `127.0.0.1`。若要共用伺服器，請先閱讀[部署指南](DEPLOY.md)，並妥善保護 `.env` 和資料庫。

</details>

## 核對持倉

請**新建一個範例帳戶**。以下股數和價格均為虛構。儲存初始持倉時，帳本會新增一筆買入記錄。第二步只核對對帳單，避免將同一批股票重複入帳。

### 1. 記錄一次初始持倉

依序開啟「**資產追蹤 → 持倉管理 → 錄入持倉**」。選擇「**新建帳戶**」，命名為 `Atlas`，市場選「**A 股 · CNY**」。輸入股票代碼 `600519`、股數 **10**、每股成本 **100**，記帳日期填 **2026-01-05**。保留「**買入 / 初始持倉**」，點選「**儲存記錄**」。

<a href="assets/readme/personal/entry-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/entry-small-zh.png">
    <img src="assets/readme/personal/entry-zh.png" alt="Atlas 初始持倉表單，顯示股票代碼、股數、成本、記帳日期及儲存記錄按鈕">
  </picture>
</a>

### 2. 核對對帳單

> **開發預覽** · 使用 `main` 時，開啟[帳戶與交易明細](http://127.0.0.1:8000/portfolio/ledger)，確認只有一筆買入，數量 10 股、單價 100 元。下方的快速對帳與日報面板仍在開發中。

開啟「[**帳戶日報與一句話記帳**](http://127.0.0.1:8000/portfolio#reconcile)」，選擇 Atlas，貼上下列文字，再點選「**預覽草稿**」。

```text
2026-01-05 持有 600519 10 股 成本 100 元
```

<a href="assets/readme/personal/compare-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/compare-small-zh.png">
    <img src="assets/readme/personal/compare-zh.png" alt="預覽顯示持倉與帳本一致，股數和每股成本的差額均為零">
  </picture>
</a>

**核對結果應為 10 股，每股成本 100 元人民幣。** 把 `10` 改成 `12` 再預覽一次，就會看到相差 **2 股**。寫明日期的「持有」會核對當日持倉。「買入」或「賣出」須另行確認才會記入帳本。這些操作都不會向券商下單。

若要每天留存記錄，請勾選「**每天儲存日報**」，按帳戶時區選擇時間，再點選「**儲存日報計畫**」。日報採用本機快取的收盤價。若合計欄位空白，請先查看有多少持倉缺少行情。執行排程時，後端須保持運作。

## 設定價格告警

> **開發預覽** · 目前 `main` 的一般價格規則在首次檢查符合條件時就可能觸發。接收訊息前需設定通知管道。下方的穿越提醒和站內收件匣仍在開發中。

在持倉卡片上選擇「**設定價格告警 → 達到上限（≥）**」，輸入 **135**，勾選「**僅在價格穿越閾值時提醒**」。[查看填好的規則](assets/readme/personal/rule-zh.png)

![以人民幣計價的範例，132 元建立基準，134 元仍低於 135 元，136 元穿越上限，137 元仍在上限之上，不會再次觸發。](assets/readme/personal/crossing.svg)

第一筆有效報價會建立比較基準。價格從 134 元升至 136 元時觸發告警。行情中斷後，系統會重新建立基準。儲存規則本身不會送出測試訊息。

**請先確認收件人。** 持倉告警可能包含持倉成本。若未勾選任何通知管道，系統會使用已設定且符合條件的所有管道。全新安裝且未設定外部管道時，提醒只會留在站內收件匣。

點選「**新增此閾值告警**」，再選「**開啟背景告警**」。背景監控會檢查所有已啟用的規則，需要後端持續運作並取得有效報價。前往[告警中心](http://127.0.0.1:8000/alerts)查看觸發記錄與傳送狀態。[告警指南](holding-price-alerts.md) · [通知設定](notifications.md)

## 連接 AI

> **開發預覽** · 目前 `main` 的實驗性 Codex 對話設定詳見[模型指南](LLM_CONFIG_GUIDE.md)。下方的連線畫面、訂閱驗證、持倉工具和第二模型複核仍在開發中。

開啟[**投研助理**](http://127.0.0.1:8000/overview)。已有 ChatGPT 訂閱可選「**連接本機 Codex**」。要使用本機模型或其他服務商，請選「**設定模型**」。送出前請確認服務商及任務會分享哪些資料。取得行情、讀取新聞和遠端推論都可能使用外部服務。

<a href="assets/readme/personal/start-zh.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/start-small-zh.png">
    <img src="assets/readme/personal/start-zh.png" alt="投研助理的模型設定入口，以及收件匣、持倉對帳、帳戶日報和執行記錄捷徑">
  </picture>
</a>

<details>
<summary>透過 ChatGPT 訂閱使用 Codex</summary>

請採用單人部署，後端可在 macOS、Linux 或 WSL 內執行。在後端主機安裝 Codex CLI，以 ChatGPT 帳號登入，並確認能從該主機的 `PATH` 找到 `codex`。儲存後端選項後，請重新檢查連線。安裝預覽只能確認已安裝，無法核實訂閱權限。

若以檔案設定，請更新 `.env` 中的下列值，再重新啟動伺服器。

```dotenv
AGENT_MODE=true
AGENT_ARCH=single
AGENT_BACKEND=codex_app_server
AGENT_ORCHESTRATOR_TIMEOUT_S=600
```

僅安裝用戶端無法確認計費來源。送出問題前請先核對登入方式和服務商，其他任務有各自的模型設定。

</details>

<details>
<summary>使用本機模型或服務商 API</summary>

前往「**工作區設定 → 平台設定 → 模型與執行時**」，設定支援工具呼叫的模型，測試連線後儲存。[模型設定指南](LLM_CONFIG_GUIDE.md)列出 Ollama 和各服務商的設定方式。呼叫服務商 API 可能產生費用。

</details>

### 查詢單一帳戶

選定 Codex 後，開啟投研助理的會話能力，啟用「**組合快照**」（`get_portfolio_snapshot`）。請保留開頭的 `Account`，將 `#1` 換成持倉卡片顯示的帳戶編號。該帳戶的持倉和已儲存的收盤價可能會傳送給模型。

> Account #1，請列出 2026-01-05 的持股數量與平均成本。哪些股票缺少收盤價？無法核實的數值請留白。

每則訊息只填一個帳戶編號。工具以先進先出法（FIFO）讀取已儲存的資料。若要產生獨立報告，請開啟[個股研究](http://127.0.0.1:8000/stock-research)，輸入股票代碼並執行研究。閱讀時請核對資料日期、反方論點與缺少的證據。可在[任務與執行](http://127.0.0.1:8000/runs)重新開啟已儲存的結果。對話記錄與研究報告分開儲存。

**協作現況。** 專家圓桌以 AI 模擬不同投研觀點。你可以選用第二個 Codex 模型複核回答。透過 Claude Code 和 WorkBuddy 自動進行跨服務商分析，能否僅使用訂閱額度仍未經驗證。[專家討論](expert-discussion.md)

## 探索工作台

| 想做的事 | 從這裡開始 |
| --- | --- |
| 查看市場動態與資料涵蓋範圍 | [市場雷達](http://127.0.0.1:8000/market-intelligence) · [海外市場](international-markets.md) · [加密貨幣現貨](crypto-spot.md) |
| 依策略為候選股票排名 | [策略選股](http://127.0.0.1:8000/screening) · [選股指南](screening-engine.md) |
| 比較模擬成交、成本與報酬 | [交易推演](http://127.0.0.1:8000/trading) · [模擬交易指南](strategy-portfolios.md) |
| 核對資金進出與交易明細 | [帳戶與交易流水](http://127.0.0.1:8000/portfolio/ledger) · [持倉研究](holdings-research.md) |
| 管理定期工作與權限 | [定時任務](http://127.0.0.1:8000/schedules) · [能力中心](http://127.0.0.1:8000/capabilities) · [系統架構](web-decision-workspace.md) |

目前 `main` 的桌面應用程式需要保持視窗開啟才能持續執行背景工作。

> **開發預覽** · 桌面版關閉視窗後，後端仍可繼續執行。結束應用程式或讓主機進入睡眠會中斷監控。`/device` 的唯讀收件匣需要部署 HTTPS 伺服器並由管理員配對。本機教學不會啟用此功能。

<details>
<summary>開發、桌面版建置與測試</summary>

保持後端在連接埠 8000 執行。另開一個終端機視窗，從專案根目錄啟動前端。

```bash
cd apps/dsa-web
npm run dev -- --host 127.0.0.1
```

Vite 預設使用連接埠 5173。若後端位址不同，請設定 `DSA_WEB_API_PROXY_TARGET`。[API 參考](http://127.0.0.1:8000/docs) · [測試](testing.md) · [桌面版打包](desktop-package.md) · [參與開發](CONTRIBUTING.md) · [更新記錄](CHANGELOG.md)

</details>

[MIT 授權條款](../LICENSE) · [第三方聲明](../THIRD_PARTY_NOTICES.md)。AI Stock 供研究與模擬交易使用，模擬交易採用虛擬資金。歷史回放可能受模型訓練時所學知識影響，過去績效不保證未來報酬。
