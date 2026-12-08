// @vitest-environment happy-dom
/**
 * One configuration page: which of them run the repo-side probes on arrival, the page an address
 * nobody built gets, the pages that hold several requirements: Git Source, Tickets, Runtime, and
 * what a reader who may not change the config is left with.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { UNREACHABLE } from "../api/http";
import { ADMIN_PERMISSIONS, holding, MEMBER_PERMISSIONS } from "../api/organization.fixture";
import { keys } from "../api/queries";
import { TRACKERS } from "../api/trackers.fixture";
import type { ReadinessCheck, ReadinessItem } from "../api/types/config";
import type { ProjectDetail } from "../api/types/projects";
import { APP_PREFIX } from "../prefix";
import { byText, choose, click, type Mounted, mount, press, settle, type } from "../testDom";
import { ProjectConfigurationSectionPage } from "./ProjectConfigurationSectionPage";
import { PROJECT_ID, project } from "./project.fixture";

const fetchMock = vi.fn();
let view: Mounted | null = null;

beforeEach(() => {
  fetchMock.mockImplementation(() => Promise.reject(new TypeError("offline")));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

async function page(
  section: string,
  over: Partial<ProjectDetail> = {},
  permissions = ADMIN_PERMISSIONS,
): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  holding(qc, permissions);
  qc.setQueryData(keys.project(PROJECT_ID), project(over));
  // The list refuses anyone else, so only such a reader's page has it to read.
  if (permissions.includes("runtimes:manage")) qc.setQueryData(keys.runtimes, []);
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT_ID}/configuration/${section}`]}>
        <Routes>
          <Route
            path="/projects/:projectId/configuration/:section"
            element={<ProjectConfigurationSectionPage />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await settle();
  return view.container;
}

const paths = () =>
  fetchMock.mock.calls.map(([url]) =>
    new URL(String(url), "http://api").pathname.slice(APP_PREFIX.length),
  );

const SECRETS = {
  key: "secrets" as const,
  process: null,
  runtime_slug: null,
  state: "ok" as const,
  summary: "every declared secret is stored",
  detail: null,
  remedy: null,
  link: null,
};

describe("a configuration page", () => {
  it("runs the repo-side probes when its own row is one of them", async () => {
    const root = await page("repository-setup");
    expect(root.querySelector("h1")?.textContent).toBe("Git source");
    expect(paths()).toContain(`/api/projects/${PROJECT_ID}/readiness`);
    // Nothing answered, and the page says so rather than leaving the row "not checked".
    expect(root.textContent).toContain("Couldn't check the repository");
  });

  it("reads nothing from the repository for a row the project's own payload answers", async () => {
    const root = await page("secrets", { readiness: [SECRETS] });
    expect(root.querySelector("h1")?.textContent).toBe("Secrets");
    expect(root.textContent).toContain("Ready");
    expect(root.textContent).toContain("every declared secret is stored");
    expect(paths()).not.toContain(`/api/projects/${PROJECT_ID}/readiness`);
  });

  it("names itself and nothing above it: the frame says where it is", async () => {
    const root = await page("details");
    expect(root.querySelector("h1")?.textContent).toBe("Details");
    expect(root.querySelector('nav[aria-label="Breadcrumbs"]')).toBeNull();
  });

  it("says so for a section nobody built, with the way back to the overview", async () => {
    const root = await page("plumbing");
    expect(root.querySelector("h1")?.textContent).toBe("Page not found");
    expect(root.querySelector(`a[href="/projects/${PROJECT_ID}/configuration"]`)).not.toBeNull();
    expect(paths()).not.toContain(`/api/projects/${PROJECT_ID}/readiness`);
  });
});

/** Only a paused project with no tickets may change its host. */
const PAUSED = { active: false };

const OUT_OF_REACH: ReadinessItem = {
  key: "app_access",
  process: null,
  runtime_slug: null,
  state: "blocked",
  summary: "northwind/harbor-invoices is not in reach",
  detail: "the App is installed on northwind but cannot see northwind/harbor-invoices",
  remedy: null,
  link: "https://github.com/organizations/northwind/settings/installations/1",
};

function answer(readiness: ReadinessItem[]) {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    const path = new URL(String(url), "http://api").pathname;
    const json = (body: unknown) =>
      Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    if (path.endsWith("/readiness")) return json({ readiness, warnings: [] });
    if (path.endsWith("/api/trackers")) return json(TRACKERS);
    if (path.endsWith("/github-connection") && !init?.method) return json(STORED);
    if (init?.method === "PATCH") return json(project(JSON.parse(String(init.body))));
    if (init?.method === "PUT") return json({ ...SOURCE, ...JSON.parse(String(init.body)) });
    return Promise.reject(new TypeError("offline"));
  });
}

/** A stored token: its list is asked for at once, and the offline answer leaves the typed field. */
const STORED = {
  mode: "token",
  app_id: "",
  bot_login: "",
  installations: {},
  private_key_set: false,
  webhook_secret_set: false,
  token_set: true,
  webhook_url: "",
};

/** The typed field, once the list the connection asked for has failed. */
async function repoField(root: HTMLElement): Promise<HTMLInputElement | null> {
  const list = byText(root, "button", "List repositories");
  if (list) await click(list);
  await settle(5);
  return field(root, "Repository URL");
}

const SOURCE = {
  id: 1,
  project_id: PROJECT_ID,
  kind: "github",
  external_ref: "northwind/harbor-invoices",
  webhook_secret_ref: null,
  last_polled_at: null,
  created_at: "2026-10-01T00:00:00Z",
};

/** The control a label names, matched whole: "Repository" is not "Repository host". */
function field(root: HTMLElement, label: string): HTMLInputElement | null {
  const tag = [...root.querySelectorAll("label")].find(
    (l) => l.textContent?.replace(/\s*\*$/, "").trim() === label,
  );
  return tag ? (document.getElementById(tag.htmlFor) as HTMLInputElement | null) : null;
}

