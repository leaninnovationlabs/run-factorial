// @vitest-environment happy-dom
/**
 * The map from code-host logins to tracker users, under a ticket source on a tracker that is not
 * the code host: each login with the person it names, a person found by name and saved by id,
 * and no editor where the tracker is the code host, whose users are its logins.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { keys } from "../../api/keys";
import { holding } from "../../api/organization.fixture";
import { TRACKERS } from "../../api/trackers.fixture";
import type { ReadinessItem } from "../../api/types/config";
import type { Project, ProjectDetail } from "../../api/types/projects";
import type { TrackerConnectionOut, TrackerUsersOut } from "../../api/types/requests";
import { byText, click, type Mounted, mount, settle, type } from "../../testDom";
import { TicketSourceBody } from "./TicketSourceBody";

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

const PROJECT_ID = 9042;

const USERS: TrackerUsersOut = {
  entries: [
    { login: "alice", user: "aliddell", name: "Alice Liddell" },
    { login: "bob", user: "bsmith", name: null },
  ],
};

const MISSING: ReadinessItem = {
  key: "tracker_users",
  process: null,
  runtime_slug: null,
  state: "warn",
  summary: "1 login with no tracker user",
  detail: "The processes name carol, with no tracker user in this project.",
  remedy: null,
  link: null,
  missing_logins: ["carol"],
};

const CONNECTION: TrackerConnectionOut = {
  kind: "jira",
  stored: { JIRA_ACCESS_TOKEN: true, JIRA_WEBHOOK_SECRET: true },
  settings: { base_url: "https://jira.acme.example", account: "factorial-bot" },
  webhook_url: "",
};

function project(kind: string, ref: string): ProjectDetail {
  return {
    id: PROJECT_ID,
    name: "widgets",
    github_repo: "northwind/widgets",
    settings: { github: { mode: "token" } },
    ticket_source: {
      id: 1,
      project_id: PROJECT_ID,
      kind,
      external_ref: ref,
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
}

async function mounted(detail: ProjectDetail): Promise<HTMLElement> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  holding(qc);
  qc.setQueryData(keys.trackers, TRACKERS);
  vi.spyOn(api, "listTrackers").mockResolvedValue(TRACKERS);
  vi.spyOn(api, "getTrackerConnection").mockResolvedValue(CONNECTION);
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <TicketSourceBody project={detail} rows={[MISSING]} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await settle();
  return view.container;
}

/** The control a label names, by the label's start. */
function field(root: HTMLElement, label: string): HTMLInputElement {
  for (const each of root.querySelectorAll("label")) {
    if (each.textContent?.trim().startsWith(label)) {
      const id = each.getAttribute("for");
      const found = id ? root.querySelector<HTMLInputElement>(`#${CSS.escape(id)}`) : null;
      if (found) return found;
    }
  }
  throw new Error(`no field labelled ${label}`);
}

function entryOf(root: HTMLElement, login: string): HTMLElement {
  const list = root.querySelector('[aria-label="Tracker users"]');
  for (const row of list?.querySelectorAll<HTMLElement>("li") ?? []) {
    if (row.querySelector("code")?.textContent === login) return row;
  }
  throw new Error(`no entry for ${login}`);
}

const ON_JIRA = project("jira", "ABC");

describe("the tracker users", () => {
  it("shows each login with its tracker person", async () => {
    const users = vi.spyOn(api, "getTrackerUsers").mockResolvedValue(USERS);
    const root = await mounted(ON_JIRA);

    expect(users).toHaveBeenCalledWith(PROJECT_ID);
    expect(entryOf(root, "alice").textContent).toContain("Alice Liddell");
    expect(entryOf(root, "bob").textContent).toContain("bsmith");
    expect(byText(entryOf(root, "bob"), "button", "Remove")).not.toBeNull();
  });

  it("adding a login saves the picked person's id", async () => {
    vi.spyOn(api, "getTrackerUsers").mockResolvedValue(USERS);
    const search = vi
      .spyOn(api, "searchTrackerPeople")
      .mockResolvedValue([{ id: "cdanvers", name: "Carol Danvers" }]);
    const patch = vi.spyOn(api, "patchTrackerUsers").mockResolvedValue({} as Project);
    const root = await mounted(ON_JIRA);

    await click(byText(root, "button", "carol"));
    const login = field(root, "Login").value;
    await type(field(root, "Find a person"), "Ca");
    await type(field(root, "Find a person"), "Car");
    await settle(350);
    await settle();
    const searched = [...search.mock.calls];
    await click(root.querySelector('input[type="radio"][value="cdanvers"]'));
    await click(byText(root, "button", "Add"));
    await settle();

    expect(login).toBe("carol");
    expect(searched).toEqual([[PROJECT_ID, "Car"]]);
    expect(root.textContent).toContain("Carol Danvers");
    expect(patch).toHaveBeenCalledWith(PROJECT_ID, { set: { carol: "cdanvers" } });
  });

  it("remove sends a remove", async () => {
    vi.spyOn(api, "getTrackerUsers").mockResolvedValue(USERS);
    const patch = vi.spyOn(api, "patchTrackerUsers").mockResolvedValue({} as Project);
    const root = await mounted(ON_JIRA);

    await click(byText(entryOf(root, "alice"), "button", "Remove"));
    await settle();

    expect(patch).toHaveBeenCalledWith(PROJECT_ID, { remove: ["alice"] });
  });

  it("a code host tracker shows no editor", async () => {
    const users = vi.spyOn(api, "getTrackerUsers").mockResolvedValue(USERS);
    const root = await mounted(project("github", "northwind/widgets"));

    expect(root.textContent).not.toContain("Tracker users");
    expect(root.querySelector('[aria-label="Tracker users"]')).toBeNull();
    expect(users).not.toHaveBeenCalled();
  });
});
