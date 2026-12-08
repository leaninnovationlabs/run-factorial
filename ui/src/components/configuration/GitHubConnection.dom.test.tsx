// @vitest-environment happy-dom
/**
 * The Git source's GitHub connection: App or access token, which fields each mode shows, what
 * a save sends, and what a reader without `projects:manage` is left with.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { keys } from "../../api/keys";
import { holding, MEMBER_PERMISSIONS } from "../../api/organization.fixture";
import type { GitHubConnection } from "../../api/types/config";
import type { ProjectDetail } from "../../api/types/projects";
import { choose, click, type Mounted, mount, settle, type } from "../../testDom";
import { RepositorySetupBody } from "./RepositorySetupBody";

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const detail = {
  id: 9042,
  name: "widgets",
  github_repo: "northwind/widgets",
  settings: { github: { mode: "app", app_id: "123" } },
  ticket_source: {
    id: 1,
    project_id: 9042,
    kind: "github",
    external_ref: "northwind/widgets",
    webhook_secret_ref: null,
    last_polled_at: null,
    created_at: "2026-08-01T00:00:00Z",
  },
  secret_names: [],
  declared_secrets: [],
  runtime_provided_secrets: [],
  secret_deliveries: [],
  blockers: [],
  warnings: [],
  readiness: [],
  processes: [],
} as unknown as ProjectDetail;

const APP: GitHubConnection = {
  mode: "app",
  app_id: "123",
  bot_login: "northwind-bot[bot]",
  installations: { northwind: 7 },
  private_key_set: true,
  webhook_secret_set: true,
  token_set: false,
  webhook_url: "https://factorial.example.com/factorial/webhooks/github/apps/123",
};

const PERMISSIONS = [
  { scope: "contents", access: "write" },
  { scope: "checks", access: "read" },
];

async function mounted(
  connection: GitHubConnection = APP,
  permissions?: string[],
  project: ProjectDetail = detail,
): Promise<HTMLElement> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  holding(qc, permissions);
  qc.setQueryData(keys.githubConnection(detail.id), connection);
  qc.setQueryData(keys.githubPermissions, PERMISSIONS);
  vi.spyOn(api, "getGitHubConnection").mockResolvedValue(connection);
  vi.spyOn(api, "getGitHubApp").mockRejectedValue(new Error("not here"));
  // An empty list leaves the typed field, which these tests are about.
  vi.spyOn(api, "searchRepositories").mockResolvedValue({ repositories: [], truncated: false });
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <RepositorySetupBody project={project} rows={[]} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return view.container;
}

const field = (root: HTMLElement, label: string): HTMLInputElement | null => {
  for (const each of root.querySelectorAll("label")) {
    if (each.textContent?.trim().startsWith(label)) {
      const id = each.getAttribute("for");
      return (id && root.querySelector<HTMLInputElement>(`#${CSS.escape(id)}`)) || null;
    }
  }
  return null;
};

describe("the GitHub connection", () => {
  it("opens on GitHub for a GitHub source that still carries the GitLab form's hint", async () => {
    const stale = {
      ...detail,
      settings: {
        ...detail.settings,
        forge: "gitlab",
        gitlab: { base_url: "https://gitlab.example" },
      },
    } as ProjectDetail;
    const root = await mounted(APP, undefined, stale);
    expect(root.querySelector<HTMLSelectElement>("select")?.value).toBe("github");
    expect(field(root, "GitLab URL")).toBeNull();
    expect(field(root, "Repository URL")).not.toBeNull();
  });

  it("shows App fields by default and Token fields when chosen", async () => {
    const root = await mounted({ ...APP, mode: null, app_id: "", webhook_url: "" });
    await settle();
    expect(root.textContent).toContain("Connect with");
    expect(field(root, "App ID")).not.toBeNull();
    expect(field(root, "Private key")).not.toBeNull();
    expect(field(root, "Access token")).toBeNull();
    await choose(field(root, "Connect with"), "token");
    expect(field(root, "Access token")).not.toBeNull();
    expect(field(root, "App ID")).toBeNull();
    expect(field(root, "Private key")).toBeNull();
    expect(field(root, "Webhook secret")).not.toBeNull();
    expect(field(root, "Bot username")).not.toBeNull();
  });

  it("shows the token consequences next to Access token", async () => {
    const root = await mounted({ ...APP, mode: "token", token_set: true });
    expect(root.textContent).toContain(
      "Every agent run of this project gets this token, and Factorial does not rotate it. Do not give it Workflows: an agent could then change the CI that runs with your repository's secrets, and Factorial cannot check this. Use an account that cannot approve pull requests here, so an agent cannot approve its own work. A GitHub App is safer: each run gets a one-hour token for this repository only.",
    );
    const items = [...root.querySelectorAll("[data-permissions] li")].map((li) => li.textContent);
    expect(items).toEqual([
      "Contents: write. Push branches and read files.",
      "Checks: read. Read CI results.",
    ]);
    const create = [...root.querySelectorAll("a")].find(
      (a) => a.textContent === "Create one on GitHub",
    );
    expect(create?.getAttribute("href")).toBe(
      "https://github.com/settings/personal-access-tokens/new?name=Factorial&contents=write&issues=write&pull_requests=write&checks=read",
    );
    expect(create?.getAttribute("target")).toBe("_blank");
    expect(root.textContent).toContain("Leave blank to keep the stored token.");
  });

  it("sends only the fields typed, never empty secrets", async () => {
    const root = await mounted();
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    const update = vi.spyOn(api, "updateProject").mockResolvedValue({} as never);
    await type(field(root, "Private key"), "-----BEGIN KEY-----");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(put).toHaveBeenCalledWith(9042, {
      mode: "app",
      app_id: "123",
      private_key: "-----BEGIN KEY-----",
    });
    expect(update).not.toHaveBeenCalled();
  });

  it("refreshes a renamed App's login without sending the form's edits", async () => {
    const root = await mounted();
    const put = vi
      .spyOn(api, "putGitHubConnection")
      .mockResolvedValue({ ...APP, bot_login: "renamed[bot]" });
    await type(field(root, "Private key"), "-----BEGIN KEY-----");
    const refresh = [...root.querySelectorAll("button")].find(
      (each) => each.textContent === "Refresh from GitHub",
    );
    await click(refresh ?? null);
    await settle();
    expect(put).toHaveBeenCalledExactlyOnceWith(9042, { mode: "app" });
    expect(root.textContent).toContain("GitHub says renamed[bot].");
  });

  it("sends the connection only once the repository is saved", async () => {
    const root = await mounted();
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    let saved: (value: never) => void = () => {};
    vi.spyOn(api, "updateProject").mockReturnValue(
      new Promise((resolve) => {
        saved = resolve;
      }),
    );
    await type(field(root, "Repository URL"), "northwind/gadgets");
    await type(field(root, "Private key"), "-----BEGIN KEY-----");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(api.updateProject).toHaveBeenCalledWith(9042, { github_repo: "northwind/gadgets" });
    expect(put).not.toHaveBeenCalled();
    saved({} as never);
    await settle();
    expect(put).toHaveBeenCalledTimes(1);
  });

  it("sends no connection when the repository is refused", async () => {
    const root = await mounted();
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    vi.spyOn(api, "updateProject").mockRejectedValue(new Error("refused"));
    await type(field(root, "Repository URL"), "northwind/gadgets");
    await type(field(root, "Private key"), "-----BEGIN KEY-----");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(put).not.toHaveBeenCalled();
  });

  it("sends no bot username after switching from App to token", async () => {
    const root = await mounted();
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    await choose(field(root, "Connect with"), "token");
    await type(field(root, "Access token"), "ghp_new");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(put).toHaveBeenCalledWith(9042, { mode: "token", token: "ghp_new" });
  });

  it("sends a token project's bot username only when it was edited", async () => {
    const root = await mounted({ ...APP, mode: "token", token_set: true });
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    await type(field(root, "Bot username"), " ci-bot ");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(put).toHaveBeenCalledWith(9042, { mode: "token", bot_login: "ci-bot" });
  });

  it("lists the App's permissions from the API", async () => {
    const root = await mounted();
    expect(root.textContent).toContain("The App needs these permissions");
    expect(root.querySelectorAll("[data-permissions] li")).toHaveLength(2);
  });

  it("shows the webhook URL from the connection", async () => {
    const root = await mounted();
    expect(root.textContent).toContain("Webhook URL");
    const shown = field(root, "Webhook URL");
    expect(shown?.value).toBe(APP.webhook_url);
    expect(shown?.readOnly).toBe(true);
    expect(root.textContent).toContain("Copy");
  });

  it("a reader sees the connection read-only with no secret inputs", async () => {
    const root = await mounted(APP, MEMBER_PERMISSIONS);
    expect(field(root, "App ID")?.readOnly).toBe(true);
    expect(field(root, "Private key")).toBeNull();
    expect(field(root, "Webhook secret")).toBeNull();
    expect(root.querySelector("button[type='submit']")).toBeNull();
    expect(field(root, "Webhook URL")?.value).toBe(APP.webhook_url);
  });

  it("a reader sees which secrets are stored and where the App is installed, with no inputs", async () => {
    const root = await mounted(
      { ...APP, private_key_set: true, webhook_secret_set: false },
      MEMBER_PERMISSIONS,
    );
    const states = [...root.querySelectorAll("[data-stored-state]")].map(
      (each) => each.textContent,
    );
    expect(states).toEqual(["Private key: Stored", "Webhook secret: Not set"]);
    expect(root.textContent).toContain("Installed on");
    expect(root.textContent).toContain("northwind · installation 7");
    expect(root.querySelector("textarea")).toBeNull();
    expect(root.querySelector("input[type='password']")).toBeNull();
  });

  it("a manager sees Stored beside a stored key's input", async () => {
    const root = await mounted({ ...APP, mode: "token", token_set: true });
    const input = field(root, "Access token");
    expect(input?.parentElement?.parentElement?.textContent).toContain("Access token: Stored");
    expect(root.textContent).not.toContain("Installed on");
  });
});

describe("the GitHub server", () => {
  const sectionOpen = (root: HTMLElement) =>
    root.querySelector("button[aria-expanded]")?.getAttribute("aria-expanded") === "true";

  it("folds Additional configuration away while nothing in it is set", async () => {
    const root = await mounted();
    expect(sectionOpen(root)).toBe(false);
  });

  it("opens on a stored server, and builds the token and App links from it", async () => {
    const root = await mounted({
      ...APP,
      mode: "token",
      token_set: true,
      base_url: "https://ghe.example.com",
      ca_bundle_set: true,
    });
    expect(sectionOpen(root)).toBe(true);
    expect(field(root, "Server URL")?.value).toBe("https://ghe.example.com");
    expect(root.textContent).toContain("CA certificate: Stored");
    const create = [...root.querySelectorAll("a")].find((a) =>
      a.textContent?.startsWith("Create one"),
    );
    expect(create?.getAttribute("href")).toMatch(
      /^https:\/\/ghe\.example\.com\/settings\/personal-access-tokens\/new\?/,
    );
  });

  it("saves the server URL and the CA typed", async () => {
    const root = await mounted();
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    await click(root.querySelector("button[aria-expanded]"));
    await type(field(root, "Server URL"), "https://ghe.example.com/");
    await type(field(root, "CA certificate"), "-----BEGIN CERTIFICATE-----");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(put).toHaveBeenCalledWith(9042, {
      mode: "app",
      app_id: "123",
      base_url: "https://ghe.example.com",
      ca_bundle: "-----BEGIN CERTIFICATE-----",
    });
  });

  it("removes a stored CA certificate on save", async () => {
    const root = await mounted({ ...APP, ca_bundle_set: true });
    const put = vi.spyOn(api, "putGitHubConnection").mockResolvedValue(APP);
    const remove = [...root.querySelectorAll("button")].find(
      (each) => each.textContent?.trim() === "Remove certificate",
    );
    await click(remove ?? null);
    expect(root.textContent).toContain("CA certificate: Removed on save");
    await click(root.querySelector("button[type='submit']"));
    await settle();
    expect(put).toHaveBeenCalledWith(9042, { mode: "app", app_id: "123", ca_bundle: "" });
  });

  it("says a server URL with a port cannot be used", async () => {
    const root = await mounted();
    await click(root.querySelector("button[aria-expanded]"));
    await type(field(root, "Server URL"), "https://ghe.example.com:8443");
    expect(root.textContent).toContain("Leave out the port");
  });

  it("keeps drawing while a server URL is typed, and says it is not a URL yet", async () => {
    const root = await mounted();
    await click(root.querySelector("button[aria-expanded]"));
    for (const partial of ["g", "ghe.corp", "https://"]) {
      await type(field(root, "Server URL"), partial);
      expect(root.textContent).toContain("Enter the server's URL, including https://.");
    }
    expect(field(root, "Server URL")).not.toBeNull();
  });
});
