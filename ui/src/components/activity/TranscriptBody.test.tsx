// @vitest-environment happy-dom
/**
 * An `AskUserQuestion` call's question and answer under it. Both are agent- or human-typed
 * strings, so they must reach the page as text, never as markup. Then what a transcript with no
 * turns, or none left, says instead.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type { RunActivityResponse } from "../../api/types/requests";
import type { StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import { GITHUB_FORGE, type Mounted, mount, settle } from "../../testDom";
import { TranscriptBody } from "./Transcript";

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const ask = (question: string, answer: string | null, ok: boolean | null = answer !== null) => ({
  tool: "AskUserQuestion",
  target: null,
  ok,
  result: null,
  question,
  answer,
});

it("shows each question and its answer as text, and whether one may still come", async () => {
  const activity: RunActivityResponse = {
    step_run_id: 7,
    runtime_run_id: "7-build-agent-abc",
    turns: [
      {
        index: 1,
        text: [],
        thinking: [],
        tools: [ask("<b>Include</b> archived rows?", "<img src=x onerror=alert(1)>")],
      },
      { index: 2, text: [], thinking: [], tools: [ask("Ship it?", null, null)] },
      { index: 3, text: [], thinking: [], tools: [ask("Merge it?", null, false)] },
    ],
    milestones: [],
    outcome: null,
    cost_usd: null,
    truncated: false,
  };
  vi.spyOn(api, "getRunActivity").mockResolvedValue(activity);
  const shown = run(7, "build", 1, "succeeded", {
    runtime_run_id: "7-build-agent-abc",
  }) as StepRun;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  view = await mount(
    <QueryClientProvider client={qc}>
      <TranscriptBody run={shown} />
    </QueryClientProvider>,
  );
  await settle();

  const log = view.container.querySelector('[role="log"]');
  expect(log?.querySelector("b, img")).toBeNull();
  expect(log?.textContent).toContain("<b>Include</b> archived rows?");
  expect(log?.textContent).toContain("<img src=x onerror=alert(1)>");
  expect(log?.textContent).toMatch(/Ship it\?.*No answer yet/);
  expect(log?.textContent).toMatch(/Merge it\? Answer: No answer(?! yet)/);
});

async function shownFor(status: string, answer: () => Promise<RunActivityResponse>) {
  vi.spyOn(api, "getRunActivity").mockImplementation(answer);
  const shown = run(7, "build", 1, status, { runtime_run_id: "7-build-agent-abc" }) as StepRun;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await mount(
    <QueryClientProvider client={qc}>
      <TranscriptBody run={shown} />
    </QueryClientProvider>,
  );
  await settle();
  return view.container.textContent ?? "";
}

const EMPTY: RunActivityResponse = {
  step_run_id: 7,
  runtime_run_id: "7-build-agent-abc",
  turns: [],
  milestones: [],
  outcome: null,
  cost_usd: null,
  truncated: false,
};

it("says an ended run with no turns recorded none, rather than none yet", async () => {
  const text = await shownFor("succeeded", async () => EMPTY);
  expect(text).toContain("This run recorded no output");
  expect(text).not.toContain("yet");
});

it("says a live run with no turns has captured nothing yet", async () => {
  const text = await shownFor("running", async () => EMPTY);
  expect(text).toContain("Nothing captured yet");
});

it("says a purged transcript was deleted, and what the ticket still holds", async () => {
  const text = await shownFor("succeeded", async () => {
    throw new ApiError(410, "gone");
  });
  expect(text).toContain(
    "Transcript deletedThis run's transcript was deleted after it finished. Its activity and costs are still on the ticket.",
  );
});

it("renders a final message's heading, paragraphs and list as separate blocks", async () => {
  const message = [
    "The fix is ready for approval.",
    "",
    "**Key findings**",
    "",
    "- Pump 3 lost pressure at 14:02",
    "- The cause is a worn seal",
  ].join("\n");
  vi.spyOn(api, "getRunActivity").mockResolvedValue({
    step_run_id: 7,
    runtime_run_id: "7-build-agent-abc",
    turns: [{ index: 1, text: [message], thinking: [], tools: [] }],
    milestones: [],
    outcome: null,
    cost_usd: null,
    truncated: false,
  });
  const shown = run(7, "build", 1, "succeeded", { runtime_run_id: "7-build-agent-abc" }) as StepRun;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await mount(
    <QueryClientProvider client={qc}>
      <TranscriptBody run={shown} />
    </QueryClientProvider>,
  );
  await settle();

  const log = view.container.querySelector('[role="log"]');
  const items = [...(log?.querySelectorAll("ul > li") ?? [])].map((li) => li.textContent);
  expect(items).toEqual(["Pump 3 lost pressure at 14:02", "The cause is a worn seal"]);
  const paragraphs = [...(log?.querySelectorAll("p") ?? [])].map((p) => p.textContent);
  expect(paragraphs).toContain("The fix is ready for approval.");
  expect(paragraphs).toContain("Key findings");
});

it("opens an ended run on its summary: status, its pull request and its last word", async () => {
  const activity: RunActivityResponse = {
    step_run_id: 7,
    runtime_run_id: "7-build-agent-abc",
    turns: [
      {
        index: 1,
        text: [],
        thinking: [
          "I should read the spec first, then the failing test, and only then touch code.",
        ],
        tools: [
          { tool: "Read", target: "a.ts", ok: true, result: null, question: null, answer: null },
          { tool: "Read", target: "b.ts", ok: true, result: null, question: null, answer: null },
          { tool: "Bash", target: "make", ok: false, result: "boom", question: null, answer: null },
          {
            tool: "mcp__linear__get",
            target: null,
            ok: true,
            result: null,
            question: null,
            answer: null,
          },
        ],
      },
      {
        index: 2,
        text: [
          "Opened https://github.com/o/r/pull/56 at commit abc1234f for src/app/x.ts, colour ab12cd34, like https://evil.test/o/r/pull/57",
        ],
        thinking: [],
        tools: [],
      },
    ],
    milestones: ["session started"],
    outcome: null,
    cost_usd: null,
    truncated: false,
  };
  vi.spyOn(api, "getRunActivity").mockResolvedValue(activity);
  const shown = run(7, "build", 1, "succeeded", { runtime_run_id: "7-build-agent-abc" }) as StepRun;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await mount(
    <QueryClientProvider client={qc}>
      <TranscriptBody run={shown} repo={{ name: "o/r", forge: GITHUB_FORGE }} />
    </QueryClientProvider>,
  );
  await settle();
  const summary = view.container.querySelector('[aria-label="Run summary"]');
  // The run's header says the status; the card does not repeat it.
  expect(summary?.textContent).not.toContain("Succeeded");
  const pull = summary?.querySelector("a");
  expect(pull?.textContent).toBe("PR #56");
  expect(pull?.getAttribute("href")).toBe("https://github.com/o/r/pull/56");
  // The agent wrote the URL: one outside the project's repository is never a link.
  expect(summary?.querySelectorAll("a")).toHaveLength(1);
  expect(summary?.textContent).toContain("PR #57");
  expect(view.container.textContent).not.toContain("session started");

  const log = view.container.querySelector('[role="log"]');
  expect(log?.textContent).toContain("Ran 1 command · Read 2 files · Used linear");
  expect(log?.querySelectorAll("[data-turn-dot]").length).toBe(2);
  expect(log?.querySelector("[data-turn-dot]")?.getAttribute("data-turn-dot")).toBe(
    "bg-chart-danger",
  );
  // Only the matched pull request URL is a link; the commit and the path are text.
  expect(log?.querySelectorAll('ol ul[aria-label="Mentioned"] a').length).toBe(1);
  expect(log?.querySelectorAll('ol ul[aria-label="Mentioned"] code').length).toBe(3);
  expect(log?.textContent).toContain("abc1234f");
  const chipped = [...(log?.querySelectorAll("ol code") ?? [])].map((c) => c.textContent);
  expect(chipped).not.toContain("ab12cd34");
  expect(log?.textContent).toContain("src/app/x.ts");
  const reasoning = [...(log?.querySelectorAll("button[aria-expanded]") ?? [])].find((button) =>
    button.textContent?.endsWith("(reasoning)"),
  );
  expect(reasoning?.textContent).toContain("I should read the spec");
  expect(reasoning?.getAttribute("aria-expanded")).toBe("false");
});
