// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { holding } from "../api/organization.fixture";
import { keys } from "../api/queries";
import type { Runtime } from "../api/types/runtimes";
import { RuntimeActions } from "../components/runtimes/RuntimeDetail";
import { byText, click, type Mounted, mount, settle } from "../testDom";
import { RuntimePage } from "./RuntimePage";
import { RuntimesPage } from "./RuntimesPage";

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const MANAGED = { id: 4, slug: "factorial-managed", name: "Factorial Managed" } as Runtime;

describe("Add Factorial Managed", () => {
  it("sends one POST however often it is clicked, then opens the new runtime", async () => {
    let resolve: (row: Runtime) => void = () => {};
    const add = vi
      .spyOn(api, "addManagedRuntime")
      .mockImplementation(() => new Promise((done) => (resolve = done)));
    vi.spyOn(api, "listRuntimes").mockResolvedValue([]);
    vi.spyOn(api, "managedRuntime").mockResolvedValue({ offered: true, present: false });
    const qc = new QueryClient();
    holding(qc);
    qc.setQueryData(keys.runtimes, []);
    qc.setQueryData(keys.runtimeManaged, { offered: true, present: false });
    view = await mount(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/runtimes"]}>
          <Routes>
            <Route path="/runtimes" element={<RuntimesPage />} />
            <Route path="/runtimes/:slug" element={<p>runtime page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const button = byText(view.container, "button", "Add Factorial Managed");
    await click(button);
    await click(button);
    resolve(MANAGED);
    await settle();
    expect(add).toHaveBeenCalledTimes(1);
    expect(view.container.textContent).toContain("runtime page");
  });
});

describe("deleting the managed runtime", () => {
  it("lists its bound projects and says how to bring it back", async () => {
    vi.spyOn(api, "listRuntimeProjects").mockResolvedValue([
      { id: 11, name: "widgets", github_repo: "acme/widgets" },
    ]);
    const qc = new QueryClient();
    view = await mount(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <RuntimeActions runtime={MANAGED} onDeleted={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await click(view.container.querySelector('button[aria-label="More actions"]'));
    await click(byText(document.body, '[role="menuitem"]', "Delete runtime"));
    await settle();
    const text = document.body.textContent ?? "";
    expect(text).toContain("widgets");
    expect(text).toContain("Add Factorial Managed");
  });

  it("marks the managed state stale once the delete lands", async () => {
    vi.spyOn(api, "listRuntimeProjects").mockResolvedValue([]);
    vi.spyOn(api, "deleteRuntime").mockResolvedValue(undefined);
    vi.spyOn(api, "listRuntimes").mockResolvedValue([]);
    vi.spyOn(api, "managedRuntime").mockResolvedValue({ offered: true, present: false });
    const qc = new QueryClient();
    qc.setQueryData(keys.runtimeManaged, { offered: true, present: true });
    view = await mount(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <RuntimeActions runtime={MANAGED} onDeleted={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await click(view.container.querySelector('button[aria-label="More actions"]'));
    await click(byText(document.body, '[role="menuitem"]', "Delete runtime"));
    await settle();
    await click(byText(document.body, "button", "Delete runtime"));
    await settle();
    expect(qc.getQueryState(keys.runtimeManaged)?.isInvalidated).toBe(true);
  });
});

describe("deleting a runtime from its page", () => {
  it("lands on the runtimes list", async () => {
    vi.spyOn(api, "listRuntimeProjects").mockResolvedValue([]);
    let deleted = false;
    vi.spyOn(api, "deleteRuntime").mockImplementation(async () => {
      deleted = true;
    });
    vi.spyOn(api, "managedRuntime").mockResolvedValue({ offered: true, present: false });
    const qc = new QueryClient();
    holding(qc);
    const row = {
      ...MANAGED,
      type: "claude_api",
      details: { model_key: "managed" },
      metadata: {},
      credential_names: [],
      credentials: [],
      connected_projects: 0,
      last_auth_failure: null,
      sandbox_key: "managed",
    } as Runtime;
    vi.spyOn(api, "listRuntimes").mockImplementation(async () => (deleted ? [] : [row]));
    qc.setQueryData(keys.runtimes, [row]);
    qc.setQueryData(keys.runtimeManaged, { offered: true, present: true });
    view = await mount(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/runtimes/factorial-managed"]}>
          <Routes>
            <Route path="/runtimes" element={<p>runtimes list</p>} />
            <Route path="/runtimes/:slug" element={<RuntimePage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await click(view.container.querySelector('button[aria-label="More actions"]'));
    await click(byText(document.body, '[role="menuitem"]', "Delete runtime"));
    await settle();
    await click(byText(document.body, "button", "Delete runtime"));
    await settle();
    expect(view.container.textContent).toContain("runtimes list");
  });
});
