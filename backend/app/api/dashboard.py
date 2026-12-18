from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from backend.app.core.database import Database
from backend.app.core.security import Caller, Identity
from backend.app.models import AuditEvent
from backend.app.schemas.dashboard import (
    AgentKind, AuditFilters, AuditPage, AuditPageFilters, AuditRead, DashboardFilters, DashboardSummary,
    ReportKind, TraceId,
)
from backend.app.schemas.policies import Identifier
from backend.app.services.dashboard import (
    AGENT_KIND, PROTECTED_OUTCOMES, audit_query, csv_events, event_detail, filtered_audit, page_events, report_query,
    require_audit_reader, summary, trace_events, transaction_scope,
)


router = APIRouter()


def reader(tenant_id: Identifier, caller: Caller) -> Identity:
    return require_audit_reader(tenant_id, caller)


Reader = Annotated[Identity, Depends(reader)]


@router.get("/dashboard/summary", tags=["dashboard"])
def overview(tenant_id: Identifier, caller: Reader, db: Database,
             filters: Annotated[DashboardFilters, Query()]) -> DashboardSummary:
    return summary(db, tenant_id, caller, filters)


@router.get("/dashboard/activity", tags=["dashboard"])
def activity(tenant_id: Identifier, caller: Reader, db: Database,
             filters: Annotated[AuditPageFilters, Query()]) -> AuditPage:
    query = filtered_audit(tenant_id, caller, filters).where(
        AuditEvent.outcome.in_(PROTECTED_OUTCOMES), AGENT_KIND.is_not(None),
    )
    return page_events(db, query, caller, filters)


@router.get("/audit/events", tags=["audit"])
def audit_events(tenant_id: Identifier, caller: Reader, db: Database,
                 filters: Annotated[AuditPageFilters, Query()]) -> AuditPage:
    return page_events(db, filtered_audit(tenant_id, caller, filters), caller, filters)


@router.get("/audit/events/{event_id}", tags=["audit"])
def audit_event(tenant_id: Identifier, event_id: UUID, caller: Reader, db: Database) -> AuditRead:
    query = audit_query(tenant_id, caller, DashboardFilters()).where(AuditEvent.id == event_id)
    return event_detail(db, query, caller)


@router.get("/audit/traces/{trace_id}", tags=["audit"])
def audit_trace(tenant_id: Identifier, trace_id: TraceId, caller: Reader, db: Database) -> list[AuditRead]:
    query = audit_query(tenant_id, caller, DashboardFilters()).where(AuditEvent.trace_id == trace_id)
    return trace_events(db, query, caller)


@router.get("/audit/timeline/{kind}/{entity_id}", tags=["audit"])
def audit_timeline(tenant_id: Identifier, kind: AgentKind, entity_id: UUID, caller: Reader, db: Database,
                   filters: Annotated[AuditPageFilters, Query()]) -> AuditPage:
    scope = transaction_scope(db, tenant_id, caller, kind, entity_id)
    query = filtered_audit(tenant_id, caller, filters).where(scope)
    return page_events(db, query, caller, filters, chronological=True)


@router.get("/reports/{report}", tags=["reports"], response_class=StreamingResponse,
            responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}})
def export_report(tenant_id: Identifier, report: ReportKind, caller: Reader, db: Database,
                  filters: Annotated[AuditFilters, Query()]) -> StreamingResponse:
    query = report_query(tenant_id, caller, report, filters)
    rows = db.execute(query.execution_options(yield_per=200))
    return StreamingResponse(csv_events(rows, caller), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{report}.csv"',
        "Cache-Control": "no-store",
    })
