from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.realtime_bus import project_room, publish_realtime_event, research_room
from app.core.time import utc_now
from app.domain.collaboration import CollaboratorRole
from app.domain.research import (
    ResearchProgressStage,
    ResearchProgressStepStatus,
    ResearchStatus,
)
from app.domain.states import ProjectStatus
from app.domain.documents import DocumentStatus
from app.models.collaboration import ResearchMember
from app.models.document import Document
from app.models.job import BackgroundJob
from app.models.report import Source
from app.models.research import Research
from app.schemas.research import (
    ResearchCreate,
    ResearchProgressResponse,
    ResearchProgressStep,
    ResearchUpdate,
)
from app.services.collaboration.access import (
    accessible_project_ids_select,
    actor_for_user,
    require_project_access,
    require_research_access,
)
from app.services.collaboration.service import attach_research_collab_metadata
from app.services.research.titles import (
    FALLBACK_TITLE_MAX_LENGTH,
    build_fallback_title,
    is_auto_generated_title,
    legacy_fallback_title,
    normalize_short_title,
)


def broadcast_research_event(
    session: Session,
    record: Research,
    event_type: str,
    *,
    actor_id: UUID | None = None,
) -> None:
    rooms = [research_room(record.id)]
    if record.project_id is not None:
        rooms.append(project_room(record.project_id))
    publish_realtime_event(
        rooms,
        event_type,
        {
            "researchId": str(record.id),
            "projectId": str(record.project_id) if record.project_id else None,
            "title": record.title,
            "question": record.question,
            "status": str(record.status.value),
            "progressStage": record.progress_stage.value if record.progress_stage else None,
            "version": record.version,
            "updatedAt": record.updated_at.isoformat(),
        },
        actor=actor_for_user(session, actor_id),
    )

PROGRESS_STAGES: tuple[tuple[ResearchProgressStage, str], ...] = (
    (ResearchProgressStage.PLANNING, "Planning research"),
    (ResearchProgressStage.SEARCHING_SOURCES, "Searching sources"),
    (
        ResearchProgressStage.FINDING_DOCUMENTS,
        "Finding relevant files",
    ),
    (ResearchProgressStage.REVIEWING_EVIDENCE, "Reviewing evidence"),
    (ResearchProgressStage.BUILDING_SYNTHESIS, "Building synthesis"),
)
# Runs that find their own sources online use these titles instead.
DISCOVERY_STAGE_TITLES: dict[ResearchProgressStage, str] = {
    ResearchProgressStage.SEARCHING_SOURCES: "Finding sources",
    ResearchProgressStage.FINDING_DOCUMENTS: "Reading the sources found",
}
PROJECT_STATUS_STAGE_MAP: dict[ProjectStatus, ResearchProgressStage] = {
    ProjectStatus.PAPERS_DISCOVERED: ResearchProgressStage.SEARCHING_SOURCES,
    ProjectStatus.PAPERS_SELECTED: ResearchProgressStage.FINDING_DOCUMENTS,
    ProjectStatus.PROCESSING: ResearchProgressStage.FINDING_DOCUMENTS,
    ProjectStatus.RESEARCH_READY: ResearchProgressStage.REVIEWING_EVIDENCE,
    ProjectStatus.ANALYZING: ResearchProgressStage.REVIEWING_EVIDENCE,
    ProjectStatus.REVIEW_READY: ResearchProgressStage.BUILDING_SYNTHESIS,
    ProjectStatus.REPORT_READY: ResearchProgressStage.BUILDING_SYNTHESIS,
}


def _commit(session: Session) -> None:
    try:
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise AppError(
            "The research record could not be saved",
            status_code=500,
            code="research_persistence_error",
        ) from exc


def create_research(session: Session, payload: ResearchCreate, user_id: UUID | None = None) -> Research:
    if payload.project_id is not None:
        if user_id is None:
            raise AppError(
                "A project-scoped research run requires an authenticated user",
                status_code=422,
                code="research_project_user_required",
            )
        require_project_access(
            session,
            payload.project_id,
            user_id,
            min_role=CollaboratorRole.EDITOR,
        )
    attached = _documents_to_attach(session, payload, user_id)
    research = Research(
        user_id=user_id,
        project_id=payload.project_id,
        question=payload.question,
        title=payload.title or build_fallback_title(payload.question),
        domain=payload.domain,
        research_depth=payload.research_depth,
        status=ResearchStatus.DRAFT,
        project_status=ProjectStatus.DRAFT,
    )
    if attached is not None:
        research.documents_scoped = True
        research.attached_documents = attached
    session.add(research)
    _commit(session)
    session.refresh(research)
    attach_research_collab_metadata(session, [research], user_id)
    return research


