/**
 * The wire models, mirroring `orchestrator/api/schemas/`.
 *
 * Hand-written rather than generated from the OpenAPI document: the surface is small, and a
 * generated client would hide exactly the shapes worth reading. Keys are snake_case because the
 * API's are — re-casing at the boundary would mean every field appears under two names depending
 * on which side of the fetch you are reading.
 */

/** `db.models.TicketStatus` — the pipeline status, of which labels are a projection. */
export type TicketStatus = "running" | "waiting_gate" | "blocked" | "done" | "exited";

/**
 * `db.models.StepRunStatus`. `approved` and `rejected` are human-gate outcomes.
 *
 * `interrupted` is a run a human stopped and means to continue — deliberately not `cancelled`,
 * because the orchestrator parks the ticket instead of retrying it.
 *
 * `idle` is a run whose agent is waiting on a person in its terminal: the session is
 * still live, so it can be joined, answered or interrupted.
 */
export type StepRunStatus =
  | "running"
  | "idle"
  | "waiting"
  | "succeeded"
  | "failed"
  | "timeout"
  | "cancelled"
  | "interrupted"
  | "approved"
  | "rejected";

export type StepKind = "agent" | "human_gate" | "action" | "check";

/** An organization (`GET /api/orgs`): the tenant every page under `/orgs/<slug>` acts in. The
 *  slug is the URL's and never changes; the name can. */

/** Why a run was parked (`runtime.contract.ParkReason`): a human's Interrupt, a
 *  session left idle (decision 56), a session ended from its terminal, a token rollover that
 *  resumes on the same tick, or a session that reached `terminal.session_ceiling`. */
export type ParkReason = "user" | "idle" | "exited" | "rollover" | "ceiling";

export interface TicketListItem {
  id: number;
  external_key: string;
  /** The issue title as the orchestrator last observed it, or null for a ticket it has not ticked
   *  since titles were stored. Rows fall back to the issue number. */
  title: string | null;
  current_step: string;
  status: TicketStatus;
  /** The status of the highest attempt at `current_step`, or null when it has none. See
   *  `OverviewTicket.latest_run_status` — the same refinement, for the project page's rows. */
  latest_run_status: StepRunStatus | null;
  /** While that run is parked, why; null otherwise. `idle` is Waiting, every other reason
   *  Interrupted (`ui/src/status.ts`). */
  park_reason: ParkReason | null;
  owner_at_admission: string;
  process_version_id: number;
  /** The lane this ticket runs, from the snapshot it pinned. Badged on the row: with several
   *  processes per project, a step name no longer says which process it belongs to. */
  process_key: string;
  attempts: number;
  /** Attempt at the step it is on now, counted from the ticket's last restart, or null before
   *  its first run there. Over 1 means Retrying. See `OverviewTicket.attempt`: the same figure,
   *  so a lane filter here files a ticket where the board does. Optional: an older API omits it. */
  attempt?: number | null;
  /** The same three figures `StepRun` carries per attempt, summed over the ticket's. Zero rather
   *  than null for a ticket that has not run — see `ProjectSpend`. */
  input_tokens: number;
  output_tokens: number;
  /** Serialized as a string: `Decimal` over JSON, so it keeps its exact scale. */
  cost_usd: string;
  /** True when any summed run's figure is an estimate: one estimated part makes the total one. */
  cost_estimated: boolean;
  admitted_at: string;
  closed_at: string | null;
  /** See `TicketDetail.quarantined_at`. */
  quarantined_at: string | null;
  updated_at: string;
}

export interface TicketListResponse {
  project_id: number;
  status: TicketStatus | null;
  open_only: boolean;
  tickets: TicketListItem[];
}

