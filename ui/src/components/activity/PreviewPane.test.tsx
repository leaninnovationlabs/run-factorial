// @vitest-environment happy-dom
// @vitest-environment-options {"settings":{"disableIframePageLoading":true}}
/**
 * A run's preview against a polled URL: what it shows before one is published, and that a poll
 * only touches the frame when the answer changed — or when the pane moves to another attempt,
 * which remounts it even at the same URL.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import { keys } from "../../api/keys";
import type { OutputEntry, RunPreview } from "../../api/types/requests";
import type { StepRun } from "../../api/types/tickets";
import { AuthProvider } from "../../auth";
import { type ForgeHost, forgeHost } from "../../forge";
import { run } from "../../pages/TicketPage.fixture";
import { click, type Mounted, mount, settle } from "../../testDom";
import { LivePreviewTab } from "./PreviewPane";

let view: Mounted | null = null;

beforeEach(() => {
  vi.spyOn(api, "authMe").mockRejectedValue(new ApiError(401, "no session"));
  outputs({});
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const client = () =>
  new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchInterval: false, staleTime: Number.POSITIVE_INFINITY },
    },
  });

function Host({ shown, latest, forge }: { shown: StepRun; latest: StepRun; forge: ForgeHost }) {
  return (
    <LivePreviewTab key={shown.id} run={shown} forge={forge} autoStart={shown.id === latest.id} />
  );
}

function viewer(
  qc: QueryClient,
  shown: StepRun,
  latest: StepRun = shown,
  forge: ForgeHost = forgeHost(null, {}),
) {
  return (
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <Host shown={shown} latest={latest} forge={forge} />
      </AuthProvider>
    </QueryClientProvider>
  );
}

const NONE: RunPreview = {
  step_run_id: 0,
  urls: [],
  status: "none",
  reason: null,
  served_by_runtime: false,
  startable: false,
  unavailable: null,
  head_sha: null,
  uncommitted: false,
  stops_at: null,
  beside_session: false,
  renewing: false,
  restartable: false,
};

function answers(...previews: Partial<RunPreview>[]) {
  const spy = vi.spyOn(api, "getRunPreview");
  for (const preview of previews) {
    spy.mockImplementationOnce(async (stepRunId) => ({
      ...NONE,
      ...preview,
      step_run_id: stepRunId,
    }));
  }
}

/** The same answer to every poll, for a pane that asks more than once. */
function always(preview: Partial<RunPreview>) {
  vi.spyOn(api, "getRunPreview").mockImplementation(async (stepRunId) => ({
    ...NONE,
    ...preview,
    step_run_id: stepRunId,
  }));
}

/** Each run's output entries, by run id; a run not named has none. */
function outputs(byRun: Record<number, OutputEntry[]>) {
  vi.spyOn(api, "getRunOutputs").mockImplementation(async (stepRunId) => ({
    step_run_id: stepRunId,
    entries: byRun[stepRunId] ?? [],
    cut_off: false,
    changed_files: [],
  }));
}

function publishes(...urls: (string | null)[]) {
  answers(...urls.map((url) => ({ urls: url ? [{ service: null, url }] : [] })));
}

async function poll(qc: QueryClient) {
  await act(() => qc.refetchQueries());
  await settle();
}

const WEB = { service: "web", url: "https://3000-x.e2b.test" };
const frame = () => document.querySelector("iframe");
const build = (id: number, attempt: number) => run(id, "build", attempt, "succeeded") as StepRun;