MAX_ATTACHED_DOCUMENTS = 100


def _documents_to_attach(
    session: Session, payload: ResearchCreate, user_id: UUID | None
) -> list[Document] | None:
    """Check the documents picked for a new run and return them.

    ``None`` means no list was sent, so the run is not limited to chosen
    documents. Documents that don't exist, belong to someone else, or sit
    outside the run's project get the same 404, so nothing leaks.
    """
    if payload.document_ids is None:
        return None
    wanted = list(dict.fromkeys(payload.document_ids))
    if not wanted:
        if payload.project_id is not None:
            # A project run with nothing picked uses the whole project.
            return None
        raise AppError(
            "Upload or pick a document first",
            status_code=422,
            code="research_documents_required",
        )
    if user_id is None:
        raise AppError(
            "Choosing documents requires an authenticated user",
            status_code=422,
            code="research_documents_user_required",
        )
    if len(wanted) > MAX_ATTACHED_DOCUMENTS:
        raise AppError(
            f"Pick at most {MAX_ATTACHED_DOCUMENTS} documents",
            status_code=422,
            code="research_documents_too_many",
        )
    filters = [Document.id.in_(wanted)]
    if payload.project_id is not None:
        filters.append(Document.project_id == payload.project_id)
    else:
        accessible_projects = accessible_project_ids_select(user_id, include_archived=False)
        filters.append(
            or_(
                Document.user_id == user_id,
                Document.project_id.in_(accessible_projects),
            )
        )
    found = {document.id: document for document in session.scalars(select(Document).where(*filters))}
    if len(found) != len(wanted):
        raise AppError("Document not found", status_code=404, code="document_not_found")
    return [found[document_id] for document_id in wanted]


def list_research(
    session: Session,
    *,
    search: str | None,
    domain: str | None,
    status: ResearchStatus | None,
    limit: int,
    offset: int,
    include_archived: bool,
    user_id: UUID | None = None,
    project_id: UUID | None = None,
) -> tuple[list[Research], int]:
    filters = []
    if project_id is not None:
        if user_id is None:
            raise AppError(
                "A project-scoped research list requires an authenticated user",
                status_code=422,
                code="research_project_user_required",
            )
        require_project_access(
            session, project_id, user_id, min_role=CollaboratorRole.VIEWER
        )
        filters.append(Research.project_id == project_id)
    elif user_id is not None:
        direct_research = select(ResearchMember.research_id).where(
            ResearchMember.user_id == user_id
        )
        accessible_projects = accessible_project_ids_select(
            user_id, include_archived=True
        )
        filters.append(
            or_(
                Research.user_id == user_id,
                Research.id.in_(direct_research),
                Research.project_id.in_(accessible_projects),
            )
        )
    normalized_search = search.strip() if search else None
    normalized_domain = domain.strip() if domain else None

    if not include_archived:
        filters.append(Research.archived_at.is_(None))
    if normalized_search:
        filters.append(
            or_(
                Research.title.icontains(normalized_search, autoescape=True),
                Research.question.icontains(normalized_search, autoescape=True),
            )
        )
    if normalized_domain:
        filters.append(func.lower(Research.domain) == normalized_domain.lower())
    if status is not None:
        filters.append(Research.status == status)

    total = session.scalar(
        select(func.count()).select_from(Research).where(*filters)
    )
    statement = (
        select(Research)
        .where(*filters)
        .order_by(Research.updated_at.desc(), Research.id.desc())
        .limit(limit)
        .offset(offset)
    )
    items = list(session.scalars(statement).all())
    attach_research_collab_metadata(session, items, user_id)
    return items, total or 0


def get_research(
    session: Session,
    research_id: UUID,
    user_id: UUID | None = None,
    *,
    min_role: CollaboratorRole = CollaboratorRole.VIEWER,
    include_archived: bool = False,
) -> Research:
    record, _ = require_research_access(
        session,
        research_id,
        user_id,
        min_role=min_role,
        include_archived=include_archived,
    )
    return record


