// @vitest-environment happy-dom
/**
 * The Projects page draws cards or a list, as the reader last chose. The list sorts by its
 * column heads, so the select the cards need goes with them.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { holding } from "../api/organization.fixture";
import { keys } from "../api/queries";
import { byText, click, type Mounted, mount } from "../testDom";
import { PROJECTS_LAYOUT_KEY, ProjectsPage } from "./ProjectsPage";
import { listed, overview, usage, usageOf } from "./projects.fixture";

const PROJECTS = [listed(1, { name: "Alpha" }), listed(2, { name: "Bravo" })];

let view: Mounted | null = null;

beforeEach(() => window.localStorage.clear());

afterEach(async () => {
  await view?.unmount();
  view = null;
  window.localStorage.clear();
});

async function open(url = "/projects") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } },
  });
  holding(client);
  client.setQueryData(keys.projects, PROJECTS);
  client.setQueryData(keys.overview, overview(PROJECTS, { 1: { running: 1 }, 2: { running: 2 } }));
  client.setQueryData(
    keys.projectsUsage,
    usage(usageOf(1, { cost_usd: "1.00" }), usageOf(2, { cost_usd: "4.00" })),
  );
  view = await mount(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/projects" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return view.container;
}

const cards = (root: HTMLElement) =>
  [...root.querySelectorAll('ul[aria-label="Projects"] > li')].map(
    (card) => card.querySelector("a")?.textContent,
  );
const tableRows = (root: HTMLElement) =>
  [...root.querySelectorAll("tbody tr")].map((row) => row.querySelector("a")?.textContent);
const sortSelect = (root: HTMLElement) =>
  root.querySelector<HTMLSelectElement>('select[aria-label="Sort by"]');
const pressed = (root: HTMLElement) =>
  root.querySelector('[role="group"][aria-label="Layout"] [aria-pressed="true"]')?.textContent;
const toggle = (root: HTMLElement) => root.querySelector('[role="group"][aria-label="Layout"]');

describe("the Projects page's layout", () => {
  it("opens on cards, with the select that sorts them", async () => {
    const root = await open();
    expect(cards(root)).toEqual(["Alpha", "Bravo"]);
    expect(tableRows(root)).toEqual([]);
    expect(pressed(root)).toBe("Cards");
    expect(sortSelect(root)).not.toBeNull();
  });

  it("draws the list once the reader picks List, and opens on it the next time", async () => {
    let root = await open();
    await click(byText(root, "button", "List"));
    expect(tableRows(root)).toEqual(["Alpha", "Bravo"]);
    expect(cards(root)).toEqual([]);
    expect(window.localStorage.getItem(PROJECTS_LAYOUT_KEY)).toBe("list");
    await view?.unmount();
    root = await open();
    expect(pressed(root)).toBe("List");
    expect(tableRows(root)).toEqual(["Alpha", "Bravo"]);
  });

  it("leaves the list's sort to its column heads", async () => {
    window.localStorage.setItem(PROJECTS_LAYOUT_KEY, "list");
    const root = await open("/projects?sort=spend-desc");
    expect(sortSelect(root)).toBeNull();
    expect(tableRows(root)).toEqual(["Bravo", "Alpha"]);
    expect(root.querySelector('th[aria-sort="descending"]')?.textContent).toContain("Spend");
  });

  it("leads the bar with the toggle, so the sort that comes and goes with cards cannot move it", async () => {
    const root = await open();
    const bar = toggle(root)?.parentElement;
    expect(bar?.firstElementChild).toBe(toggle(root));
    await click(byText(root, "button", "List"));
    expect(toggle(root)?.parentElement?.firstElementChild).toBe(toggle(root));
  });

  it("names each card in a heading, with the repository behind its host's mark beside it", async () => {
    const root = await open();
    const card = root.querySelector('ul[aria-label="Projects"] > li');
    expect(card?.querySelector("h2")?.textContent).toBe("Alpha");
    const repo = card?.querySelector<HTMLAnchorElement>('a[aria-label="acme/repo-1 on GitHub"]');
    expect(repo?.href).toBe("https://github.com/acme/repo-1");
    expect(repo?.querySelector('[data-glyph="forge-github"]')).not.toBeNull();
    expect(card?.textContent).not.toContain("acme/repo-1");
  });
});
