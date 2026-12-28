<div align="center">

[English](../README.md) · [简体中文](README_ZH.md) · [繁體中文](README_CHT.md) · [日本語](README_JA.md) · **한국어**

</div>

# ![AI Stock · Personal Agent](assets/readme/personal/cover.svg)

**AI Stock**은 보유 종목과 관심 종목을 꾸준히 살펴볼 수 있는 개인용 리서치 도구입니다. 거래 내역을 기록하고 가격 알림을 설정한 뒤, 궁금한 종목의 보유 내역을 불러와 AI와 함께 분석할 수 있습니다. **거래 원장과 가격 알림은 모델 API 키 없이도 쓸 수 있습니다.**

[데모 둘러보기](https://myaistock.top/try) · [빠른 시작](#빠른-시작) · [보유 내역 확인](#보유-내역-확인) · [가격 알림 설정](#가격-알림-설정) · [AI 연결](#ai-연결) · [전체 가이드](INDEX_EN.md)

현재 `main`에서는 보유 종목 등록, 거래 내역 확인, 가격 알림 설정이 가능합니다. **개발 미리보기**로 표시한 기능은 개발 중입니다.

## 설치 전에 보고서 살펴보기

[데모](https://myaistock.top/try)에서 **Stock research**를 열어 보세요. 어떤 근거가 더 있으면 분석 결과가 달라질까요? **Roundtable**에서 **Show next contribution**을 누르면 현금 흐름을 중시하는 의견과 특정 고객에 대한 매출 의존도를 우려하는 의견을 비교할 수 있습니다. 두 화면 모두 가상의 사례를 사용하므로 로그인하거나 모델 크레딧을 쓰지 않고 살펴볼 수 있습니다.

이 가이드의 스크린샷과 메뉴·버튼 이름은 영어 화면을 기준으로 합니다.

<a href="assets/readme/personal/study-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/study-small-en.png">
    <img src="assets/readme/personal/study-en.png" alt="가상의 주가 흐름과 기업 평가에 추가로 필요한 근거를 보여 주는 종목 리서치 데모">
  </picture>
</a>

계정이 있다면 [온라인 작업 공간](https://myaistock.top/)을 여세요. 설치 후에는 [로컬 데모](http://127.0.0.1:8000/try)에서도 같은 예시를 확인할 수 있습니다. 실제 모델 체험에는 서버 모드와 별도 이용 한도가 필요합니다. 로컬에서 거래를 기록할 때는 체험 계정에 로그인할 필요가 없습니다.

## 빠른 시작

이 예제에서는 **Python 3.12**, **Node.js 22.x 중 22.12 이상**, **npm 10 이상**을 사용합니다. 명령어는 macOS와 Linux 셸 기준입니다. 다른 환경은 [배포 가이드](DEPLOY_EN.md)를 참고하세요.

**1. 백엔드를 설치합니다.** 소스 코드가 이미 있다면 저장소 루트에서 처음 두 줄을 건너뛰고 실행하세요. 기존 `.env` 파일은 그대로 유지됩니다.

```bash
git clone https://github.com/EthanAlgoX/AIStock.git AI-Stock
cd AI-Stock
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
```

**2. 웹 앱을 빌드하고 로컬 서버를 시작합니다.** 사용 중에는 이 터미널을 열어 두세요.

```bash
(cd apps/dsa-web && npm ci && npm run build)
python main.py --serve-only --host 127.0.0.1 --port 8000
```

**3. [Portfolio](http://127.0.0.1:8000/portfolio)를 엽니다.** **Add holding** 버튼을 찾아보세요. [홈페이지](http://127.0.0.1:8000/)에서는 제품 소개를 볼 수 있습니다. [리서치 어시스턴트](http://127.0.0.1:8000/overview)에서 모델 연결을 요청하더라도 다음 두 실습은 연결 없이 진행할 수 있습니다.

<details>
<summary>서버 상태를 확인하거나 빈 화면 문제 해결하기</summary>

다른 터미널을 열고 다음 명령을 실행하세요.

```bash
curl --fail http://127.0.0.1:8000/api/health
```

- 응답에 `"status":"ok"`가 있는지 확인하세요. 이 명령은 API 상태만 확인합니다. 화면이 비어 있다면 빌드 후 저장소 루트에 `static/index.html`이 생성됐는지 확인하세요.
- 8000번 포트를 이미 사용 중이라면 `--port` 값을 바꾸고 위 링크에도 같은 포트를 적용하세요.
- 로컬 관리 화면은 기본값인 `127.0.0.1`에서만 접속하도록 유지하세요. 서버를 공유하기 전에 [배포 가이드](DEPLOY_EN.md)를 읽고 `.env`와 데이터베이스를 비공개로 관리하세요.

</details>

## 보유 내역 확인

**새 테스트 계좌**로 시작하세요. 아래 수량과 가격은 모두 가상입니다. 기초 보유분을 저장하면 원장에 매수 내역이 한 건 추가됩니다. 두 번째 단계에서는 같은 주식을 중복 등록하지 않고 증권사 잔고 내역과 원장을 대조합니다.

### 1. 보유 종목을 한 번만 등록하기

**Assets → Portfolio → Add holding**을 엽니다. **New account**를 선택하고 계좌 이름을 `Atlas`로 입력한 뒤 **China A · CNY**를 고르세요. 종목 코드는 `600519`, 수량은 **10주**, 주당 매입가는 **100위안**, 날짜는 **2026-01-05**로 입력합니다. **Buy / opening holding**을 선택한 상태에서 **Save record**를 누르세요.

<a href="assets/readme/personal/entry-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/entry-small-en.png">
    <img src="assets/readme/personal/entry-en.png" alt="Atlas 계좌의 종목, 수량, 매입가, 기준일을 입력한 화면과 Save record 버튼">
  </picture>
</a>

### 2. 잔고 내역과 원장 대조하기

> **개발 미리보기** · `main`에서는 [Accounts & transactions](http://127.0.0.1:8000/portfolio/ledger)에서 주당 100위안에 10주를 매수한 내역이 한 건인지 확인하세요. 아래의 간편 대조 및 일일 요약 기능은 개발 중입니다.

**[Account brief & quick entry](http://127.0.0.1:8000/portfolio#reconcile)**에서 Atlas 계좌를 선택하세요. 아래 한 줄을 붙여 넣고 **Preview draft**를 누릅니다.

```text
2026-01-05 HOLD 600519 10 SHARES COST 100 CNY
```

<a href="assets/readme/personal/compare-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/compare-small-en.png">
    <img src="assets/readme/personal/compare-en.png" alt="보유 내역이 원장과 일치하며 수량과 주당 매입가 차이가 모두 0으로 표시된 미리보기">
  </picture>
</a>

원장의 보유 수량은 **10주**, 평균 매입가는 **100위안**으로 그대로 유지됩니다. `10`을 `12`로 바꿔 다시 미리 보면 **2주 차이**가 표시됩니다. 날짜를 지정한 `HOLD`는 해당 날짜의 잔고를 대조합니다. `BUY`와 `SELL`은 별도로 확인해야 원장에 반영됩니다. 어느 경우에도 증권사에 주문을 보내지 않습니다.

매일 기록을 남기려면 **Save a daily brief**를 선택하고 계좌의 시간대에 맞춰 시각을 지정한 뒤 **Save daily schedule**을 누르세요. 일일 요약에는 저장된 종가가 사용됩니다. 합계가 비어 있으면 먼저 누락된 가격이 있는지 확인하세요. 예약한 작업을 실행하려면 백엔드가 켜져 있어야 합니다.

## 가격 알림 설정

> **개발 미리보기** · `main`의 가격 알림은 처음 확인할 때 이미 조건을 충족하면 바로 발생할 수 있습니다. 메시지를 받으려면 알림 채널을 설정하세요. 아래의 기준가 돌파 알림과 앱 내 수신함은 개발 중입니다.

보유 종목에서 **Set price alerts → At or above (≥)**를 선택하세요. **135**를 입력하고 **Only notify on a threshold crossing**을 켭니다. [입력 예시 보기](assets/readme/personal/rule-en.png)

![위안화 가격 예시. 132에서 기준을 잡고 134까지는 135보다 낮습니다. 136에서 기준선을 넘고 137에서는 이미 기준선 위에 있어 추가 알림이 없습니다.](assets/readme/personal/crossing.svg)

이 설정에서는 처음으로 유효한 시세가 들어오면 비교 기준을 잡습니다. 가격이 134에서 136으로 오를 때 알림이 발생합니다. 시세가 중간에 끊기면 비교 기준을 다시 잡습니다. 규칙을 저장하는 것만으로는 테스트 메시지가 발송되지 않습니다.

**먼저 수신 대상을 확인하세요.** 알림에는 매입가가 포함될 수 있습니다. 채널을 선택하지 않으면 설정된 채널 중 사용 가능한 모든 채널로 발송됩니다. 새로 설치해 외부 채널을 설정하지 않았다면 앱 내 수신함에서만 알림을 받습니다.

**Add threshold alert**를 누른 뒤 **Enable alert monitor**를 선택하세요. 모니터는 활성화된 모든 규칙을 확인하며, 백엔드가 실행 중이고 유효한 시세가 있어야 작동합니다. [Alerts](http://127.0.0.1:8000/alerts)에서 알림 발생 내역과 전송 상태를 확인하세요. [가격 알림 가이드](holding-price-alerts.md) · [알림 채널 설정](notifications.md)

## AI 연결

> **개발 미리보기** · `main`의 실험적 Codex 채팅은 [모델 설정 안내](LLM_CONFIG_GUIDE_EN.md)를 참조하세요. 아래의 연결 화면, 구독 확인, 보유 내역 도구 및 두 번째 모델 검토는 개발 중입니다.

**[Research assistant](http://127.0.0.1:8000/overview)**를 여세요. 기존 ChatGPT 구독을 사용하려면 **Connect local Codex**를, 로컬 모델이나 다른 제공업체를 사용하려면 **Configure model**을 선택합니다. 요청을 보내기 전에 선택한 제공업체와 공유할 데이터를 확인하세요. 시세와 뉴스 조회, 원격 모델 추론에는 외부 서비스가 사용될 수 있습니다.

<a href="assets/readme/personal/start-en.png">
  <picture>
    <source media="(max-width: 600px)" srcset="assets/readme/personal/start-small-en.png">
    <img src="assets/readme/personal/start-en.png" alt="Connect local Codex와 Configure model 버튼, 수신함, 잔고 대조, 일일 요약, 실행 기록이 있는 리서치 어시스턴트 화면">
  </picture>
</a>

<details>
<summary>ChatGPT 구독으로 Codex 사용하기</summary>

macOS, Linux 또는 WSL 안에서 백엔드를 실행하는 단일 사용자 환경이 필요합니다. 백엔드가 실행되는 컴퓨터에 Codex CLI를 설치하고 ChatGPT 계정으로 로그인하세요. 백엔드의 PATH에서 `codex` 명령을 찾을 수 있어야 합니다. 백엔드 선택을 저장한 뒤 연결 상태를 다시 확인하세요. 설치 여부만으로는 구독을 사용할 수 있는지 알 수 없습니다.

파일로 설정하려면 `.env`에서 다음 값을 수정하고 서버를 다시 시작하세요.

```dotenv
AGENT_MODE=true
AGENT_ARCH=single
AGENT_BACKEND=codex_app_server
AGENT_ORCHESTRATOR_TIMEOUT_S=600
```

설치만으로는 과금 경로를 확인할 수 없습니다. 질문을 보내기 전에 로그인 방식과 제공업체를 확인하세요. 다른 작업에는 별도의 모델 설정이 적용됩니다.

</details>

<details>
<summary>로컬 모델 또는 제공업체 API 사용하기</summary>

**Workspace → Platform settings → Models & runtime**에서 도구 호출을 지원하는 모델을 설정하고 연결을 테스트한 뒤 저장하세요. [모델 가이드](LLM_CONFIG_GUIDE_EN.md)에서 Ollama와 각 제공업체의 설정 방법을 확인할 수 있습니다. 제공업체 API 호출에는 요금이 부과될 수 있습니다.

</details>

### 계좌 하나를 지정해 질문하기

Codex를 선택한 뒤 어시스턴트의 기능 설정에서 **Portfolio Snapshot**(`get_portfolio_snapshot`)을 켜세요. 아래 `#1`을 보유 내역에 표시된 계좌 번호로 바꿉니다. 선택한 계좌의 보유 내역과 저장된 종가가 모델에 전송될 수 있습니다.

> Account #1 기준으로 2026-01-05에 보유한 종목별 수량과 평균 매입가를 정리해 줘. 종가가 누락된 종목은 뭐야? 확인할 수 없는 값은 빈칸으로 남겨 줘.

한 메시지에는 계좌 번호를 하나만 넣으세요. 이 도구는 선입선출법(FIFO)으로 저장된 거래 내역을 분석합니다. 별도 보고서가 필요하면 **[Stock research](http://127.0.0.1:8000/stock-research)**에 종목 코드를 입력하고 리서치를 실행하세요. 자료의 기준일, 반론, 부족한 근거를 확인하고 **[Tasks & runs](http://127.0.0.1:8000/runs)**에서 저장된 결과를 다시 열어 보세요. 대화 기록과 리서치 보고서는 따로 저장됩니다.

**Roundtable**에서는 AI가 여러 투자 관점에서 의견을 제시합니다. 다른 Codex 모델에 답변을 한 번 더 검토해 달라고 요청할 수도 있습니다. Claude Code와 WorkBuddy를 연동해 구독 한도만으로 자동 분석하는 기능은 아직 검증되지 않았습니다. [전문가 토론](expert-discussion.md)

## 작업 공간 둘러보기

| 하고 싶은 일 | 바로가기 |
| --- | --- |
| 시장 상황과 데이터 제공 범위 확인 | [Market radar](http://127.0.0.1:8000/market-intelligence) · [지원 시장](international-markets_EN.md) · [암호화폐 현물](crypto-spot_EN.md) |
| 전략에 따라 후보 종목 순위 매기기 | [Strategy screening](http://127.0.0.1:8000/screening) · [종목 선별 가이드](screening-engine.md) |
| 모의 체결 내역, 비용, 수익률 비교 | [Trade simulation](http://127.0.0.1:8000/trading) · [시뮬레이션 가이드](strategy-portfolios_EN.md) |
| 현금 흐름과 거래 내역 확인 | [Accounts & transactions](http://127.0.0.1:8000/portfolio/ledger) · [보유 종목 리서치](holdings-research.md) |
| 반복 작업과 권한 관리 | [Scheduled tasks](http://127.0.0.1:8000/schedules) · [Capabilities](http://127.0.0.1:8000/capabilities) · [시스템 구조](web-decision-workspace.md) |

`main`에서는 백그라운드 작업이 실행되는 동안 데스크톱 창을 열어 두세요.

> **개발 미리보기** · 데스크톱 앱은 창을 닫아도 백엔드를 계속 실행할 수 있습니다. 앱을 종료하거나 컴퓨터가 절전 모드로 전환되면 모니터링이 중단됩니다. `/device`의 읽기 전용 수신함을 사용하려면 HTTPS로 서버를 배포하고 관리자가 기기를 페어링해야 합니다. 위 로컬 설치 과정에서는 이 기능이 활성화되지 않습니다.

<details>
<summary>개발, 데스크톱 앱 빌드 및 테스트</summary>

백엔드를 8000번 포트에서 실행해 둔 채 다른 터미널을 열고 저장소 루트에서 다음 명령으로 프런트엔드를 시작하세요.

```bash
cd apps/dsa-web
npm run dev -- --host 127.0.0.1
```

Vite의 기본 포트는 5173입니다. 백엔드 주소가 다르면 `DSA_WEB_API_PROXY_TARGET`을 설정하세요. [API 문서](http://127.0.0.1:8000/docs) · [테스트](testing.md) · [데스크톱 앱 패키징](desktop-package.md) · [기여 안내](CONTRIBUTING_EN.md) · [변경 이력](CHANGELOG.md)

</details>

[MIT 라이선스](../LICENSE) · [제3자 소프트웨어 고지](../THIRD_PARTY_NOTICES.md)

AI Stock은 투자 리서치와 모의 거래를 위한 도구입니다. 시뮬레이션에는 가상 자금이 사용됩니다. 과거 시점의 분석을 재현할 때 모델이 학습 과정에서 얻은 지식이 결과에 영향을 줄 수 있습니다. 과거 성과가 미래 수익을 보장하지 않습니다.
