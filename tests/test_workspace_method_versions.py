"""A Run's method and its audit information must describe the same Skill revision."""
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_workspace_service import _empty_bindings, _task_payload, workspace  # noqa: F401


def test_saved_formal_method_is_the_audited_version_even_after_archival(workspace):
    skill = workspace.create_skill({"name": "Cash flow", "instructions": "first version"})
    task = workspace.create_task(_task_payload(
        "research", subject={"stock": "600519"}, config={"strategyVersionId": 1},
        capabilities=_empty_bindings(skillIds=[skill["id"]], toolIds=["run_stock_research"]),
    ))
    workspace.update_skill(skill["id"], {"instructions": "revised"})
    workspace.archive_skill(skill["id"])
    with patch("src.services.workspace_service._WORKERS"):
        snapshot = workspace.create_run(task["id"])["taskSnapshot"]
    assert snapshot["config"]["methodSnapshot"]["skills"][0]["instructions"] == "first version"
    assert snapshot["capabilitySnapshot"]["skills"] == [{"id": skill["id"], "version": skill["version"]}]


def test_queued_task_executes_the_recorded_method_and_next_run_uses_edit(workspace):
    skill = workspace.create_skill({"name": "Cash flow", "instructions": "first version"})
    task = workspace.create_task(_task_payload(
        "market_analysis", capabilities=_empty_bindings(skillIds=[skill["id"]]),
    ))
    with patch("src.services.workspace_service._WORKERS") as workers:
        first = workspace.create_run(task["id"])
        execute, *args = workers.submit.call_args.args
        updated = workspace.update_skill(skill["id"], {"instructions": "second version"})
        reply = SimpleNamespace(success=True, content="sample", backend="test", model="test", tool_calls_log=[])
        with patch.object(workspace, "_call_agent", return_value=reply) as agent:
            execute(*args)
        assert workspace.get_run(first["id"])["status"] == "completed"
        assert agent.call_args.args[-1] == "### Cash flow\nfirst version"
        second = workspace.create_run(task["id"])
    for run, expected in ((first, skill), (second, updated)):
        assert run["taskSnapshot"]["capabilitySnapshot"]["skills"] == [
            {"id": skill["id"], "version": expected["version"]}]


def test_followup_reuses_expert_method_and_version(workspace):
    from tests.test_workspace_discussion import payload, agent
    from tests.test_workspace_service import _ImmediateExecutor

    skill = workspace.create_skill({"name": "Flow", "instructions": "original"})
    data = payload(expertCapabilities={"-1002": {"skillIds": []}})
    data["capabilities"]["skillIds"] = [skill["id"]]
    with patch("src.services.workspace_service._WORKERS", _ImmediateExecutor()), patch.object(
        workspace, "_call_agent", side_effect=agent
    ):
        first = workspace.create_run(workspace.create_task(data)["id"])
        workspace.update_skill(skill["id"], {"instructions": "changed"})
        second = workspace.create_run(workspace.create_task(payload(parentDiscussionRunId=first["id"]))["id"])
    for run in (first, second):
        assert run["status"] == "completed"
        snap = run["taskSnapshot"]
        assert snap["capabilitySnapshot"]["skills"] == [{"id": skill["id"], "version": skill["version"]}]
        members = snap["discussionSnapshot"]["members"]
        assert [m["skillInstructions"] for m in members] == ["### Flow\noriginal", ""]


def test_audit_distinguishes_selected_version_from_current_catalog(workspace):
    skill = workspace.create_skill({"name": "Cash flow", "instructions": "first version"})
    task = workspace.create_task(_task_payload(
        "research", subject={"stock": "600519"}, config={"strategyVersionId": 1},
        capabilities=_empty_bindings(skillIds=[skill["id"]], toolIds=["run_stock_research"]),
    ))
    current = workspace.update_skill(skill["id"], {"instructions": "revised"})
    with patch("src.services.workspace_service._WORKERS"):
        audit = workspace.create_run(task["id"])["taskSnapshot"]["capabilitySnapshot"]
    assert audit["skills"] == [{"id": skill["id"], "version": skill["version"]}]
    assert audit["catalogSkills"] == [{"id": skill["id"], "version": current["version"], "enabled": True}]


def test_disabling_queued_ordinary_method_prevents_call(workspace):
    skill = workspace.create_skill({"name": "Flow", "instructions": "original"})
    task = workspace.create_task(_task_payload(
        "market_analysis", capabilities=_empty_bindings(skillIds=[skill["id"]]),
    ))
    with patch("src.services.workspace_service._WORKERS") as workers:
        run = workspace.create_run(task["id"])
        execute, *args = workers.submit.call_args.args
        workspace.update_skill(skill["id"], {"enabled": False})
        with patch.object(workspace, "_call_agent") as agent:
            execute(*args)
    agent.assert_not_called()
    assert workspace.get_run(run["id"])["errorCode"] == "capability_binding_invalid"
