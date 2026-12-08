/**
 * The Projects page's structural invariants, rendered with `renderToString` against a pre-seeded
 * query cache as `RuntimesPage.test.tsx` is: no fetch, no DOM, first paint only. A window with
 * no media is not a phone, so this is the card grid.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToString } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { holding, MEMBER_PERMISSIONS } from "../api/organization.fixture";
import { keys } from "../api/queries";
import type { ProjectListItem, ProjectsUsage } from "../api/types/projects";
import type { Runtime } from "../api/types/runtimes";
import type { OverviewResponse } from "../api/types/tickets";
import { NewProjectPage } from "./NewProjectPage";
import { ProjectsPage } from "./ProjectsPage";
import { listed, overview, usage, usageOf } from "./projects.fixture";

const PROJECTS: ProjectListItem[] = [
  listed(1, { name: "Storefront web", description: "Customer storefront and checkout" }),
  listed(2, { name: "Billing service" }),
  listed(3, { name: "Internal tools", active: false }),
];

const BOARD = overview(PROJECTS, {
  1: { admitted: 2, running: 6, gate: 2, error: 1, retrying: 1, done: 5 },
  2: { running: 3 },
});

const USAGE = usage(
  usageOf(1, {
    done: 86,
    velocity_per_week: 4.12,
    cost_usd: "412.80",
    last_run_at: "2026-09-14T11:56:00Z",
  }),
  usageOf(2, {
    done: 41,
    velocity_per_week: 2.3,
    cost_usd: "268.15",
    cost_estimated: true,
    last_run_at: "2026-09-14T09:48:00Z",
  }),
  usageOf(3),
);

function render({
  rows = PROJECTS,
  board = BOARD,
  sums = USAGE,
  url = "/projects",
  permissions,
  runtimes,
}: {
  rows?: ProjectListItem[];
  board?: OverviewResponse;
  sums?: ProjectsUsage;
  url?: string;
  permissions?: string[];
  runtimes?: Runtime[];
} = {}): string {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  holding(qc, permissions);
  qc.setQueryData(keys.projects, rows);
  qc.setQueryData(keys.overview, board);
  qc.setQueryData(keys.projectsUsage, sums);
  if (runtimes) qc.setQueryData(keys.runtimes, runtimes);
  return renderToString(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/projects" element={<ProjectsPage />} />
          <Route path="/projects/new" element={<NewProjectPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** One project's card: from its `<li>` to the next. */
function card(html: string, name: string): string {
  const cards = html.split("<li ").slice(1);
  return cards.find((each) => each.includes(`>${name}</a>`)) ?? "";
}

