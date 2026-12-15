import { orgPath, query, request, send } from "./http";
import type {
  ChangeRequestResult,
  CompletionResult,
  ConflictFixResult,
  Review,
  RunActivityResponse,
  RunOutputs,
  RunPreview,
} from "./types/requests";
import type {
  BoardResponse,
  FleetRefreshResult,
  GatePullRequest,
  IssueActivity,
  OverviewResponse,
  ProjectDashboard,
  RefreshResult,
  RequestResult,
  RestartPreview,
  RunInputs,
  Span,
  TerminalInfo,
  TicketDetail,
  TicketIssue,
  TicketListResponse,
  TicketProcess,
  TicketStatus,
  TimelineResponse,
} from "./types/tickets";

export const ticketApi = {
  listTickets: (id: number, options: { status?: TicketStatus; openOnly?: boolean } = {}) =>
    request<TicketListResponse>(
      `/api/projects/${id}/tickets${query({ status: options.status, open_only: options.openOnly })}`,
    ),

  getBoard: (id: number) => request<BoardResponse>(`/api/projects/${id}/board`),

  /** The project dashboard's one read; `span` goes over the wire as itself, `all` included. */
  getDashboard: (id: number, span: Span) =>
    request<ProjectDashboard>(`/api/projects/${id}/dashboard${query({ span })}`),

  getTicket: (ticketId: number) => request<TicketDetail>(`/api/tickets/${ticketId}`),

  getTimeline: (ticketId: number) => request<TimelineResponse>(`/api/tickets/${ticketId}/timeline`),

  getTicketProcess: (ticketId: number) =>
    request<TicketProcess>(`/api/tickets/${ticketId}/process`),

  /** The ticket's issue as GitHub has it now. The one ticket read that leaves the database, so
   *  it is also the one that can be slow or answer 503 when the project has no GitHub connection. */
  getTicketIssue: (ticketId: number) => request<TicketIssue>(`/api/tickets/${ticketId}/issue`),
  getIssueActivity: (ticketId: number, before?: string) =>
    request<IssueActivity>(`/api/tickets/${ticketId}/issue/activity${query({ before })}`),
  getTicketGatePullRequest: (ticketId: number) =>
    request<GatePullRequest>(`/api/tickets/${ticketId}/gate-pull-request`),

  interruptRun: (stepRunId: number) =>
    send<RequestResult>("POST", `/api/step-runs/${stepRunId}/interrupt`),

  /** Start a failed step's next attempt now, continuing the failed session where it can. */
  retryStep: (stepRunId: number) =>
    send<RequestResult>("POST", `/api/step-runs/${stepRunId}/retry-step`),

  /** A fleet pass now — admission, then every ticket (decision 4). Answers 202 at once: nothing
   *  marks when a fleet pass is done, so the page's polling shows it. */
  refreshFleet: () => send<FleetRefreshResult>("POST", orgPath("/refresh")),

  /** One pass over the ticket now, which the API waits for (decision 4). */
  refreshTicket: (ticketId: number) =>
    send<RefreshResult>("POST", `/api/tickets/${ticketId}/refresh`),

  /** Exit, re-enter and unblock are REQUESTS the loop honours on the pass they wake (decision
   *  29): 202, not a transition. Each answers once that pass has landed, or when the wait runs
   *  out. */
  /** `close_issue` closes the issue as well: the gate message's Close and exit (decision 79). */
  exitTicket: (ticketId: number, body?: { close_issue: boolean }) =>
    send<RequestResult>("POST", `/api/tickets/${ticketId}/exit`, body),

  reenterTicket: (ticketId: number) =>
    send<RequestResult>("POST", `/api/tickets/${ticketId}/reenter`),

  unblockTicket: (ticketId: number) =>
    send<RequestResult>("POST", `/api/tickets/${ticketId}/unblock`),

  /** Unlike exit, reenter and unblock, this is not a request the loop reads later: `acquire_leases`
   *  excludes a quarantined ticket, so it would never lease one to observe the request. The
   *  route writes the ticket directly, and 202 still — the ticket query is what confirms it. */
  requeueTicket: (ticketId: number) =>
    send<RequestResult>("POST", `/api/tickets/${ticketId}/requeue`),

  /** What a restart would cancel, close and delete, read live off the forge. A forecast: the worker
   *  works it out again from its own observation when it answers. */
  getRestartPreview: (ticketId: number) =>
    request<RestartPreview>(`/api/tickets/${ticketId}/restart/preview`),

  /** A REQUEST, like exit (#321): 202 once the pass it woke has landed. `process_version_id`
   *  names the snapshot to restart on, and the API refuses it once the lane has moved past it. */
  restartTicket: (
    ticketId: number,
    body: { process_version_id?: number; allow_current_pin?: boolean; allow_merged?: boolean },
  ) => send<RequestResult>("POST", `/api/tickets/${ticketId}/restart`, body),

  /** Redo a step and every step after it from a clean start (decision 76). Dashboard only. */
  redoStep: (ticketId: number, body: { target_step: string; note?: string }) =>
    send<RequestResult>("POST", `/api/tickets/${ticketId}/redo`, body),

  getRunActivity: (stepRunId: number) =>
    request<RunActivityResponse>(`/api/step-runs/${stepRunId}/activity`),

  getRunPreview: (stepRunId: number) => request<RunPreview>(`/api/step-runs/${stepRunId}/preview`),
  getRunOutputs: (stepRunId: number) => request<RunOutputs>(`/api/step-runs/${stepRunId}/outputs`),
  getRunInputs: (stepRunId: number) => request<RunInputs>(`/api/step-runs/${stepRunId}/inputs`),

  /** REQUESTS, like interrupt: the loop wakes or parks the run's kept sandbox on the pass this
   *  wakes, and the answer is the preview as that pass left it (decision 54). */
  startPreview: (stepRunId: number, restart = false) =>
    send<RunPreview>("POST", `/api/step-runs/${stepRunId}/preview/start`, { restart }),
  keepPreview: (stepRunId: number) =>
    send<RunPreview>("POST", `/api/step-runs/${stepRunId}/preview/keep`),
  stopPreview: (stepRunId: number) =>
    send<RunPreview>("POST", `/api/step-runs/${stepRunId}/preview/stop`),

  /** What the run's terminal offers now, by the gateway's own admission rule (decision 57). */
  getRunTerminal: (stepRunId: number) =>
    request<TerminalInfo>(`/api/step-runs/${stepRunId}/terminal`),

  /** A REQUEST to reopen the run's own agent session, read-only, in its kept workspace: the
   *  inspect pass starts it, and `getRunTerminal` shows it starting, then open or refused. */
  openSession: (stepRunId: number) =>
    send<TerminalInfo>("POST", `/api/step-runs/${stepRunId}/inspect`),

  /** A REQUEST to close the run's open session now, freeing its awake slot: the inspect pass ends
   *  it, and `getRunTerminal` then shows it closed. */
  closeSession: (stepRunId: number) =>
    send<TerminalInfo>("POST", `/api/step-runs/${stepRunId}/inspect/close`),

  /** A REQUEST to continue a parked session, `answer` as its next turn (decision 26).
   *  `pending` while an earlier one is unanswered. */
  resumeSession: (stepRunId: number, answer: string | null) =>
    send<RequestResult>("POST", `/api/step-runs/${stepRunId}/resume-session`, { answer }),

  /** A REQUEST, like interrupt: the loop rejects the review gate on the pass this wakes. The
   *  key is chosen once per form, so a retried submission answers with the first request. */
  requestChanges: (stepRunId: number, feedback: string, idempotencyKey: string) =>
    send<ChangeRequestResult>("POST", `/api/step-runs/${stepRunId}/changes`, {
      feedback,
      idempotency_key: idempotencyKey,
    }),

  /** A REQUEST for an agent to fix a waiting gate's conflicting or behind pull request. The key
   *  is kept through a failed send, so a retried press answers with the first request. */
  requestConflictFix: (stepRunId: number, idempotencyKey: string) =>
    send<ConflictFixResult>("POST", `/api/step-runs/${stepRunId}/conflict-fix`, {
      idempotency_key: idempotencyKey,
    }),

  /** A REQUEST to check the run's postconditions now and accept it when they hold (decision 78).
   *  `pending` while an earlier one for this run is unanswered; `getCompletion` polls the answer. */
  requestCompletion: (
    stepRunId: number,
    body: { allow_unmet?: boolean; seen_failures?: string[] },
  ) => send<CompletionResult>("POST", `/api/step-runs/${stepRunId}/complete`, body),

  getCompletion: (stepRunId: number, requestId: number) =>
    request<CompletionResult>(`/api/step-runs/${stepRunId}/completion/${requestId}`),

  /** What Approve on the run would approve. Reads the forge on every call. */
  getReview: (stepRunId: number) => request<Review>(`/api/step-runs/${stepRunId}/review`),

  /** Approve the run at `headSha`, the commit the person looked at: 409 once the branch moved.
   *  `pending` when the same person already approved that commit. */
  approveStep: (stepRunId: number, headSha: string) =>
    send<RequestResult>("POST", `/api/step-runs/${stepRunId}/approve`, { head_sha: headSha }),

  /** The organization's whole factory, for the board on `/overview`: every project at once. */
  getOverview: (doneDays?: number) =>
    request<OverviewResponse>(orgPath(`/overview${query({ done_days: doneDays })}`)),
};