export interface StepRun {
  id: number;
  step_name: string;
  kind: StepKind;
  attempt: number;
  status: StepRunStatus;
  failure_reason: string | null;
  decided_by: string | null;
  runtime_run_id: string | null;
  /**
   * The substrate this run's manifest DECLARES — not necessarily the one that executed it.
   * The executing substrate is carried by the `agent_spawned` timeline entry.
   */
  runtime_kind: string | null;
  /** The model id the run was specced with, stamped at spawn. Null for gates and actions. */
  model: string | null;
  input_tokens: number | null;
  /** The cache-read part of `input_tokens`, when the substrate reported one. */
  cached_input_tokens: number | null;
  output_tokens: number | null;
  /** Serialized as a string: `Decimal` over JSON, so it keeps its exact scale. */
  cost_usd: string | null;
  /** What kind of figure `cost_usd` is: measured by the substrate, or priced by the worker at
   *  list from the tokens. Null with `cost_usd` when neither could say. */
  cost_source: CostSource | null;
  /** Who forced the run past its failed conditions (decision 78). Its `status` then reads
   *  `succeeded`, which the page never shows as a success. */
  forced_by: string | null;
  /** When a redo set the run aside (decision 76): history, not where the ticket stands. */
  superseded_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  created_at: string;
  /** The ticket's generation when the run started (`TicketDetail.generation`). Attempt numbers
   *  keep counting across a restart, so this, not the number, tells a run from before one. */
  generation: number;
  /** A waiting merging gate's pull request cannot merge as it stands, or null: it conflicts with
   *  its target or is behind it. Read from the newest observation, so it can be a push stale. */
  mergeability: "conflicting" | "behind" | null;
  /** The branch `mergeability` is measured against, when the observation named it. */
  base_ref: string | null;
  /** The gate's lane has a step that can fix a conflict: the button is offered only then. */
  can_fix_conflict: boolean;
  /** A conflict fix was asked for and the loop has not answered yet. */
  conflict_fix_pending: boolean;
  /** The gate sent its pull request to the lane's fix step. `status` reads `rejected`, which
   *  is not a reviewer's rejection and is never shown as one. */
  conflict_send_back: boolean;
  /** Each predicate call of the run's newest acceptance and whether it held. Null for a gate, or
   *  a run recorded before checks were kept: its expectations show unmarked. */
  checks: Check[] | null;
}

/** One expected result as the acceptance evaluated it: `holds` is null for a call the verdict
 *  never reached. `call` is config text with values filled in, shown as text. */
export interface Check {
  call: string;
  holds: boolean | null;
}

/** A session waiting at its prompt with its postconditions unmet. */
export interface TerminalIdle {
  reason: string;
  since: string | null;
  /** The agent's question: agent-written text, shown as text. */
  question: string | null;
  /** When the loop acts at the earliest if nobody answers. Typing into the terminal defers
   * it, and a retry also waits for the step's CI to settle. */
  parks_at: string | null;
  /** What the loop does then: park for a person, or end the run so its step retries. */
  at_deadline: "park" | "retry";
}

/** Why a parked session stopped: `idle`, `exited` (its terminal was quit), `rollover`,
 *  `ceiling`, or `user`. */
export interface TerminalParked {
  reason: string;
  question: string | null;
  /** The error the stretch's last turn ended in: data, shown as text. */
  turn_error: string | null;
  /** The postconditions still unmet when it went idle, or when its terminal was quit. */
  unmet: string[] | null;
  /** `unmet` in words. Absent from an API older than it, and null where `unmet` is or where the
   *  park's event predates it. */
  needs?: string[] | null;
  at: string;
}

/** The run's open session (the inspect view): `starting` while a request waits for the inspect pass, `failed`
 *  when that pass refused it or the start failed. */
export interface InspectInfo {
  status: "none" | "starting" | "open" | "parked" | "failed";
  reason: string | null;
  /** What `reason`'s code is worded with (`viewClosed`): who closed it, a limit, a span. */
  reason_details?: Record<string, string | number>;
  startable: boolean;
  unavailable: string | null;
}

/** `GET /step-runs/{id}/terminal` (decision 57): what the run's terminal offers, by the rule the
 *  gateway admits by. */
export interface TerminalInfo {
  step_run_id: number;
  enabled: boolean;
  /** The origin the gateway answers on; empty for the API's own (decision 57). */
  gateway_origin: string;
  kind: "session" | "inspect" | null;
  attachable: boolean;
  /** Why the gateway would not accept a viewer now, as its close frame says it. */
  why_not: string | null;
  why_not_code: number | null;
  /** Why a person cannot type into it, when the gateway would accept a viewer. */
  read_only: string | null;
  status: string;
  idle: TerminalIdle | null;
  parked: TerminalParked | null;
  resumable: boolean;
  resume_pending: boolean;
  inspect: InspectInfo;
  kept_until: string | null;
  /** The answer cannot change until someone acts. */
  settled: boolean;
  /** The earliest later run working in this run's workspace, and its attempt number. */
  continued_by: number | null;
  continued_by_attempt: number | null;
}

