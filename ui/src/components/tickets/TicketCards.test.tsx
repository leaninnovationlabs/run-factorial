// @vitest-environment happy-dom
/**
 * A project's tickets as cards: the facts a table row carries, a page at a time, with the
 * table's own empty and filtered states.
 */

import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TicketListItem } from "../../api/types/tickets";
import { NO_VALUE } from "../../format";
import { byText, click, GITHUB_FORGE, GITHUB_TRACKER, type Mounted, mount } from "../../testDom";
import { TicketCards } from "./TicketCards";

const TICKET: TicketListItem = {
  id: 41,
  external_key: "118",
  title: "Retry the webhook receiver",
  current_step: "spec",
  process_key: "standard",
  status: "running",
  latest_run_status: "running",
  park_reason: null,
  owner_at_admission: "operator",
  process_version_id: 1,
  attempts: 2,
  attempt: 1,
  input_tokens: 41_900,
  output_tokens: 9200,
  cost_usd: "0.9400",
  cost_estimated: false,
  admitted_at: "2026-08-30T12:00:00Z",
  closed_at: null,
  quarantined_at: null,
  updated_at: "2026-08-30T12:30:00Z",
};

const many = (count: number) =>
  Array.from({ length: count }, (_, index) => ({
    ...TICKET,
    id: index + 1,
    external_key: String(index + 1),
  }));

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
});

async function render(props: Partial<Parameters<typeof TicketCards>[0]> = {}) {
  view = await mount(
    <MemoryRouter>
      <TicketCards
        tickets={[TICKET]}
        tracker={GITHUB_TRACKER}
        forge={GITHUB_FORGE}
        isLoading={false}
        {...props}
      />
    </MemoryRouter>,
  );
  return view.container;
}

const cards = (root: HTMLElement) => [
  ...root.querySelectorAll<HTMLElement>('ul[aria-label="Tickets"] > li'),
];
/** A card's figure under its label, as `StatTile` draws it. */
const fact = (card: HTMLElement, label: string) =>
  [...card.querySelectorAll("[data-stat]")]
    .find((tile) => tile.querySelector("[data-stat-label]")?.textContent === label)
    ?.querySelector("[data-stat-value]")?.textContent;

describe("TicketCards", () => {
  it("says which ticket each card is, where it stands and what it has cost", async () => {
    const [card] = cards(await render());
    if (!card) throw new Error("no card");
    expect(card.querySelector('a[href="/tickets/41"]')?.textContent).toBe("#118");
    expect(card.textContent).toContain("Retry the webhook receiver");
    expect(card.textContent).toContain("Running");
    expect(card.textContent).toContain("standard");
    expect(card.querySelector("code")?.textContent).toBe("spec");
    expect(fact(card, "Cost")).toBe("$0.94");
    expect(card.textContent).toContain("41.9K in / 9.2K out");
    expect(fact(card, "Runs")).toBe("2");
    expect(card.textContent).toContain("operator");
    expect(card.textContent).toContain("Updated");
  });

  it("heads each card with the ticket's title", async () => {
    const [card] = cards(await render());
    expect(card?.querySelector("h3")?.textContent).toBe("Retry the webhook receiver");
  });

  it("writes the empty mark for a ticket that has spent nothing", async () => {
    const [card] = cards(
      await render({ tickets: [{ ...TICKET, cost_usd: "0", input_tokens: 0, output_tokens: 0 }] }),
    );
    if (!card) throw new Error("no card");
    expect(fact(card, "Cost")).toBe(NO_VALUE);
    expect(card.textContent).not.toContain(" in / ");
  });

  it("words a card's status as the board does when asked, so Admitted is not read as Running", async () => {
    const fresh = { ...TICKET, attempts: 0, attempt: null, latest_run_status: null };
    expect(cards(await render({ tickets: [fresh] }))[0]?.textContent).toContain("Running");
    await view?.unmount();
    const [card] = cards(await render({ tickets: [fresh], splitsRunning: true }));
    expect(card?.textContent).toContain("Admitted");
    expect(card?.textContent).not.toContain("Running");
  });

  it("draws a page of cards at a time and says which", async () => {
    const onSetPage = vi.fn();
    let root = await render({ tickets: many(30), onSetPage });
    expect(cards(root)).toHaveLength(25);
    expect(root.textContent).toContain("1 to 25 of 30");
    await click(root.querySelector('button[aria-label="Next page"]'));
    expect(onSetPage).toHaveBeenCalledWith(2);
    await view?.unmount();
    root = await render({ tickets: many(30), page: 2 });
    expect(cards(root).map((card) => card.querySelector("a")?.textContent)).toEqual([
      "#26",
      "#27",
      "#28",
      "#29",
      "#30",
    ]);
    expect(root.textContent).toContain("26 to 30 of 30");
  });

  it("ranks every ticket by the sort before `only` narrows them", async () => {
    const tickets = [
      { ...TICKET, id: 1, external_key: "1", cost_usd: "1.00" },
      { ...TICKET, id: 2, external_key: "2", cost_usd: "3.00" },
      { ...TICKET, id: 3, external_key: "3", cost_usd: "2.00" },
    ];
    const root = await render({
      tickets,
      sort: "cost",
      order: "desc",
      only: (ticket) => ticket.id !== 2,
    });
    expect(cards(root).map((card) => card.querySelector("a")?.textContent)).toEqual(["#3", "#1"]);
  });

  it("says when there are no tickets yet", async () => {
    const root = await render({ tickets: [] });
    expect(cards(root)).toHaveLength(0);
    expect(root.textContent).toContain("No tickets yet");
  });

  it("offers the whole list back when a filter matches none", async () => {
    const onClearFilter = vi.fn();
    const root = await render({ tickets: [], isFiltered: true, onClearFilter });
    expect(root.textContent).toContain("No tickets match this filter");
    await click(byText(root, "button", "Clear filter"));
    expect(onClearFilter).toHaveBeenCalled();
  });

  it("holds the cards' places while the first read is on its way", async () => {
    const root = await render({ tickets: undefined, isLoading: true });
    const list = root.querySelector('ul[aria-label="Tickets"]');
    expect(list?.getAttribute("aria-busy")).toBe("true");
    expect(root.textContent).not.toContain("No tickets yet");
  });
});
