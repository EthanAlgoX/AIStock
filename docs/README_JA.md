<div align="center">

[English](../README.md) · [简体中文](README_ZH.md) · [繁體中文](README_CHT.md) · **日本語** · [한국어](README_KO.md)

</div>

# ![AI Stock · Personal Agent](assets/readme/personal/cover.svg)

**AI Stock** は、保有株や気になる銘柄を継続して調べるための個人向けワークスペースです。取引を記録し、株価アラートを確認して、保有状況をもとに AI に質問できます。**取引台帳と株価アラートは、モデルの API キーがなくても使えます。**

[デモを試す](https://myaistock.top/try) · [クイックスタート](#クイックスタート) · [保有株を照合する](#保有株を照合する) · [株価アラートを設定する](#株価アラートを設定する) · [AI を接続する](#ai-を接続する) · [ガイド一覧](INDEX_EN.md)

現在の `main` では保有株の登録、取引履歴の確認、株価アラートの設定ができます。**開発プレビュー** と記した機能は開発中です。

## インストール前にレポートを見る

[デモ](https://myaistock.top/try)で **Stock research** を選びます。どんな情報があれば、分析の結論が変わるでしょうか。**Roundtable** を開き、**Show next contribution** を押して、キャッシュフローに着目する意見と、特定の顧客への依存を懸念する意見を比べてみてください。どちらも架空の事例で、ログインは不要です。モデルの利用枠も消費しません。

このガイドのスクリーンショットは英語版です。ボタンやメニューの名前も画面に合わせて英語で記載しています。

<a href="assets/readme/personal/study-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/study-small-en.png">
    <img src="assets/readme/personal/study-en.png" alt="架空の株価推移と、企業の評価に必要な追加資料を示す個別株リサーチのデモ">
  </picture>
</a>

アカウントをお持ちの方は[オンライン版](https://myaistock.top/)を開けます。インストール後は[ローカル版のデモ](http://127.0.0.1:8000/try)でも同じ事例を確認できます。実際の AI を試すにはサーバーモードと専用の利用枠が必要です。ローカルの台帳を使うだけなら、試用アカウントは不要です。

## クイックスタート

ここでは **Python 3.12**、**Node.js 22.x（22.12 以降）**、**npm 10 以上**を使います。コマンドは macOS または Linux のシェル向けです。その他の環境については[デプロイガイド](DEPLOY_EN.md)をご覧ください。

**1. バックエンドをインストールします。** すでにソースコードがある場合は、リポジトリのルートで 3 行目から実行してください。既存の `.env` はそのまま残ります。

```bash
git clone https://github.com/EthanAlgoX/AIStock.git AI-Stock
cd AI-Stock
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
```

**2. Web アプリをビルドして、ローカルサーバーを起動します。** 使用中はこのターミナルを開いたままにしてください。

```bash
(cd apps/dsa-web && npm ci && npm run build)
python main.py --serve-only --host 127.0.0.1 --port 8000
```

**3. [Portfolio](http://127.0.0.1:8000/portfolio) を開きます。** **Add holding** ボタンがあることを確認してください。[トップページ](http://127.0.0.1:8000/)には製品紹介があります。[リサーチアシスタント](http://127.0.0.1:8000/overview)でモデルの接続を求められても、次の保有株の照合とアラート設定には不要です。

<details>
<summary>サーバーの動作確認と、画面が真っ白な場合の対処</summary>

別のターミナルで次のコマンドを実行します。

```bash
curl --fail http://127.0.0.1:8000/api/health
```

- 応答に `"status":"ok"` があれば API は稼働しています。画面が表示されない場合は、ビルドによってリポジトリのルートに `static/index.html` が生成されたか確認してください。
- ポート 8000 が使用中なら `--port` を変更し、ブラウザーで開く URL にも同じポート番号を指定します。
- ローカルの管理画面は既定の `127.0.0.1` で利用してください。サーバーを共有する前に[デプロイガイド](DEPLOY_EN.md)を確認し、`.env` とデータベースは非公開にしてください。

</details>

## 保有株を照合する

練習用に**新しい口座**を作ります。以下の株数と価格はすべて架空の値です。初期保有分を保存すると、台帳に買い取引が 1 件記録されます。残高明細と照らし合わせるときは、二重計上を防ぐために手順 2 の照合機能を使います。

### 1. 保有株を一度だけ登録する

**Assets → Portfolio → Add holding** を開きます。**New account** を選び、口座名を `Atlas`、市場と通貨を **China A · CNY** に設定します。銘柄コードは `600519`、株数は **10 株**、取得単価は **100 元**、記帳日は **2026-01-05** と入力します。**Buy / opening holding** を選択したまま **Save record** を押します。

<a href="assets/readme/personal/entry-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/entry-small-en.png">
    <img src="assets/readme/personal/entry-en.png" alt="Atlas 口座の初期保有分の入力例。銘柄、株数、取得単価、記帳日、Save record ボタンが表示されている">
  </picture>
</a>

### 2. 残高明細と台帳を照合する

> **開発プレビュー** · `main` では [Accounts & transactions](http://127.0.0.1:8000/portfolio/ledger) で、単価 100 元、数量 10 株の買いが 1 件だけあることを確認してください。以下の簡易照合と日報は開発中です。

**[Account brief & quick entry](http://127.0.0.1:8000/portfolio#reconcile)** を開き、Atlas を選びます。次の 1 行を貼り付けて **Preview draft** を押します。

```text
2026-01-05 HOLD 600519 10 SHARES COST 100 CNY
```

<a href="assets/readme/personal/compare-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/compare-small-en.png">
    <img src="assets/readme/personal/compare-en.png" alt="照合結果に Holding matches the ledger と表示され、株数と取得単価の差がともにゼロになっている">
  </picture>
</a>

**照合後も、台帳は 10 株、取得単価 100 元のままです。** `10` を `12` に変えてもう一度プレビューすると、**2 株**の差が表示されます。日付を指定した `HOLD` では、その日までの取引を反映した保有状況と照合できます。`BUY` と `SELL` は、別途確定操作を行うと台帳に反映されます。いずれの操作でも証券会社に注文は送信されません。

毎日の記録を残すには、**Save a daily brief** を選び、口座のタイムゾーンで時刻を設定して **Save daily schedule** を押します。日報は保存済みの終値を使います。合計欄が空白なら、まず終値がそろっているか確認してください。定刻に日報を作成するには、バックエンドを起動したままにします。

## 株価アラートを設定する

> **開発プレビュー** · `main` では初回の確認時に条件を満たしているとアラートが発生する場合があります。受信するには通知先の設定が必要です。以下のしきい値をまたいだ時だけの通知とアプリ内受信箱は開発中です。

保有銘柄の **Set price alerts → At or above (≥)** を選びます。**135** と入力し、**Only notify on a threshold crossing** をオンにします。[入力済みのルールを見る](assets/readme/personal/rule-en.png)

![株価の例。132 元を基準に、134 元では 135 元未満、136 元でしきい値を上抜ける。137 元では上回ったままなので再通知しない](assets/readme/personal/crossing.svg)

この設定では、最初に取得した有効な株価を基準にします。例では 134 元から 136 元に上がった時点でアラートが発生します。データが途切れると基準はリセットされます。ルールを保存しただけではテスト通知は送信されません。

**先に通知先を確認してください。** 保有株のアラートには取得原価が含まれる場合があります。通知先の選択が空欄だと、設定済みの利用可能な全チャネルに送信されます。初期状態で外部チャネルを設定していない場合は、アプリ内の受信箱にだけ届きます。

**Add threshold alert** を押し、続いて **Enable alert monitor** を選びます。監視対象は有効なルールすべてです。監視にはバックエンドの稼働と有効な株価データが必要です。[Alerts](http://127.0.0.1:8000/alerts) で発生履歴と配信状況を確認できます。[株価アラートのガイド](holding-price-alerts.md) · [通知の設定](notifications.md)

## AI を接続する

> **開発プレビュー** · `main` の実験的な Codex チャットは[モデル設定ガイド](LLM_CONFIG_GUIDE_EN.md)を参照してください。以下の接続画面、契約確認、保有株ツールと別モデルによるレビューは開発中です。

**[Research assistant](http://127.0.0.1:8000/overview)** を開きます。既存の ChatGPT サブスクリプションを使う場合は **Connect local Codex**、ローカルモデルや他社のサービスを使う場合は **Configure model** を選びます。送信前に、接続先とタスクで共有されるデータを確認してください。相場情報やニュースの取得、リモートモデルによる推論には外部サービスを利用する場合があります。

<a href="assets/readme/personal/start-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/start-small-en.png">
    <img src="assets/readme/personal/start-en.png" alt="リサーチアシスタントの初期画面。Connect local Codex、Configure model、受信箱、保有株の照合、日報、実行履歴への入口がある">
  </picture>
</a>

<details>
<summary>ChatGPT のサブスクリプションで Codex を使う</summary>

macOS、Linux、または WSL 内でバックエンドを実行するシングルユーザー環境が対象です。バックエンドを動かすマシンに Codex CLI をインストールし、ChatGPT でサインインします。バックエンドの実行環境から `codex` を呼び出せるよう、`PATH` を確認してください。画面でバックエンドの選択を保存し、接続を再確認します。インストール状況のプレビューだけでは、サブスクリプションの利用可否は確認できません。

ファイルで設定する場合は、`.env` の次の項目を更新してサーバーを再起動します。

```dotenv
AGENT_MODE=true
AGENT_ARCH=single
AGENT_BACKEND=codex_app_server
AGENT_ORCHESTRATOR_TIMEOUT_S=600
```

インストールだけでは課金先を確認できません。質問を送信する前にログイン方法とプロバイダーを確認してください。ほかのジョブには個別のモデル設定があります。

</details>

<details>
<summary>ローカルモデルや外部サービスの API を使う</summary>

**Workspace → Platform settings → Models & runtime** でツール呼び出しに対応したモデルを設定し、接続テストを行って保存します。[モデル設定ガイド](LLM_CONFIG_GUIDE_EN.md)に Ollama と各サービスの設定例があります。外部の API は利用料が発生する場合があります。

</details>

### 口座を指定して質問する

Codex を選んだ状態でアシスタントの機能一覧を開き、**Portfolio Snapshot**（`get_portfolio_snapshot`）を有効にします。例の `account #1` の `#1` を保有銘柄に表示される口座番号に置き換えてください。指定した口座の保有状況と保存済みの終値がモデルに送信される場合があります。

> account #1 について、2026-01-05 時点の銘柄ごとの保有株数と平均取得単価を一覧にしてください。終値が欠けている銘柄はどれですか。確認できない数値は空欄にしてください。

1 回の質問で指定できる口座番号は 1 つです。ツールは保存済みのデータを読み取り、先入先出法（FIFO）で保有状況を計算します。個別のレポートを作成するには、**[Stock research](http://127.0.0.1:8000/stock-research)** で銘柄コードを入力し、調査を実行します。情報源の日付、反対意見、不足している根拠も確認しましょう。保存した結果は **[Tasks & runs](http://127.0.0.1:8000/runs)** で再度開けます。チャット履歴と調査レポートは別々に保存されます。

**モデル間の連携**　Roundtable の参加者は、異なる視点での分析をシミュレートします。別の Codex モデルに回答のレビューを依頼することもできます。Claude Code と WorkBuddy を組み合わせ、サブスクリプションの利用枠だけで自動分析できるかは未検証です。[専門家による討議](expert-discussion.md)

## ワークスペースの機能一覧

| 目的 | 画面とガイド |
| --- | --- |
| 市場の動向とデータの取得範囲を確認する | [Market radar](http://127.0.0.1:8000/market-intelligence) · [対応市場](international-markets_EN.md) · [暗号資産の現物取引](crypto-spot_EN.md) |
| 戦略に沿って候補銘柄を順位付けする | [Strategy screening](http://127.0.0.1:8000/screening) · [スクリーニングガイド](screening-engine.md) |
| 模擬取引の約定、コスト、リターンを比較する | [Trade simulation](http://127.0.0.1:8000/trading) · [シミュレーションガイド](strategy-portfolios_EN.md) |
| 入出金と取引履歴を確認する | [Accounts & transactions](http://127.0.0.1:8000/portfolio/ledger) · [保有株の調査](holdings-research.md) |
| 定期タスクと権限を管理する | [Scheduled tasks](http://127.0.0.1:8000/schedules) · [Capabilities](http://127.0.0.1:8000/capabilities) · [システム構成](web-decision-workspace.md) |

`main` のデスクトップ版ではバックグラウンド処理中もウィンドウを開いたままにしてください。

> **開発プレビュー** · デスクトップ版ではウィンドウを閉じてもバックエンドを動かしておけます。アプリを終了したり、マシンがスリープしたりすると監視は中断します。`/device` の読み取り専用受信箱を使うには、HTTPS のサーバー環境と管理者によるペアリングが必要です。このガイドのローカル環境では無効です。

<details>
<summary>開発、デスクトップ版のビルド、テスト</summary>

バックエンドをポート 8000 で起動したまま、別のターミナルでリポジトリのルートから次のコマンドを実行します。

```bash
cd apps/dsa-web
npm run dev -- --host 127.0.0.1
```

Vite の既定ポートは 5173 です。バックエンドのアドレスが異なる場合は `DSA_WEB_API_PROXY_TARGET` を設定してください。[API リファレンス](http://127.0.0.1:8000/docs) · [テスト](testing.md) · [デスクトップ版のパッケージ作成](desktop-package.md) · [コントリビューション](CONTRIBUTING_EN.md) · [変更履歴](CHANGELOG.md)

</details>

[MIT ライセンス](../LICENSE) · [サードパーティに関する表記](../THIRD_PARTY_NOTICES.md)

AI Stock は調査と模擬取引のためのツールです。シミュレーションには仮想資金を使います。過去の相場を再現した結果には、モデルが学習時に得た知識が影響する場合があります。過去の成績は将来のリターンを保証するものではありません。