/** `reported` is a bill; `estimated` is a list price the worker computed — notional on a
 *  subscription — and is drawn with a `~` wherever it is shown. */
export type CostSource = "reported" | "estimated";

/** A snapshot, by its row and by the commit it was read from (`api.schemas.PinOut`). */
export interface Pin {
  process_version_id: number;
  sha: string;
}

export interface TicketDetail {
  id: number;
  project_id: number;
  external_key: string;
  /** The observed issue title, as the lists carry it. Null for a ticket the orchestrator has not
   *  ticked since titles were stored; the header falls back to the issue number. */
  title: string | null;
  process_version_id: number;
  /** See `TicketListItem.process_key`. Read from the pinned snapshot, so a ticket keeps the lane
   *  it entered however the project's default or its own labels change later. */
  process_key: string;
  /** The commit the pinned snapshot was read from. */
  process_sha: string;
  /** The lane's current snapshot, or null when the lane is retired. Another `process_version_id`
   *  than the ticket's own is what offers Restart on latest (#321). */
  lane_head: Pin | null;
  /** 1 from admission, one more per restart. Only this generation's runs say where the ticket
   *  stands; earlier ones are history (`StepRun.generation`). */
  generation: number;
  owner_at_admission: string;
  current_step: string;
  status: TicketStatus;
  admitted_at: string;
  closed_at: string | null;
  /** Non-null means the loop has stopped leasing this ticket (decision 31) — see the requeue
   *  button in the header and condition `quarantined` in `status.ts`. */
  quarantined_at: string | null;
  /** Passes that raised in a row; non-zero is why refresh is refused. Optional: for a moment
   *  during a deploy the dashboard can be newer than the API it talks to. */
  consecutive_failures?: number;
  /** See `TicketListItem.park_reason`. */
  park_reason?: ParkReason | null;
  /** The step a Redo pressed now would start again, or null where Redo is not offered. */
  redo_target: string | null;
  /** The current step's preconditions from the pinned config, in words, with the ticket's own
   *  values filled in; empty when the step has none. Optional only for an API older than it. */
  waiting_on?: string[];
  /** Set while the ticket's start waits on the Factorial Managed Key's limit; null otherwise. */
  sandbox_wait?: SandboxWait | null;
  step_runs: StepRun[];
}

/** Exit, re-enter, restart, interrupt, requeue: always 202, a request. Each waits for the pass it
 *  woke (decision 49), so `landed` says whether the refetch that follows will show that pass. */
export interface RequestResult {
  status: string;
  landed: boolean;
}

/** A run a restart would stop (`api.schemas.RestartRunOut`). */
export interface RestartRun {
  step: string;
  attempt: number;
  kind: string;
}

/** An open pull request a restart would close (`api.schemas.RestartPrOut`). */
export interface RestartPr {
  number: number;
  url: string;
  head: string;
  base: string;
}

/** Why a restart cannot go ahead now — `issue_closed`, `quarantined`, `done` or `lane_retired` —
 *  with the API's own sentence for it. */
export interface RestartBlocker {
  reason: string;
  detail: string;
}

/**
 * `GET /api/tickets/:id/restart/preview`: what a restart would cancel, abandon, close and delete,
 * read live off GitHub. A forecast only: the worker works it out again from its own observation
 * when it answers. `target` is null for a retired lane; `current_pin` is a ticket already on it.
 */
export interface RestartPreview {
  current: Pin;
  target: Pin | null;
  current_pin: boolean;
  /** The run in flight it cancels. */
  live_run: RestartRun | null;
  /** The interrupted or idle-parked session it abandons, with its kept workspace. */
  parked_run: RestartRun | null;
  close_prs: RestartPr[];
  delete_branches: string[];
  /** The ticket's pull requests already merged into a branch it does not own, such as `main`. A
   *  restart may repeat that work, so the person confirms it, and the request says
   *  `allow_merged`. */
  merged_outside: RestartPr[];
  blockers: RestartBlocker[];
}

/** `POST /refresh` (decision 4): always 202. */
export interface FleetRefreshResult {
  requested_at: string;
}

/** `POST /tickets/{id}/refresh` (decision 4): 200 when `landed`, 202 when the API stopped waiting
 *  first. Either way `ticket` is the ticket as it stands. */