const text = (html: string) =>
  html
    .replace(/<!--.*?-->/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ");

/** The cards' names, each the link in its card's heading. */
const names = (html: string) =>
  [...html.matchAll(/<h2 [^>]*><a [^>]*href="[^"]*"[^>]*>([^<]*)</g)].map((match) => match[1]);

describe("the cards", () => {
  it("draws one card for each project, each a link to its project", () => {
    const html = render();
    expect(names(html)).toEqual(["Storefront web", "Billing service", "Internal tools"]);
    expect(card(html, "Storefront web")).toContain('href="/projects/1"');
  });

  it("heads a card with the name, admission, repository and description", () => {
    const first = card(render(), "Storefront web");
    expect(first).toContain("Active");
    expect(first).toContain("acme/repo-1");
    expect(first).toContain("Customer storefront and checkout");
    expect(card(render(), "Internal tools")).toContain("Paused");
  });

  it("names no runtime: a project binds one for each process, and its settings list them", () => {
    expect(text(render())).not.toMatch(/Runtime/);
  });

  it("opens a GitLab project's repository on GitLab", () => {
    const html = render({
      rows: [
        listed(1, {
          github_repo: "group/project",
          settings: { gitlab: { base_url: "https://gitlab.com" } },
          ticket_source: {
            id: 1,
            project_id: 1,
            kind: "gitlab",
            external_ref: "group/project",
            webhook_secret_ref: null,
            last_polled_at: null,
            created_at: "2026-09-01T09:00:00Z",
          },
        }),
      ],
    });
    expect(html).toContain('href="https://gitlab.com/group/project"');
    expect(html).not.toContain("github.com");
  });

  it("states velocity, the count done and spend in the dashboard's words", () => {
    const first = text(card(render(), "Storefront web"));
    expect(first).toContain("Velocity 4.1 a week");
    expect(first).toContain("86 done all time");
    expect(first).toContain("Spend $412.80");
  });

  it("marks an estimated spend with a tilde", () => {
    expect(text(card(render(), "Billing service"))).toContain("Spend ~$268.15");
  });

  it("counts open tickets from the board's lanes, Done left out", () => {
    expect(text(card(render(), "Storefront web"))).toContain("Tickets · 12 open");
    expect(text(card(render(), "Billing service"))).toContain("Tickets · 3 open");
  });

  it("says when a project last ran", () => {
    expect(card(render(), "Storefront web")).toContain('dateTime="2026-09-14T11:56:00Z"');
  });

  it("opens a lane's tickets on the project's Tickets page, with the status filter set to it", () => {
    const first = card(render(), "Storefront web");
    expect(first).toContain('href="/projects/1/tickets?status=waiting_gate"');
    expect(first).toContain('aria-label="Storefront web, Gate, 2 tickets"');
    expect(card(render(), "Billing service")).not.toContain("status=waiting_gate");
  });

  it("writes a dash for what a project does not have yet, and a zero for what it counts", () => {
    const empty = text(card(render(), "Internal tools"));
    expect(empty).toContain("Tickets · 0 open");
    expect(empty).toContain("Velocity -");
    expect(empty).toContain("Spend -");
    expect(empty).toContain("Last run -");
    expect(empty).not.toContain("done all time");
  });
});

describe("what a reader may do", () => {
  it("offers an admin Create project", () => {
    expect(render()).toContain("Create project");
  });

  it("offers a member the cards and no way to create a project", () => {
    const html = render({ permissions: MEMBER_PERMISSIONS });
    expect(names(html)).toHaveLength(3);
    expect(html).not.toContain("Create project");
  });
});

describe("the admission filter", () => {
  it("shows every project by default, paused ones too", () => {
    expect(names(render())).toHaveLength(3);
  });

  it("shows only active projects under ?show=active", () => {
    expect(names(render({ url: "/projects?show=active" }))).toEqual([
      "Storefront web",
      "Billing service",
    ]);
  });

  it("shows only paused projects under ?show=paused", () => {
    expect(names(render({ url: "/projects?show=paused" }))).toEqual(["Internal tools"]);
  });

  it("still says there are no projects yet when there are none", () => {
    expect(render({ rows: [] })).toContain("No projects yet");
  });
});

describe("the sort", () => {
  it("keeps the list's own order until a reader asks for another", () => {
    expect(names(render())).toEqual(["Storefront web", "Billing service", "Internal tools"]);
  });

  it("orders the cards by the figure the address names", () => {
    expect(names(render({ url: "/projects?sort=spend-asc" }))).toEqual([
      "Internal tools",
      "Billing service",
      "Storefront web",
    ]);
    expect(names(render({ url: "/projects?sort=open-desc" }))).toEqual([
      "Storefront web",
      "Billing service",
      "Internal tools",
    ]);
  });

  it("ignores a sort the page does not offer", () => {
    expect(names(render({ url: "/projects?sort=created-desc" }))).toEqual([
      "Storefront web",
      "Billing service",
      "Internal tools",
    ]);
  });
});

function runtime(type: Runtime["type"], credential_names: string[] = []): Runtime {
  return {
    id: 1,
    slug: "team",
    name: "Team",
    type,
    details: {},
    metadata: {},
    credential_names,
    credentials: [],
    connected_projects: 0,
    last_auth_failure: null,
    sandbox_key: "own",
    template: null,
    sandbox_gap: null,
    created_at: "2026-09-01T09:00:00Z",
    updated_at: "2026-09-01T09:00:00Z",
  };
}

describe("a runtime first", () => {
  const ADMIN = undefined;

  it("asks for a runtime, and offers no way to the form, while the organization has none", () => {
    const html = render({ rows: [], permissions: ADMIN, runtimes: [] });
    expect(html).toContain("Set up a runtime first");
    expect(html).toContain('href="/runtimes/new"');
    expect(html).not.toContain('href="/projects/new"');
    expect(html).toContain('aria-disabled="true"');
  });

  it("asks for a credential while no runtime has one connected", () => {
    const html = render({ permissions: ADMIN, runtimes: [runtime("claude_api")] });
    expect(html).toContain("Connect a runtime&#x27;s credential first");
    expect(html).toContain('href="/runtimes"');
    expect(html).not.toContain('href="/projects/new"');
  });

  it("offers Create project once a runtime is connected", () => {
    for (const ready of [runtime("claude_api", ["ANTHROPIC_API_KEY"]), runtime("codex_bedrock")]) {
      const html = render({ permissions: ADMIN, runtimes: [ready] });
      expect(html).not.toContain("Set up a runtime first");
      expect(html).not.toContain("credential first");
      expect(html).toContain('href="/projects/new"');
    }
  });

  it("shows the message in place of the form when the create page is opened directly", () => {
    const html = render({ rows: [], url: "/projects/new", permissions: ADMIN, runtimes: [] });
    expect(html).toContain("Set up a runtime first");
    expect(html).not.toContain("Repository");
  });
});
