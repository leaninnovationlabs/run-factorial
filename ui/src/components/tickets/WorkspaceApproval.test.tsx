// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import type { StepRun, TicketDetail } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import { APP_PREFIX } from "../../prefix";
import { byText, click, type Mounted, mount, settle, type } from "../../testDom";
import type { ProcessConfigLike } from "../flow";
import { WorkspaceApproval } from "./WorkspaceApproval";

const PR_URL = "https://github.com/acme/app/pull/39";
const CONFIG = {
  entry: { step: "build" },
  steps: [
    { name: "build", kind: "agent", next: "code_review_gate" },
    {
      name: "code_review_gate",
      kind: "human_gate",
      next: "done",
      gate: { onReject: { rerunStep: "build" } },
    },
  ],
  terminal: { step: "done" },
} as unknown as ProcessConfigLike;
const reviewedRun = run(11, "build", 1, "succeeded") as StepRun;
const gateRun = run(12, "code_review_gate", 1, "waiting", {
  kind: "human_gate",
  base_ref: "main",
}) as StepRun;
const ticket = {
  id: 7,
  project_id: 1,
  status: "waiting_gate",
  current_step: "code_review_gate",
} as unknown as TicketDetail;

const fetchMock = vi.fn();
let view: Mounted | null = null;

beforeEach(() => {
  fetchMock.mockImplementation(() =>
    Promise.resolve(new Response(JSON.stringify({ outcome: "accepted" }), { status: 200 })),
  );
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

async function gateWaiting(
  shown: StepRun = gateRun,
  over: { state?: string; merged?: boolean } = {},
): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  qc.setQueryData(keys.gatePullRequest(ticket.id), {
    ticket_id: ticket.id,
    number: 39,
    url: PR_URL,
    head_ref: "build/7-rows",
    base_ref: "main",
    ci: "passing",
    approved_by: [],
    changes_requested_by: ["reviewer"],
    state: "open",
    merged: false,
    ...over,
  });
  view = await mount(
    <QueryClientProvider client={qc}>
      <WorkspaceApproval
        ticket={ticket}
        step="code_review_gate"
        run={shown}
        config={CONFIG}
        runs={[reviewedRun, gateRun]}
        entries={[]}
        forge={{ kind: "github", origin: "https://github.com" }}
      />
    </QueryClientProvider>,
  );
  await settle();
  return view.container;
}

const posts = () =>
  fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === "POST")
    .map(([url]) => new URL(String(url), "http://api").pathname.slice(APP_PREFIX.length));

describe("WorkspaceApproval on a pull request gate", () => {
  it("offers no dashboard approve on a pull request gate", async () => {
    const page = await gateWaiting();
    const buttons = [...page.querySelectorAll("button")].map((b) => b.textContent ?? "");
    expect(buttons.some((name) => /approve/i.test(name))).toBe(false);
    const link = byText(page, "a", "Approve on GitHub");
    expect(link?.getAttribute("href")).toBe(PR_URL);
    expect(page.textContent).toContain("PR #39· build/7-rows into main");
    expect(page.textContent).toContain("CI passing");
  });

  it("says a pull request closed without a merge is closed, and offers no approve", async () => {
    const page = await gateWaiting(gateRun, { state: "closed", merged: false });
    expect(page.textContent).toContain("PR #39 was closed without merging");
    expect(page.textContent).not.toContain("waits for your Approve");
    expect(byText(page, "a", "Approve on GitHub")).toBeNull();
  });

  it("never shows the waiting gate's pull request on an earlier gate's tab", async () => {
    const earlier = run(9, "code_review_gate", 0, "approved", {
      kind: "human_gate",
      decided_by: "lead",
    }) as StepRun;
    const page = await gateWaiting(earlier);
    expect(page.textContent).not.toContain("#39");
    expect(byText(page, "a", "Approve on GitHub")).toBeNull();
    expect(page.textContent).toContain("Approver: lead");
  });

  it("sends a gate's change request against the reviewed agent run, not the gate", async () => {
    const page = await gateWaiting();
    await click(byText(page, "button", "Request changes"));
    await type(page.querySelector("textarea"), "Tighten the rows.");
    await click(byText(page, "button", "Send change request"));
    await settle();
    expect(posts().at(-1)).toBe(`/api/step-runs/${reviewedRun.id}/changes`);
  });
});