export interface RefreshResult {
  /** A pass that claimed the ticket after the request has released it. */
  landed: boolean;
  requested_at: string;
  ticket: TicketDetail;
}

/**
 * The config snapshot a ticket pinned at admission (`GET /api/tickets/:id/process`).
 *
 * `content` is `dict[str, Any]` on the wire — an old or hand-posted snapshot may be missing
 * anything — so it stays unknown here and is narrowed by `isProcessConfigLike` before the
 * process graph reads it. Its keys are `process.yaml`'s camelCase, not the API's snake_case.
 */
export interface TicketProcess {
  ticket_id: number;
  process_version_id: number;
  /** Which lane this ticket runs, and the commit its config was read from — together, what
   *  identifies the steps for the rest of this ticket's life. */
  process_key: string;
  source_commit_sha: string;
  content: Record<string, unknown>;
}

/**
 * A ticket's issue, read live off GitHub (`GET /api/tickets/:id/issue`).
 *
 * Not part of `TicketDetail`: the orchestrator stores no copy of the issue text — GitHub owns it
 * and the loop only observes it — so this costs a round trip to GitHub and is fetched on demand,
 * when a reader actually opens the description.
 */
export interface TicketIssue {
  ticket_id: number;
  repo: string;
  /** The ticket's key as its tracker writes it. */
  key: string;
  title: string;
  /** The body verbatim, markdown and all. Empty string for an issue with no description. */
  body: string;
  /** `open` or `closed`, as GitHub spells it — not the ticket's pipeline status. */
  state: string;
  /** Null where the tracker does not say. */
  author: string | null;
  created_at: string | null;
  updated_at: string | null;
  comment_count: number | null;
  assignees: string[];
  /** Sorted. */
  labels: string[];
}

/** One thing a run was given, by name and location; never its content. Only an `answer` carries
 *  `text`: the person's own words. */
export interface RunInput {
  name: string;
  kind:
    | "file"
    | "ticket_body"
    | "ticket_comments"
    | "pr_review_comments"
    | "retry_briefing"
    | "change_request"
    | "redo_note"
    | "answer";
  path: string | null;
  url: string | null;
  text: string | null;
  at: string | null;
}

/** `GET /step-runs/{id}/inputs`. */
export interface RunInputs {
  step_run_id: number;
  items: RunInput[];
}

/** One comment or event of the issue, read live from its tracker. `body` is tracker text: render
 *  it as text or sanitised Markdown, never as HTML. */
export interface IssueActivityItem {
  kind: "comment" | "event";
  id: string;
  at: string;
  actor: string | null;
  is_bot: boolean;
  body: string | null;
  event:
    | "labeled"
    | "unlabeled"
    | "assigned"
    | "unassigned"
    | "review_requested"
    | "closed"
    | "reopened"
    | "renamed"
    | null;
  labels: string[];
  /** The assignee, the requested reviewer, or the new title. */
  detail: string | null;
}

/** `GET /tickets/{id}/issue/activity`: oldest first; `older` is the cursor for the page before. */
export interface IssueActivity {
  items: IssueActivityItem[];
  older: string | null;
}

/** Live gate pull/MR pick from `GET /tickets/{id}/gate-pull-request`. */
export interface GatePullRequest {
  ticket_id: number;
  number: number | null;
  url: string | null;
  head_ref: string | null;
  base_ref?: string | null;
  /** CI on the head; null when the forge could not be read. */
  ci?: "passing" | "failing" | "pending" | "none" | null;
  /** Logins whose latest review approves, and whose latest review requests changes. */
  approved_by?: string[];
  changes_requested_by?: string[];
  /** `closed` and not `merged` is a gate holding on a close (decision 79). */
  state: string | null;
  merged: boolean | null;
}

