// @vitest-environment happy-dom
/**
 * The board's lanes in the tickets page's status filter. A lane on a project's card opens the
 * filter set to it; Admitted and Retrying name no status, so they are options of their own,
 * narrowed from the running tickets as the board files them. Each holds those tickets, says so
 * in the filter itself, and gives the whole list back the moment the reader asks, in either
 * layout.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { keys } from "../api/queries";
import type { TicketListItem } from "../api/types/tickets";
import { byText, choose, click, type Mounted, mount, settle } from "../testDom";
import { ProjectTicketsPage, TICKETS_LAYOUT_KEY } from "./ProjectTicketsPage";
import { PROJECT_ID, project } from "./project.fixture";

const NOW = Date.now();
const daysAgo = (days: number) => new Date(NOW - days * 86_400_000).toISOString();

function ticket(key: number, over: Partial<TicketListItem> = {}): TicketListItem {
  return {
    id: key,
    external_key: String(key),
    title: `ticket ${key}`,
    current_step: "build",
    status: "running",
    latest_run_status: "running",
    park_reason: null,
    owner_at_admission: "",
    process_version_id: 1,
    process_key: "simple",
    attempts: 2,
    attempt: 1,
    input_tokens: 0,
    output_tokens: 0,
    cost_usd: "0",
    cost_estimated: false,
    admitted_at: daysAgo(30),
    closed_at: null,
    quarantined_at: null,
    updated_at: daysAgo(1),
    ...over,
  };
}

// Running: #31 and #34 have not run, #33 is a second attempt. #32 cost the most, so a sort chosen
// under Admitted never ranked it.
const TICKETS: TicketListItem[] = [
  ticket(31, { attempts: 0, attempt: null, latest_run_status: null, cost_usd: "1.00" }),
  ticket(32, { cost_usd: "9.00" }),
  ticket(33, { attempt: 2, cost_usd: "2.00" }),
  ticket(34, { attempts: 0, attempt: null, latest_run_status: null, cost_usd: "3.00" }),
  ticket(35, { status: "waiting_gate", latest_run_status: "waiting" }),
  ticket(36, { status: "blocked", latest_run_status: "interrupted", park_reason: "user" }),
  ticket(37, { status: "done", latest_run_status: "approved", closed_at: daysAgo(2) }),
];

const runningOf = (tickets: TicketListItem[]) =>
  tickets.filter((each) => each.status === "running");

let view: Mounted | null = null;

beforeEach(() => {
  vi.spyOn(api, "listTickets").mockResolvedValue({
    project_id: PROJECT_ID,
    status: "running",
    open_only: false,
    tickets: runningOf(TICKETS),
  });
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
  window.localStorage.clear();
});

function Where() {
  return <output data-where>{useLocation().search}</output>;
}

async function open(search: string, tickets = TICKETS): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  qc.setQueryData(
    keys.project(PROJECT_ID),
    project({ ticket_count: tickets.length, open_ticket_count: tickets.length - 1 }),
  );
  qc.setQueryData(keys.tickets(PROJECT_ID), {
    project_id: PROJECT_ID,
    status: null,
    open_only: false,
    tickets,
  });
  qc.setQueryData(keys.tickets(PROJECT_ID, "running"), {
    project_id: PROJECT_ID,
    status: "running",
    open_only: false,
    tickets: runningOf(tickets),
  });
  qc.setQueryData(keys.pendingIssues(PROJECT_ID), []);
  qc.setQueryData(keys.board(PROJECT_ID), {
    project_id: PROJECT_ID,
    cells: [
      { current_step: "build", status: "running", count: runningOf(tickets).length },
      { current_step: "spec", status: "waiting_gate", count: 1 },
      { current_step: "build", status: "blocked", count: 1 },
    ],
    in_flight: [],
  });
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT_ID}/tickets${search}`]}>
        <Where />
        <Routes>
          <Route path="/projects/:projectId/tickets" element={<ProjectTicketsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return view.container;
}

/** Each ticket's table row or card. Its first link is its number. */
const items = (root: HTMLElement) => [
  ...root.querySelectorAll('tbody tr, ul[aria-label="Tickets"] > li'),
];
const rows = (root: HTMLElement) =>
  items(root)
    .map((item) => item.querySelector("a")?.textContent ?? "")
    .filter(Boolean);
const where = (root: HTMLElement) => root.querySelector("[data-where]")?.textContent ?? "";
const filter = (root: HTMLElement) =>
  root.querySelector<HTMLSelectElement>('select[aria-label="Filter tickets by status"]');
/** The status of `key`'s ticket: a row's fourth cell, or the lozenge in a card's head. */
const statusOf = (root: HTMLElement, key: number) => {
  const item = items(root).find((each) => each.querySelector("a")?.textContent === `#${key}`);
  const status = item?.matches("tr")
    ? item.querySelectorAll("td")[3]
    : item?.querySelector("div > div:first-child > [data-appearance]");
  return status?.textContent;
};

describe.each(["cards", "list"] as const)(
  "the board's lanes in the status filter, as %s",
  (layout) => {
    beforeEach(() => window.localStorage.setItem(TICKETS_LAYOUT_KEY, layout));

    it("offers Admitted and Retrying among the statuses, in the board's order, with their counts", async () => {
      const root = await open("");
      expect([...(filter(root)?.options ?? [])].map((option) => option.textContent)).toEqual([
        "All (7)",
        "Admitted (2)",
        "Running (4)",
        "Waiting at gate (1)",
        "Stopped (1)",
        "Retrying (1)",
        "Done (1)",
        "Exited (0)",
        "Admission (0)",
      ]);
    });

    it("holds the running tickets the board files under Admitted, and says so in the filter", async () => {
      const root = await open("?status=admitted");
      expect(filter(root)?.value).toBe("admitted");
      expect(rows(root)).toEqual(["#31", "#34"]);
      expect(root.textContent).not.toContain("Lane:");
    });

    it("holds the running tickets the board files under Retrying", async () => {
      const root = await open("?status=retrying");
      expect(rows(root)).toEqual(["#33"]);
      expect(statusOf(root, 33)).toBe("Retrying");
    });

    it("words a row's status as the board does under Admitted, and as its status under Running", async () => {
      const root = await open("?status=admitted");
      expect(statusOf(root, 31)).toBe("Admitted");
      await choose(filter(root), "running");
      await settle();
      expect(where(root)).toBe("?status=running");
      expect(rows(root)).toEqual(["#31", "#32", "#33", "#34"]);
      expect(statusOf(root, 31)).toBe("Running");
    });

    it("ranks every running ticket by the sort before Admitted narrows them", async () => {
      const root = await open("?status=admitted&sort=cost-desc");
      expect(rows(root)).toEqual(["#34", "#31"]);
      await choose(filter(root), "running");
      await settle();
      expect(where(root)).toBe("?status=running&sort=cost-desc");
      expect(rows(root)).toEqual(["#32", "#34", "#33", "#31"]);
    });

    it("offers the whole list when Retrying has emptied since the card was drawn", async () => {
      const root = await open(
        "?status=retrying",
        TICKETS.filter((each) => each.id !== 33),
      );
      expect(rows(root)).toEqual([]);
      expect(root.textContent).toContain("No tickets match this filter");
      await click(byText(root, "button", "Clear filter"));
      expect(where(root)).toBe("");
      expect(rows(root)).toHaveLength(TICKETS.length - 1);
    });
  },
);