describe("the preview", () => {
  it("keeps the frame through an unchanged poll and moves it for a new URL", async () => {
    const qc = client();
    publishes(
      "https://preview.example/a",
      "https://preview.example/a",
      "https://preview.example/b",
    );
    view = await mount(viewer(qc, build(7, 1)));
    await settle();
    const first = frame();
    expect(first?.getAttribute("src")).toBe("https://preview.example/a");
    // No popups or modal dialogs: a preview must not draw over the dashboard (design.md §7.9).
    expect(first?.getAttribute("sandbox")).toBe("allow-scripts allow-same-origin allow-forms");

    await poll(qc);
    expect(frame()).toBe(first);

    await poll(qc);
    expect(frame()?.getAttribute("src")).toBe("https://preview.example/b");
  });

  it("remounts the frame for another attempt at the same URL", async () => {
    const qc = client();
    publishes("https://preview.example/a");
    // Already answered, as it is when a reader goes back to an attempt they had open: no
    // loading state comes between the two frames to remount it by accident.
    qc.setQueryData(keys.runPreview(9), {
      ...NONE,
      step_run_id: 9,
      urls: [{ service: null, url: "https://preview.example/a" }],
    });
    view = await mount(viewer(qc, build(7, 1)));
    await settle();
    const first = frame();

    await view.rerender(viewer(qc, build(9, 2)));
    await settle();

    expect(frame()).not.toBeNull();
    expect(frame()).not.toBe(first);
    expect(frame()?.getAttribute("title")).toBe("build preview, attempt 2");
  });

  it("offers Start on a kept run, and sends it", async () => {
    answers({ served_by_runtime: true, startable: true });
    const start = vi.spyOn(api, "startPreview").mockResolvedValue({
      ...NONE,
      step_run_id: 7,
      served_by_runtime: true,
      status: "starting",
    });
    view = await mount(viewer(client(), build(7, 1), build(9, 2)));
    await settle();

    await click(button("Start preview"));
    await settle();

    expect(start).toHaveBeenCalledWith(7);
    expect(document.body.textContent).toContain("Starting the preview");
  });

  it("frames the first service and links the others", async () => {
    answers({
      served_by_runtime: true,
      status: "ready",
      urls: [
        { service: "web", url: "https://3000-sbx.e2b.app" },
        { service: "api", url: "https://8000-sbx.e2b.app" },
      ],
    });
    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(frame()?.getAttribute("src")).toBe("https://3000-sbx.e2b.app");
    expect(link("Open api")?.getAttribute("href")).toBe("https://8000-sbx.e2b.app");
    expect(button("Stop preview")).not.toBeNull();
  });

  it("says why a preview failed, and offers Start again", async () => {
    answers({
      served_by_runtime: true,
      startable: true,
      status: "failed",
      reason: "setup failed:\nnpm ERR! boom",
    });
    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(document.body.textContent).toContain(
      "The preview couldn't startPress Start preview to try again.",
    );
    expect(document.querySelector("details:not([open]) pre")?.textContent).toBe(
      "setup failed:\nnpm ERR! boom",
    );
    expect(button("Start preview")).not.toBeNull();
  });

  it("says when hours refused a preview, in place of advice to start it again", async () => {
    const reason =
      "this organization used its 2 hours of compute time for the week. Start the preview again after Monday, 2026-08-24 00:00 UTC";
    answers({
      served_by_runtime: true,
      startable: true,
      status: "failed",
      code: "no_hours",
      reason,
    });
    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(document.body.textContent).toContain(`The preview couldn't startT${reason.slice(1)}.`);
    expect(document.body.textContent).not.toContain("to try again");
    expect(document.querySelector("details")).toBeNull();
  });

  it("warns when the sandbox holds changes no commit has", async () => {
    answers({
      served_by_runtime: true,
      status: "ready",
      uncommitted: true,
      head_sha: "0123abcdef",
      urls: [{ service: "web", url: "https://3000-s.e2b.app" }],
    });
    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(document.body.textContent).toContain("uncommitted changes");
    expect(document.body.textContent).toContain("0123abc");
    expect(document.body.textContent).toContain("The pull request's diff is what merges.");
  });

  it("calls it a merge request on GitLab", async () => {
    answers({
      served_by_runtime: true,
      status: "ready",
      uncommitted: true,
      head_sha: null,
      urls: [{ service: "web", url: "https://3000-s.e2b.app" }],
    });
    const gitlab = forgeHost({ kind: "gitlab" }, {});
    view = await mount(viewer(client(), build(7, 1), build(7, 1), gitlab));
    await settle();

    expect(document.body.textContent).toContain(
      "This preview can show files that are not in the merge request. The merge request's diff is what merges.",
    );
  });

  it("starts the preview by itself on the latest attempt, once", async () => {
    // The answer is a start the loop declined, so the cache moves on with Start still offered.
    const start = vi.spyOn(api, "startPreview").mockResolvedValue({
      ...NONE,
      step_run_id: 7,
      status: "stopped",
      served_by_runtime: true,
      startable: true,
    });
    always({ status: "none", served_by_runtime: true, startable: true });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(start).toHaveBeenCalledOnce();
  });

  it("waits for a click on an older attempt", async () => {
    const start = vi.spyOn(api, "startPreview");
    always({ status: "none", served_by_runtime: true, startable: true });

    view = await mount(viewer(client(), build(7, 1), build(9, 2)));
    await settle();

    expect(start).not.toHaveBeenCalled();
  });

  it("does not start a failed preview by itself", async () => {
    const start = vi.spyOn(api, "startPreview");
    always({ status: "failed", served_by_runtime: true, startable: true, reason: "boom" });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(start).not.toHaveBeenCalled();
  });

  it("does not start a renewing preview by itself: the loop already asked", async () => {
    const start = vi.spyOn(api, "startPreview");
    always({ status: "stopped", served_by_runtime: true, startable: true, renewing: true });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(start).not.toHaveBeenCalled();
  });

  it("warns five minutes before an idle close and keeps it running on request", async () => {
    const soon = new Date(Date.now() + 4 * 60_000).toISOString();
    always({ status: "ready", served_by_runtime: true, stops_at: soon, urls: [WEB] });
    const keep = vi
      .spyOn(api, "keepPreview")
      .mockResolvedValue({ ...NONE, step_run_id: 7, status: "ready", urls: [WEB] });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();
    expect(document.body.textContent).toContain("Stopping at");
    expect(document.body.textContent).toContain(
      "The preview stops then because nobody is using it.",
    );
    await click(button("Keep running"));

    expect(keep).toHaveBeenCalledOnce();
  });

  it("does not warn while the close is more than five minutes away", async () => {
    const later = new Date(Date.now() + 20 * 60_000).toISOString();
    always({ status: "ready", served_by_runtime: true, stops_at: later, urls: [WEB] });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(document.body.textContent).not.toContain("Stopping at");
  });

  it("offers Restart while serving, and says when it runs beside a session", async () => {
    always({
      status: "ready",
      served_by_runtime: true,
      restartable: true,
      beside_session: true,
      urls: [WEB],
    });
    const start = vi
      .spyOn(api, "startPreview")
      .mockResolvedValue({ ...NONE, step_run_id: 7, status: "starting" });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();
    expect(document.body.textContent).toContain(
      "Until it finishes, the app can't call outside services.",
    );
    await click(button("Restart"));

    expect(start).toHaveBeenCalledWith(7, true);
  });

  it("shows a renewing preview as coming back, not as stopped", async () => {
    always({ status: "stopped", served_by_runtime: true, renewing: true });

    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(document.body.textContent).toContain("Restarting the preview");
  });

  it("says a preview stopped for idle, and offers Start", async () => {
    always({ status: "stopped", served_by_runtime: true, startable: true, reason: "idle" });

    view = await mount(viewer(client(), build(7, 1), build(9, 2)));
    await settle();

    expect(document.body.textContent).toContain("Stopped after it sat idle.");
    expect(button("Start preview")).not.toBeNull();
  });

  it("leaves a person's Stop alone after it first saw the preview running", async () => {
    const qc = client();
    const start = vi
      .spyOn(api, "startPreview")
      .mockResolvedValue({ ...NONE, step_run_id: 7, status: "starting" });
    answers(
      { status: "ready", served_by_runtime: true, urls: [WEB] },
      { status: "stopped", served_by_runtime: true, startable: true, reason: "stopped by a@x.dev" },
    );

    view = await mount(viewer(qc, build(7, 1)));
    await settle();
    await poll(qc);

    expect(start).not.toHaveBeenCalled();
    await click(button("Start preview"));
    expect(start).toHaveBeenCalledOnce();
  });

  it("leaves an idle close alone after it first saw the preview running", async () => {
    const qc = client();
    const start = vi.spyOn(api, "startPreview");
    answers(
      { status: "ready", served_by_runtime: true, urls: [WEB] },
      { status: "stopped", served_by_runtime: true, startable: true, reason: "idle" },
    );

    view = await mount(viewer(qc, build(7, 1)));
    await settle();
    await poll(qc);

    expect(start).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("Stopped after it sat idle.");
  });

  it("leaves a failed renewal alone after it first saw the preview renewing", async () => {
    const qc = client();
    const start = vi.spyOn(api, "startPreview");
    answers(
      { status: "stopped", served_by_runtime: true, startable: true, renewing: true },
      {
        status: "stopped",
        served_by_runtime: true,
        startable: true,
        reason: "renewal\nkilled: out of memory",
      },
    );

    view = await mount(viewer(qc, build(7, 1)));
    await settle();
    await poll(qc);

    expect(start).not.toHaveBeenCalled();
  });

  it("shows the idle warning as the clock reaches five minutes before the close", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    try {
      const closes = new Date(Date.now() + 6 * 60_000).toISOString();
      always({ status: "ready", served_by_runtime: true, stops_at: closes, urls: [WEB] });

      view = await mount(viewer(client(), build(7, 1)));
      await settle();
      expect(document.body.textContent).not.toContain("Stopping at");

      await act(async () => {
        await vi.advanceTimersByTimeAsync(75_000);
      });

      expect(document.body.textContent).toContain("Stopping at");
    } finally {
      vi.useRealTimers();
    }
  });

  it("says why a runtime-served preview cannot start", async () => {
    answers({ served_by_runtime: true, unavailable: "previews run in a cloud sandbox" });
    view = await mount(viewer(client(), build(7, 1)));
    await settle();

    expect(document.body.textContent).toContain("previews run in a cloud sandbox");
    expect(button("Start preview")).toBeNull();
  });
});

function button(name: string): HTMLButtonElement | null {
  return (
    [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === name) ?? null
  );
}

function link(name: string): HTMLAnchorElement | null {
  return [...document.querySelectorAll("a")].find((a) => a.textContent?.trim() === name) ?? null;
}
