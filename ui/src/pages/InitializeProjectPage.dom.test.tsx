// @vitest-environment happy-dom
/**
 * Initialize project: Skip writes nothing, a run does every step from the template and runtime
 * picked, or copies the default branch's own folder (picked for the person) with its permits and
 * a default process, stops at a failure, and a factorial branch already there is left to the
 * Process page.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { keys } from "../api/keys";
import { ADMIN_PERMISSIONS, holding } from "../api/organization.fixture";
import type { ProjectReadiness } from "../api/types/projects";
import type { Runtime } from "../api/types/runtimes";
import { byText, click, type Mounted, mount, settle } from "../testDom";
import { InitializeProjectPage } from "./InitializeProjectPage";
import { project } from "./project.fixture";

let view: Mounted | null = null;

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.reject(new TypeError("offline"))),
  );
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  window.localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const ID = 77;

const RUNTIME = {
  id: 1,
  slug: "team",
  name: "Team",
  type: "codex_bedrock",
  credential_names: [],
  // A sandbox runtime, so the project's allowlist has to permit it.
  details: { isolation: "e2b" },
} as unknown as Runtime;

const lane = (key: string) => ({
  key,
  yaml: `specVersion: factorial/v1\nkind: Process\nname: ${key}\n# runtime: claude-api\nsteps: []\n`,
  content: {},
  agents: [],
});

const TEMPLATES = {
  templates: [
    {
      key: "simple",
      title: "Simple template",
      description: "Plan, build, review.",
      lanes: [lane("primary")],
    },
    {
      key: "superpowers",
      title: "Superpowers template",
      description: "Brainstorm first.",
      lanes: [lane("superpowers")],
    },
  ],
};

function readiness(summary: string): ProjectReadiness {
  return {
    readiness: [
      {
        key: "config_branch",
        process: null,
        runtime_slug: null,
        state: summary === "missing" ? "blocked" : "warn",
        summary,
        detail: null,
        remedy: null,
      },
    ],
    warnings: [],
  } as unknown as ProjectReadiness;
}

async function mounted(
  options: { summary?: string; runtimesRead?: boolean; permissions?: string[] } = {},
): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  holding(qc, options.permissions ?? ADMIN_PERMISSIONS);
  qc.setQueryData(
    keys.project(ID),
    project({ id: ID, name: "widgets", github_repo: "northwind/widgets", active: false }),
  );
  qc.setQueryData(keys.projectReadiness(ID), readiness(options.summary ?? "missing"));
  qc.setQueryData(keys.processTemplates, TEMPLATES);
  if (options.runtimesRead !== false) qc.setQueryData(keys.runtimes, [RUNTIME]);
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/projects/${ID}/initialize`]}>
        <Routes>
          <Route path="/projects/:projectId/initialize" element={<InitializeProjectPage />} />
          <Route path="/projects/:projectId" element={<p data-opened>project page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await settle();
  return view.container;
}

/** Every route a run calls, answering as a repository with nothing in it yet would. */
function stubRun() {
  return {
    branch: vi
      .spyOn(api, "createConfigBranch")
      .mockResolvedValue({ branch: "factorial", sha: "abc" }),
    preview: vi.spyOn(api, "previewConfigBundle").mockResolvedValue({
      files: [
        { path: ".factorial/processes/process-primary.yaml", body: "x", present_in_repo: false },
      ],
    } as never),
    commit: vi.spyOn(api, "commitConfig").mockResolvedValue({} as never),
    sync: vi.spyOn(api, "syncProcessVersions").mockResolvedValue({
      sha: "def",
      results: [{ process: "ours", outcome: "created", version_id: 1 }],
      agent_warnings: [],
      default_process_moved: null,
    }),
    setDefault: vi.spyOn(api, "setDefaultProcess").mockResolvedValue({} as never),
    permits: vi.spyOn(api, "changePermits").mockResolvedValue({} as never),
    labels: vi.spyOn(api, "createLabels").mockResolvedValue({ created: ["factorial:new"] }),
    activate: vi.spyOn(api, "setProjectActive").mockResolvedValue({} as never),
  };
}