export interface TimelineEntry {
  /** The event's log id — total order, and the stable identity of this entry. */
  id: number;
  type: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface TimelineResponse {
  ticket_id: number;
  entries: TimelineEntry[];
}

export interface BoardCell {
  current_step: string;
  status: TicketStatus;
  count: number;
}

export interface InFlightRun {
  step_run_id: number;
  ticket_id: number;
  external_key: string;
  step_name: string;
  kind: StepKind;
  attempt: number;
  status: StepRunStatus;
  runtime_run_id: string | null;
  started_at: string | null;
  created_at: string;
}

/** A project's usage across every attempt of every ticket. Zero, never null: a project that has
 *  spent nothing has spent zero, and the header decides for itself what to draw for that. */
export interface ProjectSpend {
  input_tokens: number;
  output_tokens: number;
  /** Serialized as a string: `Decimal` over JSON, so it keeps its exact scale. */
  cost_usd: string;
  /** See `TicketListItem.cost_estimated`. */
  cost_estimated: boolean;
}

export interface BoardResponse {
  project_id: number;
  cells: BoardCell[];
  in_flight: InFlightRun[];
  /** Carried by the board rather than by `ProjectDetail` because this is the project read the
   *  dashboard polls; the detail read probes GitHub and is fetched once. */
  spend: ProjectSpend;
}

/** `?span=` on the dashboard read: whole UTC Monday weeks plus the current one, clipped to the
 *  first admission, or all time. Every figure follows it but `lifetime` and the NOW figures. */
export type Span = "4w" | "12w" | "all";

/** `db.models.EnteredBy`: how an attempt came to be. `reject_rerun` and `redo` are rework,
 *  `retry` follows a failure, and `restart` is a new generation's first attempt (#321); a row
 *  older than the column is null, and is none of them. */
export type EnteredBy =
  | "next"
  | "reject_rerun"
  | "admission"
  | "retry"
  | "restart"
  | "redo"
  | "conflict_fix"
  | "conflict_fixed";

/** `done`, `exited`, or else `open`: a complement, not a stored status. */
export type TicketOutcome = "done" | "open" | "exited";

/** `RunCountsOut`: how a set of runs was priced. Gates count; `subscription` counts runs on a
 *  `*_subscription` runtime, whose dollars are API-rate equivalents rather than an invoice. */
export interface RunCounts {
  total: number;
  priced: number;
  estimated: number;
  subscription: number;
  cached_input_tokens: number;
}

/** `PerDoneOut`: done tickets each priced over their whole life; the two figures are null until
 *  one is done. */
export interface PerDone {
  tickets: number;
  mean_usd: string | null;
  median_usd: string | null;
  cost_estimated: boolean;
}

/** Whatever the span: kept for MCP callers, and the Spend card's "all time" line. */
export interface DashboardLifetime {
  /** The board's figure, served again here so the cards and the bars under them are one read. */
  spend: ProjectSpend;
  tickets: { done: number; exited: number; open: number; total: number };
  per_done: PerDone;
  runs: RunCounts;
}

/** Distinct tickets with that closure in the period; `admitted` by `admitted_at`. */
export interface PeriodTickets {
  done: number;
  exited: number;
  admitted: number;
}

/** Admission to the latest done event, over the tickets done in the period. */
export interface LeadTime {
  tickets: number;
  median_seconds: number | null;
}

/** `PeriodFiguresOut`: the cards' figures over one period. */
export interface PeriodFigures {
  /** `WindowSpendOut`, the same four fields as the board's spend, over the period's runs. */
  spend: ProjectSpend;
  runs: RunCounts;
  tickets: PeriodTickets;
  /** Tickets done in the period, each priced over its whole life. */
  per_done: PerDone;
  /** Done per 7 days; null for a period under a day. */
  velocity_per_week: number | null;
  lead_time: LeadTime;
  /** Runs in the period a person forced past their failed conditions (decision 78). */
  forced_steps: number;
}

/** `TimeSplitOut`: the lead time of the tickets done in the window, each over its whole life.
 *  `idle_seconds` is what is left per ticket, never below zero. */
export interface TimeSplitFigures {
  tickets: number;
  lead_seconds: number;
  agent_seconds: number;
  gate_seconds: number;
  paused_seconds: number;
  idle_seconds: number;
}

/** `OpenGateOut`: a human gate waiting at `as_of`. NOW. */
export interface OpenGate {
  ticket_id: number;
  external_key: string;
  title: string | null;
  step: string;
  attempt: number;
  waiting_since: string;
}

/** `SlowestDoneOut`: the ticket done in the window with the longest lead time, and its single
 *  longest gate wait, null when it had none. */
export interface SlowestDone {
  ticket_id: number;
  external_key: string;
  title: string | null;
  lead_seconds: number;
  wait_step: string | null;
  wait_seconds: number | null;
}

export interface OutcomeSpend {
  outcome: TicketOutcome;
  tickets: number;
  cost_usd: string;
  tokens: number;
  cost_estimated: boolean;
}

export interface TicketSpend {
  ticket_id: number;
  external_key: string;
  title: string | null;
  status: TicketStatus;
  attempts: number;
  tokens: number;
  cost_usd: string;
  cost_estimated: boolean;
}

/** The tickets past the top of the list, folded into one row. */
export interface SpendFold {
  tickets: number;
  cost_usd: string;
  cost_estimated: boolean;
}

export interface StepSegment {
  step: string;
  kind: StepKind;
  attempt: number;
  entered_by: EnteredBy | null;
  status: StepRunStatus;
  model: string | null;
  runtime_kind: string | null;
  runtime_type: string | null;
  started_at: string | null;
  ended_at: string | null;
  /** Time the run sat paused for a person, inside `started_at` to `ended_at`. */
  parked_seconds: number;
  /** Active seconds: `ended_at - started_at - parked_seconds`; null while the run is going, or
   *  if it never started. */
  seconds: number | null;
  tokens: number;
  cost_usd: string;
  cost_estimated: boolean;
  /** `StepRun.forced_by`. */
  forced_by: string | null;
  /** `StepRun.superseded_at`. */
  superseded_at: string | null;
}

export interface TicketStepCosts {
  ticket_id: number;
  external_key: string;
  title: string | null;
  cost_usd: string;
  cost_estimated: boolean;
  /** In run order: by first start, then by row. */
  segments: StepSegment[];
}

/** `events.analytics.StepTime`: one step of one lane and its median run, or wait for a gate. */
export interface StepTime {
  process_key: string;
  step: string;
  kind: StepKind;
  runs: number;
  median_seconds: number;
  /** Null under `limits.p90_min_runs` runs. */
  p90_seconds: number | null;
  max_seconds: number;
}

export interface SpendBucket {
  count: number;
  cost_usd: string;
  cost_estimated: boolean;
}

/** Spend that produced no merged change. The rows overlap on purpose, and `total_usd` is over
 *  the union of their runs, so a failed attempt of an exited ticket counts once. */
export interface UnmergedSpend {
  rework: SpendBucket;
  exited: SpendBucket;
  failed: SpendBucket;
  /** Agent attempts a redo set aside, counted in attempts. */
  set_aside: SpendBucket;
  total_usd: string;
  cost_estimated: boolean;
}

export interface ClosedTicket {
  ticket_id: number;
  external_key: string;
  outcome: "done" | "exited";
}

export interface DashboardWeek {
  /** A UTC Monday, as a date: `2026-09-14`. */
  week_start: string;
  done: number;
  exited: number;
  cost_usd: string;
  cost_estimated: boolean;
  closed: ClosedTicket[];
}

export interface LargestRun {
  ticket_id: number;
  external_key: string;
  title: string | null;
  step: string;
  attempt: number;
  model: string | null;
  cost_usd: string;
  cost_estimated: boolean;
  tokens: number;
  seconds: number | null;
}

export interface MostAttempts {
  ticket_id: number;
  external_key: string;
  title: string | null;
  step: string;
  attempts: number;
  rework: number;
  retries: number;
  cost_usd: string;
  rework_cost_usd: string;
  cost_estimated: boolean;
}

export interface LongestGate {
  ticket_id: number;
  external_key: string;
  title: string | null;
  step: string;
  attempt: number;
  status: StepRunStatus;
  seconds: number;
}

/** The callouts, by rule; each is null when its rule finds nothing. */
export interface DashboardExtremes {
  largest_run: LargestRun | null;
  most_attempts: MostAttempts | null;
  /** Decided or cancelled, so a wait cut short by an exit still shows. */
  longest_gate: LongestGate | null;
  slowest_done: SlowestDone | null;
  /** The first of `open_gates`. NOW. */
  longest_open_wait: OpenGate | null;
}

/** The server's list bounds and thresholds, served back. */
export interface DashboardLimits {
  by_ticket: number;
  step_costs: number;
  open_gates: number;
  p90_min_runs: number;
}

/**
 * The project dashboard's one read, `GET /api/projects/{id}/dashboard` (tech-stack decision 61).
 * Every figure the tab draws is in here; the browser computes nothing from it but a bar's width.
 * Every sum carries `cost_estimated`; every duration is in seconds.
 */
export interface ProjectDashboard {
  project_id: number;
  span: Span;
  /** The window's start: a UTC Monday `span` weeks before this week's, moved up to the first
   *  admission when that is later (`clipped`); the first admission for `all`. */
  since: string;
  /** The start of the period of the same length before `since`, or null when there is none. */
  previous_since: string | null;
  clipped: boolean;
  /** One clock read at the top of the request, for "as of" and the window's end. */
  as_of: string;
  /** Whatever the span. The cards read `period`. */
  lifetime: DashboardLifetime;
  period: PeriodFigures;
  /** Null for `all`, for a clipped window, and when the period before starts before the first
   *  admission. */
  previous: PeriodFigures | null;
  /** Tickets neither done nor exited at `as_of`. NOW. */
  open_now: number;
  time_split: TimeSplitFigures;
  /** Longest waiting first, cut at `limits.open_gates`. NOW. */
  open_gates: OpenGate[];
  /** Always three rows, `done`, `open`, `exited`, zero-filled. */
  by_outcome: OutcomeSpend[];
  /** The costliest tickets, costliest first; `limits.by_ticket` of them. */
  by_ticket: TicketSpend[];
  by_ticket_rest: SpendFold | null;
  /** Admitted tickets with no run at all; they count under `open` at zero. */
  unrun_tickets: number;
  /** Per-attempt costs for the costliest `limits.step_costs` tickets. */
  step_costs: TicketStepCosts[];
  /** Agent, check and action steps, then the gates, each ordered by first start. */
  steps: StepTime[];
  gates: StepTime[];
  unmerged: UnmergedSpend;
  /** UTC Monday weeks, oldest first. */
  weeks: DashboardWeek[];
  extremes: DashboardExtremes;
  limits: DashboardLimits;
}

export interface OverviewProject {
  id: number;
  name: string;
  active: boolean;
}

/**
 * One ticket as the factory board draws it (`GET /api/orgs/{org}/overview`).
 */
/** Why a ticket waits for a sandbox now (`events.sandbox_waits`). A `limit` of 0 means the
 *  Factorial Managed Key is not available to the organization; scope `pool` means every managed
 *  sandbox the deployment allows is in use; scope `compute`, that the organization used its
 *  hours for the week; scope `billing`, that it has no active trial or subscription. */
export interface SandboxWait {
  scope: "billing" | "organization" | "pool" | "compute" | "credit";
  /** Runs, hours for `compute`, or dollars for `credit`. */
  limit: number;
  running: number;
  /** The waiting runtime's slug, and its id while it exists. */
  runtime: string;
  runtime_id: number | null;
  /** When the week's hours or the month's credit come back; `compute` and `credit` only.
   *  Optional: an older API omits it. */
  resets_at?: string | null;
}

export interface OverviewTicket {
  ticket_id: number;
  project_id: number;
  external_key: string;
  /** Observed issue title, or null for a ticket not ticked since the column shipped. The
   *  orchestrator's loop already reads the issue every tick, so this costs no extra round trip. */
  title: string | null;
  current_step: string;
  status: TicketStatus;
  /** Which ADLC lane this ticket runs. Badged per row and deliberately not a board axis: with
   *  several processes per project, step names are no longer stable even within one project,
   *  which is why the bands key on status. */
  process_key: string;
  /** The status of the highest attempt at `current_step`, or null when it has none.
   *  `status` alone cannot tell an interrupted ticket from an escalated one — both park as
   *  `blocked` — so the lane and the pill are derived from the pair (`ui/src/status.ts`). */
  latest_run_status: StepRunStatus | null;
  /** See `TicketListItem.park_reason`. */
  park_reason: ParkReason | null;
  /** `step_run` rows across every step — "has it run at all", not a retry count. */
  runs: number;
  /** Attempt at the step it is on now, counted from the ticket's last restart, or null between
   *  steps. Over 1 means Retrying. */
  attempt: number | null;
  /** Serialized as a string: `Decimal` over JSON, so it keeps its exact scale. */
  cost_usd: string;
  /** See `TicketListItem.cost_estimated`. */
  cost_estimated: boolean;
  tokens: number;
  minutes: number;
  /** See `TicketDetail.quarantined_at`. */
  quarantined_at: string | null;
  /** See `TicketDetail.sandbox_wait`. Optional: an older API omits it. */
  sandbox_wait?: SandboxWait | null;
}

export interface OverviewResponse {
  projects: OverviewProject[];
  tickets: OverviewTicket[];
  done_days: number;
}
