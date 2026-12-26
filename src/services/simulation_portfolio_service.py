"""Run and persist daily rule portfolios using existing simulation ledgers."""

from __future__ import annotations
import json
import hashlib
import logging
import math
import uuid
from src.repositories.simulation_audit_repo import event as audit_event
from src.repositories import simulation_session_repo as execution_sessions
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import select, update, or_, delete
from src.storage import (
    DatabaseManager,
    SimulationAccountRecord,
    SimulationPortfolioDefinitionRecord,
    SimulationStrategyRecord,
    SimulationStrategyVersionRecord,
    SimulationPortfolioRunRecord,
    SimulationRunRecord,
    SimulationOrderRecord,
    SimulationFillRecord,
    SimulationPositionRecord,
    SimulationEquitySnapshotRecord,
    utc_naive_now,
)
from src.services.simulation_portfolio_engine import (
    TEMPLATES, BENCHMARKS, GRID_RULE_VERSION, historical_review, metrics, normalize_portfolio_symbols, step,
)
from src.services.jev_decision_service import JevInputBudgetExceeded
from src.workspace_scope import ThreadPoolExecutor

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="paper-portfolio")
_LOG = logging.getLogger(__name__)
_HISTORY_PADDING = timedelta(days=150)
_CALENDAR_ERRORS = (ValueError, KeyError, ImportError, NameError, RuntimeError)