const UNPROTECTED: ReadinessItem = {
  key: "branch_protection",
  process: null,
  runtime_slug: null,
  state: "warn",
  summary: "main is not protected",
  detail: null,
  remedy: "gh api -X PUT repos/northwind/harbor-invoices/branches/main/protection --input -",
  link: null,
};

const check = (key: string, title: string, passed: boolean, fix: Partial<ReadinessCheck> = {}) => ({
  key,
  title,
  description: `${title}: what it holds`,
  passed,
  remedy: null,
  link: null,
  ...fix,
});

const PROTECTION_CHECKED: ReadinessItem = {
  ...UNPROTECTED,
  summary: "main: stale approvals not dismissed",
  remedy: null,
  checks: [
    check("protected", "Has a protection rule", true),
    {
      // The server sends a passing check's command too; the page keeps it to itself.
      ...check("approval", "Requires an approving review", true, {
        remedy: "gh api -X PATCH … -F required_approving_review_count=1",
      }),
      description: "A pull request needs one approval before it merges.",
    },
    check("dismiss_stale", "Dismisses stale approvals", false, {
      remedy:
        "gh api -X PATCH repos/northwind/harbor-invoices/branches/main/protection/required_pull_request_reviews -F dismiss_stale_reviews=true",
    }),
  ],
};

const CONFIG_RULES: ReadinessItem = {
  ...UNPROTECTED,
  key: "config_branch_rules",
  state: "warn",
  summary: "factorial: pull_request stops the builder's commits",
  remedy: null,
  checks: [
    check("no_force_push", "Blocks force-push", true),
    check("no_deletion", "Blocks deletion", true),
    check("builder_can_commit", "Lets the builder commit", false, {
      link: "https://github.com/northwind/harbor-invoices/settings/rules",
    }),
  ],
};

function patches() {
  return fetchMock.mock.calls
    .filter(([, init]) => init?.method === "PATCH")
    .map(([, init]) => JSON.parse(String(init?.body)));
}

describe("Process", () => {
  it("speaks once for an unknown head, not again for the config never being synced", async () => {
    answer([
      {
        ...UNPROTECTED,
        key: "config_branch",
        summary: "unknown head eeeeeee",
        detail: "Another Factorial install wrote it.",
      },
    ]);
    const root = await page("process", {
      readiness: [
        {
          ...UNPROTECTED,
          key: "process_config",
          state: "blocked",
          summary: "never synced",
          detail: "No process yet. Sync one from the repository.",
        },
      ],
    });
    await settle(20);
    expect(root.textContent).toContain("Review the factorial branch before Factorial syncs it");
    expect(root.textContent).not.toContain("never synced");
    expect(root.textContent).not.toContain("Sync one from the repository");
  });

  const NEVER_SYNCED: ReadinessItem = {
    ...SECRETS,
    key: "process_config",
    state: "blocked",
    summary: "never synced",
    detail: "No process yet. Sync one from the repository.",
  };
  const NOT_CONNECTED: ReadinessItem = {
    ...SECRETS,
    key: "github_connection",
    state: "blocked",
    summary: "not connected",
    detail: "No GitHub connection. Connect this project to GitHub with an App or a token.",
  };
  const button = (root: HTMLElement, name: string) =>
    [...root.querySelectorAll<HTMLButtonElement>("button")].find(
      (each) => each.textContent === name,
    );

  it("says once that GitHub isn't connected, with where to connect, and shuts Edit and Sync", async () => {
    // It said "never synced" with advice to sync, the server's sentence with a bare link, and
    // "press Edit config, then Commit and sync": three things, none naming the cause.
    const root = await page("process", { readiness: [NEVER_SYNCED, NOT_CONNECTED], processes: [] });
    await settle(20);
    const notice = byText(root, "h3", "Connect this project to GitHub")?.closest("section");
    expect(notice?.textContent).toContain("no GitHub connection yet");
    expect(byText(notice as HTMLElement, "a", "Connect GitHub")?.getAttribute("href")).toBe(
      `/projects/${PROJECT_ID}/configuration/repository-setup`,
    );
    expect(byText(notice as HTMLElement, "a", "GitHub App guide")?.getAttribute("href")).toBe(
      "https://www.runfactorial.com/docs/github-app/",
    );
    expect(root.textContent).not.toContain("never synced");
    expect(root.textContent).not.toContain("Sync one from the repository");
    expect(root.textContent).not.toContain("Commit and sync");
    expect(button(root, "Edit config")?.disabled).toBe(true);
    expect(button(root, "Sync config")?.disabled).toBe(true);
    expect(root.textContent).not.toContain("Connect GitHub first");
  });

  it("asks a reader who may not connect it to ask an admin, with no Connect button", async () => {
    const root = await page(
      "process",
      { readiness: [NEVER_SYNCED, NOT_CONNECTED], processes: [] },
      MEMBER_PERMISSIONS,
    );
    await settle(20);
    const notice = byText(root, "h3", "Connect this project to GitHub")?.closest("section");
    expect(notice?.textContent).toContain("Ask a project admin to connect it.");
    expect(byText(notice as HTMLElement, "a", "Connect GitHub")).toBeNull();
  });

  const REFUSED: ReadinessItem = {
    ...SECRETS,
    key: "app_access",
    state: "blocked",
    summary: "GitHub rejected this project's access token",
    detail: "Save a new token on Git source.",
  };
  const CONNECTED: ReadinessItem = { ...NOT_CONNECTED, state: "ok", summary: "connected" };

  it("shuts Edit and Sync while GitHub refuses a stored connection, and says where to fix it", async () => {
    answer([REFUSED]);
    const root = await page("process", { readiness: [NEVER_SYNCED, CONNECTED], processes: [] });
    await settle(20);
    const notice = byText(
      root,
      "h3",
      "Fix the GitHub connection before you edit the process",
    )?.closest("section");
    expect(notice?.textContent).toContain("GitHub rejected this project's access token");
    expect(byText(notice as HTMLElement, "a", "Open Git source")?.getAttribute("href")).toBe(
      `/projects/${PROJECT_ID}/configuration/repository-setup`,
    );
    expect(root.textContent).not.toContain("never synced");
    expect(button(root, "Edit config")?.disabled).toBe(true);
    expect(button(root, "Sync config")?.disabled).toBe(true);
  });

  it("leaves the process open when only the intake repository is out of reach", async () => {
    answer([
      {
        ...REFUSED,
        summary: "northwind/intake is not in reach",
        checks: [
          check("northwind/harbor-invoices", "northwind/harbor-invoices", true),
          check("northwind/intake", "northwind/intake", false),
        ],
      },
    ]);
    const root = await page("process", { readiness: [NEVER_SYNCED, CONNECTED], processes: [] });
    await settle(20);
    expect(root.textContent).not.toContain("Fix the GitHub connection");
    expect(button(root, "Sync config")?.disabled).toBe(false);
  });

  it("draws no connection notice for a connected project", async () => {
    const root = await page("process", {
      readiness: [NEVER_SYNCED, { ...NOT_CONNECTED, state: "ok", summary: "connected" }],
      processes: [],
    });
    await settle(20);
    expect(root.textContent).not.toContain("Connect this project to GitHub");
    expect(root.textContent).toContain("never synced");
    expect(button(root, "Sync config")?.disabled).toBe(false);
  });
});