def map_project_status(
    project_status: ProjectStatus,
    *,
    started: bool,
    current_stage: ResearchProgressStage | None,
) -> tuple[ResearchStatus, ResearchProgressStage | None]:
    """Map one internal workflow milestone to its stable public progress state."""
    if project_status == ProjectStatus.DRAFT:
        if started:
            return ResearchStatus.RESEARCHING, ResearchProgressStage.PLANNING
        return ResearchStatus.DRAFT, None
    if project_status == ProjectStatus.PROCESSING_FAILED:
        return ResearchStatus.FAILED, current_stage
    if project_status == ProjectStatus.REPORT_READY:
        return ResearchStatus.COMPLETED, ResearchProgressStage.BUILDING_SYNTHESIS
    return ResearchStatus.RESEARCHING, PROJECT_STATUS_STAGE_MAP[project_status]


def _stage_index(stage: ResearchProgressStage | None) -> int | None:
    if stage is None:
        return None
    for index, (candidate, _title) in enumerate(PROGRESS_STAGES):
        if candidate == stage:
            return index
    return None


def _step_status(
    index: int,
    current_index: int | None,
    *,
    completed: bool,
    failed: bool,
    active: bool,
) -> ResearchProgressStepStatus:
    if completed:
        return ResearchProgressStepStatus.COMPLETED
    if current_index is None or index > current_index:
        return ResearchProgressStepStatus.PENDING
    if index < current_index:
        return ResearchProgressStepStatus.COMPLETED
    if failed:
        return ResearchProgressStepStatus.FAILED
    if active:
        return ResearchProgressStepStatus.ACTIVE
    return ResearchProgressStepStatus.PENDING


def _build_progress_steps(research: Research) -> list[ResearchProgressStep]:
    current_index = _stage_index(research.progress_stage)
    completed = research.project_status == ProjectStatus.REPORT_READY
    failed = research.project_status == ProjectStatus.PROCESSING_FAILED
    active = research.status == ResearchStatus.RESEARCHING

    steps = []
    titles = DISCOVERY_STAGE_TITLES if research.discovery_scope else {}
    for index, (stage, title) in enumerate(PROGRESS_STAGES):
        steps.append(
            ResearchProgressStep(
                id=stage,
                title=titles.get(stage, title),
                status=_step_status(
                    index,
                    current_index,
                    completed=completed,
                    failed=failed,
                    active=active,
                ),
            )
        )
    return steps


def get_research_progress(
    session: Session,
    research_id: UUID,
    user_id: UUID | None = None,
) -> ResearchProgressResponse:
    research, my_role = require_research_access(
        session,
        research_id,
        user_id,
        min_role=CollaboratorRole.VIEWER,
    )
    current_step_index = _stage_index(research.progress_stage)
    documents_ready, documents_preparing = _document_readiness(session, research)
    failure_reason = (
        _failure_reason(session, research, documents_ready)
        if research.status == ResearchStatus.FAILED
        else None
    )
    return ResearchProgressResponse(
        id=research.id,
        project_id=research.project_id,
        question=research.question,
        status=research.status,
        research_depth=research.research_depth,
        current_stage=research.progress_stage,
        current_step_index=current_step_index,
        steps=_build_progress_steps(research),
        sources_discovered=research.sources_discovered,
        sources_reviewed=research.sources_reviewed,
        documents_found=research.documents_found,
        started_at=research.started_at,
        stage_started_at=research.stage_started_at,
        updated_at=research.updated_at,
        completed_at=research.completed_at,
        failed_at=research.failed_at,
        failure_reason=failure_reason,
        failure_provider=research.failure_provider if failure_reason else None,
        failure_model=research.failure_model if failure_reason else None,
        failure_type=_safe_failure_type(research.failure_type) if failure_reason else None,
        documents_ready=documents_ready,
        documents_preparing=documents_preparing,
        auto_discover=bool(research.discovery_scope),
        my_role=my_role,
    )


