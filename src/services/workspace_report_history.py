"""Non-destructive grouping of legacy tool reports with their invoking runs."""

from collections import OrderedDict
import json
import re
from threading import Lock
from weakref import WeakKeyDictionary

from sqlalchemy import select

from data_provider.base import normalize_stock_code
from src.storage import WorkspaceArtifactRecord as Artifact


# Increase when the interpretation of a persisted outcome or reference changes.
LISTING_VERSION = 1

# Old databases remain read-only when browsing. Keep only outcome and link
# metadata, scoped to the actual database object and never to a request ID.
_legacy = WeakKeyDictionary()
_lock = Lock()


def _legacy_entry(database, row, projection=None):
    key = (row.id, row.updated_at, row.status)
    with _lock:
        cache = _legacy.setdefault(database, OrderedDict())
        if projection is not None:
            cache[key] = projection
            if len(cache) > 512:
                cache.popitem(last=False)
        entry = cache.get(key)
        if entry is not None:
            cache.move_to_end(key)
        return entry


def run_listing(workspace, session, rows):
    """Hydrate only older results that don't yet have compact history metadata."""
    from src.services.workspace_service import _load

    cached, missing, grouped = {}, set(), {}
    for row in rows:
        if row.status in {"queued", "running"}:
            continue
        summary = _load(row.result_summary_json, {})
        entry = summary.get("_listing") if isinstance(summary, dict) else None
        if not valid_projection(entry, row.status):
            entry = _legacy_entry(workspace.db, row)
        if entry is None:
            missing.add(row.id)
        else:
            cached[row.id] = entry
    if missing:
        for artifact in session.scalars(select(Artifact).where(Artifact.run_id.in_(missing))
                                        .order_by(Artifact.created_at)):
            grouped.setdefault(artifact.run_id, []).append(artifact)
    items = []
    for row in rows:
        item = workspace._run_item(row, None, grouped.get(row.id, []), cached.get(row.id))
        if row.id in missing:
            cached[row.id] = _legacy_entry(workspace.db, row, listing_projection(item))
        item["artifacts"] = []
        items.append(item)
    annotate_report_history(items, {key: entry["references"] for key, entry in cached.items()})
    return items


def report_references(source: dict) -> list[str]:
    if source["status"] in {"queued", "running"} or source["triggerType"] == "agent_tool":
        return []
    if any(a.get("type") in {"ResearchReport", "CandidateList"}
           and isinstance(a.get("content"), dict) and a["content"].get("status") == "success"
           and isinstance(a["content"].get("result"), dict) for a in source["artifacts"]):
        return []
    references = set()
    for artifact in source["artifacts"]:
        references.update(re.findall(r"/runs/([a-f0-9]{32})(?![a-f0-9])",
                                     (artifact.get("text") or "") + json.dumps(artifact.get("content"), ensure_ascii=False)))
    return sorted(references)


def listing_projection(item):
    return {"version": LISTING_VERSION, "status": item["status"], "outcome": dict(item["outcome"]),
            "references": report_references(item)}


def valid_projection(value, status):
    if not isinstance(value, dict) or value.get("version") != LISTING_VERSION or value.get("status") != status:
        return False
    outcome, references = value.get("outcome"), value.get("references")
    return (isinstance(outcome, dict) and isinstance(outcome.get("status"), str)
            and isinstance(outcome.get("message"), str)
            and isinstance(references, list) and all(isinstance(ref, str) for ref in references))


def annotate_report_history(items: list[dict], cached_references=None) -> None:
    """Link only exact references to matching tool reports created during a run.

    Never merge by company name or proximity alone. Ambiguous/multi-report runs
    remain independent. The run ledger and stored artifacts are unchanged.
    """
    by_id = {item["id"]: item for item in items}
    for source in items:
        references = (cached_references or {}).get(source["id"])
        if references is None:
            references = report_references(source)
        matches = []
        for run_id in references:
            target = by_id.get(run_id)
            if not target or target["triggerType"] != "agent_tool" or target["kind"] != source["kind"]:
                continue
            if target.get("outcome", {}).get("status") not in {"produced", "empty"}:
                continue
            original, formal = source["taskSnapshot"], target["taskSnapshot"]
            if original.get("market") != formal.get("market"):
                continue
            start, end = source.get("startedAt") or source["createdAt"], source.get("completedAt")
            if not end or not start <= target["createdAt"] <= end:
                continue
            if source["kind"] == "research":
                left = original.get("subject", {}).get("stock")
                right = formal.get("subject", {}).get("stock")
                if not left or not right or normalize_stock_code(left) != normalize_stock_code(right):
                    continue
            matches.append(target)
        if len(matches) == 1:
            target = matches[0]
            source["primaryReportRunId"] = target["id"]
            target.setdefault("relatedRunIds", []).append(source["id"])
            target.setdefault("reportTitle", source["taskSnapshot"].get("name"))
