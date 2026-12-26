"""The dashboard must keep outcomes separate from the last execution state."""
import json
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event

from src.storage import (
    WorkspaceArtifactRecord as Artifact, WorkspaceMarketSubscriptionRecord as Subscription,
    WorkspaceRunRecord as Run, WorkspaceScheduleRecord as Schedule, WorkspaceTaskRecord as Task,
)
from tests.test_workspace_service import workspace  # noqa: F401


def test_schedule_subscription_lasts_until_last_trigger_but_preserves_history(workspace):
    with workspace.db.session_scope() as session:
        seed(session, "1", research(1))
    workspace.delete_market_subscription("1")
    published = workspace.create_schedule({
        "taskId": "1", "scheduleMode": "daily", "runAt": "15:00", "publishToMarket": True,
    })
    assert len(workspace.list_market_subscriptions("CN")) == 1
    workspace.delete_schedule(published["id"])
    subscription, = workspace.list_market_subscriptions("CN")
    assert [s["id"] for s in subscription["schedules"]] == ["1"]
    workspace.delete_schedule("1")
    assert workspace.list_market_subscriptions("CN") == []
    with workspace.db.get_session() as session:
        assert session.get(Artifact, "1").run_id == "1"
        assert session.get(Run, "1").task_id == "1"
    assert workspace.get_task("1")["name"] == "1"


@pytest.mark.parametrize("subscribe_first", [True, False])
@pytest.mark.parametrize("enabled", [True, False])
def test_explicit_subscriptions_survive_schedule_deletion(workspace, subscribe_first, enabled):
    with workspace.db.session_scope() as session:
        seed(session, "1", research(1))
    workspace.delete_market_subscription("1")
    workspace.delete_schedule("1")
    explicit = {"taskId": "1", "market": "CN", "title": "independent", "enabled": enabled}
    if subscribe_first:
        workspace.create_market_subscription(explicit)
    plan = workspace.create_schedule({
        "taskId": "1", "scheduleMode": "daily", "runAt": "16:30", "publishToMarket": True,
    })
    if not subscribe_first:
        workspace.create_market_subscription(explicit)
    workspace.delete_schedule(plan["id"])
    subscription, = workspace.list_market_subscriptions("CN")
    assert subscription["title"] == "independent"
    assert subscription["enabled"] is enabled
    assert not subscription["schedules"]
    assert subscription["latestArtifact"]["id"] == "1"