def _document_readiness(session: Session, research: Research) -> tuple[int, int]:
    """Count ready and still-processing documents in the run's scope."""
    if research.documents_scoped:
        filters = [Document.id.in_(research.document_ids)]
    elif research.project_id is not None:
        filters = [Document.project_id == research.project_id]
    elif research.user_id is not None:
        filters = [Document.user_id == research.user_id]
    else:
        return 0, 0
    counts = dict(
        session.execute(
            select(Document.status, func.count(Document.id))
            .where(*filters)
            .group_by(Document.status)
        ).all()
    )
    ready = int(counts.get(DocumentStatus.INDEXED, 0))
    preparing = int(counts.get(DocumentStatus.UPLOADED, 0)) + int(
        counts.get(DocumentStatus.PROCESSING, 0)
    )
    return ready, preparing


# Error codes from the pipeline mapped to the few reasons the UI explains.
_FAILURE_REASONS = {
    "paused_by_user": "paused",
    "generation_unavailable": "model_unavailable",
    "generation_invalid_request": "model_unavailable",
    "generation_timeout": "model_unavailable",
    "generation_empty_response": "model_unavailable",
    "daily_model_quota_exceeded": "quota_reached",
    "no_discoverable_sources": "no_discoverable_sources",
    "discovery_disabled": "discovery_disabled",
}

_FAILURE_TYPES = {"quota", "auth", "timeout", "unavailable", "other"}


def _safe_failure_type(value: str | None) -> str | None:
    if not value:
        return None
    return value if value in _FAILURE_TYPES else "other"


def _failure_reason(session: Session, research: Research, documents_ready: int) -> str:
    last_error = session.scalar(
        select(BackgroundJob.last_error)
        .where(BackgroundJob.target_id == research.id, BackgroundJob.last_error.is_not(None))
        .order_by(BackgroundJob.updated_at.desc())
        .limit(1)
    )
    if last_error:
        code = last_error.split(":", 1)[0].strip()
        if code in _FAILURE_REASONS:
            return _FAILURE_REASONS[code]
    if research.failure_type:
        return "model_unavailable"
    if documents_ready == 0:
        return "no_ready_documents"
    return "unexpected"


def pause_research(
    session: Session,
    research_id: UUID,
    user_id: UUID,
) -> Research:
    """Pause an active research run so the user can edit the question or resume."""
    from app.services.jobs import queue as job_queue
    from app.services.observability.usage import release_research_shared_quota

    research = get_research(
        session, research_id, user_id, min_role=CollaboratorRole.EDITOR
    )
    if research.status not in (ResearchStatus.DRAFT, ResearchStatus.RESEARCHING):
        raise AppError(
            "Only active research runs can be paused",
            status_code=409,
            code="research_not_pausable",
        )
    job_queue.cancel_jobs(
        session,
        job_queue.RUN_RESEARCH,
        research.id,
        reason="paused_by_user",
        commit=False,
    )
    release_research_shared_quota(session, research.id, commit=False)
    timestamp = utc_now()
    research.status = ResearchStatus.FAILED
    research.project_status = ProjectStatus.PROCESSING_FAILED
    research.failed_at = timestamp
    research.failure_provider = None
    research.failure_model = None
    research.failure_type = None
    research.updated_at = timestamp
    _commit(session)
    session.refresh(research)
    attach_research_collab_metadata(session, [research], user_id)
    broadcast_research_event(session, research, "research.failed", actor_id=user_id)
    return research


def restart_research(session: Session, research_id: UUID, *, commit: bool = True) -> Research:
    """Put a failed run back to the start so it can be run again in place."""
    research = get_research(session, research_id)
    if research.status != ResearchStatus.FAILED:
        raise AppError(
            "Only research that stopped before finishing can be run again",
            status_code=409,
            code="research_not_retryable",
        )
    timestamp = utc_now()
    research.status = ResearchStatus.RESEARCHING
    research.project_status = ProjectStatus.DRAFT
    research.progress_stage = ResearchProgressStage.PLANNING
    research.sources_discovered = 0
    research.sources_reviewed = 0
    research.documents_found = 0
    research.started_at = timestamp
    research.stage_started_at = timestamp
    research.completed_at = None
    research.failed_at = None
    research.updated_at = timestamp
    if commit:
        _commit(session)
        session.refresh(research)
        broadcast_research_event(session, research, "research.started")
    else:
        session.flush()
    return research