describe("Details", () => {
  it("is the name and a description in a text area, and nothing else", async () => {
    answer([]);
    const root = await page("details");
    expect(field(root, "Name")).not.toBeNull();
    expect(field(root, "Description")?.tagName).toBe("TEXTAREA");
    expect(field(root, "Repository URL")).toBeNull();
    expect(paths()).not.toContain(`/api/projects/${PROJECT_ID}/readiness`);
  });

  it("saves only what changed", async () => {
    answer([]);
    const root = await page("details");
    expect(byText(root, "button", "Save details")?.hasAttribute("disabled")).toBe(true);
    await type(field(root, "Description"), "Invoices for the harbor office");
    await click(byText(root, "button", "Save details"));
    await settle(20);
    expect(patches()).toEqual([{ description: "Invoices for the harbor office" }]);
  });
});

describe("Git Source", () => {
  it("says a repository the App cannot see under its URL, with the fix as a button", async () => {
    answer([OUT_OF_REACH]);
    const root = await page("repository-setup");
    await settle(20);
    expect(paths()).toContain(`/api/projects/${PROJECT_ID}/readiness`);
    expect(root.textContent).toContain("Cannot run");
    const note = root.querySelector("[data-access-note]");
    expect(note?.closest("form")).not.toBeNull();
    expect(note?.textContent).toContain("cannot see northwind/harbor-invoices");
    const fix = note?.querySelector(`a[href="${OUT_OF_REACH.link}"]`);
    expect(fix?.getAttribute("data-appearance")).toBe("default");
    // Said once: the box at the top leaves it to the note.
    expect(root.querySelector("[data-issue]")).toBeNull();
    expect([...root.querySelectorAll("h3")].map((h) => h.textContent)).not.toContain(
      "GitHub App access",
    );
  });

  it("says nothing about access when the App can reach the repository", async () => {
    answer([{ ...OUT_OF_REACH, state: "ok", summary: "installed", detail: null }]);
    const root = await page("repository-setup");
    await settle(20);
    expect(root.querySelector("[data-access-note]")).toBeNull();
    expect(root.textContent).not.toContain("The App must be installed");
  });

  it("puts every other problem on the page in the one box, leaving the branch rules to their checks", async () => {
    answer([
      OUT_OF_REACH,
      UNPROTECTED,
      { ...CONFIG_RULES, state: "warn", summary: "factorial: force-push allowed" },
      { ...UNPROTECTED, key: "ci_workflows", summary: "no workflows", remedy: null },
    ]);
    const root = await page("repository-setup");
    await settle(20);
    expect(root.querySelectorAll("section:has([data-issue])")).toHaveLength(1);
    expect(
      [...root.querySelectorAll("[data-issue]")].map((row) => row.getAttribute("data-issue")),
    ).toEqual(["ci_workflows-"]);
  });

  it("numbers each branch and draws its rules check by check, a command beside each failure", async () => {
    answer([PROTECTION_CHECKED, CONFIG_RULES]);
    const root = await page("repository-setup");
    await settle(20);
    expect([...root.querySelectorAll("h4")].map((h) => h.textContent)).toEqual([
      "1. Default branch",
      "2. Config branch factorial",
    ]);
    const check = (key: string) => root.querySelector(`[data-check="${key}"]`);
    expect(check("approval")?.textContent).toContain("Requires an approving review");
    expect(check("approval")?.textContent).toContain("needs one approval");
    // A passing check says what it holds and offers nothing to run.
    expect(byText(check("approval") as HTMLElement, "button", "Show command")).toBeNull();

    const failing = check("dismiss_stale") as HTMLElement;
    const copy = byText(failing, "button", "Copy");
    expect(copy?.getAttribute("aria-label")).toBe("Copy Dismisses stale approvals");
    const toggle = byText(failing, "button", "Show command");
    const code = document.getElementById(toggle?.getAttribute("aria-controls") ?? "");
    expect(code?.hidden).toBe(true);
    await click(toggle);
    expect(code?.textContent).toContain("-F dismiss_stale_reviews=true");

    // A rule that has to come out of someone's ruleset is a way there, not a command.
    const blocked = check("builder_can_commit") as HTMLElement;
    expect(byText(blocked, "button", "Show command")).toBeNull();
    expect(blocked.querySelector("a")?.getAttribute("href")).toBe(
      "https://github.com/northwind/harbor-invoices/settings/rules",
    );
  });

  it("shows the branch rules only while the form holds the saved repository", async () => {
    answer([PROTECTION_CHECKED, CONFIG_RULES]);
    const root = await page("repository-setup");
    await settle(20);
    const shown = () =>
      [...root.querySelectorAll("h3")].some((h) => h.textContent === "Branch protection");
    expect(shown()).toBe(true);
    await type(await repoField(root), "");
    expect(shown()).toBe(false);
    await type(await repoField(root), "https://github.com/northwind/harbor-ledger");
    expect(shown()).toBe(false);
    await type(await repoField(root), "https://github.com/northwind/harbor-invoices");
    expect(shown()).toBe(true);
    // GitHub reads a name in any case as the same repository.
    await type(await repoField(root), "https://github.com/Northwind/Harbor-Invoices");
    expect(shown()).toBe(true);
  });

  it("numbers from what it shows, when a process ignores the default branch", async () => {
    answer([CONFIG_RULES]);
    const root = await page("repository-setup");
    await settle(20);
    expect([...root.querySelectorAll("h4")].map((h) => h.textContent)).toEqual([
      "1. Config branch factorial",
    ]);
  });

  it("opens on the project's host, and lets a manager choose the other", async () => {
    answer([]);
    const root = await page("repository-setup", PAUSED);
    const host = field(root, "Repository host") as unknown as HTMLSelectElement | null;
    expect(host?.value).toBe("github");
    expect(host?.disabled).toBe(false);
    expect(field(root, "Connect with")).not.toBeNull();
    await choose(host, "gitlab");
    expect(field(root, "GitLab URL")).not.toBeNull();
    expect(field(root, "Connect with")).toBeNull();
  });

  it("says a host change moves the ticket source with it", async () => {
    answer([]);
    const root = await page("repository-setup", { ...PAUSED, ticket_source: SOURCE });
    expect(root.textContent).toContain("Tickets come from GitHub Issues, through this connection.");
    await choose(field(root, "Repository host"), "gitlab");
    expect(root.textContent).toContain(
      "Saving moves the ticket source to GitLab Issues on this repository.",
    );
  });

  it("connects GitLab with its settings, and stores only the secrets typed", async () => {
    answer([]);
    const root = await page("repository-setup", PAUSED);
    await choose(field(root, "Repository host"), "gitlab");
    await type(field(root, "GitLab URL"), "https://gitlab.example.com/");
    await type(field(root, "Access token"), "glpat-token");
    await type(await repoField(root), "harbor/finance/invoices");
    await click(byText(root, "button", "Save"));
    await settle(20);

    expect(patches()).toEqual([
      {
        github_repo: "harbor/finance/invoices",
        settings: expect.objectContaining({
          forge: "gitlab",
          gitlab: { base_url: "https://gitlab.example.com", bot_login: "", ca_bundle: "" },
        }),
      },
    ]);
    const puts = fetchMock.mock.calls
      .filter(([, init]) => init?.method === "PUT")
      .map(([url, init]) => [
        new URL(String(url), "http://api").pathname.slice(APP_PREFIX.length),
        JSON.parse(String(init?.body)),
      ]);
    expect(puts).toEqual([
      [`/api/projects/${PROJECT_ID}/secrets/GITLAB_TOKEN`, { value: "glpat-token" }],
    ]);
  });

  it("says which stored GitLab secrets a new server removed, and not the one typed", async () => {
    answer([]);
    const answered = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((url: string, init?: RequestInit) =>
      init?.method === "PATCH"
        ? Promise.resolve(
            new Response(
              JSON.stringify({
                ...project({}),
                removed_secrets: ["GITLAB_CA_BUNDLE", "GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET"],
              }),
              { status: 200, headers: { "content-type": "application/json" } },
            ),
          )
        : answered?.(url, init),
    );
    const root = await page("repository-setup", PAUSED);
    await choose(field(root, "Repository host"), "gitlab");
    await type(field(root, "GitLab URL"), "https://gitlab.example.com/");
    await type(field(root, "Access token"), "glpat-token");
    await type(await repoField(root), "harbor/finance/invoices");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(root.textContent).toContain(
      "Factorial removed what was stored for the old server: CA certificate, webhook secret. Enter the new server's.",
    );
  });

  it("refuses a repository URL on another host than the GitLab URL", async () => {
    answer([]);
    const root = await page("repository-setup", PAUSED);
    await choose(field(root, "Repository host"), "gitlab");
    await type(field(root, "GitLab URL"), "https://gitlab.example.com");
    await type(field(root, "Access token"), "glpat-token");
    await type(await repoField(root), "https://git.harbor.example/finance/invoices");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(root.textContent).toContain(
      "The repository URL is on https://git.harbor.example, not on this GitLab URL.",
    );
    expect(patches()).toEqual([]);
  });

  it("points a GitHub repository on another host at the server URL, before asking the API", async () => {
    answer([]);
    const root = await page("repository-setup");
    await type(await repoField(root), "https://github.harbor.example/finance/invoices");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(root.textContent).toContain(
      "Use a URL on github.com or owner/name. For another server, set its URL under Additional configuration.",
    );
    expect(patches()).toEqual([]);
  });

  it("refuses a GitLab connection with no URL before asking the API, but not one with no token", async () => {
    answer([]);
    const root = await page("repository-setup", PAUSED);
    await choose(field(root, "Repository host"), "gitlab");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(root.textContent).toContain("Enter the GitLab URL, including https://");
    // A single-organization deployment's own token serves a project that stores none.
    expect(root.textContent).not.toContain("Paste a GitLab access token.");
    expect(patches()).toEqual([]);
  });

  it("takes a GitLab project's nested path as saved, so its branch checks show", async () => {
    answer([UNPROTECTED]);
    const root = await page("repository-setup", {
      github_repo: "harbor/finance/invoices",
      ticket_source: { ...SOURCE, kind: "gitlab", external_ref: "harbor/finance/invoices" },
    });
    const host = field(root, "Repository host") as unknown as HTMLSelectElement | null;
    expect(host?.value).toBe("gitlab");
    expect(field(root, "Repository URL")?.value).toBe("harbor/finance/invoices");
    expect(root.textContent).not.toContain("Use the project's GitLab URL");
    expect(root.querySelector('[data-branch-checks="branch_protection"]')).not.toBeNull();
    expect(root.textContent).toContain("Factorial opens the merge requests");
    expect(root.textContent).toContain("GitLab applies these rules");
  });

  it("takes a repository's URL and saves it as owner/name", async () => {
    answer([]);
    const root = await page("repository-setup");
    await type(await repoField(root), "https://github.com/northwind/harbor-ledger.git");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(patches()).toEqual([{ github_repo: "northwind/harbor-ledger" }]);
  });

  it("refuses a repository that is not owner/name before asking the API", async () => {
    answer([]);
    const root = await page("repository-setup");
    await type(await repoField(root), "harbor-ledger");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(root.textContent).toContain("Use a GitHub URL or owner/name.");
    expect(patches()).toEqual([]);
  });

  it("heads each section, with a row nobody could check as information under it", async () => {
    const unread = "not checked: Factorial cannot reach northwind/harbor-invoices";
    answer([OUT_OF_REACH, { ...UNPROTECTED, state: "unknown", summary: unread }]);
    const root = await page("repository-setup");
    await settle(20);
    const headings = [...root.querySelectorAll("section > div:first-child > h3")];
    expect(headings.map((h) => h.textContent)).toEqual([
      "Repository and connection",
      "Branch protection",
    ]);
    const state = root.querySelector("[data-branch-checks] h4")?.nextElementSibling;
    expect(state?.textContent).toBe(unread);
    expect(
      state?.querySelector('[data-glyph="status-information"]')?.getAttribute("class"),
    ).toContain("text-icon-information");
  });

  it("says why a row was not checked when the server said", async () => {
    const why = "branch protection not checked: the App lacks administration: read";
    answer([{ ...UNPROTECTED, state: "unknown", summary: "not checked", detail: why }]);
    const root = await page("repository-setup");
    await settle(20);
    const heading = [...root.querySelectorAll("h4")].find(
      (h) => h.textContent === "1. Default branch",
    );
    expect(heading?.nextElementSibling?.textContent).toBe(why);
  });

  it("holds the branch protection, not the labels, and folds the command away", async () => {
    answer([{ ...UNPROTECTED, key: "labels", summary: "2 missing", remedy: null }, UNPROTECTED]);
    const root = await page("repository-setup");
    await settle(20);
    const headings = [...root.querySelectorAll("h3")].map((h) => h.textContent);
    expect(headings).not.toContain("Ticket labels");
    expect(headings).toContain("Branch protection");

    const toggle = byText(root, "button", "Show command");
    expect(toggle?.getAttribute("aria-expanded")).toBe("false");
    const code = document.getElementById(toggle?.getAttribute("aria-controls") ?? "");
    expect(code?.hidden).toBe(true);
    await click(toggle);
    expect(code?.hidden).toBe(false);
    expect(code?.textContent).toContain(UNPROTECTED.remedy);
  });

  const ACCESS: ReadinessItem = {
    ...UNPROTECTED,
    key: "app_access",
    state: "blocked",
    summary: "GitHub rejected this project's access token",
    detail: "Save a new token on Git source.",
    remedy: null,
  };

  // Above the form, not beside its button: the page's messages lead it.
  function leads(root: HTMLElement, text: string): boolean {
    const form = root.querySelector("form");
    return root.textContent?.includes(text) === true && form?.textContent?.includes(text) === false;
  }

  it("checks GitHub after a save, and leads the page with what failed", async () => {
    answer([ACCESS]);
    const root = await page("repository-setup");
    expect(root.textContent).not.toContain("can't reach GitHub");

    await type(await repoField(root), "northwind/harbor-ledger");
    await click(byText(root, "button", "Save"));
    await settle(20);

    expect(paths().filter((path) => path.endsWith("/readiness"))).toHaveLength(2);
    expect(
      leads(
        root,
        "Saved, but Factorial can't reach GitHub: GitHub rejected this project's access token",
      ),
    ).toBe(true);
    // The fix is said once, under the field it is about.
    expect(root.querySelector("form")?.textContent).toContain("Save a new token on Git source.");
    expect(leads(root, "The note under the repository says what to fix.")).toBe(true);
  });

  it("says GitHub is in reach after a save that reaches it", async () => {
    answer([{ ...ACCESS, state: "ok", summary: "northwind/harbor-invoices", detail: null }]);
    const root = await page("repository-setup");
    await type(await repoField(root), "northwind/harbor-ledger");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(leads(root, "Saved. Factorial can reach GitHub.")).toBe(true);
  });

  it("leads the page with a save that failed, and checks nothing", async () => {
    answer([ACCESS]);
    const others = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((url: string, init?: RequestInit) =>
      init?.method === "PATCH"
        ? Promise.resolve(
            new Response(JSON.stringify({ detail: "The repository moved." }), { status: 409 }),
          )
        : others?.(url, init),
    );
    const root = await page("repository-setup");
    await type(await repoField(root), "northwind/harbor-ledger");
    await click(byText(root, "button", "Save"));
    await settle(20);
    expect(leads(root, "Couldn't save the Git source")).toBe(true);
    expect(root.textContent).not.toContain("can't reach GitHub");
    expect(paths().filter((path) => path.endsWith("/readiness"))).toHaveLength(1);
  });

  it.each(["app-access", "branch-protection", "ci-workflows", "gate-approvers"])(
    "is where the old %s address now goes",
    async (old) => {
      answer([]);
      const root = await page(old);
      expect(root.querySelector("h1")?.textContent).toBe("Git source");
    },
  );
});