def test_upgrading_unknown_subscription_origin_never_deletes_it(tmp_path):
    from sqlalchemy import create_engine, inspect
    from src.services.workspace_service import WorkspaceService
    from src.storage import Base, DatabaseManager

    url = f"sqlite:///{tmp_path / 'legacy.sqlite'}"
    previous = create_engine(url)
    try:
        Base.metadata.create_all(previous)
        with previous.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE workspace_market_subscriptions DROP COLUMN schedule_managed")
            conn.execute(Task.__table__.insert().values(
                id="old", name="saved", market="CN", task_kind="screening", objective="review",
            ))
            conn.exec_driver_sql(
                "INSERT INTO workspace_market_subscriptions "
                "(id, task_id, market, title, enabled, position, created_at, updated_at) "
                "VALUES ('old', 'old', 'CN', 'saved', 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
    finally:
        previous.dispose()
    DatabaseManager.reset_instance()
    try:
        service = WorkspaceService(DatabaseManager(url))
        assert "schedule_managed" in {
            col["name"] for col in inspect(service.db._engine).get_columns("workspace_market_subscriptions")
        }
        plan = service.create_schedule({
            "taskId": "old", "scheduleMode": "daily", "runAt": "16:30", "publishToMarket": True,
        })
        service.delete_schedule(plan["id"])
        assert service.list_market_subscriptions("CN")[0]["id"] == "old"
    finally:
        DatabaseManager.reset_instance()


@contextmanager
def count_selects(workspace):
    statements = []

    def record(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(workspace.db._engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(workspace.db._engine, "before_cursor_execute", record)


def seed(session, key, result, kind="ResearchReport", status="completed"):
    task_kind = "screening" if kind == "CandidateList" else "research"
    now = datetime(2026, 1, 2, 9)
    session.add(Task(id=key, task_kind=task_kind, name=key, market="CN", objective="review"))
    session.flush()
    session.add(Subscription(id=key, task_id=key, market="CN", title=key, position=int(key)))
    session.add(Schedule(id=key, task_id=key, name=key, schedule_mode="daily", next_run_at=now))
    session.add(Run(id=key, task_id=key, task_kind=task_kind, status=status, completed_at=now, created_at=now,
                    data_snapshot_id=key, task_snapshot_json='{"config":{"strategyVersionId":1}}'))
    session.flush()
    session.add(Artifact(id=key, run_id=key, artifact_type=kind, title=key, created_at=now,
                         content_json=json.dumps({"status": "success", "contract": kind, "result": result,
                                                  "asOf": "2026-01-02T08:00:00Z"})))
    return now


def research(key):
    return {"report": {"summary": {"analysis_summary": f"Summary {key}"},
                       "details": {"risk_warning": "Liquidity", "raw": "omitted"}}}


def test_nested_research_summary(workspace):
    with workspace.db.session_scope() as session:
        seed(session, "1", research(1))
    artifact = workspace.list_market_subscriptions("CN")[0]["latestArtifact"]
    assert artifact["summary"]["text"] == "Summary 1"
    assert artifact["summary"]["risks"] == ["Liquidity"]
    assert "omitted" not in json.dumps(artifact)


@pytest.mark.parametrize("candidates", [[], [{"symbol": "ABC"}]])
def test_screening_summary_including_empty_result(workspace, candidates):
    with workspace.db.session_scope() as session:
        seed(session, "1", {"candidates": candidates, "snapshot_count": 120, "universe_size": 140},
             "CandidateList")
    summary = workspace.list_market_subscriptions("CN")[0]["latestArtifact"]["summary"]
    assert summary["candidateCount"] == len(candidates)
    assert summary["scannedCount"] == 120 and summary["universeSize"] == 140
    assert summary["asOf"] == "2026-01-02T08:00:00Z"
    assert "candidates" not in summary


def test_formal_report_survives_failed_interpretation_and_ignores_other_artifacts(workspace):
    with workspace.db.session_scope() as session:
        now = seed(session, "1", research(1), status="failed")
        session.add(Artifact(id="opinion", run_id="1", artifact_type="ExpertOpinion", title="x",
                             created_at=now - timedelta(minutes=1)))
        session.add(Artifact(id="raw", run_id="1", artifact_type="AgentResponse", title="x",
                             created_at=now - timedelta(minutes=2)))
    item = workspace.list_market_subscriptions("CN")[0]
    assert item["latestRun"]["status"] == "failed"
    assert item["latestArtifact"]["id"] == "1"


@pytest.mark.parametrize("size", [20, 50])
def test_bounded_dashboard_queries_preserve_previous_report(workspace, size):
    with workspace.db.session_scope() as session:
        for index in range(size):
            key = str(index)
            now = seed(session, key, research(index))
            session.add(Run(id=f"failed-{key}", task_id=key, task_kind="research", status="failed",
                            created_at=now + timedelta(days=1), completed_at=now + timedelta(days=1)))
        session.flush()
        session.add(Artifact(id="bad", run_id="failed-0", artifact_type="ResearchReport",
                             title="unverified", content_json="not json"))
    with count_selects(workspace) as statements:
        items = workspace.list_market_subscriptions("CN")
    assert len(statements) <= 6
    assert len(items) == size
    for index, item in enumerate(items):
        key = str(index)
        assert item["task"]["id"] == key
        assert item["latestRun"]["id"] == f"failed-{key}"
        assert item["latestArtifact"]["dataSnapshotId"] == key
        assert item["latestArtifact"]["summary"]["text"] == f"Summary {index}"
        assert [s["id"] for s in item["schedules"]] == [key]
    assert workspace.list_market_subscriptions("US") == []


def test_expert_catalog_batches_builtin_checks_without_resetting_edits(workspace):
    experts = workspace.list_experts()
    teams = workspace.list_expert_teams()
    workspace.update_expert(experts[0]["id"], {"prompt": "my prompt", "enabled": False})
    with count_selects(workspace) as statements:
        after = workspace.list_experts()
        assert workspace.list_expert_teams() == teams
    assert len(statements) <= 6
    edited = next(e for e in after if e["id"] == experts[0]["id"])
    assert edited["prompt"] == "my prompt" and not edited["enabled"]


def test_subscriptions_are_database_scoped_even_for_identical_ids(tmp_path):
    from uuid import uuid4

    from src.services.workspace_service import WorkspaceService
    from src.storage import DatabaseManager
    from src.workspace_scope import workspace_scope

    databases = [DatabaseManager.open_workspace(f"sqlite:///{tmp_path / name}", uuid4().hex)
                 for name in ("a.db", "b.db")]
    try:
        for i, db in enumerate(databases):
            with workspace_scope(db), db.session_scope() as session:
                seed(session, "1", research(i))
        for i, db in enumerate(databases):
            with workspace_scope(db):
                item, = WorkspaceService(db).list_market_subscriptions("CN")
                assert item["latestArtifact"]["summary"]["text"] == f"Summary {i}"
    finally:
        for db in databases:
            db._engine.dispose()