def start_research(session: Session, research_id: UUID) -> Research:
    """Start progress for trusted internal callers without executing research."""
    research = get_research(session, research_id)
    if research.started_at is not None or research.status != ResearchStatus.DRAFT:
        raise AppError(
            "Research has already started",
            status_code=409,
            code="research_already_started",
        )

    timestamp = utc_now()
    summary_status, progress_stage = map_project_status(
        ProjectStatus.DRAFT,
        started=True,
        current_stage=research.progress_stage,
    )
    research.status = summary_status
    research.project_status = ProjectStatus.DRAFT
    research.progress_stage = progress_stage
    research.sources_discovered = 0
    research.sources_reviewed = 0
    research.documents_found = 0
    research.started_at = timestamp
    research.stage_started_at = timestamp
    research.completed_at = None
    research.failed_at = None
    research.updated_at = timestamp
    _commit(session)
    session.refresh(research)
    broadcast_research_event(session, research, "research.started", actor_id=research.user_id)
    return research


def update_research_lifecycle(
    session: Session,
    research_id: UUID,
    project_status: ProjectStatus,
) -> Research:
    """Apply a trusted internal workflow milestone to persisted progress."""
    research = get_research(session, research_id)
    if research.started_at is None:
        raise AppError(
            "Research progress has not started",
            status_code=409,
            code="research_not_started",
        )

    timestamp = utc_now()
    summary_status, progress_stage = map_project_status(
        project_status,
        started=True,
        current_stage=research.progress_stage,
    )
    if progress_stage != research.progress_stage:
        research.stage_started_at = timestamp

    research.status = summary_status
    research.project_status = project_status
    research.progress_stage = progress_stage
    research.completed_at = (
        timestamp if project_status == ProjectStatus.REPORT_READY else None
    )
    research.failed_at = (
        timestamp if project_status == ProjectStatus.PROCESSING_FAILED else None
    )
    research.updated_at = timestamp
    _commit(session)
    session.refresh(research)
    event_type = (
        "research.completed"
        if project_status == ProjectStatus.REPORT_READY
        else (
            "research.failed"
            if project_status == ProjectStatus.PROCESSING_FAILED
            else "research.progress"
        )
    )
    broadcast_research_event(session, research, event_type)
    return research


def update_progress_counts(
    session: Session,
    research_id: UUID,
    *,
    sources_discovered: int | None = None,
    sources_reviewed: int | None = None,
    documents_found: int | None = None,
) -> Research:
    """Persist factual counters supplied by trusted internal callers."""
    research = get_research(session, research_id)
    if all(
        value is None
        for value in (sources_discovered, sources_reviewed, documents_found)
    ):
        raise AppError(
            "At least one progress count must be provided",
            status_code=422,
            code="invalid_research_progress_counts",
        )

    next_sources_discovered = (
        research.sources_discovered
        if sources_discovered is None
        else sources_discovered
    )
    next_sources_reviewed = (
        research.sources_reviewed if sources_reviewed is None else sources_reviewed
    )
    next_documents_found = (
        research.documents_found if documents_found is None else documents_found
    )
    if (
        next_sources_discovered < 0
        or next_sources_reviewed < 0
        or next_documents_found < 0
        or next_sources_reviewed > next_sources_discovered
    ):
        raise AppError(
            "Research progress counts are invalid",
            status_code=422,
            code="invalid_research_progress_counts",
        )

    research.sources_discovered = next_sources_discovered
    research.sources_reviewed = next_sources_reviewed
    research.documents_found = next_documents_found
    research.updated_at = utc_now()
    _commit(session)
    session.refresh(research)
    return research


