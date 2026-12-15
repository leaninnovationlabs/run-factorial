// @vitest-environment happy-dom
// @vitest-environment-options {"settings":{"disableIframePageLoading":true}}
/**
 * A run's live preview starts a sandbox, so the workspace starts it only when its Live preview
 * tab is opened: a step tab's views, whichever is shown, never ask for it.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type { RunPreview } from "../../api/types/requests";
import type { StepRun } from "../../api/types/tickets";
import { AuthProvider } from "../../auth";
import { forgeHost } from "../../forge";
import { run } from "../../pages/TicketPage.fixture";
import { type Mounted, mount, settle } from "../../testDom";
import { LivePreviewTab } from "../activity/PreviewPane";
import { WorkspaceViews } from "./WorkspaceViews";
import type { View } from "./workspaceTabs";

let view: Mounted | null = null;
const forge = forgeHost(null, {});
const build = run(7, "build", 1, "succeeded", {
  runtime_run_id: "r-7",
  started_at: "2026-08-25T09:00:00Z",
  ended_at: "2026-08-25T09:10:00Z",
}) as StepRun;

const STARTABLE: RunPreview = {
  step_run_id: 7,
  urls: [],
  status: "none",
  reason: null,
  served_by_runtime: true,
  startable: true,
  unavailable: null,
  head_sha: null,
  uncommitted: false,
  stops_at: null,
  beside_session: false,
  renewing: false,
  restartable: false,
};

let start: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.spyOn(api, "authMe").mockRejectedValue(new ApiError(401, "no session"));
  vi.spyOn(api, "getRunActivity").mockResolvedValue({ turns: [] } as never);
  vi.spyOn(api, "getRunPreview").mockResolvedValue(STARTABLE);
  start = vi.spyOn(api, "startPreview").mockResolvedValue({ ...STARTABLE, status: "starting" });
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

function wrap(node: ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchInterval: false } },
  });
  return (
    <QueryClientProvider client={qc}>
      <AuthProvider>{node}</AuthProvider>
    </QueryClientProvider>
  );
}

describe("the live preview", () => {
  it.each<View>(["transcript", "audit"])("is not asked for by the %s view", async (shown) => {
    view = await mount(
      wrap(
        <WorkspaceViews
          ticketId={1}
          run={build}
          view={shown}
          latest={build}
          asking={false}
          awaitsReview={false}
          entries={[]}
          timeline={[]}
          spawn={undefined}
          repo="acme/app"
          forge={forge}
          tracker={null}
          approval={null}
          onSelectRun={() => {}}
          onAnswer={() => {}}
        />,
      ),
    );
    await settle(10);
    expect(api.getRunPreview).not.toHaveBeenCalled();
    expect(start).not.toHaveBeenCalled();
  });

  it("starts when its tab opens on the latest attempt", async () => {
    view = await mount(wrap(<LivePreviewTab run={build} forge={forge} autoStart />));
    await settle(10);
    expect(start).toHaveBeenCalledOnce();
  });
});