describe("Tickets", () => {
  it("holds the ticket source and the labels, the labels' fix in the page's box", async () => {
    answer([{ ...UNPROTECTED, key: "labels", summary: "2 missing", remedy: null }]);
    const root = await page("ticket-source");
    await settle(20);
    expect(root.querySelector("h1")?.textContent).toBe("Tickets");
    const headings = [...root.querySelectorAll("section > div:first-child > h3")];
    expect(headings.map((h) => h.textContent)).toEqual(["Ticket source", "Ticket labels"]);
    const issue = root.querySelector('[data-issue="labels-"]');
    expect(issue?.textContent).toContain("Ticket labels: 2 missing");
    expect(byText(issue as HTMLElement, "button", "Create missing labels")).not.toBeNull();
  });

  it("says why the labels could not be read, with a way to try again", async () => {
    answer([{ ...UNPROTECTED, key: "labels", summary: "2 missing", remedy: null }]);
    const root = await page("ticket-source");
    await settle(20);
    expect(root.textContent).toContain("Couldn't load the labels");
    expect(root.textContent).toContain(UNREACHABLE);
    expect(byText(root, "button", "Try again")).not.toBeNull();
    expect(root.textContent).not.toContain("No process config yet");
  });

  it("says no process is synced yet when the labels read answers that", async () => {
    answer([{ ...UNPROTECTED, key: "labels", summary: "2 missing", remedy: null }]);
    const others = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((url: string, init?: RequestInit) =>
      new URL(String(url), "http://api").pathname.endsWith("/labels")
        ? Promise.resolve(
            new Response(JSON.stringify({ detail: "no process version" }), { status: 409 }),
          )
        : others?.(url, init),
    );
    const root = await page("ticket-source");
    await settle(20);
    expect(root.textContent).toContain("No process config yet");
    expect(root.textContent).not.toContain("Couldn't load the labels");
  });

  it("is where the old labels address now goes", async () => {
    answer([]);
    const root = await page("labels");
    expect(root.querySelector("h1")?.textContent).toBe("Tickets");
  });

  it("offers the Git source's host and every tracker that is not a code host", async () => {
    answer([]);
    const root = await page("ticket-source");
    const source = field(root, "Source") as unknown as HTMLSelectElement | null;
    const options = [...(source?.options ?? [])].map((o) => [o.value, o.disabled, o.text]);
    expect(options).toEqual([
      ["github", false, "GitHub Issues"],
      ["gitlab", true, "GitLab Issues (not with a GitHub Git source yet)"],
      ["jira", false, "Jira"],
    ]);
    expect(root.textContent).toContain("Uses the GitHub connection from the Git source.");
    expect(field(root, "Connect with")).toBeNull();
    expect(field(root, "Access token")).toBeNull();
  });

  it("follows a GitLab Git source, set before any ticket source", async () => {
    answer([]);
    const root = await page("ticket-source", {
      github_repo: "harbor/finance/invoices",
      settings: { forge: "gitlab", gitlab: { base_url: "https://gitlab.example.com" } },
      secret_names: ["GITLAB_TOKEN"],
    });
    const source = field(root, "Source") as unknown as HTMLSelectElement | null;
    expect(source?.value).toBe("gitlab");
    expect(field(root, "GitLab URL")).toBeNull();
    await click(byText(root, "button", "Save"));
    await settle(20);
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      kind: "gitlab",
      external_ref: "harbor/finance/invoices",
      webhook_secret_ref: "GITLAB_WEBHOOK_SECRET",
    });
  });

  it("asks for the Git source first while it has no connection, and saves nothing", async () => {
    answer([]);
    const root = await page("ticket-source", {
      readiness: [
        { ...SECRETS, key: "github_connection", state: "blocked", summary: "not connected" },
      ],
    });
    await settle(20);
    const notice = byText(root, "h3", "Set up the Git source first")?.closest("section");
    expect(byText(notice as HTMLElement, "a", "Open Git source")?.getAttribute("href")).toBe(
      `/projects/${PROJECT_ID}/configuration/repository-setup`,
    );
    expect(byText(root, "button", "Save")?.hasAttribute("disabled")).toBe(true);
  });

  it("sets the source to the project's repository by default", async () => {
    answer([]);
    const root = await page("ticket-source");
    expect(field(root, "Issues repository")?.value).toBe("northwind/harbor-invoices");

    await click(byText(root, "button", "Save"));
    await settle(20);

    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(new URL(String(put?.[0]), "http://api").pathname.slice(APP_PREFIX.length)).toBe(
      `/api/projects/${PROJECT_ID}/ticket-source`,
    );
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      kind: "github",
      external_ref: "northwind/harbor-invoices",
      webhook_secret_ref: null,
    });
  });

  it("has nothing to save until the source changes", async () => {
    answer([]);
    const root = await page("ticket-source", { ticket_source: SOURCE });
    expect(byText(root, "button", "Save")?.hasAttribute("disabled")).toBe(true);
  });
});

