// @vitest-environment happy-dom
/**
 * The tickets page draws cards or the table, as the reader last chose. Cards have no column
 * heads to sort by, so they bring a sort of their own; a phone always draws the list, and the
 * Admission filter's rows are not tickets, so neither offers the choice. As on the Projects page,
 * the cards stand on the page and the table is a panel with no title: the page's title names
 * them both.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { keys } from "../api/queries";
import type { TicketListItem } from "../api/types/tickets";
import { byText, choose, click, type Mounted, mount, settle } from "../testDom";
import { ProjectTicketsPage, TICKETS_LAYOUT_KEY } from "./ProjectTicketsPage";
import { PROJECT_ID, project } from "./project.fixture";

const screen = vi.hoisted(() => ({ phone: false }));
vi.mock("../components/ui/media", async (original) => ({
  ...(await original<typeof import("../components/ui/media")>()),
  useIsPhone: () => screen.phone,
}));

function ticket(key: number, cost: string): TicketListItem {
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
    attempts: 1,
    attempt: 1,
    input_tokens: 0,
    output_tokens: 0,
    cost_usd: cost,
    cost_estimated: false,
    admitted_at: "2026-11-01T12:00:00Z",
    closed_at: null,
    quarantined_at: null,
    updated_at: "2026-11-02T12:00:00Z",
  };
}

// The API's order, newest first; #12 cost the most.
const TICKETS = [ticket(13, "1.00"), ticket(12, "5.00"), ticket(11, "2.00")];

let view: Mounted | null = null;

beforeEach(() => {
  screen.phone = false;
  window.localStorage.clear();
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  window.localStorage.clear();
});

function Where() {
  return <output data-where>{useLocation().search}</output>;
}

async function open(search = ""): Promise<HTMLElement> {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  qc.setQueryData(keys.project(PROJECT_ID), project({ ticket_count: 3, open_ticket_count: 3 }));
  qc.setQueryData(keys.tickets(PROJECT_ID), {
    project_id: PROJECT_ID,
    status: null,
    open_only: false,
    tickets: TICKETS,
  });
  qc.setQueryData(keys.tickets(PROJECT_ID, "running"), {
    project_id: PROJECT_ID,
    status: "running",
    open_only: false,
    tickets: TICKETS.filter((each) => each.status === "running"),
  });
  qc.setQueryData(keys.pendingIssues(PROJECT_ID), []);
  qc.setQueryData(keys.board(PROJECT_ID), { project_id: PROJECT_ID, cells: [], in_flight: [] });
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

const toggle = (root: HTMLElement) => root.querySelector('[role="group"][aria-label="Layout"]');
const cards = (root: HTMLElement) =>
  [...root.querySelectorAll('ul[aria-label="Tickets"] > li [data-stat]')].length > 0
    ? [...root.querySelectorAll('ul[aria-label="Tickets"] > li')].map(
        (card) => card.querySelector("a")?.textContent,
      )
    : [];
const tableRows = (root: HTMLElement) =>
  [...root.querySelectorAll("tbody tr")].map((row) => row.querySelector("a")?.textContent);
const sortSelect = (root: HTMLElement) =>
  root.querySelector<HTMLSelectElement>('select[aria-label="Sort tickets by"]');
const where = (root: HTMLElement) => root.querySelector("[data-where]")?.textContent ?? "";

describe("the tickets page's layout", () => {
  it("opens on cards, in the API's order", async () => {
    const root = await open();
    expect(cards(root)).toEqual(["#13", "#12", "#11"]);
    expect(tableRows(root)).toEqual([]);
    expect(toggle(root)?.querySelector('[aria-pressed="true"]')?.textContent).toBe("Cards");
  });

  it("draws the table once the reader picks List, and opens on it the next time", async () => {
    let root = await open();
    await click(byText(root, "button", "List"));
    expect(tableRows(root)).toEqual(["#13", "#12", "#11"]);
    expect(cards(root)).toEqual([]);
    expect(window.localStorage.getItem(TICKETS_LAYOUT_KEY)).toBe("list");
    await view?.unmount();
    root = await open();
    expect(tableRows(root)).toEqual(["#13", "#12", "#11"]);
  });

  it("sorts the cards from a select of their own, since cards have no column heads", async () => {
    const root = await open();
    await choose(sortSelect(root), "cost");
    await settle();
    expect(where(root)).toBe("?sort=cost-desc");
    expect(cards(root)).toEqual(["#12", "#11", "#13"]);
    await click(root.querySelector('button[aria-label="Sort ascending"]'));
    expect(where(root)).toBe("?sort=cost-asc");
    expect(cards(root)).toEqual(["#13", "#11", "#12"]);
    await choose(sortSelect(root), "");
    await settle();
    expect(where(root)).toBe("");
    expect(cards(root)).toEqual(["#13", "#12", "#11"]);
  });

  it("leaves the sort to the column heads in the list", async () => {
    window.localStorage.setItem(TICKETS_LAYOUT_KEY, "list");
    const root = await open("?sort=cost-desc");
    expect(sortSelect(root)).toBeNull();
    expect(tableRows(root)).toEqual(["#12", "#11", "#13"]);
  });

  it("puts the toggle first under the page's title, then the filter and the cards' sort", async () => {
    const root = await open();
    const header = toggle(root)?.closest("header");
    expect(header?.querySelector("h1")?.textContent).toBe("Tickets");
    const controls = [...(header?.querySelectorAll('[aria-label="Layout"], select') ?? [])];
    expect(controls.map((each) => each.getAttribute("aria-label"))).toEqual([
      "Layout",
      "Filter tickets by status",
      "Sort tickets by",
    ]);
  });

  it("draws the cards on the page and the table in a panel, neither under a second title", async () => {
    let root = await open();
    expect(root.querySelector('ul[aria-label="Tickets"]')?.closest("section")).toBeNull();
    expect(root.querySelector("h2")).toBeNull();
    await click(byText(root, "button", "List"));
    expect(root.querySelector("table")?.closest("section")).not.toBeNull();
    expect(root.querySelector("h2")).toBeNull();
    await view?.unmount();
    root = await open("?status=admission");
    expect(root.querySelector("section h2")?.textContent).toContain("Awaiting admission");
  });

  it("offers no layout under Admission, whose rows are open issues and not tickets", async () => {
    const root = await open("?status=admission");
    expect(toggle(root)).toBeNull();
    expect(sortSelect(root)).toBeNull();
  });

  it("draws the list on a phone, whatever the reader chose on a wider screen", async () => {
    screen.phone = true;
    const root = await open();
    expect(toggle(root)).toBeNull();
    expect(sortSelect(root)).toBeNull();
    expect(cards(root)).toEqual([]);
  });
});
