// @vitest-environment happy-dom
/**
 * Create project: a new project must bring its credential, its ticket source is the same host's
 * issues on its repository, and a step that fails is retried on the project already created,
 * with what was edited since.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { keys } from "../api/keys";
import { ADMIN_PERMISSIONS, holding } from "../api/organization.fixture";
import type { Project } from "../api/types/projects";
import type { Runtime } from "../api/types/runtimes";
import { byText, choose, click, type Mounted, mount, settle, type } from "../testDom";
import { NewProjectPage } from "./NewProjectPage";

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
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const READY = {
  id: 1,
  slug: "team",
  name: "Team",
  type: "codex_bedrock",
  credential_names: [],
} as unknown as Runtime;

async function mounted(): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  holding(qc, ADMIN_PERMISSIONS);
  qc.setQueryData(keys.runtimes, [READY]);
  qc.setQueryData(keys.githubPermissions, [{ scope: "contents", access: "write" }]);
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/projects/new"]}>
        <Routes>
          <Route path="/projects/new" element={<NewProjectPage />} />
          <Route path="/projects/:id/initialize" element={<p data-opened>initialize</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return view.container;
}

function field(root: HTMLElement, label: string): HTMLInputElement | null {
  const tag = [...root.querySelectorAll("label")].find(
    (l) => l.textContent?.replace(/\s*\*$/, "").trim() === label,
  );
  return tag ? (document.getElementById(tag.htmlFor) as HTMLInputElement | null) : null;
}

/** Lists the typed credential's repositories and chooses `name`. */
async function pick(root: HTMLElement, name: string, names = [name]): Promise<void> {
  vi.spyOn(api, "searchRepositories").mockResolvedValue({
    repositories: names.map((full_name) => ({ full_name, private: true, default_branch: "main" })),
    truncated: false,
  });
  await click(byText(root, "button", "List repositories"));
  await settle();
  await choose(field(root, "Repository"), name);
}

const CREATED = { id: 77, name: "widgets", github_repo: "northwind/widgets" } as Project;

describe("Create project", () => {
  it("lists the App's permissions before a project exists", async () => {
    const root = await mounted();
    await settle();
    expect(root.textContent).toContain("The App needs these permissions");
    expect([...root.querySelectorAll("[data-permissions] li")].map((li) => li.textContent)).toEqual(
      ["Contents: write. Push branches and read files."],
    );
  });

  it("asks for a GitHub credential before creating anything", async () => {
    const root = await mounted();
    const create = vi.spyOn(api, "createProject");
    await type(field(root, "Name"), "widgets");
    await click(byText(root, "button", "Create project"));
    await settle();
    expect(root.textContent).toContain("Enter the App ID.");
    expect(root.textContent).toContain("Paste the App's private key.");
    expect(create).not.toHaveBeenCalled();
  });

  it("creates the project on GitHub, then its ticket source and connection, then opens Initialize project", async () => {
    const root = await mounted();
    const create = vi.spyOn(api, "createProject").mockResolvedValue(CREATED);
    const source = vi.spyOn(api, "putTicketSource").mockResolvedValue({} as never);
    const connect = vi.spyOn(api, "putGitHubConnection").mockResolvedValue({} as never);
    await type(field(root, "Name"), "widgets");
    await type(field(root, "App ID"), "123");
    await type(field(root, "Private key"), "-----BEGIN KEY-----");
    await pick(root, "northwind/widgets");
    await click(byText(root, "button", "Create project"));
    await settle(20);
    expect(create).toHaveBeenCalledWith({
      name: "widgets",
      github_repo: "northwind/widgets",
      description: null,
      settings: { forge: "github" },
    });
    expect(source).toHaveBeenCalledWith(77, {
      kind: "github",
      external_ref: "northwind/widgets",
      webhook_secret_ref: null,
    });
    expect(source.mock.invocationCallOrder[0] ?? 0).toBeLessThan(
      connect.mock.invocationCallOrder[0] ?? 0,
    );
    expect(connect).toHaveBeenCalledWith(77, {
      mode: "app",
      app_id: "123",
      private_key: "-----BEGIN KEY-----",
    });
    expect(root.querySelector("[data-opened]")).not.toBeNull();
  });

  it("creates a GitLab project from its full URL, and stores the token typed", async () => {
    const root = await mounted();
    const create = vi.spyOn(api, "createProject").mockResolvedValue(CREATED);
    const secret = vi.spyOn(api, "putSecret").mockResolvedValue({ name: "GITLAB_TOKEN" });
    const source = vi.spyOn(api, "putTicketSource").mockResolvedValue({} as never);
    await type(field(root, "Name"), "invoices");
    await click(root.querySelector('fieldset input[value="gitlab"]'));
    await type(field(root, "GitLab URL"), "https://git.harbor.example");
    await type(field(root, "Access token"), "glpat-token");
    await pick(root, "finance/sub/invoices");
    await click(byText(root, "button", "Create project"));
    await settle(20);
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        github_repo: "finance/sub/invoices",
        settings: {
          forge: "gitlab",
          gitlab: expect.objectContaining({ base_url: "https://git.harbor.example" }),
        },
      }),
    );
    expect(secret).toHaveBeenCalledWith(77, "GITLAB_TOKEN", { value: "glpat-token" });
    expect(source).toHaveBeenCalledWith(77, {
      kind: "gitlab",
      external_ref: "finance/sub/invoices",
      webhook_secret_ref: "GITLAB_WEBHOOK_SECRET",
    });
  });

  it("saves the whole form again onto the project it created, after a refused connection", async () => {
    const root = await mounted();
    const create = vi.spyOn(api, "createProject").mockResolvedValue(CREATED);
    const update = vi.spyOn(api, "updateProject").mockResolvedValue(CREATED as never);
    const source = vi.spyOn(api, "putTicketSource").mockResolvedValue({} as never);
    const connect = vi
      .spyOn(api, "putGitHubConnection")
      .mockRejectedValueOnce(new Error("The App is not installed on northwnd."))
      .mockResolvedValueOnce({} as never);
    await type(field(root, "Name"), "widgets");
    await type(field(root, "App ID"), "123");
    await type(field(root, "Private key"), "-----BEGIN KEY-----");
    await pick(root, "northwnd/widgets", ["northwnd/widgets", "northwind/widgets"]);
    await click(byText(root, "button", "Create project"));
    await settle(20);
    expect(root.textContent).toContain("The project is created, but its setup is not finished");
    expect(update).not.toHaveBeenCalled();

    await choose(field(root, "Repository"), "northwind/widgets");
    await click(byText(root, "button", "Finish setup"));
    await settle(20);
    expect(create).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenCalledWith(77, {
      name: "widgets",
      description: "",
      github_repo: "northwind/widgets",
      settings: { forge: "github" },
    });
    const patched = update.mock.invocationCallOrder[0] ?? 0;
    expect(patched).toBeLessThan(source.mock.invocationCallOrder[1] ?? 0);
    expect(patched).toBeLessThan(connect.mock.invocationCallOrder[1] ?? 0);
    expect(source).toHaveBeenLastCalledWith(77, {
      kind: "github",
      external_ref: "northwind/widgets",
      webhook_secret_ref: null,
    });
    expect(connect).toHaveBeenCalledTimes(2);
    expect(root.querySelector("[data-opened]")).not.toBeNull();
  });
});
