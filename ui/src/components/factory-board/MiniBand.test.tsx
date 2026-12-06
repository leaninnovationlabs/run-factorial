import { renderToString } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { countLanes, type IssueNode, LANE_LABELS, LANES, type Lane } from "./lanes";
import { MiniBand, SLOTS_PER_LANE } from "./MiniBand";

let next = 0;
function node(over: Partial<IssueNode> = {}): IssueNode {
  next += 1;
  return {
    id: next,
    key: String(next),
    title: null,
    projectId: 7,
    step: "build",
    latestRunStatus: "running",
    status: "running",
    runs: 1,
    attempt: 1,
    costUsd: 0,
    minutes: 0,
    tokens: 0,
    ...over,
  };
}

const many = (count: number, over: Partial<IssueNode> = {}) =>
  Array.from({ length: count }, () => node(over));

const NODES = [
  ...many(2, { runs: 0, attempt: null, latestRunStatus: null }),
  ...many(6),
  ...many(3, { status: "waiting_gate" }),
  ...many(1, { status: "blocked", latestRunStatus: "failed" }),
  ...many(4, { status: "done" }),
];

function render(nodes: IssueNode[], isLoading = false): string {
  return renderToString(
    <MemoryRouter>
      <MiniBand
        nodes={nodes}
        project="Storefront web"
        hrefOf={(lane) => `/lanes/${lane}`}
        isLoading={isLoading}
      />
    </MemoryRouter>,
  );
}

/** The markup of one lane's column: from its name to the next lane's. */
function column(html: string, lane: Lane): string {
  const names = LANES.map((each) => `>${LANE_LABELS[each]}</span>`);
  const at = html.indexOf(names[LANES.indexOf(lane)] as string);
  const end =
    LANES.indexOf(lane) + 1 < LANES.length
      ? html.indexOf(names[LANES.indexOf(lane) + 1] as string)
      : html.length;
  return html.slice(at, end);
}

const lit = (html: string, lane: Lane) =>
  (column(html, lane).match(new RegExp(`data-look="${lane}"`, "g")) ?? []).length;
const slots = (html: string, lane: Lane) =>
  (column(html, lane).match(/factory-board__slot/g) ?? []).length;

describe("the mini band", () => {
  it("draws the board's six lanes in the board's order", () => {
    const html = render(NODES);
    const order = LANES.map((lane) => html.indexOf(`>${LANE_LABELS[lane]}</span>`));
    expect(order.every((at) => at >= 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
  });

  it("lights one square for each ticket, in the lane the board files it in", () => {
    const html = render(NODES);
    const counts = countLanes(NODES);
    for (const lane of LANES) {
      expect(lit(html, lane)).toBe(counts[lane]);
      expect(slots(html, lane)).toBe(SLOTS_PER_LANE);
    }
  });

  it("says every lane's count in words, because a square says none", () => {
    expect(render(NODES)).toContain(
      'aria-label="Tickets by state: 2 admitted, 6 running, 3 gate, 1 error, 0 retrying, 4 done"',
    );
  });

  it("makes a lane that holds tickets a link to them, named for where it goes", () => {
    const html = render(NODES);
    expect(html).toContain('href="/lanes/gate"');
    expect(html).toContain('aria-label="Storefront web, Gate, 3 tickets"');
    expect(html).toContain('aria-label="Storefront web, Error, 1 ticket"');
  });

  it("leaves an empty lane plain: no link, so no hover cue and no tab stop", () => {
    const html = render(NODES);
    expect(html).not.toContain("/lanes/retrying");
    expect((html.match(/<a /g) ?? []).length).toBe(5);
  });

  it("fills a lane that holds more than it can draw, and still states the true count", () => {
    const html = render(many(SLOTS_PER_LANE + 4));
    expect(lit(html, "running")).toBe(SLOTS_PER_LANE);
    expect(slots(html, "running")).toBe(SLOTS_PER_LANE);
    expect(html).toContain(`aria-label="Storefront web, Running, ${SLOTS_PER_LANE + 4} tickets"`);
    expect(html).toContain(`${SLOTS_PER_LANE + 4} running`);
  });

  it("draws the lattice hollow while the tickets are on their way, and links nowhere", () => {
    const html = render([], true);
    expect(html).not.toContain("<a ");
    expect(html).not.toContain("data-look=");
    expect((html.match(/factory-board__slot--vacant/g) ?? []).length).toBe(
      LANES.length * SLOTS_PER_LANE,
    );
    expect(html).not.toContain("0 admitted");
  });

  it("holds no control of its own: a square is a picture", () => {
    const html = render(NODES);
    expect(html).not.toContain("<button");
    expect(html).not.toContain("data-ticket");
  });
});
