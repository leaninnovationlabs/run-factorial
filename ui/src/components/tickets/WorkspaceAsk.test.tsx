// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run as runOf } from "../../pages/TicketPage.fixture";
import { APP_PREFIX } from "../../prefix";
import { byText, click, type Mounted, mount, settle, type } from "../../testDom";
import { WorkspaceAsk } from "./WorkspaceAsk";

const run = runOf(21, "review", 2, "interrupted") as StepRun;
const fetchMock = vi.fn();
let view: Mounted | null = null;

beforeEach(() => {
  fetchMock.mockImplementation(() =>
    Promise.resolve(new Response(JSON.stringify({ status: "accepted" }), { status: 200 })),
  );
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

const lastPost = () => {
  const [url, init] = fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === "POST")
    .at(-1) ?? [undefined, undefined];
  return {
    path: new URL(String(url), "http://api").pathname.slice(APP_PREFIX.length),
    body: JSON.parse(String((init as RequestInit).body)),
  };
};

it("resumes with no answer when only spaces were typed", async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await mount(
    <QueryClientProvider client={qc}>
      <WorkspaceAsk run={run} ticketId={7} question="Tick Task 2?" parked="question" />
    </QueryClientProvider>,
  );
  await type(view.container.querySelector("#workspace-answer"), "   ");
  await click(byText(view.container, "button", "Send and resume"));
  await settle();
  expect(lastPost()).toEqual({
    path: `/api/step-runs/${run.id}/resume-session`,
    body: { answer: null },
  });
});
