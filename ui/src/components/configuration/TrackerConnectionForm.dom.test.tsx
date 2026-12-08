// @vitest-environment happy-dom
/**
 * A ticket source on a tracker that is not the code host: choosing it in the Source select, and
 * connecting it from the form its own description draws. Nothing the server stores as a secret
 * is ever put back into a field.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import { keys } from "../../api/keys";
import { holding } from "../../api/organization.fixture";
import { JIRA_TRACKER, TRACKERS } from "../../api/trackers.fixture";
import type { ProjectDetail, TicketSource } from "../../api/types/projects";
import type { TrackerConnectionOut } from "../../api/types/requests";
import { byText, choose, click, type Mounted, mount, settle, type } from "../../testDom";
import { TicketSourceBody } from "./TicketSourceBody";

let view: Mounted | null = null;

// The section's other reads (its labels, the Git source's repositories) find no server.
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
const WEBHOOK_URL = "https://factorial.example.com/webhooks/trackers/jira/projects/9042";
const REFUSED = "Jira refused the personal access token.";
const SITE = "https://jira.acme.example";
const PEM = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIU\nAAAA\n-----END CERTIFICATE-----";

function project(source: Pick<TicketSource, "kind" | "external_ref"> | null): ProjectDetail {
  return {
    id: PROJECT_ID,
    name: "widgets",
    github_repo: "northwind/widgets",
    settings: { github: { mode: "token" } },
    ticket_source: source && {
      id: 1,
      project_id: PROJECT_ID,
      webhook_secret_ref: null,
      last_polled_at: null,
      created_at: "2026-08-01T00:00:00Z",
      ...source,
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

const ON_JIRA = project({ kind: "jira", external_ref: "ABC" });

const UNSET: TrackerConnectionOut = {
  kind: "jira",
  stored: { JIRA_ACCESS_TOKEN: false, JIRA_WEBHOOK_SECRET: false },
  settings: {},
  webhook_url: WEBHOOK_URL,
};

const SAVED: TrackerConnectionOut = {
  ...UNSET,
  stored: { JIRA_ACCESS_TOKEN: true, JIRA_WEBHOOK_SECRET: true },
  settings: {
    base_url: SITE,
    close_transition: "Ship",
    account: "factorial-bot",
  },
};

async function mounted(
  detail: ProjectDetail,
  connection: TrackerConnectionOut = UNSET,
): Promise<HTMLElement> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  holding(qc);
  qc.setQueryData(keys.trackers, TRACKERS);
  qc.setQueryData(keys.trackerConnection(PROJECT_ID), connection);
  vi.spyOn(api, "listTrackers").mockResolvedValue(TRACKERS);
  vi.spyOn(api, "getTrackerConnection").mockResolvedValue(connection);
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <TicketSourceBody project={detail} rows={[]} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return view.container;
}

/** The control a label names, by the label's start. */
function field<T extends HTMLElement = HTMLInputElement>(root: HTMLElement, label: string): T {
  for (const each of root.querySelectorAll("label")) {
    if (each.textContent?.trim().startsWith(label)) {
      const id = each.getAttribute("for");
      const found = id ? root.querySelector<T>(`#${CSS.escape(id)}`) : null;
      if (found) return found;
    }
  }
  throw new Error(`no field labelled ${label}`);
}

async function fill(root: HTMLElement): Promise<void> {
  await type(field(root, "Base URL"), SITE);
  await type(field(root, "JIRA_ACCESS_TOKEN"), "a-token");
  await type(field(root, "JIRA_WEBHOOK_SECRET"), "a-secret");
}

describe("choosing a tracker", () => {
  it("lists a tracker that is not a code host as a choice", async () => {
    const put = vi.spyOn(api, "putTicketSource").mockResolvedValue({} as TicketSource);
    const root = await mounted(project(null));
    const source = field<HTMLSelectElement>(root, "Source");

    const options = [...source.options].map((o) => [o.value, o.disabled, o.text]);
    await choose(source, "jira");
    const ref = field(root, "Jira project key");
    await type(ref, " ABC ");
    await click(byText(root, "button", "Save"));
    await settle();

    expect(options).toEqual([
      ["github", false, "GitHub Issues"],
      ["gitlab", true, "GitLab Issues (not with a GitHub Git source yet)"],
      ["jira", false, "Jira"],
    ]);
    expect(ref.placeholder).toBe("ABC");
    expect(put).toHaveBeenCalledWith(PROJECT_ID, { kind: "jira", external_ref: "ABC" });
    expect(root.textContent).not.toContain("Set up the Git source first");
  });
});

