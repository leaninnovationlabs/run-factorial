// @vitest-environment happy-dom
/**
 * The Factorial GitHub App on the Git source and Create project: which connection a form opens on,
 * the sign-in that stands in for a credential and its trip to GitHub, and that a save sends the
 * repositories chosen on screen. With it, the repository lists of the other connections.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, useState } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import { keys } from "../../api/keys";
import { ADMIN_PERMISSIONS, holding, MEMBER_PERMISSIONS } from "../../api/organization.fixture";
import type { GitHubApp, GitHubConnection } from "../../api/types/config";
import type { Project, ProjectDetail } from "../../api/types/projects";
import type { Runtime } from "../../api/types/runtimes";
import { AuthProvider, useAuth } from "../../auth";
import { NewProjectPage } from "../../pages/NewProjectPage";
import { byText, choose, click, type Mounted, mount, settle, type } from "../../testDom";
import { Home } from "../shell/AppShell";
import { FlagGroup } from "../ui";
import { clearFlags } from "../ui/Flag";
import { RepositorySetupBody } from "./RepositorySetupBody";
import { TicketSourceBody } from "./TicketSourceBody";

let view: Mounted | null = null;
let queries: QueryClient;
const assign = vi.fn();

beforeEach(() => {
  vi.spyOn(window.location, "assign").mockImplementation(assign);
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.reject(new TypeError("offline"))),
  );
  window.sessionStorage.clear();
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  assign.mockReset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const soon = (minutes = 8) => new Date(Date.now() + minutes * 60_000).toISOString();

const APP: GitHubApp = {
  available: true,
  slug: "run-factorial",
  login: null,
  repositories: [],
  truncated: false,
  expires_at: null,
};
const signedIn = (change: Partial<GitHubApp> = {}): GitHubApp => ({
  ...APP,
  login: "octocat",
  repositories: [
    { id: 1, full_name: "acme/web" },
    { id: 2, full_name: "acme/issues" },
    { id: 3, full_name: "acme/other" },
  ],
  expires_at: soon(),
  ...change,
});

const NONE: GitHubConnection = {
  mode: null,
  app_id: "",
  bot_login: "",
  installations: {},
  private_key_set: false,
  webhook_secret_set: false,
  token_set: false,
  webhook_url: "",
};
const OWN: GitHubConnection = { ...NONE, mode: "app", app_id: "123", private_key_set: true };
const SHARED: GitHubConnection = { ...NONE, mode: "factorial", bot_login: "run-factorial[bot]" };

const project = (change: Record<string, unknown> = {}) =>
  ({
    id: 9042,
    name: "web",
    github_repo: "acme/web",
    settings: {
      github: { mode: "factorial", code_repository: "acme/web", intake_repository: null },
    },
    ticket_source: {
      id: 1,
      project_id: 9042,
      kind: "github",
      external_ref: "acme/web",
      webhook_secret_ref: null,
      last_polled_at: null,
      created_at: "2026-08-01T00:00:00Z",
    },
    secret_names: [],
    declared_secrets: [],
    secret_deliveries: [],
    readiness: [],
    processes: [],
    ...change,
  }) as unknown as ProjectDetail;

/** Draws the project again as another read of it found it. */
let refetched: (next: ProjectDetail) => void = () => {};

function Git({ detail }: { detail: ProjectDetail }) {
  const [drawn, setDrawn] = useState(detail);
  refetched = setDrawn;
  return <RepositorySetupBody project={drawn} rows={[]} />;
}

function Where() {
  const { pathname, search } = useLocation();
  return <p data-where>{`${pathname}${search}`}</p>;
}

async function at(
  entry: string,
  app: GitHubApp | Error | Promise<GitHubApp>,
  connection: GitHubConnection,
  detail: ProjectDetail,
  permissions = ADMIN_PERMISSIONS,
): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  queries = qc;
  holding(qc, permissions);
  qc.setQueryData(keys.runtimes, [
    { id: 1, slug: "team", name: "Team", type: "codex_bedrock", credential_names: [] },
  ] as unknown as Runtime[]);
  qc.setQueryData(keys.githubPermissions, [{ scope: "contents", access: "write" }]);
  qc.setQueryData(keys.githubConnection(detail.id), connection);
  if (app instanceof Error) vi.spyOn(api, "getGitHubApp").mockRejectedValue(app);
  else vi.spyOn(api, "getGitHubApp").mockReturnValue(Promise.resolve(app));
  vi.spyOn(api, "getGitHubConnection").mockResolvedValue(connection);
  vi.spyOn(api, "getProjectReadiness").mockRejectedValue(new Error("not asked"));
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>
        <Where />
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/overview" element={<FlagGroup />} />
          <Route path="/projects/new" element={<NewProjectPage />} />
          <Route path="/projects/:id/initialize" element={<p data-opened>initialize</p>} />
          <Route path="/git" element={<Git detail={detail} />} />
          <Route path="/tickets" element={<TicketSourceBody project={detail} rows={[]} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await settle();
  return view.container;
}

const create = (app: GitHubApp | Error, entry = "/projects/new") => at(entry, app, NONE, project());
const git = (
  app: GitHubApp | Error,
  connection = SHARED,
  detail = project(),
  permissions = ADMIN_PERMISSIONS,
) => at("/git", app, connection, detail, permissions);

function field(root: HTMLElement, label: string): HTMLInputElement | null {
  const tag = [...root.querySelectorAll("label")].find(
    (l) => l.textContent?.replace(/\s*\*$/, "").trim() === label,
  );
  return tag ? (document.getElementById(tag.htmlFor) as HTMLInputElement | null) : null;
}
const options = (root: HTMLElement, label: string) =>
  [...(field(root, label)?.querySelectorAll("option") ?? [])].map((o) => o.textContent);
/** A choice the create page draws as cards and other pages as a dropdown. */
function group(root: HTMLElement, label: string): HTMLFieldSetElement | null {
  return (
    [...root.querySelectorAll("fieldset")].find(
      (set) =>
        set
          .querySelector("legend")
          ?.textContent?.replace(/\s*\*$/, "")
          .trim() === label,
    ) ?? null
  );
}
const chosen = (root: HTMLElement, label: string): string | null =>
  field(root, label)?.value ??
  group(root, label)?.querySelector<HTMLInputElement>("input:checked")?.value ??
  null;
const choices = (root: HTMLElement, label: string) => {
  const set = group(root, label);
  return set
    ? [...set.querySelectorAll("input")].map((input) =>
        input.closest("label")?.querySelector(".font-medium")?.textContent?.trim(),
      )
    : options(root, label);
};
async function pick(root: HTMLElement, label: string, value: string): Promise<void> {
  const set = group(root, label);
  if (set) await click(set.querySelector(`input[value="${value}"]`));
  else await choose(field(root, label), value);
}
const submit = async (root: HTMLElement) => {
  await click(root.querySelector("button[type='submit']"));
  await settle(20);
};

function saves() {
  return {
    create: vi.spyOn(api, "createProject").mockResolvedValue({ id: 77 } as Project),
    update: vi.spyOn(api, "updateProject").mockResolvedValue({} as never),
    source: vi.spyOn(api, "putTicketSource").mockResolvedValue({} as never),
    connect: vi.spyOn(api, "putGitHubConnection").mockResolvedValue(SHARED),
    secret: vi.spyOn(api, "putSecret").mockResolvedValue({ name: "x" }),
  };
}
const orderOf = (spy: { mock: { invocationCallOrder: number[] } }) =>
  spy.mock.invocationCallOrder[0] ?? 0;