def advance_research_progress(
    session: Session,
    research_id: UUID,
    *,
    project_status: ProjectStatus | None = None,
    sources_discovered: int | None = None,
    sources_reviewed: int | None = None,
    documents_found: int | None = None,
    commit: bool = True,
) -> Research:
    """Atomically apply progress counters and/or lifecycle stage in a single transaction."""
    research = get_research(session, research_id)
    timestamp = utc_now()

    if any(value is not None for value in (sources_discovered, sources_reviewed, documents_found)):
        next_sources_discovered = (
            research.sources_discovered
            if sources_discovered is None
            else sources_discovered
        )
        next_sources_reviewed = (
            research.sources_reviewed if sources_reviewed is None else sources_reviewed
        )
        next_documents_found = (
            research.documents_found if documents_found is None else documents_found
        )
        if (
            next_sources_discovered < 0
            or next_sources_reviewed < 0
            or next_documents_found < 0
            or next_sources_reviewed > next_sources_discovered
        ):
            raise AppError(
                "Research progress counts are invalid",
                status_code=422,
                code="invalid_research_progress_counts",
            )
        research.sources_discovered = next_sources_discovered
        research.sources_reviewed = next_sources_reviewed
        research.documents_found = next_documents_found

    if project_status is not None:
        if research.started_at is None:
            raise AppError(
                "Research progress has not started",
                status_code=409,
                code="research_not_started",
            )
        summary_status, progress_stage = map_project_status(
            project_status,
            started=True,
            current_stage=research.progress_stage,
        )
        if progress_stage != research.progress_stage:
            research.stage_started_at = timestamp
        research.status = summary_status
        research.project_status = project_status
        research.progress_stage = progress_stage
        research.completed_at = (
            timestamp if project_status == ProjectStatus.REPORT_READY else None
        )
        research.failed_at = (
            timestamp if project_status == ProjectStatus.PROCESSING_FAILED else None
        )

    research.updated_at = timestamp
    if commit:
        _commit(session)
        session.refresh(research)
        event_type = (
            "research.completed"
            if project_status == ProjectStatus.REPORT_READY
            else (
                "research.failed"
                if project_status == ProjectStatus.PROCESSING_FAILED
                else "research.progress"
            )
        )
        broadcast_research_event(session, research, event_type)
    else:
        session.flush()
    return research


def mark_research_completed(session: Session, research_id: UUID) -> Research:
    return update_research_lifecycle(session, research_id, ProjectStatus.REPORT_READY)


def mark_research_failed(session: Session, research_id: UUID) -> Research:
    return update_research_lifecycle(
        session,
        research_id,
        ProjectStatus.PROCESSING_FAILED,
    )


def update_research(
    session: Session,
    research_id: UUID,
    payload: ResearchUpdate,
    user_id: UUID | None = None,
) -> Research:
    research = get_research(
        session, research_id, user_id, min_role=CollaboratorRole.EDITOR
    )
    if payload.version is not None and payload.version != research.version:
        raise AppError(
            "This research chat was updated by a collaborator. Refresh to see the latest version.",
            status_code=409,
            code="version_conflict",
            details={
                "currentVersion": research.version,
                "title": research.title,
                "question": research.question,
            },
        )
    updates = payload.model_dump(exclude_unset=True, exclude={"version"})
    for field, value in updates.items():
        setattr(research, field, value)
    if "title" in updates and research.report is not None:
        research.report.title = research.title
    research.version += 1
    research.updated_at = utc_now()

    _commit(session)
    session.refresh(research)
    attach_research_collab_metadata(session, [research], user_id)
    broadcast_research_event(session, research, "research.updated", actor_id=user_id)
    return research


def archive_research(session: Session, research_id: UUID, user_id: UUID | None = None) -> None:
    research = get_research(
        session, research_id, user_id, min_role=CollaboratorRole.OWNER
    )
    archived_at = utc_now()
    research.archived_at = archived_at
    research.version += 1
    research.updated_at = archived_at
    _commit(session)
    broadcast_research_event(session, research, "research.archived", actor_id=user_id)


def restore_research(session: Session, research_id: UUID, user_id: UUID | None = None) -> Research:
    """Bring back a deleted research run. Deleting only hides it, so undo is safe."""
    research = get_research(
        session,
        research_id,
        user_id,
        min_role=CollaboratorRole.OWNER,
        include_archived=True,
    )
    if research.archived_at is not None:
        research.archived_at = None
        research.version += 1
        research.updated_at = utc_now()
        _commit(session)
        session.refresh(research)
        broadcast_research_event(session, research, "research.restored", actor_id=user_id)
    attach_research_collab_metadata(session, [research], user_id)
    return research


def attach_source_counts(session: Session, records: list[Research]) -> list[Research]:
    """Fill the response-only ``source_count`` with one grouped query."""
    if not records:
        return records
    counts = dict(
        session.execute(
            select(Source.research_id, func.count(Source.id))
            .where(Source.research_id.in_([record.id for record in records]))
            .group_by(Source.research_id)
        ).all()
    )
    for record in records:
        record.source_count = int(counts.get(record.id, 0))  # type: ignore[attr-defined]
    return records