describe("the connection form", () => {
  it("renders the connection form from the tracker's fields", async () => {
    const root = await mounted(ON_JIRA);

    expect(field(root, "Base URL").type).toBe("url");
    expect(field(root, "Issue type for new issues").value).toBe("Task");
    expect(field(root, "Close transition").value).toBe("");
    expect(field(root, "JIRA_ACCESS_TOKEN").type).toBe("password");
    expect(field(root, "JIRA_WEBHOOK_SECRET").type).toBe("password");
    expect(field(root, "Webhook URL").value).toBe(WEBHOOK_URL);
    for (const each of JIRA_TRACKER.fields) expect(root.textContent).toContain(each.help);
    expect(byText(root, "button", "Copy")).not.toBeNull();
  });

  it("generate fills the webhook secret", async () => {
    const put = vi.spyOn(api, "putTrackerConnection").mockResolvedValue(SAVED);
    const root = await mounted(ON_JIRA);
    await fill(root);

    await click(byText(root, "button", "Generate"));
    const secret = field(root, "JIRA_WEBHOOK_SECRET");
    const generated = secret.value;
    const shownAs = secret.type;
    await click(byText(root, "button", "Save connection"));
    await settle();

    expect(generated).toMatch(/^[0-9a-f]{64}$/);
    expect(shownAs).toBe("text");
    expect([secret.type, secret.value]).toEqual(["password", ""]);
    expect(put).toHaveBeenCalledWith(PROJECT_ID, {
      settings: { base_url: SITE, issue_type: "Task" },
      values: { JIRA_ACCESS_TOKEN: "a-token", JIRA_WEBHOOK_SECRET: generated },
    });
  });

  it("a refused connection shows Jira's reason", async () => {
    vi.spyOn(api, "putTrackerConnection").mockRejectedValue(new ApiError(422, REFUSED));
    const root = await mounted(ON_JIRA);
    await fill(root);

    await click(byText(root, "button", "Save connection"));
    await settle();

    expect(root.textContent).toContain("Couldn't save the Jira connection");
    expect(root.textContent).toContain(REFUSED);
  });

  it("a pem field is a multi-line monospaced input", async () => {
    const put = vi.spyOn(api, "putTrackerConnection").mockResolvedValue(SAVED);
    const root = await mounted(ON_JIRA);
    await fill(root);
    const ca = field<HTMLTextAreaElement>(root, "Certificate authority");

    await type(ca, PEM);
    await click(byText(root, "button", "Save connection"));
    await settle();

    expect(ca).toBeInstanceOf(HTMLTextAreaElement);
    expect([ca.name, ca.className.includes("font-mono")]).toEqual(["ca_pem", true]);
    expect(put).toHaveBeenCalledWith(PROJECT_ID, {
      settings: { base_url: SITE, issue_type: "Task", ca_pem: PEM },
      values: { JIRA_ACCESS_TOKEN: "a-token", JIRA_WEBHOOK_SECRET: "a-secret" },
    });
  });

  it("a saved credential is never shown", async () => {
    const put = vi.spyOn(api, "putTrackerConnection").mockResolvedValue(SAVED);
    const root = await mounted(ON_JIRA, SAVED);

    const before = ["JIRA_ACCESS_TOKEN", "JIRA_WEBHOOK_SECRET"].map(
      (name) => field(root, name).value,
    );
    await type(field(root, "JIRA_ACCESS_TOKEN"), "a-token");
    await type(field(root, "JIRA_WEBHOOK_SECRET"), "a-secret");
    await click(byText(root, "button", "Save connection"));
    await settle();

    expect(before).toEqual(["", ""]);
    expect(field(root, "Base URL").value).toBe(SITE);
    expect(field(root, "Close transition").value).toBe("Ship");
    expect(root.textContent).toContain("JIRA_ACCESS_TOKEN: Stored");
    expect(put).toHaveBeenCalledTimes(1);
    expect(field(root, "JIRA_ACCESS_TOKEN").value).toBe("");
    expect(field(root, "JIRA_WEBHOOK_SECRET").value).toBe("");
  });
});
