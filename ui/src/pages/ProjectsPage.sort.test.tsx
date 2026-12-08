// @vitest-environment happy-dom
/**
 * The Projects page's sort, chosen for real, and the two reads that arrive after the list: the
 * order a reader asked for holds while the page polls, and a read that fails takes nothing
 * from the cards but its own figures.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { ApiError } from "../api/http";
import { holding } from "../api/organization.fixture";
import { keys } from "../api/queries";
import type { ProjectsUsage } from "../api/types/projects";
import type { OverviewResponse } from "../api/types/tickets";
import { byText, choose, click, type Mounted, mount, settle } from "../testDom";
import { ProjectsPage } from "./ProjectsPage";
import { listed, overview, usage, usageOf } from "./projects.fixture";

// Charlie is paused, so a view of the active projects leaves out the one that spends most.
const PROJECTS = [
  listed(1, { name: "Alpha" }),
  listed(2, { name: "Bravo" }),
  listed(3, { name: "Charlie", active: false }),
];
const BOARD = overview(PROJECTS, { 1: { running: 1 }, 2: { running: 5 }, 3: { running: 3 } });
const sums = (alpha: string, bravo: string, charlie: string): ProjectsUsage =>
  usage(
    usageOf(1, { cost_usd: alpha }),
    usageOf(2, { cost_usd: bravo }),
    usageOf(3, { cost_usd: charlie }),
  );
const USAGE = sums("5.00", "1.00", "9.00");

let view: Mounted | null = null;
let client: QueryClient;

beforeEach(() => window.localStorage.clear());

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

function Where() {
  return <output data-where>{useLocation().search}</output>;
}

async function open(
  url = "/projects",
  seeded: { usage?: ProjectsUsage | null; board?: OverviewResponse | null } = {},
) {
  client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  holding(client);
  client.setQueryData(keys.projects, PROJECTS);
  if (seeded.board !== null) client.setQueryData(keys.overview, seeded.board ?? BOARD);
  if (seeded.usage !== null) client.setQueryData(keys.projectsUsage, seeded.usage ?? USAGE);
  view = await mount(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <Where />
        <Routes>
          <Route path="/projects" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return view.container;
}

const names = (root: HTMLElement) =>
  [...root.querySelectorAll('ul[aria-label="Projects"] > li')].map(
    (card) => card.querySelector("a")?.textContent ?? "",
  );
const where = (root: HTMLElement) => root.querySelector("[data-where]")?.textContent ?? "";
const sortSelect = (root: HTMLElement) =>
  root.querySelector<HTMLSelectElement>('select[aria-label="Sort by"]');

describe("the Projects page's sort", () => {
  it("orders the cards by the figure chosen, most first, and says so in the address", async () => {
    const root = await open();
    expect(names(root)).toEqual(["Alpha", "Bravo", "Charlie"]);
    await choose(sortSelect(root), "spend");
    expect(names(root)).toEqual(["Charlie", "Alpha", "Bravo"]);
    expect(where(root)).toBe("?sort=spend-desc");
  });

  it("reverses on the direction button, which is there only once a sort is chosen", async () => {
    const root = await open();
    expect(root.querySelector('button[aria-label="Sort ascending"]')).toBeNull();
    await choose(sortSelect(root), "open");
    expect(names(root)).toEqual(["Bravo", "Charlie", "Alpha"]);
    await click(root.querySelector('button[aria-label="Sort ascending"]'));
    expect(names(root)).toEqual(["Alpha", "Charlie", "Bravo"]);
    expect(where(root)).toBe("?sort=open-asc");
  });

  it("goes back to the list's own order on Default order", async () => {
    const root = await open("/projects?sort=spend-desc");
    await choose(sortSelect(root), "");
    expect(names(root)).toEqual(["Alpha", "Bravo", "Charlie"]);
    expect(where(root)).toBe("");
  });

  it("does not move a card when a later read changes the figure it was ranked by", async () => {
    const root = await open("/projects?sort=spend-desc");
    expect(names(root)).toEqual(["Charlie", "Alpha", "Bravo"]);
    await act(async () => {
      client.setQueryData(keys.projectsUsage, sums("5.00", "50.00", "9.00"));
    });
    await settle();
    expect(root.textContent).toContain("$50.00");
    expect(names(root)).toEqual(["Charlie", "Alpha", "Bravo"]);
  });

  it("ranks the projects a wider view brings back, not only the ones shown when it sorted", async () => {
    const root = await open("/projects?show=active&sort=spend-desc");
    expect(names(root)).toEqual(["Alpha", "Bravo"]);
    await click(
      [...root.querySelectorAll<HTMLElement>('[role="group"] button')].find((button) =>
        button.textContent?.startsWith("All"),
      ),
    );
    expect(names(root)).toEqual(["Charlie", "Alpha", "Bravo"]);
  });

  it("ranks by a sort in the address once the figures it ranks by have arrived", async () => {
    vi.spyOn(api, "getProjectsUsage").mockResolvedValue(USAGE);
    const root = await open("/projects?sort=spend-desc", { usage: null });
    await settle();
    expect(names(root)).toEqual(["Charlie", "Alpha", "Bravo"]);
  });
});

describe("a read that fails", () => {
  it("leaves every card drawn and linked, with a dash where its figures would be", async () => {
    vi.spyOn(api, "getProjectsUsage").mockRejectedValue(new ApiError(503, "database unavailable"));
    const root = await open("/projects", { usage: null });
    await settle();
    expect(names(root)).toEqual(["Alpha", "Bravo", "Charlie"]);
    expect(byText(root, "*", "Couldn't load the figures")).not.toBeNull();
    const card = root.querySelector('ul[aria-label="Projects"] > li');
    expect(card?.querySelector('a[href="/projects/1"]')).not.toBeNull();
    expect(card?.textContent).toContain("Velocity-");
    expect(card?.textContent).toContain("Spend-");
    expect(card?.textContent).not.toContain("$0");
    // The board's read landed, so the tickets are still counted.
    expect(card?.textContent).toContain("1 open");
  });

  it("counts no open tickets when the board's read fails, rather than a zero for each", async () => {
    vi.spyOn(api, "getOverview").mockRejectedValue(new ApiError(503, "database unavailable"));
    const root = await open("/projects", { board: null });
    await settle();
    expect(byText(root, "*", "Couldn't load the tickets")).not.toBeNull();
    const card = root.querySelector('ul[aria-label="Projects"] > li');
    expect(card?.querySelector('a[href="/projects/1"]')).not.toBeNull();
    expect(card?.textContent).not.toMatch(/\d open/);
    // The sums' read landed, so the figures are still there.
    expect(card?.textContent).toContain("$5.00");
  });

  it("asks again when the reader presses Try again", async () => {
    const read = vi
      .spyOn(api, "getProjectsUsage")
      .mockRejectedValueOnce(new ApiError(503, "database unavailable"))
      .mockResolvedValue(USAGE);
    const root = await open("/projects", { usage: null });
    await settle();
    await click(byText(root, "button", "Try again"));
    await settle();
    expect(read).toHaveBeenCalledTimes(2);
    expect(root.textContent).toContain("$5.00");
    expect(byText(root, "*", "Couldn't load the figures")).toBeNull();
  });
});