const CREDENTIALS = [
  "App ID",
  "Private key",
  "Access token",
  "Webhook secret",
  "Bot username",
  "Webhook URL",
  "CA certificate",
];

describe("the connection a form opens on", () => {
  it("is the Factorial GitHub App for a new project, first of three, with no credential field", async () => {
    const root = await create(APP);
    // The create page draws both choices as cards; the settings page keeps dropdowns.
    expect(group(root, "Repository host")).not.toBeNull();
    expect(group(root, "Connect with")).not.toBeNull();
    expect(choices(root, "Connect with")).toEqual([
      "Factorial GitHub App",
      "Your own GitHub App",
      "Access token",
    ]);
    expect(chosen(root, "Connect with")).toBe("factorial");
    expect(byText(root, "button", "Connect to GitHub")).not.toBeNull();
    for (const label of CREDENTIALS) expect(field(root, label)).toBeNull();
    expect(root.textContent).not.toContain("Refresh from GitHub");
    expect(root.textContent).not.toContain("needs these permissions");
  });

  it.each([
    ["an App not set up", { ...APP, available: false }],
    ["an answer refused", new Error("403")],
  ])("is today's form for %s", async (_, app) => {
    const root = await create(app);
    expect(choices(root, "Connect with")).toEqual(["GitHub App", "Access token"]);
    expect(field(root, "App ID")).not.toBeNull();
    expect(root.textContent).toContain("Register one on GitHub");
  });

  it("is the stored one for an existing project, which a save of nothing cannot change", async () => {
    const root = await git(signedIn(), OWN);
    expect(chosen(root, "Connect with")).toBe("app");
    expect(root.querySelector<HTMLButtonElement>("button[type='submit']")?.disabled).toBe(true);
  });

  it("is the Factorial App for an existing project with none stored, until Save", async () => {
    const held = project({
      settings: {},
      readiness: [{ key: "github_connection", state: "blocked" }],
    });
    const root = await git(signedIn(), NONE, held);
    const put = saves();
    expect(chosen(root, "Connect with")).toBe("factorial");
    expect(put.connect).not.toHaveBeenCalled();
    await submit(root);
    expect(put.update).not.toHaveBeenCalled();
    expect(put.connect).toHaveBeenCalledWith(9042, {
      mode: "factorial",
      repository: "acme/web",
      intake_repository: null,
    });
    await view?.unmount();
    const canSave = (each: HTMLElement) =>
      each.querySelector<HTMLButtonElement>("button[type='submit']")?.disabled === false;
    // Opening it is no change: a live sign-in or an edit is.
    expect(canSave(await git(signedIn(), NONE, project({ settings: {} })))).toBe(true);
    await view?.unmount();
    const ranOut = signedIn({ expires_at: soon(-1) });
    expect(canSave(await git(ranOut, NONE, held))).toBe(false);
    await view?.unmount();
    const unsigned = await git(APP, NONE, held);
    expect(chosen(unsigned, "Connect with")).toBe("factorial");
    expect(canSave(unsigned)).toBe(false);
    await pick(unsigned, "Connect with", "token");
    await type(field(unsigned, "Access token"), "ghp");
    expect(canSave(unsigned)).toBe(true);
    await view?.unmount();
    const jira = { ...project().ticket_source, kind: "jira", external_ref: "PROJ" };
    const onJira = await git(signedIn(), NONE, project({ settings: {}, ticket_source: jira }));
    expect(chosen(onJira, "Connect with")).toBe("app");
    expect(canSave(onJira)).toBe(false);
    await view?.unmount();
    for (const [app, connection] of [
      [{ ...APP, available: false }, NONE],
      [new Error("403"), NONE],
      [signedIn(), { ...NONE, base_url: "https://ghe.example.com" }],
    ] as const) {
      const other = await git(app, connection, held);
      expect(chosen(other, "Connect with")).toBe("app");
      await view?.unmount();
    }
    view = null;
  });

  it("draws no connection before the stored one is known", async () => {
    const qc = new QueryClient();
    holding(qc, ADMIN_PERMISSIONS);
    vi.spyOn(api, "getGitHubApp").mockResolvedValue(APP);
    vi.spyOn(api, "getGitHubConnection").mockReturnValue(new Promise(() => {}));
    view = await mount(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <RepositorySetupBody project={project({ settings: {} })} rows={[]} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await settle(5);
    expect(field(view.container, "App ID")).toBeNull();
    expect(group(view.container, "Connect with")).toBeNull();
    expect(field(view.container, "Connect with")).toBeNull();
    expect(view.container.textContent).toContain("Checking which connections are available.");
    qc.clear();
  });

  it.each(["connected", "denied", "retry"])(
    "is not switched by %s in the address alone",
    async (outcome) => {
      const root = await at(
        `/git?github_app=${outcome}`,
        signedIn(),
        { ...NONE, mode: "token", token_set: true },
        project(),
      );
      expect(chosen(root, "Connect with")).toBe("token");
      expect(root.querySelector<HTMLButtonElement>("button[type='submit']")?.disabled).toBe(true);
    },
  );

  it.each([
    ["no answer", new Error("down")],
    ["an App not set up", { ...APP, available: false }],
  ])("falls back to the stored one after a trip, on %s", async (_, app) => {
    const stored = { ...NONE, mode: "token" as const, token_set: true };
    let root = await at("/git", APP, stored, project());
    await pick(root, "Connect with", "factorial");
    await click(byText(root, "button", "Connect to GitHub"));
    await view?.unmount();
    root = await at("/git?github_app=connected", app, stored, project());
    expect(chosen(root, "Connect with")).toBe("token");
  });

  it("stays the stored Factorial App while the deployment has none, and cannot save", async () => {
    const root = await git({ ...APP, available: false });
    const put = saves();
    expect(chosen(root, "Connect with")).toBe("factorial");
    expect(root.textContent).toContain("is not set up on this deployment");
    expect(byText(root, "button", "Connect to GitHub")).toBeNull();
    expect(put.connect).not.toHaveBeenCalled();
  });

  it("is never the Factorial App on another server, in any state of typing its URL", async () => {
    const root = await create(APP);
    await click(root.querySelector("button[aria-expanded]"));
    const server = field(root, "Server URL");
    for (const typed of ["h", "https://ghe.example.com"]) {
      await type(field(root, "Server URL"), typed);
      expect(choices(root, "Connect with")).toEqual(["GitHub App", "Access token"]);
      expect(field(root, "App ID")).not.toBeNull();
    }
    // The same element, so typing keeps its focus while the form changes above it.
    expect(field(root, "Server URL")).toBe(server);
    await type(field(root, "Server URL"), "https://github.com");
    expect(chosen(root, "Connect with")).toBe("factorial");
  });
});

describe("the order of the fields", () => {
  const label = (root: HTMLElement, name: string): Element => {
    const found = [...root.querySelectorAll("label, legend")].find((each) => {
      const text = each.textContent?.replace(/\s*\*$/, "").trim();
      // The repository is a list once one loads, and a typed URL before or without one.
      return text === name || (name === "Repository" && text === "Repository URL");
    });
    if (!found) throw new Error(`no ${name}`);
    return found;
  };
  const follows = (a: Element, b: Element) =>
    (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
  /** Each label comes after the one before it. */
  const inOrder = (root: HTMLElement, names: string[]) => {
    names.slice(1).forEach((name, i) => {
      const before = names[i] ?? "";
      expect(follows(label(root, before), label(root, name)), `${name} after ${before}`).toBe(true);
    });
  };
  const folded = (root: HTMLElement, name: string) =>
    [...root.querySelectorAll("section")]
      .filter((each) =>
        each
          .querySelector("button[aria-expanded]")
          ?.textContent?.includes("Additional configuration"),
      )
      .at(-1)
      ?.contains(label(root, name));

  it("puts the repository right after an own App's private key", async () => {
    const root = await create(APP);
    await pick(root, "Connect with", "app");
    inOrder(root, [
      "Repository host",
      "Connect with",
      "Private key",
      "Repository",
      "Webhook secret",
      "Bot username",
    ]);
    expect(folded(root, "Webhook secret")).toBe(false);
    for (const name of ["Server URL", "CA certificate", "Bot username"]) {
      expect(folded(root, name), name).toBe(true);
    }
  });

  it("puts the repository right after an access token", async () => {
    const root = await create(APP);
    await pick(root, "Connect with", "token");
    inOrder(root, [
      "Repository host",
      "Connect with",
      "Access token",
      "Repository",
      "Webhook secret",
      "Bot username",
    ]);
    expect(folded(root, "Webhook secret")).toBe(false);
    for (const name of ["Server URL", "CA certificate", "Bot username"]) {
      expect(folded(root, name), name).toBe(true);
    }
  });

  it("puts the repository right after the Factorial App's sign-in", async () => {
    const root = await create(signedIn());
    expect(root.textContent).toContain("Signed in as octocat.");
    expect(root.textContent).not.toContain("does not keep your GitHub sign-in");
    const signIn = root.querySelector("[data-factorial-sign-in]");
    const repository = label(root, "Repository");
    expect(signIn && follows(signIn, repository)).toBe(true);
    const between = [...root.querySelectorAll("label, legend")].filter(
      (each) => signIn && follows(signIn, each) && follows(each, repository),
    );
    expect(between).toEqual([]);
    expect(folded(root, "Server URL")).toBe(true);
  });

  it("asks for GitLab's URL, token and repository, then folds the rest away", async () => {
    const root = await create(APP);
    await pick(root, "Repository host", "gitlab");
    inOrder(root, [
      "Repository host",
      "GitLab URL",
      "Access token",
      "Repository",
      "Webhook secret",
      "CA bundle PEM",
    ]);
    expect(folded(root, "Webhook secret")).toBe(false);
    for (const name of ["CA bundle PEM", "Bot username"]) {
      expect(folded(root, name), name).toBe(true);
    }
    expect(group(root, "Connect with")).toBeNull();
    expect(field(root, "Connect with")).toBeNull();
  });

  it("keeps the same order on the Git source settings", async () => {
    const root = await git(APP, {
      ...OWN,
      webhook_url: "https://factorial.example.com/factorial/webhooks/github/apps/123",
    });
    inOrder(root, [
      "Repository host",
      "Connect with",
      "Private key",
      "Repository",
      "Webhook URL",
      "Webhook secret",
      "Bot username",
    ]);
    expect(folded(root, "Webhook URL")).toBe(false);
    expect(folded(root, "Webhook secret")).toBe(false);
  });
});

describe("the sign-in", () => {
  it("leaves with the form kept, no secret in storage or the address, and a path to come back to", async () => {
    const root = await create(APP);
    await type(field(root, "Name"), "web");
    await type(field(root, "Description"), "The site");
    await pick(root, "Connect with", "app");
    await type(field(root, "App ID"), "s3cret-id");
    await type(field(root, "Private key"), "s3cret-key");
    await type(field(root, "Webhook secret"), "s3cret-hook");
    vi.spyOn(api, "searchRepositories").mockRejectedValueOnce(new ApiError(422, "refused"));
    await click(byText(root, "button", "List repositories"));
    await settle();
    await type(field(root, "Repository URL"), "https://x:s3cret-pat@github.com/acme/web");
    await pick(root, "Connect with", "token");
    await type(field(root, "Access token"), "s3cret-token");
    await pick(root, "Connect with", "factorial");
    await click(byText(root, "button", "Connect to GitHub"));
    expect(assign).toHaveBeenCalledWith(
      "/factorial/auth/github-app/start?org=default&next=%2Ffactorial%2Forgs%2Fdefault%2Fprojects%2Fnew&install=true",
    );
    const kept = JSON.stringify({ ...window.sessionStorage }) + JSON.stringify({ ...localStorage });
    expect(window.sessionStorage.length).toBe(1);
    expect(kept).toContain("The site");
    expect(kept).not.toContain("s3cret");
  });

  it("brings the form back once, and takes the outcome out of the address", async () => {
    let root = await create(signedIn());
    await type(field(root, "Name"), "web");
    await type(field(root, "Description"), "The site");
    await choose(field(root, "Repository"), "acme/web");
    await click(byText(root, "button", "Refresh list"));
    await view?.unmount();

    root = await create(signedIn(), "/projects/new?github_app=connected&tab=1");
    expect(root.querySelector("[data-where]")?.textContent).toBe("/projects/new?tab=1");
    expect(field(root, "Name")?.value).toBe("web");
    expect(field(root, "Description")?.value).toBe("The site");
    expect(field(root, "Repository")?.value).toBe("acme/web");
    expect(root.textContent).toContain("Signed in as octocat.");
    expect(window.sessionStorage.length).toBe(0);
    await view?.unmount();

    root = await create(signedIn());
    expect(field(root, "Name")?.value).toBe("");
  });

  it("gives another organization's or page's form nothing", async () => {
    const root = await create(signedIn());
    await choose(field(root, "Repository"), "acme/other");
    await click(byText(root, "button", "Refresh list"));
    await view?.unmount();
    const other = await at("/git?github_app=connected", signedIn(), SHARED, project());
    expect(field(other, "Repository")?.value).toBe("acme/web");
    await click(byText(other, "button", "Refresh list"));
    await view?.unmount();
    for (const key of Object.keys(window.sessionStorage)) {
      const kept = JSON.parse(window.sessionStorage.getItem(key) ?? "{}");
      const edit = { ...kept, org: "another", repo: "acme/other" };
      window.sessionStorage.setItem(key, JSON.stringify(edit));
    }
    const mine = await at("/git?github_app=connected", signedIn(), SHARED, project());
    expect(field(mine, "Repository")?.value).toBe("acme/web");
  });

  it.each([
    ["denied", "GitHub was not given permission."],
    ["refused", "Your Factorial sign-in or your role changed"],
    ["failed", "GitHub could not complete the sign-in."],
    ["retry", "took too long, or ended in another browser"],
  ])("says what %s means, and offers it again", async (outcome, words) => {
    const root = await create(APP, `/projects/new?github_app=${outcome}`);
    expect(root.querySelector("[role='alert']")?.textContent).toContain(words);
    expect(byText(root, "button", "Connect to GitHub")).not.toBeNull();
    await view?.unmount();
    // On a project whose stored connection is another, the person was still choosing this one.
    const onGit = await at(`/git?github_app=${outcome}`, APP, OWN, project());
    expect(onGit.textContent).toContain(words);
  });

  it("goes back to the form from the app's root, when this tab still holds it", async () => {
    let root = await create(APP);
    await type(field(root, "Name"), "web");
    await click(byText(root, "button", "Connect to GitHub"));
    await view?.unmount();
    root = await create(APP, "/?github_app=retry");
    expect(field(root, "Name")?.value).toBe("web");
    expect(root.textContent).toContain("took too long, or ended in another browser");
    await view?.unmount();

    root = await create(APP, "/?github_app=retry");
    expect(root.querySelector("[data-where]")?.textContent).toBe("/overview");
    expect(document.body.textContent).toContain("The GitHub sign-in did not finish");
    act(() => clearFlags());
    await view?.unmount();

    root = await create(APP, "/");
    expect(root.querySelector("[data-where]")?.textContent).toBe("/overview");
    expect(document.body.textContent).not.toContain("did not finish");
  });

  const frames = () => settle(60);

  /** Leaves Create project for GitHub, then opens it as GitHub's answer does. */
  async function back(outcome: string, app: Parameters<typeof at>[1]) {
    await create(APP);
    await click(byText(document, "button", "Connect to GitHub"));
    await view?.unmount();
    return at(`/projects/new?github_app=${outcome}`, app, NONE, project());
  }

  it("puts the focus on what the trip brought, once", async () => {
    let root = await create(signedIn());
    expect(document.activeElement).toBe(field(root, "Name"));
    await view?.unmount();
    root = await back("connected", signedIn());
    await frames();
    expect(document.activeElement).toBe(field(root, "Repository"));
    field(root, "Description")?.focus();
    await type(field(root, "Description"), "x");
    await frames();
    expect(document.activeElement).toBe(field(root, "Description"));
    await view?.unmount();
    root = await back("connected", signedIn({ repositories: [] }));
    await frames();
    expect(document.activeElement).toBe(byText(root, "button", "Install the Factorial App"));
    await view?.unmount();
    root = await back("denied", APP);
    await frames();
    expect(document.activeElement?.textContent).toContain("GitHub was not given permission.");
    field(root, "Name")?.focus();
    await type(field(root, "Name"), "web");
    await frames();
    expect(document.activeElement).toBe(field(root, "Name"));
  });

  it("moves the focus on when a sign-in takes the message away", async () => {
    let answer: (app: GitHubApp) => void = () => {};
    const root = await back("denied", new Promise<GitHubApp>((resolve) => (answer = resolve)));
    await frames();
    queries.setQueryData(keys.githubApp, APP);
    await settle(60);
    expect(document.activeElement?.textContent).toContain("GitHub was not given permission.");
    answer(signedIn());
    queries.setQueryData(keys.githubApp, signedIn());
    await settle(80);
    expect(root.textContent).not.toContain("did not finish");
    expect(document.activeElement).toBe(field(root, "Repository"));
  });

  it("takes no focus for an address alone, nor from a field already in use", async () => {
    let root = await create(signedIn(), "/projects/new?github_app=connected");
    await frames();
    expect(document.activeElement).toBe(field(root, "Name"));
    await view?.unmount();
    root = await at("/git?github_app=connected", signedIn(), SHARED, project());
    await frames();
    expect(document.activeElement).not.toBe(field(root, "Repository"));
    await view?.unmount();
    root = await back("connected", new Promise<GitHubApp>(() => {}));
    field(root, "Name")?.focus();
    queries.setQueryData(keys.githubApp, signedIn());
    await settle(80);
    expect(document.activeElement).toBe(field(root, "Name"));
    await view?.unmount();
    // Nothing has the focus on its own after a trip, or the list could not take it.
    root = await back("connected", { ...APP, available: false });
    expect(document.activeElement).not.toBe(field(root, "Name"));
  });

  it("drops an old outcome once a sign-in is seen, even after that runs out", async () => {
    const root = await create(
      signedIn({ expires_at: new Date(Date.now() + 1_500).toISOString() }),
      "/projects/new?github_app=denied",
    );
    await settle(1_600);
    expect(root.textContent).toContain("Your GitHub sign-in expired.");
    expect(root.textContent).not.toContain("did not finish");
    queries.setQueryData(keys.githubApp, APP);
    await settle(20);
    expect(root.textContent).not.toContain("expired");
    expect(root.textContent).not.toContain("did not finish");
  });

  it("says nothing of a sign-in before the API says whether there is an App", async () => {
    const root = await at("/git", new Promise<GitHubApp>(() => {}), SHARED, project());
    expect(root.querySelector("[data-factorial-sign-in]")?.textContent).toBe("");
  });

  it("is forgotten at sign-out", async () => {
    const root = await create(APP);
    await type(field(root, "Name"), "web");
    await click(byText(root, "button", "Connect to GitHub"));
    await view?.unmount();
    expect(window.sessionStorage.length).toBe(1);
    vi.spyOn(api, "authMe").mockResolvedValue({ email: "a@example.com" });
    function Out() {
      const { signOut } = useAuth();
      return (
        <button type="button" onClick={signOut}>
          Out
        </button>
      );
    }
    view = await mount(
      <AuthProvider>
        <Out />
      </AuthProvider>,
    );
    await click(byText(view.container, "button", "Out"));
    expect(window.sessionStorage.length).toBe(0);
  });

  it("says an outcome that is not one of the words as nothing", async () => {
    const root = await create(APP, "/projects/new?github_app=<b>x</b>");
    expect(root.querySelector("[role='alert']")).toBeNull();
    expect(root.querySelector("[data-where]")?.textContent).toBe("/projects/new");
  });
});

describe("the repository list", () => {
  it("is the sign-in's, with the way to add to it", async () => {
    const root = await create(signedIn());
    expect(options(root, "Repository")).toEqual([
      "Choose a repository",
      "acme/web",
      "acme/issues",
      "acme/other",
    ]);
    expect(byText(root, "button", "Install the Factorial App")).toBeNull();
    // Adding one is the install trip, which signs in again on its way back; a refresh is not.
    await click(byText(root, "button", "Add repositories on GitHub"));
    expect(assign.mock.lastCall?.[0]).toContain("&install=true");
    await click(byText(root, "button", "Refresh list"));
    expect(assign).toHaveBeenCalledTimes(2);
    expect(assign.mock.lastCall?.[0]).not.toContain("install");
  });

  it("says when it is empty, and when it is cut short", async () => {
    const empty = await create(signedIn({ repositories: [] }));
    expect(empty.textContent).toContain("installed on no repository that octocat administers");
    expect(empty.textContent).toContain("An organization owner may have to approve the install.");
    const install = byText(empty, "button", "Install the Factorial App");
    expect(install?.dataset.appearance).toBe("primary");
    await click(install);
    expect(assign.mock.lastCall?.[0]).toContain("&install=true");
    expect(install?.parentElement?.textContent).toContain("Refresh list");
    expect(empty.textContent).not.toContain("Missing one?");
    await view?.unmount();
    const cut = await create(signedIn({ truncated: true }));
    expect(cut.textContent).toContain("GitHub listed more repositories than are shown");
  });

  it("draws a stored repository the sign-in does not reach, and refuses to save it", async () => {
    const root = await git(
      signedIn({ repositories: [{ id: 3, full_name: "acme/other" }] }),
      SHARED,
      project({ readiness: [{ key: "github_connection", state: "blocked" }] }),
    );
    const put = saves();
    expect(options(root, "Repository")).toContain("acme/web (not on the list)");
    await submit(root);
    expect(field(root, "Repository")?.getAttribute("aria-invalid")).toBe("true");
    expect(root.textContent).toContain("Choose a repository from the list.");
    expect(put.connect).not.toHaveBeenCalled();
  });

  it("a reader sees the repository and no way to change it", async () => {
    const root = await git(APP, SHARED, project(), MEMBER_PERMISSIONS);
    expect(field(root, "Repository")?.disabled).toBe(true);
    expect(field(root, "Repository")?.value).toBe("acme/web");
    expect(byText(root, "button", "Connect to GitHub")).toBeNull();
    expect(root.querySelector("button[type='submit']")).toBeNull();
    expect(api.getGitHubApp).not.toHaveBeenCalled();
  });
});

describe("a save", () => {
  it("creates the project, its ticket source, then the connection with what was picked", async () => {
    const root = await create(signedIn());
    const put = saves();
    await type(field(root, "Name"), "web");
    await choose(field(root, "Repository"), "acme/web");
    await submit(root);
    expect(put.create).toHaveBeenCalledWith({
      name: "web",
      github_repo: "acme/web",
      description: null,
      settings: { forge: "github" },
    });
    expect(put.source).toHaveBeenCalledWith(77, {
      kind: "github",
      external_ref: "acme/web",
      webhook_secret_ref: null,
    });
    expect(put.connect).toHaveBeenCalledWith(77, {
      mode: "factorial",
      repository: "acme/web",
      intake_repository: null,
    });
    expect(orderOf(put.create)).toBeLessThan(orderOf(put.source));
    expect(orderOf(put.source)).toBeLessThan(orderOf(put.connect));
    expect(root.querySelector("[data-opened]")).not.toBeNull();
  });

  it("offers no other repository for issues", async () => {
    const root = await create(signedIn());
    const put = saves();
    await type(field(root, "Name"), "web");
    await choose(field(root, "Repository"), "acme/web");
    expect(field(root, "Issues repository")).toBeNull();
    expect(root.textContent).not.toContain("another repository");
    await submit(root);
    expect(put.source).toHaveBeenCalledWith(
      77,
      expect.objectContaining({ external_ref: "acme/web" }),
    );
    expect(put.connect).toHaveBeenCalledWith(77, {
      mode: "factorial",
      repository: "acme/web",
      intake_repository: null,
    });
  });

  it("moves the issues, the repository after them, then connects", async () => {
    const root = await git(signedIn());
    const put = saves();
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(put.update).toHaveBeenCalledWith(9042, { github_repo: "acme/other" });
    expect(put.source).toHaveBeenCalledWith(9042, {
      kind: "github",
      external_ref: "acme/other",
      webhook_secret_ref: null,
    });
    expect(put.connect).toHaveBeenCalledWith(9042, {
      mode: "factorial",
      repository: "acme/other",
      intake_repository: null,
    });
    expect(orderOf(put.source)).toBeLessThan(orderOf(put.update));
    expect(orderOf(put.update)).toBeLessThan(orderOf(put.connect));
  });

  it("keeps issues on the repository when a step fails and the project is read again half saved", async () => {
    const root = await git(signedIn());
    const put = saves();
    put.update.mockRejectedValueOnce(new Error("no"));
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(put.connect).not.toHaveBeenCalled();
    // The issues moved and the code repository is still the old one.
    const source = { ...project().ticket_source, external_ref: "acme/other" };
    await act(async () => refetched(project({ ticket_source: source })));
    expect(field(root, "Issues repository")).toBeNull();
    await submit(root);
    expect(put.source).toHaveBeenCalledTimes(1);
    expect(put.update).toHaveBeenLastCalledWith(9042, { github_repo: "acme/other" });
    expect(put.connect).toHaveBeenCalledWith(
      9042,
      expect.objectContaining({ repository: "acme/other", intake_repository: null }),
    );
  });

  it("stores nothing when open tickets keep the issues where they are, and says why", async () => {
    const root = await git(signedIn());
    const put = saves();
    put.source.mockRejectedValueOnce(
      new ApiError(
        409,
        "The ticket source stays while this project has open tickets: each one reads its issue " +
          "where the source points. Finish or exit them first.",
      ),
    );
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(put.source).toHaveBeenCalledTimes(1);
    expect(put.update).not.toHaveBeenCalled();
    expect(put.connect).not.toHaveBeenCalled();
    expect(put.secret).not.toHaveBeenCalled();
    expect(root.textContent).toContain(
      "The ticket source stays while this project has open tickets",
    );
    expect(root.textContent).not.toContain("The repository was stored");
  });

  it("sends what is on screen, whatever the project became since the page was drawn", async () => {
    const root = await git(signedIn());
    const put = saves();
    vi.spyOn(api, "getProject").mockResolvedValue(project({ github_repo: "victim/private" }));
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(put.connect).toHaveBeenCalledWith(
      9042,
      expect.objectContaining({ repository: "acme/other", intake_repository: null }),
    );
  });

  it("says that issues from elsewhere move to the repository, and moves them", async () => {
    const root = await git(
      signedIn(),
      OWN,
      project({
        github_repo: "Acme/Web",
        ticket_source: { ...project().ticket_source, external_ref: "ACME/issues" },
      }),
    );
    const put = saves();
    expect(root.textContent).not.toContain("saving moves them there");
    await pick(root, "Connect with", "factorial");
    expect(field(root, "Repository")?.value).toBe("acme/web");
    expect(root.textContent).toContain("Issues come from ACME/issues now.");
    await submit(root);
    expect(put.update).not.toHaveBeenCalled();
    expect(put.source).toHaveBeenCalledWith(
      9042,
      expect.objectContaining({ external_ref: "acme/web" }),
    );
    expect(put.connect).toHaveBeenCalledWith(9042, {
      mode: "factorial",
      repository: "acme/web",
      intake_repository: null,
    });
  });

  it("leaves an unchanged project's repository and issues alone, in any spelling", async () => {
    const root = await git(
      signedIn(),
      OWN,
      project({
        github_repo: "Acme/Web",
        ticket_source: { ...project().ticket_source, external_ref: "ACME/WEB" },
      }),
    );
    const put = saves();
    await pick(root, "Connect with", "factorial");
    await submit(root);
    expect(put.update).not.toHaveBeenCalled();
    expect(put.source).not.toHaveBeenCalled();
    expect(put.connect).toHaveBeenCalledTimes(1);
  });

  it("names github.com when the project was on another server", async () => {
    const root = await git(signedIn(), { ...OWN, base_url: "https://ghe.example.com" });
    const put = saves();
    expect(choices(root, "Connect with")).toEqual(["GitHub App", "Access token"]);
    await type(field(root, "Server URL"), "");
    await pick(root, "Connect with", "factorial");
    await submit(root);
    expect(put.connect).toHaveBeenCalledWith(
      9042,
      expect.objectContaining({ mode: "factorial", base_url: "" }),
    );
  });

  it("connects a held project again with the same repositories", async () => {
    const root = await git(
      signedIn(),
      SHARED,
      project({ readiness: [{ key: "github_connection", state: "blocked" }] }),
    );
    const put = saves();
    await submit(root);
    expect(put.update).not.toHaveBeenCalled();
    expect(put.connect).toHaveBeenCalledWith(9042, {
      mode: "factorial",
      repository: "acme/web",
      intake_repository: null,
    });
  });

  it("asks for a sign-in before saving anything", async () => {
    const root = await create(APP);
    const put = saves();
    await type(field(root, "Name"), "web");
    await submit(root);
    expect(root.textContent).toContain("Connect to GitHub before you save.");
    expect(put.create).not.toHaveBeenCalled();
  });

  it("asks again once the sign-in ran out, before saving anything", async () => {
    const root = await git(signedIn());
    const put = saves();
    await choose(field(root, "Repository"), "acme/other");
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + 9 * 60_000);
    await submit(root);
    expect(root.textContent).toContain("Your GitHub sign-in expired.");
    expect(put.update).not.toHaveBeenCalled();
    expect(put.connect).not.toHaveBeenCalled();
    // A sign-in again, not the install page: the App is installed already.
    await click(byText(root, "button", "Connect to GitHub"));
    expect(assign.mock.lastCall?.[0]).not.toContain("install");
  });

  it("says the sign-in expired while the page sits open", async () => {
    const root = await create(signedIn({ expires_at: new Date(Date.now() + 1_500).toISOString() }));
    expect(root.textContent).toContain("Signed in as octocat.");
    await settle(1_600);
    expect(root.textContent).not.toContain("Signed in as octocat.");
    expect(root.textContent).toContain("Your GitHub sign-in expired.");
  });

  it("says the sign-in expired when its timer runs before the clock reaches the expiry", async () => {
    // A busy event loop can run a timer a little before Date.now() reaches its due time. Only the
    // page's expiry timer is brought forward; the test's own wait keeps its length.
    const schedule = window.setTimeout.bind(window);
    vi.spyOn(window, "setTimeout").mockImplementation(((
      handler: TimerHandler,
      ms = 0,
      ...rest: unknown[]
    ) =>
      schedule(handler, ms > 1_000 && ms <= 1_500 ? ms - 50 : ms, ...rest)) as typeof setTimeout);
    const root = await create(signedIn({ expires_at: new Date(Date.now() + 1_500).toISOString() }));
    expect(root.textContent).toContain("Signed in as octocat.");
    await settle(1_600);
    expect(root.textContent).not.toContain("Signed in as octocat.");
    expect(root.textContent).toContain("Your GitHub sign-in expired.");
  });

  it("names the project's repositories after a conflict, and keeps the choice on screen", async () => {
    const root = await git(signedIn());
    const put = saves();
    put.connect.mockRejectedValue(new ApiError(409, "The project's repositories changed."));
    vi.spyOn(api, "getProject").mockResolvedValue(
      project({
        github_repo: "acme/web",
        ticket_source: { ...project().ticket_source, external_ref: "acme/issues" },
      }),
    );
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(root.textContent).toContain("The project's repositories changed");
    expect(root.textContent).toContain("now acme/web and issues come from acme/issues");
    expect(root.textContent).toContain(
      "The repository was stored, but the project is not connected.",
    );
    expect(field(root, "Repository")?.value).toBe("acme/other");
    expect(field(root, "Issues repository")).toBeNull();
    expect(put.connect).toHaveBeenCalledTimes(1);
  });

  it("never takes up what another member moved the project to while the page was open", async () => {
    const root = await git(signedIn());
    const put = saves();
    expect(root.textContent).not.toContain("repositories changed");
    const source = project().ticket_source;
    await act(async () => refetched(project({ github_repo: "victim/private" })));
    expect(root.textContent).toContain("now victim/private and issues come from acme/web");
    await act(async () =>
      refetched(project({ ticket_source: { ...source, external_ref: "acme/issues" } })),
    );
    expect(root.textContent).toContain("now acme/web and issues come from acme/issues");
    expect(field(root, "Issues repository")).toBeNull();
    await act(async () =>
      refetched(
        project({
          github_repo: "acme/other",
          ticket_source: { ...source, external_ref: "acme/issues" },
        }),
      ),
    );
    expect(root.textContent).toContain("now acme/other and issues come from acme/issues");
    expect(field(root, "Repository")?.value).toBe("acme/web");
    await submit(root);
    expect(put.update).toHaveBeenCalledWith(9042, { github_repo: "acme/web" });
    expect(put.source).toHaveBeenCalledWith(
      9042,
      expect.objectContaining({ external_ref: "acme/web" }),
    );
    expect(put.connect).toHaveBeenCalledWith(9042, {
      mode: "factorial",
      repository: "acme/web",
      intake_repository: null,
    });
  });

  it("warns on the return of a move made during the trip", async () => {
    await git(signedIn());
    await click(byText(document, "button", "Refresh list"));
    await view?.unmount();
    const moved = project({
      github_repo: "acme/other",
      ticket_source: { ...project().ticket_source, external_ref: "acme/issues" },
    });
    const root = await at("/git?github_app=connected", signedIn(), SHARED, moved);
    expect(root.textContent).toContain("now acme/other and issues come from acme/issues");
    expect(field(root, "Repository")?.value).toBe("acme/web");
    expect(field(root, "Issues repository")).toBeNull();
    await view?.unmount();

    await git(signedIn());
    await click(byText(document, "button", "Refresh list"));
    await view?.unmount();
    const same = await at("/git?github_app=connected", signedIn(), SHARED, project());
    expect(same.textContent).not.toContain("repositories changed");
  });

  it("warns of a move back to where the project was before a save", async () => {
    const root = await git(signedIn());
    saves();
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    // The page has not read the project again yet.
    expect(root.textContent).not.toContain("repositories changed");
    const source = { ...project().ticket_source, external_ref: "acme/other" };
    await act(async () => refetched(project({ github_repo: "acme/other", ticket_source: source })));
    expect(root.textContent).not.toContain("repositories changed");
    await act(async () => refetched(project()));
    expect(root.textContent).toContain("now acme/web");
    expect(field(root, "Repository")?.value).toBe("acme/other");
  });

  it("says where another connection's save left the issues, before it moves them", async () => {
    const root = await git(signedIn(), OWN);
    const put = saves();
    await type(field(root, "Repository URL"), "acme/other");
    await submit(root);
    expect(put.source).not.toHaveBeenCalled();
    await act(async () => refetched(project({ github_repo: "acme/other" })));
    await pick(root, "Connect with", "factorial");
    expect(root.textContent).toContain("Issues come from acme/web now.");
    await submit(root);
    expect(put.source).toHaveBeenCalledTimes(1);
    expect(put.connect).toHaveBeenLastCalledWith(9042, {
      mode: "factorial",
      repository: "acme/other",
      intake_repository: null,
    });
  });

  it("says the repository was stored when the update is refused after the ticket source", async () => {
    const stored = "The repository was stored, but the project is not connected.";
    const root = await git(signedIn());
    const put = saves();
    put.source.mockRejectedValueOnce(new Error("no"));
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(root.textContent).not.toContain(stored);
    put.update.mockRejectedValueOnce(new Error("no"));
    await submit(root);
    expect(root.textContent).toContain(stored);
    await view?.unmount();

    const made = await create(signedIn());
    saves().source.mockRejectedValueOnce(new Error("no"));
    await type(field(made, "Name"), "web");
    await choose(field(made, "Repository"), "acme/web");
    await submit(made);
    expect(made.textContent).toContain(stored);
  });

  it("leaves a conflict about something else to the API's own words", async () => {
    const root = await git(signedIn());
    const put = saves();
    put.connect.mockRejectedValue(
      new ApiError(409, "The GitHub sign-in changed while saving. Connect to GitHub again."),
    );
    vi.spyOn(api, "getProject").mockResolvedValue(
      project({
        github_repo: "Acme/Other",
        ticket_source: { ...project().ticket_source, external_ref: "acme/other" },
      }),
    );
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    expect(root.textContent).toContain("The GitHub sign-in changed while saving.");
    expect(root.textContent).not.toContain("repositories changed");
    vi.spyOn(api, "getProject").mockResolvedValue(
      project({
        github_repo: "acme/other",
        ticket_source: { ...project().ticket_source, external_ref: "acme/issues" },
      }),
    );
    await submit(root);
    expect(root.textContent).toContain("now acme/other and issues come from acme/issues");
  });

  it("takes its own save, step by step, for no one else's", async () => {
    const root = await git(signedIn());
    saves();
    await choose(field(root, "Repository"), "acme/other");
    await submit(root);
    const source = project().ticket_source;
    for (const [repo, issues] of [
      ["acme/other", "acme/web"],
      ["acme/other", "acme/other"],
    ]) {
      await act(async () =>
        refetched(
          project({ github_repo: repo, ticket_source: { ...source, external_ref: issues } }),
        ),
      );
      expect(root.textContent).not.toContain("repositories changed");
    }
    await choose(field(root, "Repository"), "acme/web");
    expect(root.textContent).not.toContain("repositories changed");
  });

  it("names them on Create project too, which finishes on the project it made", async () => {
    const root = await create(signedIn());
    const put = saves();
    put.connect.mockRejectedValueOnce(new ApiError(409, "The project's repositories changed."));
    vi.spyOn(api, "getProject").mockResolvedValue(
      project({ github_repo: "acme/other", ticket_source: null }),
    );
    await type(field(root, "Name"), "web");
    await choose(field(root, "Repository"), "acme/web");
    await submit(root);
    expect(root.textContent).toContain("now acme/other");
    expect(root.textContent).toContain(
      "The repository was stored, but the project is not connected.",
    );
    expect(field(root, "Repository")?.value).toBe("acme/web");
    await click(byText(root, "button", "Refresh list"));
    await view?.unmount();

    const again = await create(signedIn(), "/projects/new?github_app=connected");
    // A second spyOn returns the first spy, calls included.
    vi.clearAllMocks();
    const finish = saves();
    await click(byText(again, "button", "Finish setup"));
    await settle(20);
    expect(finish.create).not.toHaveBeenCalled();
    expect(finish.update).toHaveBeenCalledWith(
      77,
      expect.objectContaining({ github_repo: "acme/web" }),
    );
    expect(finish.connect).toHaveBeenCalledWith(
      77,
      expect.objectContaining({ repository: "acme/web" }),
    );
  });

  it("asks for a credential when the project leaves the Factorial App", async () => {
    const root = await git(signedIn());
    const put = saves();
    await pick(root, "Connect with", "token");
    await submit(root);
    expect(root.textContent).toContain("Paste an access token.");
    expect(put.connect).not.toHaveBeenCalled();
  });
});

describe("the Tickets page of a Factorial App project", () => {
  const tickets = (detail = project()) => at("/tickets", APP, SHARED, detail);

  it("shows the project's repository, which is changed on Git source", async () => {
    const root = await tickets();
    expect(field(root, "Issues repository")?.value).toBe("acme/web");
    expect(field(root, "Issues repository")?.readOnly).toBe(true);
    expect(root.textContent).toContain("Change it on Git source.");
    expect(byText(root, "button", "Load repositories")).toBeNull();
  });

  it("says a held one needs the Git source, and still takes the repository back", async () => {
    const root = await tickets(
      project({
        readiness: [{ key: "github_connection", state: "blocked" }],
        ticket_source: { ...project().ticket_source, external_ref: "acme/issues" },
      }),
    );
    const put = saves();
    expect(root.textContent).toContain("Connect the Git source again");
    expect(byText(root, "a", "Open Git source")).not.toBeNull();
    await submit(root);
    expect(put.source).toHaveBeenCalledWith(
      9042,
      expect.objectContaining({ external_ref: "acme/web" }),
    );
  });

  it("lists repositories for the other connections, and the list is the field", async () => {
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    const root = await at(
      "/tickets",
      APP,
      OWN,
      project({ settings: { github: { mode: "token" } } }),
    );
    expect(search).toHaveBeenCalledExactlyOnceWith({ kind: "token", project_id: 9042 });
    expect(field(root, "Issues repository")?.tagName).toBe("SELECT");
    expect(options(root, "Issues repository")).toContain("acme/web (not on the list)");
    await choose(field(root, "Issues repository"), "acme/two");
    expect(field(root, "Issues repository")?.value).toBe("acme/two");
  });
});

const row = (full_name: string) => ({ full_name, private: true, default_branch: "main" });
/** Asks for a typed credential's list, as a person presses the button. */
async function listed(root: HTMLElement): Promise<void> {
  const button = byText(root, "button", "List repositories");
  if (button) await click(button);
  await settle();
}
const LIST = { repositories: [row("acme/one"), row("acme/two")], truncated: false };

describe("the other connections' lists", () => {
  it("loads a stored credential's list once on its own, and loading changes nothing", async () => {
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    const put = saves();
    const root = await git(APP, OWN, project({ github_repo: "acme/one" }));
    await settle(5);
    expect(search).toHaveBeenCalledExactlyOnceWith({ kind: "app", project_id: 9042 });
    expect(field(root, "Repository")?.value).toBe("acme/one");
    expect(field(root, "Repository URL")).toBeNull();
    expect(byText(root, "button", "Load repositories")).toBeNull();
    expect(root.querySelector<HTMLButtonElement>("button[type='submit']")?.disabled).toBe(true);
    expect(put.update).not.toHaveBeenCalled();
    await choose(field(root, "Repository"), "acme/two");
    await settle(5);
    expect(field(root, "Repository")?.value).toBe("acme/two");
    expect(search).toHaveBeenCalledTimes(1);
  });

  it("shows a stored repository the list lacks as not on it", async () => {
    vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    const root = await git(APP, OWN);
    expect(field(root, "Repository")?.value).toBe("acme/web");
    expect(options(root, "Repository")).toContain("acme/web (not on the list)");
    expect(root.querySelector<HTMLButtonElement>("button[type='submit']")?.disabled).toBe(true);
  });

  it.each([
    ["an App ID", "App ID", "456"],
    ["a server", "Server URL", "https://ghe.example.com"],
    ["a CA", "CA certificate", "PEM"],
  ])("never sends the stored one beside %s typed", async (_, label, value) => {
    const root = await git(APP, OWN);
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    await type(field(root, label), value);
    await listed(root);
    expect(search).not.toHaveBeenCalled();
    expect(field(root, "Repository")?.value).toBe("acme/web");
    expect(field(root, "Repository")?.disabled).toBe(true);
    expect(root.textContent).toContain("Enter the App ID and the private key first.");
  });

  it("lists a typed credential when asked, beside its host and with no project", async () => {
    const root = await git(APP, { ...OWN, mode: "token", token_set: true });
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    await type(field(root, "Server URL"), "https://ghe.example.com");
    await type(field(root, "CA certificate"), "PEM");
    await type(field(root, "Access token"), "ghp_typed");
    await settle(700);
    // A typed credential is never sent unasked: its server may not be typed yet.
    expect(search).not.toHaveBeenCalled();
    await listed(root);
    expect(search).toHaveBeenCalledExactlyOnceWith({
      kind: "token",
      base_url: "https://ghe.example.com",
      ca_bundle: "PEM",
      token: "ghp_typed",
    });
    expect(field(root, "Repository")?.tagName).toBe("SELECT");
    expect(field(root, "Repository URL")).toBeNull();
    // Another credential's list must not stay.
    await type(field(root, "Access token"), "ghp_other");
    expect(field(root, "Repository")?.disabled).toBe(true);
    expect(byText(root, "button", "List repositories")).not.toBeNull();
    expect(search).toHaveBeenCalledTimes(1);
  });

  it("asks for the CA again beside a typed credential, never sending the stored one", async () => {
    const root = await git(APP, { ...OWN, mode: "token", token_set: true, ca_bundle_set: true });
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    await type(field(root, "Access token"), "ghp_typed");
    await listed(root);
    expect(search).not.toHaveBeenCalled();
    expect(root.textContent).toContain("Paste the CA certificate too");
    await type(field(root, "CA certificate"), "PEM");
    await listed(root);
    expect(search).toHaveBeenCalledExactlyOnceWith({
      kind: "token",
      ca_bundle: "PEM",
      token: "ghp_typed",
    });
  });

  it("shows a dropdown on a new project from the start, then lists what was typed", async () => {
    const root = await create({ ...APP, available: false });
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    expect(field(root, "Repository URL")).toBeNull();
    expect(options(root, "Repository")).toEqual(["Enter the App ID and the private key first."]);
    await type(field(root, "App ID"), "9");
    await type(field(root, "Private key"), "pem");
    await listed(root);
    expect(search).toHaveBeenCalledExactlyOnceWith({
      kind: "app",
      app_id: "9",
      private_key: "pem",
    });
    await choose(field(root, "Repository"), "acme/two");
    expect(field(root, "Repository")?.value).toBe("acme/two");
  });

  it("falls back to typing on an error, a cut or an empty list, and tries again", async () => {
    const search = vi.spyOn(api, "searchRepositories");
    search.mockRejectedValueOnce(new ApiError(422, "GitHub refused the key."));
    const root = await git(APP, OWN);
    await settle(5);
    expect(root.querySelector("[role='alert']")?.textContent).toContain("GitHub refused the key.");
    expect(root.textContent).toContain("Type the repository instead.");
    await type(field(root, "Repository URL"), "acme/typed");
    const again = async () => {
      await click(byText(root, "button", "Try again"));
      await settle(5);
    };
    search.mockResolvedValueOnce({ ...LIST, truncated: true });
    await again();
    expect(root.textContent).toContain("Only 2 repositories are listed, and there are more.");
    search.mockResolvedValueOnce({ repositories: [], truncated: false });
    await again();
    expect(root.textContent).toContain("This connection reaches no repository.");
    expect(field(root, "Repository URL")?.value).toBe("acme/typed");
    search.mockResolvedValueOnce(LIST);
    await again();
    expect(field(root, "Repository")?.tagName).toBe("SELECT");
  });

  it("names a GitLab project by its server's URL", async () => {
    const root = await create(APP);
    await pick(root, "Repository host", "gitlab");
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue({
      repositories: [row("group/sub/app")],
      truncated: false,
    });
    expect(options(root, "Repository")).toEqual(["Enter the GitLab URL first."]);
    await type(field(root, "GitLab URL"), "https://gl.example.com");
    await type(field(root, "Access token"), "glpat");
    await listed(root);
    expect(search).toHaveBeenCalledExactlyOnceWith({
      kind: "gitlab",
      base_url: "https://gl.example.com",
      token: "glpat",
    });
    await choose(field(root, "Repository"), "group/sub/app");
    expect(field(root, "Repository")?.value).toBe("group/sub/app");
  });
});

describe("a GitLab server's stored secrets", () => {
  const gitlab = () =>
    project({
      github_repo: "group/app",
      settings: { forge: "gitlab", gitlab: { base_url: "https://old.example.com" } },
      ticket_source: { ...project().ticket_source, kind: "gitlab", external_ref: "group/app" },
      secret_names: ["GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET"],
    });

  it("are listed with the stored token until the server is another", async () => {
    const search = vi.spyOn(api, "searchRepositories").mockResolvedValue(LIST);
    const root = await git(APP, NONE, gitlab());
    expect(root.textContent).toContain("A new server removes the stored access token");
    await settle(5);
    expect(search).toHaveBeenCalledExactlyOnceWith({ kind: "gitlab", project_id: 9042 });
    await type(field(root, "GitLab URL"), "https://new.example.com");
    await listed(root);
    expect(search).toHaveBeenCalledTimes(1);
    expect(field(root, "Repository")?.value).toBe("group/app");
    expect(root.textContent).toContain("Enter the access token first.");
  });

  it("are named after a removal, though the save of the new token then failed", async () => {
    const root = await git(APP, NONE, gitlab());
    const put = saves();
    put.update.mockResolvedValue({
      removed_secrets: ["GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET"],
    } as never);
    put.secret.mockRejectedValueOnce(new Error("no"));
    await type(field(root, "GitLab URL"), "https://new.example.com");
    await type(field(root, "Access token"), "new");
    await submit(root);
    expect(root.textContent).toContain("old server: access token, webhook secret.");
    put.update.mockResolvedValue({} as never);
    put.secret.mockRejectedValueOnce(new Error("no"));
    await submit(root);
    expect(root.textContent).toContain("old server: access token, webhook secret.");
    await submit(root);
    expect(root.textContent).not.toContain("old server");
  });

  it("are named without the one typed, when the save that removed them ends well", async () => {
    const root = await git(APP, NONE, gitlab());
    const put = saves();
    put.update.mockResolvedValue({
      removed_secrets: ["GITLAB_TOKEN", "GITLAB_WEBHOOK_SECRET"],
    } as never);
    await type(field(root, "GitLab URL"), "https://new.example.com");
    await type(field(root, "Access token"), "new");
    await submit(root);
    expect(root.textContent).toContain("old server: webhook secret. Enter the new server's.");
  });

  it("are named when the project leaves GitLab, and none is asked for", async () => {
    const root = await git({ ...APP, available: false }, NONE, gitlab());
    const put = saves();
    put.update.mockResolvedValue({ removed_secrets: ["GITLAB_TOKEN"] } as never);
    await pick(root, "Repository host", "github");
    await submit(root);
    expect(root.textContent).toContain(
      "Factorial removed what was stored for GitLab: access token.",
    );
    expect(root.textContent).not.toContain("Enter the new server's");
    expect(root.textContent).toContain("The project left GitLab");
  });
});
