/**
 * The Projects page at phone width: the same projects and figures as a list. A card with its
 * status view is too tall for a phone, and the Overview leaves its board off one too.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToString } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { holding } from "../api/organization.fixture";
import { keys } from "../api/queries";
import { ProjectsPage } from "./ProjectsPage";
import { listed, overview, usage, usageOf } from "./projects.fixture";

vi.mock("../components/ui/media", async (original) => ({
  ...(await original<typeof import("../components/ui/media")>()),
  useIsPhone: () => true,
}));

const PROJECTS = [listed(1, { name: "Storefront web" }), listed(2, { name: "Internal tools" })];

function render({ board = true } = {}): string {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  holding(qc);
  qc.setQueryData(keys.projects, PROJECTS);
  if (board) {
    qc.setQueryData(
      keys.overview,
      overview(PROJECTS, { 1: { running: 9, gate: 2, error: 1, done: 4 } }),
    );
  }
  qc.setQueryData(
    keys.projectsUsage,
    usage(usageOf(1, { done: 86, velocity_per_week: 4.1, cost_usd: "412.80" }), usageOf(2)),
  );
  return renderToString(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/projects"]}>
        <Routes>
          <Route path="/projects" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const text = (html: string) =>
  html
    .replace(/<!--.*?-->/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ");

describe("the Projects page on a phone", () => {
  it("draws a list, with no card and no status view", () => {
    const html = render();
    expect(html).not.toContain("factory-board__mini");
    expect((html.match(/<li /g) ?? []).length).toBe(PROJECTS.length);
    expect(html).toContain('href="/projects/1"');
  });

  it("names each figure a card would carry", () => {
    const row = text(render());
    expect(row).toContain("Open tickets 12 · 3 waiting on people");
    expect(row).toContain("Velocity");
    expect(row).toContain("4.1 a week");
    expect(row).toContain("412.80");
    expect(row).toContain("Last run");
  });

  it("counts no open tickets before the board has answered", () => {
    const row = text(render({ board: false }));
    expect(row).toContain("Open tickets");
    expect(row).not.toMatch(/Open tickets \d/);
    expect(row).toContain("4.1 a week");
  });

  it("offers no choice of layout, since a phone always draws the list", () => {
    expect(render()).not.toContain('aria-label="Layout"');
  });

  it("carries the sort in the list's own select, not in a second one above it", () => {
    const html = render();
    expect((html.match(/aria-label="Sort by"/g) ?? []).length).toBe(1);
  });
});
