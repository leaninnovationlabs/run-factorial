// @vitest-environment happy-dom
/**
 * The tracker hooks: each asks its own route, and a write refreshes the project and its
 * readiness rows, since a connection or a people map changes what readiness says.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type Mounted, mount, settle } from "../testDom";
import { keys } from "./keys";
import {
  usePatchTrackerUsers,
  usePutTrackerConnection,
  useTrackerConnection,
  useTrackerPeopleSearch,
  useTrackers,
  useTrackerUsers,
} from "./projectQueries";

const fetchMock = vi.fn();
let view: Mounted | null = null;

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => new Response(JSON.stringify({}), { status: 200 }));
});

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.unstubAllGlobals();
});

/** Each request the hooks made, as `METHOD path`, the path from `/api/` on. */
function asked(): string[] {
  return fetchMock.mock.calls.map(([url, init]) => {
    const { pathname, search } = new URL(String(url), "http://dashboard.test");
    const method = (init as RequestInit | undefined)?.method ?? "GET";
    return `${method} ${pathname.slice(pathname.indexOf("/api/"))}${search}`;
  });
}

function body(): unknown {
  const init = fetchMock.mock.calls.at(-1)?.[1] as RequestInit | undefined;
  return init?.body === undefined ? undefined : JSON.parse(String(init.body));
}

async function run<T>(hook: () => T, qc = new QueryClient()): Promise<() => T> {
  let latest: T | undefined;
  function Probe() {
    latest = hook();
    return null;
  }
  view = await mount(
    <QueryClientProvider client={qc}>
      <Probe />
    </QueryClientProvider>,
  );
  await settle();
  return () => latest as T;
}

describe("tracker reads", () => {
  it("reads the installed trackers", async () => {
    await run(() => useTrackers());
    expect(asked()).toEqual(["GET /api/trackers"]);
  });

  it("reads a project's tracker connection and its people", async () => {
    await run(() => [useTrackerConnection(7), useTrackerUsers(7)]);
    expect(asked().sort()).toEqual([
      "GET /api/projects/7/tracker-connection",
      "GET /api/projects/7/tracker-users",
    ]);
  });

  it("searches for people only once two characters are typed", async () => {
    await run(() => [useTrackerPeopleSearch(7, "a"), useTrackerPeopleSearch(7, "al ex")]);
    expect(asked()).toEqual(["GET /api/projects/7/tracker-users/search?q=al+ex"]);
  });
});

describe("tracker writes", () => {
  function seeded(): QueryClient {
    const qc = new QueryClient();
    qc.setQueryData(keys.project(7), { id: 7 });
    qc.setQueryData(keys.projectReadiness(7), { readiness: [] });
    return qc;
  }

  function refreshed(qc: QueryClient): boolean[] {
    return [keys.project(7), keys.projectReadiness(7)].map(
      (key) => qc.getQueryState(key)?.isInvalidated ?? false,
    );
  }

  it("saves a connection and refreshes the project and its readiness", async () => {
    const qc = seeded();
    const save = await run(() => usePutTrackerConnection(7), qc);
    const given = { settings: { base_url: "https://jira.acme.example" }, values: { T: "v" } };

    await save().mutateAsync(given);

    expect(asked()).toEqual(["PUT /api/projects/7/tracker-connection"]);
    expect(body()).toEqual(given);
    expect(refreshed(qc)).toEqual([true, true]);
  });

  it("changes the people map and refreshes the project and its readiness", async () => {
    const qc = seeded();
    const change = await run(() => usePatchTrackerUsers(7), qc);

    await change().mutateAsync({ set: { octocat: "aliddell" } });

    expect(asked()).toEqual(["PATCH /api/projects/7/tracker-users"]);
    expect(body()).toEqual({ set: { octocat: "aliddell" } });
    expect(refreshed(qc)).toEqual([true, true]);
  });
});