describe("Runtime", () => {
  it("holds the permits, and is where the old permits address now goes", async () => {
    answer([]);
    const root = await page("permits");
    expect(root.querySelector("h1")?.textContent).toBe("Runtime");
    expect(root.textContent).toContain("Egress hosts");
  });

  const hostRows = (root: HTMLElement) =>
    [...root.querySelectorAll('[aria-label="Permitted egress hosts"] tbody tr')].map((row) =>
      [...row.querySelectorAll("td")].map((cell) => cell.textContent?.trim()),
    );
  const removes = (root: HTMLElement) =>
    [...root.querySelectorAll("button")]
      .map((button) => button.getAttribute("aria-label") ?? "")
      .filter((name) => name.startsWith("Remove "));
  const typed = async (root: HTMLElement) => {
    await click(byText(root, "button", "Add host"));
    await click(byText(document.body, '[role="menuitem"]', "Another host"));
    return root.querySelector<HTMLInputElement>('input[placeholder^="Add a host"]');
  };

  it("shows the deployment's egress hosts as Deployment rows, with no remove", async () => {
    const root = await page("runtime", {
      allowed_egress: ["pypi.org", "registry.npmjs.org"],
      default_egress: ["pypi.org"],
      egress_purposes: { "pypi.org": "Python packages", "registry.npmjs.org": "npm packages" },
      settings: { egress_allowlist: ["api.example.com", "pypi.org"] },
    });
    expect(hostRows(root)).toEqual([
      ["pypi.org", "Python packages", "Deployment", ""],
      ["registry.npmjs.org", "npm packages", "Deployment", ""],
      ["api.example.com", "-", "Added", ""],
      ["pypi.org", "Python packages", "Default", ""],
    ]);
    expect(removes(root)).toEqual(["Remove api.example.com", "Remove pypi.org"]);
  });

  it("lists the hosts a sandbox run always reaches first, with no remove", async () => {
    const root = await page("runtime", {
      always_egress: [
        { host: "github.com", purpose: "GitHub", when_used: false },
        { host: "*.githubusercontent.com", purpose: "GitHub", when_used: false },
        { host: "api.anthropic.com", purpose: "Claude API", when_used: false },
        {
          host: "docs.example.com",
          purpose: "MCP server docs, when an agent uses it",
          when_used: true,
        },
      ],
      settings: { egress_allowlist: ["api.example.com"] },
    });
    expect(hostRows(root)).toEqual([
      ["github.com", "GitHub", "Always", ""],
      ["*.githubusercontent.com", "GitHub", "Always", ""],
      ["api.anthropic.com", "Claude API", "Always", ""],
      ["docs.example.com", "MCP server docs, when an agent uses it", "When used", ""],
      ["api.example.com", "-", "Added", ""],
    ]);
    expect(removes(root)).toEqual(["Remove api.example.com"]);
    await type(await typed(root), "raw.githubusercontent.com");
    expect(root.textContent).toContain("A sandbox run always reaches this host.");
  });

  it("refuses to add a host every project already reaches", async () => {
    const root = await page("runtime", { allowed_egress: ["registry.npmjs.org"] });
    await type(await typed(root), "Registry.npmjs.org");
    expect(root.textContent).toContain("Always reachable for every project.");
    expect(byText(root, "button", "Add")?.hasAttribute("disabled")).toBe(true);
    const form = root.querySelector("form");
    await act(async () => {
      form?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await settle();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")).toBe(false);
  });

  it("counts a host under a wildcard default as always reachable", async () => {
    const root = await page("runtime", { allowed_egress: ["*.example.org"] });
    await type(await typed(root), "mirror.example.org");
    expect(root.textContent).toContain("Always reachable for every project.");
    await type(root.querySelector('input[placeholder^="Add a host"]'), "example.org");
    expect(root.textContent).not.toContain("Always reachable for every project.");
  });

  const EDITABLE = {
    always_egress: [{ host: "github.com", purpose: "GitHub", when_used: false }],
    default_egress: ["pypi.org"],
    egress_purposes: { "pypi.org": "Python packages", "files.example.com": "File mirror" },
    settings: { egress_allowlist: ["api.example.com", "pypi.org"] },
  };
  const editField = (root: HTMLElement, label: string) => {
    const named = [...root.querySelectorAll("label")].find(
      (element) => element.textContent?.trim() === label,
    );
    const field = named ? document.getElementById(named.htmlFor) : null;
    return field instanceof HTMLInputElement ? field : null;
  };
  const editing = async (root: HTMLElement, name: string) => {
    await click(root.querySelector(`button[aria-label="Edit ${name}"]`));
    return editField(root, "Host");
  };

  it("offers Edit on Added and Default rows only", async () => {
    const root = await page("runtime", EDITABLE);
    const edits = [...root.querySelectorAll("button")]
      .map((button) => button.getAttribute("aria-label") ?? "")
      .filter((name) => name.startsWith("Edit "));
    expect(edits).toEqual(["Edit api.example.com", "Edit pypi.org"]);
  });

  it("saves an edit as one change that adds the new host and removes the old", async () => {
    const root = await page("runtime", EDITABLE);
    const field = await editing(root, "api.example.com");
    expect(field?.value).toBe("api.example.com");
    await type(field, "Files.Example.com");
    expect(editField(root, "For")?.placeholder).toBe("File mirror");
    await type(editField(root, "For"), "  Build cache ");
    await press("Enter", editField(root, "Host") ?? document);
    await settle();
    expect(patches()).toEqual([
      {
        egress_allowlist: { add: ["files.example.com"], remove: ["api.example.com"] },
        egress_notes: { set: { "files.example.com": "Build cache" } },
      },
    ]);
  });

  it("cancels an edit on Escape, and treats an unchanged host as a cancel", async () => {
    const root = await page("runtime", EDITABLE);
    const field = await editing(root, "api.example.com");
    await type(field, "other.example.com");
    await press("Escape", field ?? document);
    expect(editField(root, "Host")).toBeNull();
    await editing(root, "api.example.com");
    await click(byText(root, "button", "Save"));
    expect(editField(root, "Host")).toBeNull();
    expect(patches()).toEqual([]);
  });

  it("refuses an invalid host or another row's host, and sends nothing", async () => {
    const root = await page("runtime", EDITABLE);
    const field = await editing(root, "api.example.com");
    await type(field, "10.0.0.1");
    expect(root.textContent).toContain("Enter a host such as api.example.com");
    await press("Enter", field ?? document);
    await type(field, "pypi.org");
    expect(root.textContent).toContain("Already permitted.");
    await click(byText(root, "button", "Save"));
    await type(field, "");
    expect(root.textContent).not.toContain("Enter a host.");
    await click(byText(root, "button", "Save"));
    expect(root.textContent).toContain("Enter a host.");
    await type(field, "github.com");
    expect(root.textContent).toContain("A sandbox run always reaches this host.");
    await settle();
    expect(patches()).toEqual([]);
  });

  it("shows a host's note over its catalog purpose", async () => {
    const root = await page("runtime", {
      ...EDITABLE,
      egress_notes: { "pypi.org": "Our wheels" },
    });
    expect(hostRows(root).find((row) => row[0] === "pypi.org" && row[2] === "Default")?.[1]).toBe(
      "Our wheels",
    );
  });

  it("suggests a host no deployment list holds", async () => {
    const root = await page("runtime", { allowed_egress: ["registry.npmjs.org"] });
    const field = await typed(root);
    expect(field?.placeholder).toBe("Add a host, such as api.example.com");
    await type(field, "10.0.0.1");
    expect(root.textContent).toContain("Enter a host such as api.example.com or *.example.com.");
  });
});

describe("a reader who may read the config but not change it", () => {
  const LABELS_MISSING: ReadinessItem = {
    ...UNPROTECTED,
    key: "labels",
    summary: "2 missing",
    remedy: null,
  };
  const PAGES: [string, Partial<ProjectDetail>, string[]][] = [
    ["details", {}, ["Save details"]],
    ["repository-setup", {}, ["Save"]],
    ["ticket-source", {}, ["Save", "Create missing labels"]],
    [
      "runtime",
      { settings: { egress_allowlist: ["registry.npmjs.org"] } },
      ["Add host", "Remove registry.npmjs.org"],
    ],
    [
      "secrets",
      { readiness: [SECRETS], declared_secrets: ["DOCS_TOKEN"], secret_names: ["STORED_TOKEN"] },
      ["Set value", "Edit", "Remove STORED_TOKEN", "Add secret"],
    ],
  ];
  const buttons = (root: HTMLElement) =>
    [...root.querySelectorAll("button")].map(
      (button) => button.getAttribute("aria-label") ?? button.textContent?.trim(),
    );
  const writes = () =>
    fetchMock.mock.calls.filter(([, init]) => (init?.method ?? "GET") !== "GET").length;

  it.each(PAGES)(
    "has every write on %s while it holds projects:manage too",
    async (section, over, controls) => {
      answer([LABELS_MISSING]);
      const root = await page(section, over);
      await settle(20);
      expect(buttons(root)).toEqual(expect.arrayContaining(controls));
    },
  );

  it.each(PAGES)("reads %s with no write on it", async (section, over, controls) => {
    answer([LABELS_MISSING]);
    const root = await page(section, over, MEMBER_PERMISSIONS);
    await settle(20);
    expect(root.querySelector("h1")?.textContent).not.toBe("Page not found");
    for (const control of controls) expect(buttons(root)).not.toContain(control);
    const fields = [
      ...root.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
        "input:not([type=radio]), textarea",
      ),
    ];
    expect(fields.every((each) => each.readOnly || each.disabled)).toBe(true);
    expect([...root.querySelectorAll("select")].every((each) => each.disabled)).toBe(true);
    expect(writes()).toBe(0);
    // The runtime list needs `runtimes:manage`, which a member lacks.
    expect(paths().some((path) => path.endsWith("/runtimes"))).toBe(false);
  });

  it("still shows what each page holds", async () => {
    answer([]);
    let root = await page("details", { description: "Invoices" }, MEMBER_PERMISSIONS);
    expect(field(root, "Name")?.value).toBe("Harbor invoices");
    expect(field(root, "Description")?.value).toBe("Invoices");
    await view?.unmount();
    root = await page(
      "secrets",
      {
        readiness: [SECRETS],
        secret_names: ["STORED_TOKEN"],
        secret_deliveries: [
          { name: "STORED_TOKEN", mode: "header", host: "api.example.com", header: "x-token" },
        ],
      },
      MEMBER_PERMISSIONS,
    );
    const supplied = root.querySelector('[data-supplied-as="header"]')?.textContent;
    expect(supplied).toContain("Header");
    expect(supplied).toContain("x-token on api.example.com");
    await view?.unmount();
    root = await page(
      "runtime",
      { settings: { runtime_allowlist: ["codex-team"], egress_allowlist: ["registry.npmjs.org"] } },
      MEMBER_PERMISSIONS,
    );
    expect(root.textContent).toContain("codex-team");
    expect(root.textContent).toContain("registry.npmjs.org");
  });

  // Enter in a read-only field still submits its form, so hiding the button is not enough.
  it.each([
    ["holds projects:manage", ADMIN_PERMISSIONS, 1],
    ["holds projects:read alone", MEMBER_PERMISSIONS, 0],
  ] as const)(
    "a submitted details form writes only for a reader who %s",
    async (_, permissions, sent) => {
      answer([]);
      const root = await page("details", {}, permissions);
      await type(field(root, "Description"), "Invoices for the harbor office");
      await act(async () => {
        root
          .querySelector("form")
          ?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      });
      await settle(20);
      expect(patches()).toHaveLength(sent);
    },
  );
});
