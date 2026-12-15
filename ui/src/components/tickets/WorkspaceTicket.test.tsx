// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TicketDetail, TimelineEntry } from "../../api/types/tickets";
import { GITHUB_FORGE, GITHUB_TRACKER, type Mounted, mount, settle } from "../../testDom";
import { WorkspaceTicket } from "./WorkspaceTicket";

const ticket = {
  id: 7,
  project_id: 1,
  external_key: "38",
  status: "running",
  current_step: "build",
} as unknown as TicketDetail;
const ISSUE = {
  ticket_id: 7,
  repo: "acme/repo",
  key: "38",
  title: "Denser rows",
  body: "The body text",
  state: "open",
  author: "lead",
  created_at: "2026-12-13T10:00:00Z",
  updated_at: null,
  comment_count: 1,
  assignees: [],
  labels: [],
};
const COMMENT = {
  kind: "comment",
  id: "c1",
  at: "2026-12-13T11:00:00Z",
  actor: "someone",
  is_bot: false,
  body: '<img src=x onerror="alert(1)"> **hi**',
  event: null,
  labels: [],
  detail: null,
};

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.unstubAllGlobals();
});

const EXITED = {
  id: 90,
  type: "ticket_exited",
  details: { via: "issue_closed" },
  created_at: "2026-12-13T12:00:00Z",
};

async function show(activity: Response, entries: TimelineEntry[] = []): Promise<HTMLElement> {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        String(url).includes("/issue/activity")
          ? activity
          : new Response(JSON.stringify(ISSUE), { status: 200 }),
      ),
    ),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await mount(
    <QueryClientProvider client={qc}>
      <WorkspaceTicket
        ticket={ticket}
        scene="running"
        tracker={GITHUB_TRACKER}
        forge={GITHUB_FORGE}
        entries={entries}
        gateSteps={new Set()}
      />
    </QueryClientProvider>,
  );
  await settle(20);
  return view.container;
}

describe("WorkspaceTicket", () => {
  it("shows a comment's markup as text", async () => {
    const page = await show(
      new Response(JSON.stringify({ items: [COMMENT], older: null }), { status: 200 }),
    );
    expect(page.querySelector("img[onerror]")).toBeNull();
    expect(page.querySelector("img")).toBeNull();
    expect([...page.querySelectorAll("strong")].some((el) => el.textContent === "hi")).toBe(true);
  });

  it.each([
    [501, "the tracker serves no activity"],
    [404, "the server is older than the route"],
  ])("falls back to the body with a note when %s: %s", async (status) => {
    const page = await show(new Response(JSON.stringify({ detail: "not here" }), { status }), [
      EXITED,
    ]);
    expect(page.textContent).toContain("The body text");
    expect(page.textContent).toContain("This ticket source doesn't show its activity here.");
    // Factorial's own log still shows: it does not come from the tracker.
    expect(page.querySelector('[aria-label="Activity"]')?.textContent).toContain("Exited");
  });
});