def _evaluation_record(config, runs, days, status):
    """Describe the exact observed sample and cash ledger; never infer missing days."""
    sample = hashlib.sha256()
    for run in runs:
        raw = json.loads(run.input_snapshot_json)
        observed = {key: raw[key] for key in ("date", "bars", "benchmarkClose")}
        sample.update(json.dumps(observed, sort_keys=True, separators=(",", ":")).encode())
        sample.update(b"\n")
    sample_hash = sample.hexdigest() if runs else None
    terms = {key: config.get(key) for key in (
        "market", "symbols", "initialCash", "commissionRate", "sellTaxRate",
        "slippageRate", "lotSize", "maxPositions", "maxWeight", "riskFreeRate",
    )}
    terms.update(protocolId="portfolio_daily_v1", timeframe="1d", sampleHash=sample_hash,
                 firstDate=days[0]["date"] if days else None,
                 lastDate=days[-1]["date"] if days else None)
    cohort = hashlib.sha256(json.dumps(terms, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    trades = [trade for day in days for trade in day.get("trades", [])]
    filled = [trade for trade in trades if trade.get("status") == "filled"]
    strategy_return = days[-1]["equity"] / config["initialCash"] - 1 if days else None
    benchmark_return = days[-1].get("benchmarkReturn") if days else None
    return dict(
        protocolId="portfolio_daily_v1", sampleHash=sample_hash, cohortKey=cohort,
        firstDate=terms["firstDate"], lastDate=terms["lastDate"], samples=len(days),
        complete=status == "completed" if config.get("mode") == "backtest" else None,
        capitalMode="shared_cash_long_only_fractional" if config["market"] == "CRYPTO" else "shared_cash_long_only_integer_lots", markPrice="utc_daily_close" if config["market"] == "CRYPTO" else "daily_close",
        filledOrders=len(filled), rejectedOrders=len(trades) - len(filled),
        feesPaid=sum(trade.get("fee", 0) for trade in filled),
        slippagePaid=sum(trade.get("slippage", 0) for trade in filled),
        averageExposure=(sum(day["marketValue"] / day["equity"] for day in days) / len(days)
                         if days else None),
        benchmarkPriceReturn=benchmark_return,
        excessVsBenchmark=(strategy_return - benchmark_return if strategy_return is not None
                           and benchmark_return is not None else None),
    )


class PortfolioCancelled(Exception):
    """The execution lease was revoked by a stop/delete operation."""


class SimulationPortfolioService:
    def __init__(self, db=None, fetcher=None, agent=None):
        self.db = db or DatabaseManager.get_instance()
        self.fetcher = fetcher
        self.agent = agent

    def _prepare_config(self, payload):
        backend = payload.get("decisionBackend", "llm")
        if backend not in {"llm", "jev", "rules"}:
            raise ValueError("Unsupported trading decision backend")
        if payload['market'] == 'CRYPTO':
            from src.services.crypto_portfolio_rules import RULES
            skill = payload.get('skillSnapshot', {}).get('id')
            if backend != 'rules' or skill not in RULES:
                raise ValueError('Choose a supported fixed crypto spot strategy')
            version = RULES[skill][1]
            if payload.get('ruleVersion', version) != version or payload.get('systemPrompt', '').strip():
                raise ValueError('Crypto rule version or model instructions are invalid')
            if payload.get('sellTaxRate', 0) != 0:
                raise ValueError('Spot crypto does not use stock sales tax')
            if payload.get('scopeRefresh', 'snapshot') != 'snapshot':
                raise ValueError('Crypto strategies use a frozen candidate universe')
            payload = dict(payload, ruleVersion=version)
        elif backend == "rules":
            if payload.get('skillSnapshot', {}).get('id') != 'high_volume_volatility_grid':
                raise ValueError('规则决策仅支持内置高量高波动网格策略。')
            if payload.get('systemPrompt', '').strip():
                raise ValueError('规则决策不使用自定义模型指令，请清空后保存。')
            if payload.get('ruleVersion', GRID_RULE_VERSION) != GRID_RULE_VERSION:
                raise ValueError('不支持的规则版本，请复制策略重新配置。')
            payload = dict(payload, ruleVersion=GRID_RULE_VERSION)
        if backend == "jev":
            from src.schemas.jev_task import JevTaskConfig
            task = JevTaskConfig.model_validate(payload.get('jevTask', {}))
            if (payload.get('skillSnapshot', {}).get('id') == 'high_volume_volatility_grid'
                    and task.lookbackDays < payload.get('gridLookbackDays', 5)):
                raise ValueError('JEV market history must cover the grid lookback window.')
            payload = dict(payload, jevTask=task.model_dump())
            from src.services.jev_decision_service import JevDecisionService
            JevDecisionService().validate_settings()
            step_size = payload.get("jevWeightStep", 0.05)
            if type(step_size) not in {int, float} or not math.isfinite(step_size) or not 0.001 <= step_size <= 1:
                raise ValueError("Invalid JEV allocation step")
            from src.config import get_config
            payload = dict(payload, jevModel=payload.get("jevModel") or get_config().typesafe_model)
        market, template = payload["market"], payload["template"]
        if payload.get('engine') == 'agent' and not payload.get('skillSnapshot'):
            raise ValueError('Agent 策略请先保存 Skill 和已确认范围，再创建验证。')
        if market not in BENCHMARKS or template not in {t["id"] for t in TEMPLATES} | {'agent'}:
            raise ValueError("不支持的市场或策略模板")
        symbols = normalize_portfolio_symbols(market, payload["symbols"])
        if market == 'CRYPTO' and payload['skillSnapshot']['id'] == 'crypto_btc_hold' and 'BTCUSDT' not in symbols:
            raise ValueError('BTC strategy requires BTCUSDT in the confirmed universe')
        if market != 'CRYPTO' and (payload['lotSize'] < 1 or int(payload['lotSize']) != payload['lotSize']):
            raise ValueError('Equity markets require integer lot sizes')
        config = dict(
            payload,
            symbols=symbols,
            engineVersion=1,
            benchmark=BENCHMARKS[market][0],
            benchmarkName=BENCHMARKS[market][1],
        )
        from zoneinfo import ZoneInfo
        from src.core.trading_calendar import MARKET_TIMEZONE

        market_today = datetime.now(ZoneInfo(MARKET_TIMEZONE[market.lower()])).date()
        if config["mode"] == "paper":
            config["startDate"] = market_today.isoformat()
            config["endDate"] = None
        elif (
            not config.get("startDate")
            or not config.get("endDate")
            or not date.fromisoformat(config["startDate"]) < date.fromisoformat(config["endDate"]) <= market_today
        ):
            raise ValueError("回测日期必须为过去的有效区间")
        if (
            config["mode"] == "backtest"
            and (date.fromisoformat(config["endDate"]) - date.fromisoformat(config["startDate"])).days > 730
        ):
            raise ValueError("单次回测最多两年")
        if market == "CN" and config["lotSize"] != 100:
            raise ValueError("第一版 A 股仅支持每手 100 股的普通股票与 ETF")
        name = config["name"].strip()
        if not name:
            raise ValueError("请输入策略名称")
        config["name"] = name
        return config

    def _definition_config(self, payload):
        if payload.get('engine') == 'agent':
            from src.services.trading_agent_service import TradingAgentService
            agent = self.agent or TradingAgentService(self.db)
            preview = agent.approved(payload.get('universePreviewId'), payload['market'])
            payload = dict(payload, symbols=[c['code'] for c in preview['candidates']],
                           universe=preview, skillSnapshot=agent.skill_snapshot(payload.get('skillId')))
        config = self._prepare_config(dict(payload, mode="paper"))
        for key in ("mode", "startDate", "endDate"):
            config.pop(key, None)
        return config

    def save_definition(self, payload):
        config = dict(self._definition_config(payload), definitionRevision=1)
        with self.db.session_scope() as session:
            row = SimulationPortfolioDefinitionRecord(name=config["name"], config_json=json.dumps(config))
            session.add(row)
            session.flush()
            audit_event(session, row.id, 'definition.created', dict(config=config), object_type='definition')
            return dict(id=row.id, name=row.name, config=config)

    def update_definition(self, definition_id, payload):
        payload = dict(payload)
        expected = payload.pop('expectedRevision')
        with self.db.get_session() as session:
            definition = session.get(SimulationPortfolioDefinitionRecord, definition_id)
            if definition is None or definition.deleted_at is not None:
                raise LookupError('策略不存在')
        config = self._definition_config(payload)
        with self.db.session_scope() as session:
            self._lock_definition(session, definition_id)
            definition = session.get(SimulationPortfolioDefinitionRecord, definition_id)
            revision = json.loads(definition.config_json).get('definitionRevision', 1)
            if expected != revision:
                raise ValueError('策略配置已更新，请刷新后重新编辑。')
            runs = [row for row in session.scalars(select(SimulationPortfolioRunRecord).where(
                SimulationPortfolioRunRecord.status != 'deleted'
            )).all() if json.loads(row.config_json).get('definitionId') == definition_id]
            if any(row.status == 'running' or (
                row.status != 'paused' and row.lease_until and row.lease_until > utc_naive_now()
            ) for row in runs):
                raise ValueError('请先暂停或停止运行，再修改配置。')
            # Preserve immutable ledgers, but revoke queued/in-flight work for the old config.
            for row in runs:
                self._halt(row, 'stopped')
            before_config = json.loads(definition.config_json)
            config['definitionRevision'] = revision + 1
            definition.name = config['name']
            definition.config_json = json.dumps(config)
            audit_event(session, definition_id, 'definition.updated', dict(before=before_config, after=config,
                        stoppedPortfolioIds=[row.id for row in runs]), object_type='definition')
            return dict(id=definition.id, name=definition.name, config=config)

    @staticmethod
    def _check_revision(session, config):
        definition_id = config.get('definitionId')
        if definition_id is None:
            return
        definition = session.get(SimulationPortfolioDefinitionRecord, definition_id)
        if definition is None or definition.deleted_at is not None:
            raise LookupError('策略不存在')
        if config.get('definitionRevision', 1) != json.loads(definition.config_json).get('definitionRevision', 1):
            raise ValueError('这是旧版配置的历史记录，请从策略页运行最新配置。')

    def definitions(self):
        with self.db.get_session() as session:
            rows = session.scalars(select(SimulationPortfolioDefinitionRecord).where(SimulationPortfolioDefinitionRecord.deleted_at.is_(None)).order_by(
                SimulationPortfolioDefinitionRecord.id.desc()
            )).all()
            return [dict(id=r.id, name=r.name, config=json.loads(r.config_json)) for r in rows]

    @staticmethod
    def _lock_definition(session, definition_id):
        # Acquire a write lock before reading: validation creation and removal
        # must not leave an orphan run when two requests race.
        changed = session.execute(update(SimulationPortfolioDefinitionRecord).where(
            SimulationPortfolioDefinitionRecord.id == definition_id,
            SimulationPortfolioDefinitionRecord.deleted_at.is_(None),
        ).values(id=SimulationPortfolioDefinitionRecord.id)).rowcount
        if not changed:
            raise LookupError("策略不存在")

    @staticmethod
    def _halt(row, status):
        from sqlalchemy.orm import object_session
        state = json.loads(row.state_json)
        state['pending'] = None
        row.state_json = json.dumps(state)
        row.status, row.lease_token, row.lease_until = status, None, None
        row.error_message = None
        execution_sessions.close(object_session(row), row, status)

    def control_definition(self, definition_id, *, remove=False):
        with self.db.session_scope() as session:
            self._lock_definition(session, definition_id)
            rows = session.scalars(select(SimulationPortfolioRunRecord).where(
                SimulationPortfolioRunRecord.status != 'deleted'
            )).all()
            affected = [r for r in rows if json.loads(r.config_json).get('definitionId') == definition_id]
            for row in affected:
                self._halt(row, 'deleted' if remove else 'stopped')
                audit_event(session, row.id, 'portfolio.deleted' if remove else 'portfolio.stopped',
                            dict(definitionId=definition_id, state=json.loads(row.state_json)))
            if remove:
                session.get(SimulationPortfolioDefinitionRecord, definition_id).deleted_at = utc_naive_now()
            return dict(id=definition_id, deleted=remove, affectedRuns=len(affected))

    def delete_portfolio(self, portfolio_id):
        with self.db.session_scope() as session:
            changed = session.execute(update(SimulationPortfolioRunRecord).where(
                SimulationPortfolioRunRecord.id == portfolio_id
            ).values(id=SimulationPortfolioRunRecord.id)).rowcount
            if not changed:
                raise LookupError("策略账户不存在")
            row = session.get(SimulationPortfolioRunRecord, portfolio_id)
            self._halt(row, 'deleted')
            audit_event(session, row.id, 'portfolio.deleted', dict(state=json.loads(row.state_json)))
        return dict(id=portfolio_id, deleted=True)

    @staticmethod
    def _claim_day(session, portfolio_id, token):
        # Serializes the final ledger commit against stop/delete, including
        # work that was already waiting for a remote model response.
        changed = session.execute(update(SimulationPortfolioRunRecord).where(
            SimulationPortfolioRunRecord.id == portfolio_id,
            SimulationPortfolioRunRecord.lease_token == token,
            SimulationPortfolioRunRecord.status.notin_(['stopped', 'deleted']),
        ).values(lease_token=token)).rowcount
        if not changed:
            raise PortfolioCancelled()

    def create_validation(self, definition_id, options):
        with self.db.get_session() as session:
            definition = session.get(SimulationPortfolioDefinitionRecord, definition_id)
            if definition is None or definition.deleted_at is not None:
                raise LookupError("策略不存在")
            config = json.loads(definition.config_json)
        if config.get('engine') != 'agent' or config.get('template') != 'agent':
            raise ValueError('固定规则策略已下线，历史记录仅供查看。请新建 Agent + 策略 Skill。')
        if config.get('engine') == 'agent' and options['mode'] == 'backtest':
            expected = 'rules' if config.get('decisionBackend') == 'rules' else 'ai_replay'
            if options.get('historyMode') != expected:
                raise ValueError('历史验证模式必须与保存的决策后端一致：规则策略使用规则回测，模型策略使用 AI 历史回放。')
        return self.create(dict(config, **options, definitionId=definition_id))

    def create(self, payload):
        config = self._prepare_config(payload)
        market, name = config["market"], config["name"]
        # A backtest needs an exchange calendar even before fetching prices.
        # Reject unavailable dependencies before committing an empty account.
        if config["mode"] == "backtest" and config.get("engine") == "agent":
            self._check_backtest_calendar(market)
        with self.db.session_scope() as session:
            if config.get('definitionId') is not None:
                self._lock_definition(session, config['definitionId'])
                self._check_revision(session, config)
            strategy = SimulationStrategyRecord(
                name=f"{name} · {uuid.uuid4().hex[:8]}", description="每日价格规则组合；独立模拟账户"
            )
            session.add(strategy)
            session.flush()
            version = SimulationStrategyVersionRecord(
                strategy_id=strategy.id,
                version=1,
                config_json=json.dumps(config),
                immutable=True,
                status="PAPER",
                label="规则引擎 v1",
            )
            session.add(version)
            session.flush()
            account = SimulationAccountRecord(
                name=strategy.name,
                currency=BENCHMARKS[market][2],
                initial_cash=config["initialCash"],
                cash_balance=config["initialCash"],
            )
            session.add(account)
            session.flush()
            row = SimulationPortfolioRunRecord(
                account_id=account.id,
                strategy_version_id=version.id,
                mode=config["mode"],
                config_json=json.dumps(config),
                state_json=json.dumps({"cash": config["initialCash"]}),
            )
            session.add(row)
            session.flush()
            result_id = row.id
            execution_sessions.lineage(session, row)
            audit_event(session, row.id, 'portfolio.created', dict(config=config, accountId=account.id),
                        version_id=version.id)
        return self.detail(result_id)

    def list(self):
        with self.db.get_session() as session:
            rows = session.scalars(
                select(SimulationPortfolioRunRecord).where(SimulationPortfolioRunRecord.status != "deleted").order_by(SimulationPortfolioRunRecord.id.desc())
            ).all()
            return [self._item(row) for row in rows]

    def overview(self):
        from src.services.simulation_overview import summarize
        with self.db.get_session() as session:
            rows = session.scalars(select(SimulationPortfolioRunRecord).where(
                SimulationPortfolioRunRecord.mode == 'paper',
                SimulationPortfolioRunRecord.status != 'deleted',
            ).order_by(SimulationPortfolioRunRecord.id.desc())).all()
            versions = [row.strategy_version_id for row in rows]
            histories = {}
            if versions:
                runs = session.scalars(select(SimulationRunRecord).where(
                    SimulationRunRecord.strategy_version_id.in_(versions),
                    SimulationRunRecord.execution_mode == 'portfolio_day',
                    SimulationRunRecord.status == 'completed',
                ).order_by(SimulationRunRecord.id)).all()
                for run in runs:
                    histories.setdefault(run.strategy_version_id, []).append(json.loads(run.result_snapshot_json))
            return [summarize(dict(self._item(row), currency=BENCHMARKS[json.loads(row.config_json)['market']][2]),
                              histories.get(row.strategy_version_id, [])) for row in rows]

    @classmethod
    def _effective_status(cls, row, config):
        """Correct legacy truncated backtests on read without changing the ledger."""
        if row.mode != 'backtest' or row.status != 'completed':
            return row.status
        end = config.get('endDate')
        if not row.last_date or not end:
            return 'ready'
        if row.last_date == end:
            return 'completed'
        try:
            last, requested = date.fromisoformat(row.last_date), date.fromisoformat(end)
            if last < requested and not cls._sessions(config['market'], last + timedelta(days=1), requested):
                return 'completed'  # Only non-trading days remain.
        except _CALENDAR_ERRORS:
            # If an exchange calendar is unavailable, do not certify completion.
            _LOG.debug("Cannot verify the final session for portfolio %s", row.id, exc_info=True)
        return 'ready'

    @classmethod
    def _item(cls, row):
        config = json.loads(row.config_json)
        return dict(
            id=row.id,
            definitionId=config.get("definitionId"),
            name=config["name"],
            mode=row.mode,
            status=cls._effective_status(row, config),
            market=config["market"],
            template=config["template"],
            lastDate=row.last_date,
            error=row.error_message,
            versionId=row.strategy_version_id,
            busy=bool(row.lease_until and row.lease_until > utc_naive_now()),
            nextCheck=row.next_check_at.isoformat(),
            config=config,
            timing=dict(signalTimeframe='1d', valuation='bar_close', execution='next_open',
                        timezone='UTC' if config['market'] == 'CRYPTO' else 'market',
                        granularity='trading_day'),
        )

    def _backtest_progress(self, item):
        """Explain what can be booked next without changing the saved run."""
        if item['status'] == 'completed':
            return dict(expectedLastDate=item['lastDate'], pendingReason=None)
        config = item['config']
        expected, reason = None, None
        try:
            sessions = self._sessions(config['market'], date.fromisoformat(config['startDate']),
                                      date.fromisoformat(config['endDate']))
            if not sessions:
                return dict(expectedLastDate=None, pendingReason='no_sessions')
            expected = sessions[-1]
            if item['status'] == 'ready' and not item['error'] and not item['busy']:
                next_day = next((day for day in sessions if day > (item['lastDate'] or '')), None)
                if next_day:
                    closed = self._last_closed(config['market']).isoformat()
                    reason = 'awaiting_market_close' if next_day > closed else 'remaining_sessions'
        except _CALENDAR_ERRORS:
            reason = 'calendar_unavailable'
        return dict(expectedLastDate=expected, pendingReason=reason)

    def detail(self, portfolio_id):
        with self.db.get_session() as session:
            row = session.get(SimulationPortfolioRunRecord, portfolio_id)
            if row is None or row.status == "deleted":
                raise LookupError("策略账户不存在")
            result = self._item(row)
            result.update(execution_sessions.describe(session, row))
            runs = session.scalars(
                select(SimulationRunRecord)
                .where(
                    SimulationRunRecord.strategy_version_id == row.strategy_version_id,
                    SimulationRunRecord.execution_mode == "portfolio_day",
                )
                .order_by(SimulationRunRecord.id)
            ).all()
            days = [json.loads(r.result_snapshot_json) for r in runs if r.status == "completed"]
            result["days"] = days
            result["historicalReview"] = historical_review(days)
            completed_runs = [r for r in runs if r.status == "completed"]
            result["evaluation"] = _evaluation_record(result["config"], completed_runs, days, result["status"])
            if row.mode == 'backtest':
                result["evaluation"].update(self._backtest_progress(result))
            from src.storage import SimulationTradingCallRecord
            calls = session.scalars(select(SimulationTradingCallRecord).where(
                SimulationTradingCallRecord.portfolio_id == portfolio_id
            ).order_by(SimulationTradingCallRecord.id.desc()).limit(20)).all()
            result['agentCalls'] = [dict(id=c.id, status=c.status, model=c.model, error=c.error_message,
                input=json.loads(c.input_json), answer=c.output_text, usage=json.loads(c.usage_json or '{}'),
                createdAt=c.created_at.isoformat()) for c in calls]
            result["metrics"] = metrics(days, result["config"]["initialCash"], result["config"]["riskFreeRate"], 365 if result["market"] == "CRYPTO" else 252)
            result["currency"] = BENCHMARKS[result["market"]][2]
            signature_keys = (
                "template",
                "engineVersion",
                "market",
                "symbols",
                "initialCash",
                "maxPositions",
                "maxWeight",
                "lotSize",
                "commissionRate",
                "sellTaxRate",
                "slippageRate",
                "riskFreeRate", "engine", "decisionBackend", "ruleVersion", "skillSnapshot",
                "cryptoLookbackDays", "cryptoRebalanceDays", "cryptoAllocation", "cryptoTopN",
                "systemPrompt", "jevTask", "jevWeightStep", "jevModel", "gridLookbackDays",
                "gridMinVolumeRatio", "gridMinRange", "gridLevels", "universe", "scopeRefresh",
            )
            signature = [result["config"].get(k, "rule" if k == "engine" else None) for k in signature_keys]
            result["comparisons"] = []
            others = session.scalars(
                select(SimulationPortfolioRunRecord)
                .where(SimulationPortfolioRunRecord.mode != row.mode, SimulationPortfolioRunRecord.status != "deleted")
                .order_by(SimulationPortfolioRunRecord.id.desc())
            ).all()
            for other in others:
                other_config = json.loads(other.config_json)
                if [other_config.get(k, "rule" if k == "engine" else None) for k in signature_keys] != signature:
                    continue
                other_runs = session.scalars(
                    select(SimulationRunRecord)
                    .where(
                        SimulationRunRecord.strategy_version_id == other.strategy_version_id,
                        SimulationRunRecord.execution_mode == "portfolio_day",
                        SimulationRunRecord.status == "completed",
                    )
                    .order_by(SimulationRunRecord.id)
                ).all()
                other_days = [json.loads(run.result_snapshot_json) for run in other_runs]
                other_evaluation = _evaluation_record(
                    other_config, other_runs, other_days, self._effective_status(other, other_config))
                result["comparisons"].append(
                    dict(
                        id=other.id,
                        name=other_config["name"],
                        mode=other.mode,
                        startDate=other_days[0]["date"] if other_days else None,
                        endDate=other.last_date,
                        samples=len(other_days),
                        metrics=metrics(other_days, other_config["initialCash"], other_config["riskFreeRate"], 365 if other_config["market"] == "CRYPTO" else 252),
                        comparable=bool(result["config"].get("decisionBackend") == "rules" and days and other_days and
                                        result["evaluation"]["cohortKey"] == other_evaluation["cohortKey"] and
                                        result["evaluation"]["complete"] is not False and
                                        other_evaluation["complete"] is not False),
                    )
                )
                if len(result["comparisons"]) >= 10:
                    break
            return result

    def control(self, portfolio_id, action):
        with self.db.session_scope() as session:
            session.execute(update(SimulationPortfolioRunRecord).where(
                SimulationPortfolioRunRecord.id == portfolio_id
            ).values(id=SimulationPortfolioRunRecord.id))
            row = session.get(SimulationPortfolioRunRecord, portfolio_id)
            if row is None or row.status == "deleted":
                raise LookupError("策略账户不存在")
            config = json.loads(row.config_json)
            if action in {'start', 'run', 'pause'}:
                self._check_revision(session, config)
            if action in {'start', 'run'} and config.get('engine') != 'agent':
                raise ValueError('固定规则策略已下线，历史记录仅供查看。请新建 Agent + 策略 Skill。')
            if action == "start" and row.mode != "paper":
                raise ValueError("历史回测只能单次运行")
            if action == "run" and row.mode == "backtest":
                self._check_backtest_calendar(config["market"])
            if action in {"start", "run"}:
                execution_sessions.ensure(session, row, explicit=row.status not in {"running", "paused"})
            if action == "start":
                if row.mode != "paper":
                    raise ValueError("历史回测只能单次运行")
                row.status, row.next_check_at = "running", utc_naive_now()
            elif action == "stop":
                self._halt(row, 'stopped')
            elif action == "pause":
                row.status = "paused"
            elif action != "run":
                raise ValueError("无效操作")
            elif row.status == 'stopped':
                row.status = 'ready'
            audit_event(session, row.id, 'portfolio.' + action, dict(status=row.status, lastDate=row.last_date),
                        version_id=row.strategy_version_id)
        if action in {"start", "run"}:
            self.enqueue(portfolio_id, automatic=action == "start")
        return self.detail(portfolio_id)

    def enqueue(self, portfolio_id, automatic=False):
        token, now = uuid.uuid4().hex, utc_naive_now()
        with self.db.session_scope() as session:
            query = update(SimulationPortfolioRunRecord).where(
                SimulationPortfolioRunRecord.id == portfolio_id,
                SimulationPortfolioRunRecord.status.notin_(['stopped', 'deleted']),
                or_(SimulationPortfolioRunRecord.lease_until.is_(None), SimulationPortfolioRunRecord.lease_until < now),
            )
            if automatic:
                query = query.where(SimulationPortfolioRunRecord.status.in_(["running", "paused"]))
            changed = session.execute(
                query.values(
                    lease_token=token,
                    lease_until=now + timedelta(minutes=20),
                    next_check_at=now + timedelta(minutes=15),
                    error_message=None,
                )
            ).rowcount
        if changed:
            try:
                _POOL.submit(self.execute, portfolio_id, token, automatic)
            except Exception:
                # No worker owns the accepted lease when submission fails.
                # Release only this attempt; a replacement must retain its
                # lease and result if the queue rejected an older submission.
                with self.db.session_scope() as session:
                    session.execute(update(SimulationPortfolioRunRecord).where(
                        SimulationPortfolioRunRecord.id == portfolio_id,
                        SimulationPortfolioRunRecord.lease_token == token,
                    ).values(lease_token=None, lease_until=None,
                             error_message="后台运行队列不可用，请稍后重试。"))
                raise
        return bool(changed)

    def recover(self):
        """Single-process server startup: interrupted checks can be retried safely."""
        with self.db.session_scope() as session:
            session.execute(
                update(SimulationPortfolioRunRecord)
                .where(SimulationPortfolioRunRecord.lease_token.is_not(None))
                .values(
                    lease_token=None,
                    lease_until=None,
                    next_check_at=utc_naive_now(),
                    error_message="服务重启，已完成日期保留；持续账户将自动恢复，单次运行可重试。",
                )
            )

    def due(self):
        with self.db.get_session() as session:
            ids = list(
                session.scalars(
                    select(SimulationPortfolioRunRecord.id).where(
                        SimulationPortfolioRunRecord.mode == "paper",
                        SimulationPortfolioRunRecord.status.in_(["running", "paused"]),
                        SimulationPortfolioRunRecord.next_check_at <= utc_naive_now(),
                    )
                )
            )
        for portfolio_id in ids:
            with self.db.get_session() as session:
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row is None or row.status not in {'running', 'paused'}:
                    continue
                config = json.loads(row.config_json)
                last = row.last_date
            if config.get('engine') != 'agent':
                with self.db.session_scope() as session:
                    session.execute(update(SimulationPortfolioRunRecord).where(
                        SimulationPortfolioRunRecord.id == portfolio_id,
                        SimulationPortfolioRunRecord.status.in_(['running', 'paused']),
                    ).values(status='paused', error_message='固定规则策略已下线，已暂停；历史记录仍可查看。'))
                continue
            try:
                closed = self._last_closed(config["market"]).isoformat()
                if (last and last >= closed) or closed < config["startDate"]:
                    continue
            except Exception:
                pass  # execute persists the calendar error and enforces the retry interval
            self.enqueue(portfolio_id, automatic=True)

    @staticmethod
    def _check_backtest_calendar(market):
        if market == "CRYPTO":
            return
        from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar

        get_exchange_calendar(MARKET_EXCHANGE[market.lower()])

    @staticmethod
    def _last_closed(market):
        import pandas as pd
        from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar

        if market == 'CRYPTO':
            return datetime.now(timezone.utc).date() - timedelta(days=1)
        calendar = get_exchange_calendar(MARKET_EXCHANGE[market.lower()])
        now = pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=20)
        session = calendar.date_to_session(now.date(), direction="previous")
        if calendar.session_close(session) > now:
            session = calendar.previous_session(session)
        return session.date()

    @staticmethod
    def _sessions(market, first, end):
        if market == 'CRYPTO':
            return [(first + timedelta(days=i)).isoformat() for i in range(max(0, (end - first).days + 1))]
        from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar
        return [d.date().isoformat() for d in get_exchange_calendar(MARKET_EXCHANGE[market.lower()]).sessions_in_range(first, end)]

    def _load(self, config, last, through=None):
        from data_provider import DataFetcherManager
        import pandas as pd

        fetcher = self.fetcher or DataFetcherManager()
        start = date.fromisoformat(last or config["startDate"]) - _HISTORY_PADDING
        end = min(self._last_closed(config["market"]), date.fromisoformat(through)) if through else self._last_closed(config["market"])
        if config["endDate"] and config["market"] != "CRYPTO":
            from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar

            requested_end = min(end, date.fromisoformat(config["endDate"]))
            end = (
                get_exchange_calendar(MARKET_EXCHANGE[config["market"].lower()])
                .date_to_session(requested_end, direction="previous")
                .date()
            )
        if (last and last >= end.isoformat()) or end < date.fromisoformat(config["startDate"]):
            return {}, {}, end
        data, sources = {}, {}
        for code in list(dict.fromkeys(config["symbols"] + [config["benchmark"]])):
            frame, source = fetcher.get_daily_data(
                code, start_date=start.isoformat(), end_date=end.isoformat(), days=(end - start).days + 1
            )
            if frame is None or frame.empty:
                raise ValueError(f"{code} 行情为空，未生成成交")
            rows = []
            for raw in frame.to_dict("records"):
                day = pd.Timestamp(raw["date"]).date()
                if start <= day <= end:
                    row = {"date": day.isoformat()}
                    for key in ("open", "close", "high", "low", "volume", "amount"):
                        value = raw.get(key)
                        row[key] = float(value) if value is not None and pd.notna(value) else 0.0
                    if any(not math.isfinite(v) or v < 0 or v > 1e15 for k, v in row.items() if k != "date"):
                        raise ValueError(f"{code} 行情包含无效数值")
                    rows.append(row)
            rows.sort(key=lambda r: r["date"])
            if not rows or rows[-1]["date"] != end.isoformat() or len({r["date"] for r in rows}) != len(rows):
                raise ValueError(f"{code} 行情未更新至 {end} 或包含重复日期，请稍后重试")
            data[code], sources[code] = rows, source
        first = max(
            date.fromisoformat(config["startDate"]),
            date.fromisoformat(last) + timedelta(days=1) if last else date.fromisoformat(config["startDate"]),
        )
        expected = set(self._sessions(config['market'], first, end))
        if expected - {r["date"] for r in data[config["benchmark"]]}:
            raise ValueError("基准交易日行情不完整，未继续记账")
        return data, sources, end

    def _prefetch_replay(self, config, last, batch):
        """A failed batch must not prevent earlier valid days from being committed."""
        if (len(batch) < 2 or config['mode'] != 'backtest'
                or config.get('universeHistory', 'frozen') != 'frozen'):
            return None
        from data_provider.base import DataFetchError
        try:
            return self._load(config, last, through=batch[-1])
        except (DataFetchError, ValueError, OSError, RuntimeError):
            _LOG.debug("Replay prefetch failed; loading each session separately", exc_info=True)
            return None

    def _persist_day(self, session, row, state, output, day, histories, baseline, sources):
        period = execution_sessions.ensure(session, row)
        output['executionSessionId'] = period.id
        output['timeContract'] = dict(tradingDate=day, market=json.loads(row.config_json)['market'],
                                     executionModel='next_open', executionPrecision='trading_day',
                                     executionAt=None, recordedAt=output.get('recordedAt') or
                                     datetime.now(timezone.utc).isoformat())
        run = SimulationRunRecord(
            strategy_version_id=row.strategy_version_id,
            execution_mode="portfolio_day",
            status="completed",
            input_snapshot_json=json.dumps(
                {"date": day, "bars": histories, "benchmarkClose": baseline, "sources": sources}
            ),
            result_snapshot_json=json.dumps(output),
            started_at=utc_naive_now(),
            completed_at=utc_naive_now(),
        )
        session.add(run)
        session.flush()
        execution_sessions.link(session, period.id, 'day', run.id, output['timeContract'])
        for trade in output["trades"]:
            order = SimulationOrderRecord(
                account_id=row.account_id,
                simulation_run_id=run.id,
                strategy_version_id=row.strategy_version_id,
                stock_code=trade["code"],
                side=trade["side"],
                quantity=trade["quantity"],
                status=trade["status"],
                reject_reason=trade["reason"],
            )
            session.add(order)
            session.flush()
            execution_sessions.link(session, period.id, 'order', order.id,
                dict(decisionReason=(trade.get('decisionEvidence') or {}).get('opinion', {}).get('reason')
                     or trade['reason'], rejectionReason=trade['reason'] if trade['status'] == 'rejected' else None,
                     signalDate=trade.get('signalDate'), decisionEvidence=trade.get('decisionEvidence'),
                     **output['timeContract']))
            if trade["status"] == "filled":
                session.add(
                    SimulationFillRecord(
                        order_id=order.id,
                        fill_price=trade["price"],
                        quantity=trade["quantity"],
                        commission=trade["fee"],
                        slippage=trade["slippage"],
                        filled_at=datetime.fromisoformat(day),
                    )
                )
        session.execute(
            delete(SimulationPositionRecord).where(SimulationPositionRecord.account_id == row.account_id)
        )
        for holding in output["holdings"]:
            session.add(
                SimulationPositionRecord(
                    account_id=row.account_id,
                    stock_code=holding["code"],
                    quantity=holding["quantity"],
                    average_cost=holding["averageCost"],
                )
            )
        account = session.get(SimulationAccountRecord, row.account_id)
        account.cash_balance = state["cash"]
        session.add(
            SimulationEquitySnapshotRecord(
                account_id=row.account_id,
                simulation_run_id=run.id,
                cash_balance=state["cash"],
                market_value=output["marketValue"],
                equity=output["equity"],
                created_at=datetime.fromisoformat(day),
            )
        )
        row.state_json, row.last_date = json.dumps(state), day

    def _execute_agent(self, portfolio_id, token, config, last, audit_id, automatic):
        from src.services.trading_agent_service import TradingAgentService
        from src.services.member_service import recheck_member

        agent = self.agent or TradingAgentService(self.db)
        closed = self._last_closed(config['market'])
        start = date.fromisoformat(config['startDate'])
        first = max(start, date.fromisoformat(last) + timedelta(days=1)) if last else start
        final_session = None
        if config['mode'] == 'backtest':
            # The requested final session may still be open. Weekend/holiday
            # endpoints, however, are satisfied by the preceding session.
            requested = self._sessions(config['market'], start, date.fromisoformat(config['endDate']))
            if not requested:
                raise ValueError('回测区间不包含交易日，请调整起止日期。')
            final_session = requested[-1]
            first_day, closed_day = first.isoformat(), closed.isoformat()
            dates = [day for day in requested if first_day <= day <= closed_day]
        else:
            dates = self._sessions(config['market'], first, closed) if first <= closed else []
        batch = dates[:20]
        batch_data = None
        remaining, processed = config.get('runTokenBudget', 100000), 0
        for day in batch:
            recheck_member()
            with self.db.get_session() as session:
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row is None or row.lease_token != token:
                    raise PortfolioCancelled()
                if automatic and row.status not in {'running', 'paused'}:
                    raise PortfolioCancelled()
                previous, previous_date, previous_status = json.loads(row.state_json), row.last_date, row.status
            paused = automatic and previous_status == 'paused'
            if paused:
                previous['pending'] = None
            snapshot = previous.get('universe') or config['universe']
            current = day == dates[-1] and config['mode'] == 'paper'
            archive = current and not paused
            if config['mode'] == 'backtest' and config.get('universeHistory') == 'recorded':
                snapshot = agent.recorded(config['market'], config['universe']['scope'], day)
            elif current and not paused:
                refresh = config.get('scopeRefresh', 'snapshot')
                previous_day = snapshot.get('decisionDate')
                due = refresh == 'daily' and previous_day != day
                if refresh == 'weekly':
                    due = not previous_day or date.fromisoformat(previous_day).isocalendar()[:2] != date.fromisoformat(day).isocalendar()[:2]
                if due:
                    snapshot = agent.resolve(config['market'], config['universe']['scope'], allow_empty=True)
                snapshot = dict(snapshot, decisionDate=day)
            candidates = [c['code'] for c in snapshot['candidates']]
            pending_codes = (previous.get('pending') or {}).get('selected', [])
            symbols = list(dict.fromkeys(candidates + list(previous.get('positions', {})) + pending_codes))
            daily_config = dict(config, symbols=symbols)
            if day == batch[0]:
                if config['market'] == 'CRYPTO':
                    batch_data = self._load(config, last, through=dates[-1])
                else:
                    batch_data = self._prefetch_replay(daily_config, previous_date, batch)
            if batch_data is not None:
                all_data, sources, _ = batch_data
                # Match the moving lower bound of a daily fetch, even for sparse
                # listings. Only the prefix through this session may reach a decision.
                lower = (date.fromisoformat(previous_date or config['startDate']) - _HISTORY_PADDING).isoformat()
                data = {code: [r for r in rows if lower <= r['date'] <= day] for code, rows in all_data.items()}
            else:
                data, sources, _ = self._load(daily_config, previous_date, through=day)
            history_size = max(21, config.get('cryptoLookbackDays', 30)) if config['market'] == 'CRYPTO' else 21
            histories = {code: data[code][-history_size:] for code in symbols}
            baseline = data[config['benchmark']][-1]['close']
            state, output = step(daily_config, previous, day, histories, baseline)
            usage = None
            if histories and not paused and (current or config['mode'] == 'backtest' or config.get('decisionBackend') == 'rules'):
                with self.db.get_session() as session:
                    active = session.get(SimulationPortfolioRunRecord, portfolio_id)
                    if active is None or active.lease_token != token:
                        raise PortfolioCancelled()
                try:
                    opinions, usage = agent.decide(dict(config, portfolioId=portfolio_id), state, day, histories, candidates, remaining, audit_id)
                except JevInputBudgetExceeded as exc:
                    if (config['mode'] == 'backtest' and processed
                            and exc.required_budget <= config['runTokenBudget']):
                        # No request or ledger write occurred for this day. A new invocation
                        # starts with a fresh budget and resumes from the last committed day.
                        break
                    raise
                remaining -= usage['tokens']
                ceilings = {code: position['quantity'] for code, position in state['positions'].items()
                            if code not in candidates}
                output['maxQuantities'] = ceilings
                state['pending'] = dict(date=day, selected=[o['code'] for o in opinions if o['targetWeight'] > 0],
                                        reduceOnly=list(ceilings), maxQuantities=ceilings,
                                        weights={o['code']: o['targetWeight'] for o in opinions},
                                        reasons={o['code']: o['reason'] for o in opinions},
                                        evidence={o['code']: dict(opinion=o, usage=usage,
                                            skillDigest=config['skillSnapshot']['digest'],
                                            decisionBackend=config.get('decisionBackend')) for o in opinions})
                if config.get('decisionBackend') == 'jev':
                    state['pending']['directions'] = {
                        o['code']: ('buy' if o['targetWeight'] > o['currentWeight'] + 1e-8 else
                                    'sell' if o['targetWeight'] < o['currentWeight'] - 1e-8 else 'hold')
                        for o in opinions
                    }
                if config['market'] == 'CRYPTO':
                    state['pending']['directions'] = {o['code']: 'hold' for o in opinions if o.get('decision') == 'hold'}
                state['agentModel'] = usage['model']
                output['opinions'] = opinions
            state['universe'], state['universeDate'] = snapshot, day
            output.update(sources=sources, universe=snapshot, usage=usage, workspaceRunId=audit_id,
                          recordedAt=datetime.now(timezone.utc).isoformat(), paused=paused,
                          replayed=config['mode'] == 'backtest' or not current,
                          validationLabel=('规则历史回测' if config['mode'] == 'backtest' else '规则每日模拟')
                          if config.get('decisionBackend') == 'rules' else
                          ('AI 历史回放（非严格规则回测）' if config['mode'] == 'backtest' else 'Agent 每日模拟'),
                          skillDigest=config['skillSnapshot']['digest'])
            with self.db.session_scope() as session:
                self._claim_day(session, portfolio_id, token)
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row.lease_token != token or row.last_date != previous_date or row.status != previous_status:
                    raise ValueError('运行状态已改变，本日未记账；可在当前状态下重试。')
                if archive:
                    snapshot = agent.store(config['market'], config['universe']['scope'], snapshot, session=session)
                    state['universe'] = output['universe'] = snapshot
                self._persist_day(session, row, state, output, day, histories, baseline, sources)
            processed += 1
            if remaining < 10000:
                break
        if final_session is not None:
            with self.db.session_scope() as session:
                self._claim_day(session, portfolio_id, token)
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row.lease_token == token:
                    row.status = 'completed' if row.last_date == final_session else 'ready'
        return processed

    def execute(self, portfolio_id, token, automatic=False):
        workspace, audit_id, failure = None, None, None
        period_context = None
        processed = 0
        cancelled = False
        try:
            with self.db.get_session() as session:
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row is None or row.lease_token != token or row.status in {'stopped', 'deleted'}:
                    raise PortfolioCancelled()
                config, last = json.loads(row.config_json), row.last_date
            from src.services.workspace_service import WorkspaceService
            from src.services.workspace_external_runs import begin, try_start

            workspace = WorkspaceService(self.db)
            audit_id = begin(
                workspace,
                "trading",
                config["name"],
                config["market"],
                {"symbols": config["symbols"]},
                {"portfolioId": portfolio_id, "mode": config["mode"]},
                trigger="schedule" if automatic else "manual",
            )
            with self.db.session_scope() as session:
                self._claim_day(session, portfolio_id, token)
                if not try_start(session, audit_id):
                    audit_id = None  # Do not finalize another worker's Run.
                    raise PortfolioCancelled()
                portfolio = session.get(SimulationPortfolioRunRecord, portfolio_id)
                period = execution_sessions.ensure(session, portfolio)
                execution_sessions.link(session, period.id, 'batch', audit_id)
                period_context = execution_sessions.current_execution_session.set(period.id)
            from src.services.member_service import recheck_member

            recheck_member()
            if config.get('engine') == 'agent':
                processed = self._execute_agent(portfolio_id, token, config, last, audit_id, automatic)
                return
            data, sources, end = self._load(config, last)
            if not data:
                return
            days = [
                r["date"]
                for r in data[config["benchmark"]]
                if r["date"] >= config["startDate"] and (not last or r["date"] > last)
            ]
            for day in days:
                from src.services.member_service import recheck_member

                recheck_member()
                histories = {code: [r for r in data[code] if r["date"] <= day][-21:] for code in config["symbols"]}
                baseline = next(r["close"] for r in data[config["benchmark"]] if r["date"] == day)
                if not math.isfinite(baseline) or baseline <= 0:
                    raise ValueError("基准行情无效")
                with self.db.session_scope() as session:
                    self._claim_day(session, portfolio_id, token)
                    row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                    if row.lease_token != token or (automatic and row.status not in {"running", "paused"}):
                        return
                    if row.last_date and row.last_date >= day:
                        continue
                    previous = json.loads(row.state_json)
                    if automatic and row.status == "paused":
                        previous["pending"] = None
                    state, output = step(config, previous, day, histories, baseline)
                    if automatic and row.status == "paused":
                        state["pending"] = None
                        output["paused"] = True
                        for opinion in output["opinions"]:
                            opinion["reason"] += " 账户已暂停：以上仅为规则观点，不执行自动买卖。"
                    output["sources"] = sources
                    output["recordedAt"] = datetime.now(timezone.utc).isoformat()
                    output["replayed"] = row.mode == "paper" and day < end.isoformat()
                    output["workspaceRunId"] = audit_id
                    self._persist_day(session, row, state, output, day, histories, baseline, sources)
                    processed += 1
            with self.db.session_scope() as session:
                self._claim_day(session, portfolio_id, token)
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row.lease_token == token and row.mode == "backtest":
                    row.status = "completed"
        except PortfolioCancelled:
            cancelled = True
        except Exception as exc:
            failure = str(exc)[:600]
            _LOG.exception("Paper portfolio %s failed", portfolio_id)
            with self.db.session_scope() as session:
                row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                if row and row.lease_token == token:
                    row.error_message = str(exc)[:600]
        finally:
            try:
                if workspace and audit_id:
                    if not failure and not cancelled:
                        workspace._store_artifact(
                            audit_id,
                            "PortfolioUpdate",
                            "策略账户更新",
                            {"portfolioId": portfolio_id, "processedDays": processed, "engineVersion": 1,
                             "decisionEngine": config.get("engine", "rule"),
                             "decisionBackend": config.get("decisionBackend") or
                             ("llm" if config.get("engine") == "agent" else "rules")},
                            text=f"策略账户 #{portfolio_id} 检查完成，本次新增 {processed} 个交易日记录。请在交易推演查看净值、持仓与逐日买卖。",
                        )
                    workspace._finish_run(audit_id, "cancelled" if cancelled else "failed" if failure else "completed", error_message=failure)
            finally:
                if period_context is not None:
                    execution_sessions.current_execution_session.reset(period_context)
                with self.db.session_scope() as session:
                    row = session.get(SimulationPortfolioRunRecord, portfolio_id)
                    if row is not None and row.lease_token == token and row.status == 'completed':
                        execution_sessions.close(session, row, 'completed')
                    session.execute(
                        update(SimulationPortfolioRunRecord)
                        .where(
                            SimulationPortfolioRunRecord.id == portfolio_id,
                            SimulationPortfolioRunRecord.lease_token == token,
                        )
                        .values(lease_until=None, lease_token=None)
                    )