async function initialize(root: HTMLElement): Promise<void> {
  await click(byText(root, "button", "Initialize project"));
  await settle(20);
}

function status(root: HTMLElement, step: string): string | null | undefined {
  return root.querySelector(`[data-step="${step}"]`)?.getAttribute("data-status");
}

describe("Initialize project", () => {
  it("folds the overview away, and keeps it folded for the next project", async () => {
    let root = await mounted();
    const toggle = () =>
      [...root.querySelectorAll<HTMLButtonElement>("button[aria-expanded]")].find((button) =>
        button.textContent?.includes("Get widgets ready for its first ticket"),
      );
    expect(toggle()?.getAttribute("aria-expanded")).toBe("true");
    await click(toggle());
    expect(toggle()?.getAttribute("aria-expanded")).toBe("false");
    await view?.unmount();
    root = await mounted();
    expect(toggle()?.getAttribute("aria-expanded")).toBe("false");
    expect(byText(root, "button", "Initialize project")).not.toBeNull();
  });

  it("skips to the project, writing nothing", async () => {
    const root = await mounted();
    const calls = stubRun();
    await click(byText(root, "button", "Skip for now"));
    expect(root.querySelector("[data-opened]")).not.toBeNull();
    expect(calls.branch).not.toHaveBeenCalled();
  });

  it("creates the branch, commits the template on its runtime, labels, activates, then says how to start", async () => {
    const root = await mounted();
    const calls = stubRun();
    // The overview's "Enable the runtime" step says it; the Process page's note would repeat it.
    expect(root.textContent).not.toContain("also permits");
    await initialize(root);
    expect(calls.branch).toHaveBeenCalledWith(ID);
    const [, content, files] = calls.commit.mock.calls[0] ?? [];
    expect(content).toContain("\nruntime: team\n");
    expect(files).toEqual([{ path: ".factorial/processes/process-primary.yaml", body: "x" }]);
    expect(calls.setDefault).toHaveBeenCalledWith(ID, "primary");
    expect(calls.permits).toHaveBeenCalledWith(ID, { runtime_allowlist: { add: ["team"] } });
    expect(calls.labels).toHaveBeenCalledWith(ID);
    expect(calls.activate).toHaveBeenCalledWith(ID, true);
    expect(calls.commit.mock.invocationCallOrder[0] ?? 0).toBeLessThan(
      calls.labels.mock.invocationCallOrder[0] ?? 0,
    );
    expect(root.querySelector("[data-step=process]")?.textContent).toContain(
      "Add the Simple process",
    );
    expect(root.querySelector("h1")?.textContent).toBe("widgets");
    expect(root.textContent).toContain("You're all set");
    expect(root.textContent).toContain("runs the Simple process");
    expect(byText(root, "a", "Open an issue on GitHub")?.getAttribute("href")).toBe(
      "https://github.com/northwind/widgets/issues/new?labels=factorial%3Anew",
    );
  });

  it("stops at a failed step, shows its error, and leaves the rest to the project's pages", async () => {
    const root = await mounted();
    const calls = stubRun();
    calls.labels.mockRejectedValue(new Error("GitHub refused to create factorial:new."));
    await initialize(root);
    expect(status(root, "process")).toBe("done");
    expect(status(root, "labels")).toBe("failed");
    expect(status(root, "activate")).toBe("pending");
    expect(root.textContent).toContain("GitHub refused to create factorial:new.");
    expect(root.textContent).toContain("Not run");
    expect(calls.activate).not.toHaveBeenCalled();
    expect(byText(root, "a", "Open the project")).not.toBeNull();
  });

  it("offers no gallery for a repository that already has a factorial branch", async () => {
    const root = await mounted({ summary: "unknown head abc1234" });
    expect(root.textContent).toContain("Initializing isn't finished");
    expect(root.textContent).toContain("already has a factorial branch");
    expect(byText(root, "button", "Initialize project")).toBeNull();
  });
});
