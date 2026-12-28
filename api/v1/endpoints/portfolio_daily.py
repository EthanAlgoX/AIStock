"""Authenticated account-local fact briefs and fill confirmations."""
from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import BaseModel, Field, StrictBool

from api.v1.errors import api_error
from src.services.portfolio_daily_service import PortfolioDailyService
from src.services.portfolio_service import PortfolioBusyError, PortfolioConflictError, PortfolioOversellError
from src.services.portfolio_trade_draft_service import PortfolioTradeDraftService

router = APIRouter(prefix="/accounts/{account_id}")
AccountId = Annotated[int, Path(gt=0)]


class DailyPlanRequest(BaseModel):
    model_config = {"extra": "forbid"}
    enabled: StrictBool
    notify: StrictBool
    run_at: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    revision: int = Field(ge=0, strict=True)


class FillRequest(BaseModel):
    model_config = {"extra": "forbid"}
    text: str = Field(min_length=1, max_length=240)


class ConfirmRequest(BaseModel):
    model_config = {"extra": "forbid"}
    confirmed: StrictBool


def _call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except PortfolioOversellError as exc:
        # Preserve the draft endpoint's conflict code for existing consumers.
        raise api_error(409, "portfolio_conflict", str(exc),
                        detail={"error": "portfolio_oversell", **exc.as_detail()}) from exc
    except (PortfolioConflictError, PortfolioBusyError) as exc:
        raise api_error(409, "portfolio_conflict", str(exc)) from exc
    except ValueError as exc:
        raise api_error(422, "portfolio_input_invalid", str(exc)) from exc


@router.get("/daily-brief")
def daily_brief(account_id: AccountId):
    return _call(PortfolioDailyService().view, account_id)


@router.put("/daily-plan")
def update_plan(account_id: AccountId, request: DailyPlanRequest):
    return _call(PortfolioDailyService().configure, account_id, **request.model_dump())


@router.post("/trade-drafts", status_code=201)
def trade_draft(account_id: AccountId, request: FillRequest):
    return _call(PortfolioTradeDraftService().create, account_id, request.text)


@router.post("/trade-drafts/{draft_id}/confirm")
def confirm_trade(account_id: AccountId, draft_id: str, request: ConfirmRequest):
    if not request.confirmed:
        raise api_error(422, "confirmation_required", "请核实实际成交流水后确认。")
    return _call(PortfolioTradeDraftService().confirm, account_id, draft_id)
