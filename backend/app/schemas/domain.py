"""Request/response models for the whole product API surface."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.core.security import MIN_PASSWORD_LENGTH
from app.schemas.common import (
    ActorRef, CredentialsView, HealthBlock, ORMModel, UserRef,
)
from app.schemas.health import DataHealth

# Deliberately not pydantic's EmailStr: it rejects special-use domains such as
# `.local`, which are exactly what a self-hosted deployment uses. The address is
# an identifier here, not a delivery target, so shape validation is enough.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class _EmailMixin:
    @field_validator("email", check_fields=False)
    @classmethod
    def _validate_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _EMAIL_RE.match(cleaned):
            raise ValueError("That is not a valid email address.")
        return cleaned

# ── auth / workspace ───────────────────────────────────────────────────────


class LoginRequest(_EmailMixin, BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(min_length=1, max_length=200)


class WorkspaceSummary(ORMModel):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str = "Asia/Bangkok"
    status: str = "ACTIVE"
    #: How many people hold a seat in this workspace. Only filled by the
    #: organisation listing, which is the one place the question is asked about
    #: workspaces other than the one being used.
    member_count: int | None = None
    #: True when the reach came from administering the organisation rather than
    #: from a membership row. The UI says so instead of implying somebody was
    #: added to this workspace by hand.
    via_organization: bool = False


class OrganizationSummary(ORMModel):
    id: uuid.UUID
    name: str
    slug: str
    #: The organisation actions the caller holds.
    actions: list[str] = Field(default_factory=list)
    status: str = "ACTIVE"
    workspace_count: int | None = None


class OrganizationUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class OrgMemberInvite(_EmailMixin, BaseModel):
    email: str = Field(max_length=255)
    full_name: str = Field(min_length=1, max_length=255)
    # Same bound as MemberInvite; the route runs `password_problems()`, which
    # is the policy that actually decides.
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=200)
    #: Organisation actions to grant; `template` names one when absent.
    actions: list[str] | None = None
    #: A template name that fills the map when `permissions`/`actions` is absent.
    template: str | None = None


class OrgMemberRoleUpdate(BaseModel):
    """The organisation actions to store; `template` names one instead."""

    actions: list[str] | None = None
    #: A template name that fills the map when `permissions`/`actions` is absent.
    template: str | None = None


class OrgMemberView(ORMModel):
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    actions: list[str] = Field(default_factory=list)
    created_at: datetime


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9][a-z0-9-]*$")
    timezone: str = "Asia/Bangkok"


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class EngineCapabilities(BaseModel):
    """The parts of a pipeline the running engine can honour.

    A field the engine ignores used to be stored and silently dropped, which
    let two pipelines write into one table. Refusing it at the API was the
    fix, but the settings form kept drawing the box -- so typing a prefix and
    pressing save produced a validation error and no way forward. The screen
    has to know before it offers.
    """

    #: `stream_prefix` and `namespace_format`. False on the embedded runner.
    destination_naming: bool = True


class CurrentUser(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str
    locale: str
    is_platform_admin: bool
    workspace: WorkspaceSummary | None = None
    workspaces: list[WorkspaceSummary] = Field(default_factory=list)
    permissions: dict[str, list[str]] = Field(default_factory=dict)
    #: The level naming each module's action set, or `custom` where none does.
    #: Sent so the browser does not keep a second, drifting idea of what `edit`
    #: means -- it had one, and it disagreed with this one.
    levels: dict[str, str] = Field(default_factory=dict)
    #: The organisation the active workspace belongs to.
    organization: OrganizationSummary | None = None
    #: Kept beside `permissions` rather than merged into it: organisation
    #: authority answers a different question from workspace authority, and
    #: merging the two hid which one a screen was actually checking.
    organization_permissions: list[str] = Field(default_factory=list)
    # True for an account created from the bootstrap one-time secret. The FE
    # sends the user straight to the change-password screen; the API refuses
    # everything else regardless of what the FE does.
    password_change_required: bool = False
    #: What the deployment's engine can actually do, for screens that would
    #: otherwise offer a control the API will refuse. Not a permission -- it
    #: does not vary by who is asking -- so it is kept out of `permissions`.
    engine_capabilities: EngineCapabilities = Field(default_factory=lambda: EngineCapabilities())


class WorkspaceSettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    timezone: str | None = None
    allow_save_without_test: bool | None = None
    auto_accept_additive_schema: bool | None = None
    restrict_new_resources: bool | None = None


class MemberView(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    created_at: datetime
    #: What this person may do here: the stored map, as the gate reads it.
    permissions: dict[str, list[str]] = Field(default_factory=dict)
    #: The level naming each module's action set, or `custom` where none does.
    #: Derived here rather than in the browser so one definition of "this is
    #: what `edit` means" serves both.
    levels: dict[str, str] = Field(default_factory=dict)
    #: How this account signs in: `password`, `google`, or `both` once a Google
    #: identity has been linked to an account that also has a password.
    auth_provider: str = "password"


class MemberInvite(_EmailMixin, BaseModel):
    email: str = Field(max_length=255)
    full_name: str = Field(min_length=1, max_length=255)
    #: Optional template name to start from when `permissions` is not sent.
    #: A template name that fills the map when `permissions`/`actions` is absent.
    template: str | None = None
    # The route runs `password_problems()`, which is the real policy. This
    # bound only stops an obviously-too-short value early; it said 8 while the
    # policy said 12, so an invite could set a password the owner of that
    # account would never be allowed to choose for themselves.
    #
    # Optional since Google sign-in arrived: an account for somebody who will
    # sign in with Google needs no password, and inventing one would leave a
    # credential nobody chose sitting in the table. The route refuses to omit
    # it unless Google sign-in is actually configured -- an account with
    # neither is an account nobody can use.
    password: str | None = Field(default=None, min_length=MIN_PASSWORD_LENGTH, max_length=200)
    #: The complete map to store. When absent, `template` fills it.
    permissions: dict[str, list[str] | str] | None = None


class MemberRoleUpdate(BaseModel):
    """The complete permission map to store, or a template that fills it."""

    #: A template name that fills the map when `permissions`/`actions` is absent.
    template: str | None = None
    permissions: dict[str, list[str] | str] | None = None


class WorkspaceHealth(BaseModel):
    """One workspace as the organisation console sees it.

    Deliberately not `WorkspaceSummary` with more fields bolted on: that type
    answers "which workspaces may I open", and is sent to every browser on
    every page load. This one answers "which of them needs somebody today",
    costs several aggregates, and is asked for by one screen.
    """

    id: uuid.UUID
    name: str
    slug: str
    status: str
    #: None where the reader holds no permission to know. The console is
    #: everybody's home now, and a new page is not a reason for a workspace
    #: permission to stop applying -- so a number nobody may see is absent
    #: rather than zero, which would be a different and false claim.
    member_count: int | None = 0
    pipeline_count: int | None = 0
    #: Pipelines whose latest run did not succeed. The number somebody scanning
    #: this page is actually looking for.
    failing_count: int | None = 0
    running_count: int | None = 0
    last_run_at: datetime | None = None
    #: True when the reader holds no membership row here and reaches it only by
    #: administering the organisation.
    via_organization: bool = False


class OrganizationOverview(BaseModel):
    workspaces: list[WorkspaceHealth] = Field(default_factory=list)
    total_workspaces: int = 0
    total_pipelines: int = 0
    total_failing: int = 0
    total_people: int = 0
    #: What this reader may do here, so the interface hides what it must
    #: rather than drawing a tab that answers 403. The backend re-checks every
    #: call regardless; this only keeps the screen honest.
    administers_organization: bool = False
    administers_members: bool = False


class WorkspaceSeat(BaseModel):
    """One cell of the people-by-workspace grid: a workspace and the module
    actions the person holds there."""

    workspace_id: uuid.UUID
    #: The membership row, which is what the seat endpoints address. Sent with
    #: the cell rather than looked up when one changes: the grid is the only
    #: caller, and making it fetch a workspace's whole member list to learn one
    #: id would be a request per cell edited.
    membership_id: uuid.UUID
    permissions: dict[str, list[str]] = Field(default_factory=dict)


class PersonAcrossWorkspaces(BaseModel):
    """One row of the grid: a person, and everywhere they can reach.

    The question no screen could answer before. A workspace's member list shows
    who is in *it*; the organisation's member list shows who is in the
    organisation. Neither says where one person can actually go, which is what
    somebody asks when an employee changes team or leaves.
    """

    user_id: uuid.UUID
    email: str
    full_name: str
    is_active: bool = True
    auth_provider: str = "password"
    #: Organisation actions held, or null when the person has no organisation
    #: row (a workspace seat only).
    org_actions: list[str] | None = None
    #: The organisation membership row, which is what that endpoint addresses.
    #: None alongside a None `org_actions`, and the two always travel together --
    #: sending the user id instead was a patch aimed at a row that does not
    #: exist, answered with "no such member".
    org_membership_id: uuid.UUID | None = None
    seats: list[WorkspaceSeat] = Field(default_factory=list)


class SeatGrant(BaseModel):
    """One workspace and the module actions held in it.

    `permissions` is the seat; `template` names one to fill it from when
    `permissions` is not sent.
    """

    workspace_id: uuid.UUID
    #: A template name that fills the map when `permissions`/`actions` is absent.
    template: str | None = None
    permissions: dict[str, list[str] | str] | None = None


class OrgPersonCreate(_EmailMixin, BaseModel):
    """Somebody joining, and everywhere they join at once.

    One call rather than one per workspace, because onboarding is one decision
    made once -- "Minh is on the marketing team, he needs these three" -- and
    splitting it across three screens is how the third one gets forgotten.
    """

    email: str = Field(max_length=255)
    full_name: str = Field(min_length=1, max_length=255)
    password: str | None = Field(default=None, min_length=MIN_PASSWORD_LENGTH, max_length=200)
    #: Organisation actions to grant. When absent, `org_template` names a template.
    org_actions: list[str] | None = None
    org_template: str | None = None
    seats: list[SeatGrant] = Field(default_factory=list)
    #: Copy every seat this person has instead of listing them by hand. The
    #: most common onboarding sentence is "same as somebody who already does
    #: this job", and typing it out again is where mistakes come from.
    like_user_id: uuid.UUID | None = None


class CopyAccessRequest(BaseModel):
    from_user_id: uuid.UUID
    #: `match` leaves the target holding exactly what the source holds, seats
    #: removed included. `add` only grants. Match is the default because "make
    #: Minh like An" means the same, not a superset.
    mode: str = "match"


class AccessChange(BaseModel):
    """What actually moved, so the interface can report it rather than claim it."""

    workspace_id: uuid.UUID
    workspace_name: str
    action: str


class AccessChangeReport(BaseModel):
    changes: list[AccessChange] = Field(default_factory=list)
    #: Set when the account itself was disabled -- offboarding somebody who
    #: belongs to no other organisation should stop them signing in, and saying
    #: so is the difference between "removed" and "removed, and locked out".
    account_deactivated: bool = False


class OrganizationPeople(BaseModel):
    people: list[PersonAcrossWorkspaces] = Field(default_factory=list)
    #: False for a workspace administrator using the same page: they manage
    #: seats in their own workspaces and have no authority over organisation
    #: roles, so that column is not theirs to edit.
    administers_organization: bool = False
    #: The columns, in the order the grid should render them.
    workspaces: list[WorkspaceSummary] = Field(default_factory=list)


class GoogleLoginRequest(BaseModel):
    #: The ID token Google Identity Services hands the page. Verified against
    #: Google's keys and this deployment's client id on the server -- the
    #: browser is never trusted about who it is.
    credential: str = Field(min_length=1, max_length=8192)


class AuthMethods(BaseModel):
    """What the sign-in page should offer. Public: it is asked before anybody
    has proved who they are, and it says nothing a login form does not."""

    password: bool = True
    google: bool = False
    #: Needed by the browser to initialise Google Identity Services. A client
    #: id is public by design -- the secret half never leaves the server.
    google_client_id: str = ""
    #: Shown under the button so somebody signing in with the wrong account
    #: reads why it was refused before trying three more times.
    google_domains: list[str] = Field(default_factory=list)
    #: What the interface speaks before anybody chooses. On this endpoint
    #: because the sign-in page is the first thing rendered, and it has to be
    #: in the right language too.
    default_locale: str = "en"


# ── connectors ─────────────────────────────────────────────────────────────


class ConnectorView(ORMModel):
    connector_key: str
    display_name: str
    connector_type: str
    category: str
    description: str | None = None
    #: Present only for connectors this product defines. The UI shows it when
    #: the reader has chosen Vietnamese and falls back to `description`.
    description_vi: str | None = None
    icon: str | None = None
    icon_url: str | None = None
    documentation_url: str | None = None
    version: str
    latest_version: str | None = None
    release_stage: str
    support_level: str = "community"
    certification: str
    status: str
    disabled_reason: str | None = None
    supports_oauth: bool
    supports_incremental: bool
    supports_cdc: bool
    supports_namespaces: bool
    supported_destination_sync_modes: list[str] = Field(default_factory=list)
    image_pulled: bool = False
    last_refreshed_at: datetime | None = None
    usage_count: int = 0
    update_available: bool = False
    selectable: bool = True


class ConnectorDetail(ConnectorView):
    spec_schema: dict[str, Any] = Field(default_factory=dict)
    spec_source: str = "BUNDLED"
    # How many tables this connector can read, when that is knowable before a
    # discover. It is for connectors this product defines, because the manifest
    # lists them; for an Airbyte image nobody knows until the connector is run
    # against real credentials, and guessing would be worse than saying nothing.
    stream_count: int | None = None
    #: The tables this connector reads, when they are known without running a
    #: discover. "What will I actually get?" is the question the setup form
    #: cannot answer, and the one people ask before spending a sync finding out.
    stream_names: list[str] = Field(default_factory=list)


# ── sources / destinations ─────────────────────────────────────────────────


class ActorDuplicate(BaseModel):
    """Copying a connection. The name is optional -- left out, the server picks
    the next free `... (n)`, which is what the button does."""

    name: str | None = Field(default=None, max_length=200)


class ActorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    connector_key: str
    description: str | None = Field(default=None, max_length=2000)
    configuration: dict[str, Any] = Field(default_factory=dict)
    credentials: dict[str, Any] = Field(default_factory=dict)
    test_before_save: bool = True
    # Signed proof that this exact configuration already passed a check in the
    # wizard, so saving does not repeat a slow connector run.
    check_token: str | None = None
    # An opaque handle to a completed OAuth consent. The refresh token itself
    # never reaches the browser, so the form sends this instead and the server
    # resolves it into the connector's credentials at save time.
    oauth_grant_id: uuid.UUID | None = None

    @field_validator("name")
    @classmethod
    def _trim(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("A name cannot be empty.")
        return trimmed


class ActorUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    configuration: dict[str, Any] | None = None
    # Omitted => credential unchanged. Present => replace (section 21.3).
    credentials: dict[str, Any] | None = None
    test_before_save: bool = False
    check_token: str | None = None
    version: int | None = None


class ActorTestRequest(BaseModel):
    """Test an unsaved form, or re-test what is stored."""

    connector_key: str | None = None
    configuration: dict[str, Any] | None = None
    credentials: dict[str, Any] | None = None


class ActorTestResult(BaseModel):
    succeeded: bool
    check_token: str | None = None
    message: str | None = None
    error_code: str | None = None
    category: str | None = None
    technical_message: str | None = None
    duration_ms: int | None = None
    tested_at: datetime


class ActorView(ORMModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    connector_key: str
    connector_display_name: str | None = None
    connector_icon: str | None = None
    connector_version: str | None = None
    status: str
    health: HealthBlock
    last_test_at: datetime | None = None
    last_test_result: str
    pipeline_count: int = 0
    owner: UserRef | None = None
    created_at: datetime
    updated_at: datetime
    version: int = 1
    available_actions: list[str] = Field(default_factory=list)
    #: `inherit` or `restricted` (see `app.services.resource_access`).
    access_mode: str = "inherit"
    #: The project the row is filed in, whose grants also apply to it.
    project_id: uuid.UUID | None = None


class ActorDetail(ActorView):
    configuration: dict[str, Any] = Field(default_factory=dict)
    credentials: CredentialsView = Field(default_factory=CredentialsView)
    spec_schema: dict[str, Any] = Field(default_factory=dict)
    active_schema_snapshot_id: uuid.UUID | None = None
    last_discovered_at: datetime | None = None


# ── schema ─────────────────────────────────────────────────────────────────


class StreamCapability(BaseModel):
    name: str
    namespace: str | None = None
    supported_sync_modes: list[str]
    source_defined_cursor: bool = False
    default_cursor_field: list[str] = Field(default_factory=list)
    source_defined_primary_key: list[list[str]] = Field(default_factory=list)
    fields: list[dict[str, Any]] = Field(default_factory=list)
    unsupported_reason: str | None = None


class SchemaSnapshotView(BaseModel):
    id: uuid.UUID
    source_id: uuid.UUID
    discovered_at: datetime
    catalog_hash: str
    stream_count: int
    connector_version: str | None = None
    streams: list[StreamCapability] = Field(default_factory=list)


class SchemaChange(BaseModel):
    kind: Literal["STREAM_ADDED", "STREAM_REMOVED", "FIELD_ADDED", "FIELD_REMOVED",
                  "FIELD_TYPE_CHANGED", "CURSOR_REMOVED", "PRIMARY_KEY_CHANGED"]
    severity: str
    namespace: str | None = None
    stream_name: str
    field_name: str | None = None
    before: str | None = None
    after: str | None = None
    message: str


class SchemaDiffView(BaseModel):
    pipeline_id: uuid.UUID
    from_snapshot_id: uuid.UUID | None
    to_snapshot_id: uuid.UUID | None
    generated_at: datetime
    has_breaking: bool
    added: list[SchemaChange] = Field(default_factory=list)
    removed: list[SchemaChange] = Field(default_factory=list)
    changed: list[SchemaChange] = Field(default_factory=list)


class SchemaApproveRequest(BaseModel):
    snapshot_id: uuid.UUID
    drop_removed_streams: bool = True


# ── pipelines ──────────────────────────────────────────────────────────────


class ScheduleConfig(BaseModel):
    type: Literal["MANUAL", "INTERVAL", "DAILY", "CRON"] = "MANUAL"
    interval_seconds: int | None = None
    time_of_day: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    cron_expression: str | None = None
    timezone: str = "Asia/Bangkok"


class StreamSelection(BaseModel):
    name: str
    namespace: str | None = None
    selected: bool = True
    sync_mode: Literal["full_refresh", "incremental"] = "full_refresh"
    destination_sync_mode: Literal["overwrite", "append", "append_dedup"] = "overwrite"
    cursor_fields: list[str] = Field(default_factory=list)
    primary_key_fields: list[list[str]] = Field(default_factory=list)
    selected_fields: list[str] | None = None


class PipelineCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    source_id: uuid.UUID
    destination_id: uuid.UUID
    schema_snapshot_id: uuid.UUID | None = None
    streams: list[StreamSelection] = Field(default_factory=list)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    overlap_policy: Literal["SKIP_IF_RUNNING", "QUEUE"] = "SKIP_IF_RUNNING"
    namespace_format: str | None = Field(default=None, max_length=120)
    stream_prefix: str | None = Field(default=None, max_length=64)
    run_first_sync: bool = True


class PipelineUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    streams: list[StreamSelection] | None = None
    schedule: ScheduleConfig | None = None
    overlap_policy: Literal["SKIP_IF_RUNNING", "QUEUE"] | None = None
    namespace_format: str | None = Field(default=None, max_length=120)
    stream_prefix: str | None = Field(default=None, max_length=64)
    version: int | None = None


class RunRef(BaseModel):
    id: uuid.UUID
    status: str
    trigger_type: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: float | None = None
    records_synced: int | None = None
    error_category: str | None = None


class PipelineView(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    status: str
    health: HealthBlock
    source: ActorRef
    destination: ActorRef
    schedule: ScheduleConfig
    next_run_at: datetime | None = None
    last_run: RunRef | None = None
    stream_count: int = 0
    owner: UserRef | None = None
    created_at: datetime
    updated_at: datetime
    version: int = 1
    available_actions: list[str] = Field(default_factory=list)
    #: `inherit` or `restricted` (see `app.services.resource_access`).
    access_mode: str = "inherit"
    #: The project the row is filed in, whose grants also apply to it.
    project_id: uuid.UUID | None = None


class StreamSyncState(BaseModel):
    """What the last sync did to one stream.

    The Status view answers "is this stream healthy, how much landed, and how
    stale is it" per stream, not per pipeline -- a pipeline that reports
    SUCCEEDED can still have one stream that read nothing, and a pipeline-level
    record count hides exactly that.

    Every field is already recorded in `pipeline_stream_stats`; until now it
    was written on every run and read by nothing.
    """

    status: str
    records_loaded: int = 0
    bytes_loaded: int = 0
    #: When the stream last landed data. Named for the question it answers on
    #: screen -- "data fresh as of" -- rather than for the run that produced it.
    synced_at: datetime | None = None


class PipelineStreamView(BaseModel):
    id: uuid.UUID
    name: str
    namespace: str | None = None
    selected: bool
    sync_mode: str
    destination_sync_mode: str
    cursor_fields: list[str] = Field(default_factory=list)
    primary_key_fields: list[list[str]] = Field(default_factory=list)
    selected_fields: list[str] | None = None
    field_count: int = 0
    fields: list[dict[str, Any]] = Field(default_factory=list)
    #: None when the stream has never been part of a completed run.
    last_sync: StreamSyncState | None = None


class ConnectionStateView(BaseModel):
    """The engine's replication cursor for one pipeline.

    Answers the question a stalled incremental sync always raises: what
    high-water mark will the next run resume from. Fetched from the engine on
    request rather than stored, because the engine owns it -- the `sync_state`
    column exists and has never been written, so serving it would have shown an
    empty panel for every pipeline forever.

    Lazy on purpose. It hangs off its own endpoint so a slow or unreachable
    engine degrades one collapsed panel instead of the whole settings page.
    """

    supported: bool = True
    state: list[dict[str, Any]] = Field(default_factory=list)
    fetched_at: datetime | None = None
    #: Set when the engine could not answer; the panel says so rather than
    #: rendering an empty state that reads as "no cursor yet".
    unavailable_reason: str | None = None


class ConnectionStateUpdate(BaseModel):
    """A replacement cursor, as the panel hands it back.

    `state` is the whole list, not a patch: the panel edits the document the
    read returned, so a partial update would silently drop the streams the
    editor did not mention -- which reads as "those streams reset" the next
    time a sync runs.
    """

    state: list[dict[str, Any]] = Field(
        description="Empty list means forget the cursor and read from the start.")

    @field_validator("state")
    @classmethod
    def _entries_are_objects(cls, value: list[Any]) -> list[Any]:
        # The panel is a free-text editor over JSON. A list of strings parses
        # fine and is meaningless to every engine, so it is refused here rather
        # than at replication time, hours later, inside a job log.
        for index, entry in enumerate(value):
            if not isinstance(entry, dict):
                raise ValueError(
                    f"item {index} has to be an object, and is "
                    f"{type(entry).__name__}")
        return value


class PipelineMetrics(BaseModel):
    success_rate_7d: float | None = None
    success_rate_30d: float | None = None
    average_duration_seconds: float | None = None
    total_runs_30d: int = 0
    records_synced_30d: int = 0
    last_success_at: datetime | None = None
    consecutive_failures: int = 0


class PipelineDetail(PipelineView):
    streams: list[PipelineStreamView] = Field(default_factory=list)
    metrics: PipelineMetrics = Field(default_factory=PipelineMetrics)
    recent_runs: list[RunRef] = Field(default_factory=list)
    active_schema_snapshot_id: uuid.UUID | None = None
    schema_snapshot_at: datetime | None = None
    schema_change_pending: bool = False
    needs_review_reason: str | None = None
    namespace_format: str | None = None
    stream_prefix: str | None = None
    overlap_policy: str = "SKIP_IF_RUNNING"


# ── runs ───────────────────────────────────────────────────────────────────


class ImportedModelView(BaseModel):
    name: str
    path: str
    layer: str
    materialization: str
    sql: str
    description: str | None = None


class ImportedSourceView(BaseModel):
    alias: str
    table: str
    catalog: str | None = None
    schema_name: str
    relation: str
    #: True when the SQL names this table literally instead of declaring it.
    direct: bool = False


class ImportedTestView(BaseModel):
    model: str
    rule: str
    column: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class GitPullResult(BaseModel):
    #: APPLIED, UNCHANGED or FAILED.
    status: str
    message: str
    last_commit: str | None = None
    changed: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BrowsedRelationView(BaseModel):
    catalog_name: str | None = None
    schema_name: str
    relation_name: str
    relation_type: str
    #: Set when this relation is already a registered asset for the Destination.
    asset_id: uuid.UUID | None = None
    #: Set when a Pipeline writes this relation, so a source AppBI keeps fresh
    #: is distinguishable from one that merely exists.
    pipeline_id: uuid.UUID | None = None
    pipeline_name: str | None = None
    #: The stream that writes it, when one can be identified. Registering with
    #: it is what keeps the Source -> Pipeline half of the lineage attached.
    pipeline_stream_id: uuid.UUID | None = None


class TransformRunNodeView(BaseModel):
    name: str
    resource_type: str
    status: str
    execution_time: float | None = None
    relation_name: str | None = None
    message: str | None = None


class RunTriggerRequest(BaseModel):
    reason: str | None = None


class RunStreamStat(BaseModel):
    stream_name: str
    namespace: str | None = None
    records_emitted: int
    bytes_emitted: int
    status: str


class RunAttemptView(BaseModel):
    attempt_number: int
    status: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: float | None = None
    records_synced: int | None = None
    bytes_synced: int | None = None
    failure_summary: str | None = None


class RunError(BaseModel):
    code: str | None = None
    category: str | None = None
    summary: str | None = None
    remediation_action: str | None = None
    technical_message: str | None = None


class RunView(BaseModel):
    id: uuid.UUID
    short_id: str
    run_type: Literal["PIPELINE", "TRANSFORM"] = "PIPELINE"
    pipeline: ActorRef | None = None
    transform: ActorRef | None = None
    operation: str | None = None
    status: str
    trigger_type: str
    triggered_by: UserRef | None = None
    retry_of_run_id: uuid.UUID | None = None
    queue_reason: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    created_at: datetime
    duration_seconds: float | None = None
    records_synced: int | None = None
    bytes_synced: int | None = None
    models_built: int | None = None
    tests_passed: int | None = None
    tests_failed: int | None = None
    tests_warned: int | None = None
    rows_affected: int | None = None
    error: RunError | None = None
    is_stale: bool = False
    actions: dict[str, bool] = Field(default_factory=dict)


class RunDetail(RunView):
    attempts: list[RunAttemptView] = Field(default_factory=list)
    stream_stats: list[RunStreamStat] = Field(default_factory=list)
    source: ActorRef | None = None
    destination: ActorRef | None = None
    trace_id: str | None = None
    technical_metadata: dict[str, Any] = Field(default_factory=dict)
    transform_nodes: list[TransformRunNodeView] = Field(default_factory=list)


class RunLogPage(BaseModel):
    run_id: uuid.UUID
    lines: list[str]
    next_cursor: int | None = None
    has_more: bool = False
    total_lines: int | None = None


# ── monitoring / alerts / audit ────────────────────────────────────────────


class OverviewKpis(BaseModel):
    active_pipelines: int = 0
    running_now: int = 0
    failed_last_24h: int = 0
    success_rate_7d: float | None = None
    sources_needing_attention: int = 0
    destinations_needing_attention: int = 0
    total_sources: int = 0
    total_destinations: int = 0
    records_synced_24h: int = 0


class OverviewResponse(BaseModel):
    #: The answer, rather than the ingredients. Everything below it is kept
    #: because other screens and the onboarding checklist read it, but the
    #: overview itself now renders from here.
    health: DataHealth = Field(default_factory=DataHealth)
    kpis: OverviewKpis
    recent_failures: list[RunView] = Field(default_factory=list)
    running: list[RunView] = Field(default_factory=list)
    recent_successes: list[RunView] = Field(default_factory=list)
    attention_pipelines: list[PipelineView] = Field(default_factory=list)
    connector_updates: list[ConnectorView] = Field(default_factory=list)
    onboarding: dict[str, bool] = Field(default_factory=dict)


class MonitoringPipelineRow(BaseModel):
    pipeline: PipelineView
    freshness_deadline: datetime | None = None
    freshness_breached: bool = False
    failure_streak: int = 0
    last_success_age_seconds: float | None = None


class MonitoringResponse(BaseModel):
    engine: dict[str, Any] = Field(default_factory=dict)
    pipelines: list[MonitoringPipelineRow] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)


class AlertRuleView(ORMModel):
    id: uuid.UUID
    name: str
    event_type: str
    resource_id: uuid.UUID | None = None
    threshold: int
    channel: str
    channel_config: dict[str, Any] = Field(default_factory=dict)
    cooldown_seconds: int
    enabled: bool
    created_at: datetime


class AlertRuleWrite(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    event_type: str
    resource_id: uuid.UUID | None = None
    threshold: int = Field(default=1, ge=1, le=100)
    channel: Literal["IN_APP", "EMAIL", "WEBHOOK"] = "IN_APP"
    channel_config: dict[str, Any] = Field(default_factory=dict)
    cooldown_seconds: int = Field(default=900, ge=0, le=86400)
    enabled: bool = True


class NotificationView(ORMModel):
    id: uuid.UUID
    event_type: str
    severity: str
    title: str
    body: str | None = None
    resource_type: str | None = None
    resource_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    remediation_action: str | None = None
    occurrence_count: int
    status: str
    created_at: datetime
    last_seen_at: datetime | None = None
    delivered_at: datetime | None = None


class AlertPolicyView(ORMModel):
    alert_class: str
    delivery_mode: str
    enabled: bool


class AlertPolicyWrite(BaseModel):
    delivery_mode: Literal["IMMEDIATE", "CONFIRM", "OFF"]
    enabled: bool = True


class NotificationChannelView(ORMModel):
    id: uuid.UUID
    name: str
    kind: str
    min_severity: str
    send_recovery: bool
    enabled: bool
    last_delivery_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime


class NotificationChannelWrite(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    # Optional on update (absent = keep the stored URL); required in practice on
    # create, enforced by the service. Never echoed back in any response.
    url: str | None = Field(default=None, max_length=2000)
    min_severity: Literal["INFO", "WARNING", "ERROR", "CRITICAL"] = "ERROR"
    send_recovery: bool = True
    enabled: bool = True


class AuditEventView(ORMModel):
    id: uuid.UUID
    actor_type: str
    actor_id: uuid.UUID | None = None
    actor_label: str | None = None
    action: str
    resource_type: str | None = None
    resource_id: uuid.UUID | None = None
    resource_name: str | None = None
    result: str
    before_summary: dict[str, Any] | None = None
    after_summary: dict[str, Any] | None = None
    trace_id: str | None = None
    created_at: datetime


class EngineReconcileItem(BaseModel):
    resource_type: str
    resource_id: uuid.UUID
    name: str


class EngineReconcileView(BaseModel):
    """What a restore beside a different engine deployment looks like.

    Carries product ids and names only. The engine handle that was actually
    checked stays below the adapter boundary -- an operator needs to know which
    source is gone, not what the engine calls it (guardrail 3).
    """

    consistent: bool
    engine_reachable: bool
    checked: int
    present: int
    foreign: int = 0
    missing: list[EngineReconcileItem] = Field(default_factory=list)
    detail: str


class EngineStatusView(BaseModel):
    """Tenant users see a generic status; admins see the detail (section 18.3)."""

    label: str
    operational: bool
    engine_type: str | None = None
    version: str | None = None
    detail: str | None = None
    checked_at: datetime | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    adapter_contract_version: str | None = None
    product_version: str | None = None
    reconciliation_lag_seconds: float | None = None
    active_runs: int | None = None
    queued_runs: int | None = None
