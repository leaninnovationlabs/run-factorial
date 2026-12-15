// @vitest-environment happy-dom
/**
 * The ticket page's actions, clicked for real. A refused request must say why, beside the control
 * that made it: the API's 409s carry operator-facing reasons, and the page used to drop them.
 */

import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { ApiError } from "../api/http";
import { keys } from "../api/queries";
import { AuthProvider } from "../auth";
import { byText, click, type Mounted, mount, settle } from "../testDom";
import { TicketPage } from "./TicketPage";
import {
  type Entry,
  PROJECT_ID,
  run,
  seeded,
  TICKET_ID,
  type TicketOver,
} from "./TicketPage.fixture";

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

async function page(
  over: TicketOver = {},
  issueState?: string,
  extra: Entry[] = [],
  project: Record<string, unknown> = {},
) {
  const qc = seeded(extra, over, issueState);
  qc.setQueryData(keys.project(PROJECT_ID), (old: object | undefined) => ({ ...old, ...project }));
  // Nothing refetches under the test: the seeded answers are the page's whole world.
  qc.setDefaultOptions({ queries: { retry: false, staleTime: Number.POSITIVE_INFINITY } });
  vi.spyOn(api, "authMe").mockResolvedValue({ email: "operator@example.com" });
  view = await mount(
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <MemoryRouter initialEntries={[`/tickets/${TICKET_ID}`]}>
          <Routes>
            <Route path="/tickets/:ticketId" element={<TicketPage />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return view.container;
}

/** Open the action's confirmation and press its confirm, which says the full action ("Exit
 *  ticket") where the button shows the short word ("Exit"). The popup floats over the page, so it
 *  is found in the document, not in `root`. */
async function confirm(root: HTMLElement, label: string, confirmLabel: string) {
  await press(root, label);
  const popup = [...document.querySelectorAll<HTMLElement>('[role="dialog"]')].at(-1);
  if (!popup) throw new Error(`pressing ${label} opened no confirmation`);
  await click(byText(popup, "button", confirmLabel));
  await settle();
}

/** The ticket's actions live in the header's More actions popup. */
async function press(root: HTMLElement, label: string) {
  await click(root.querySelector<HTMLElement>('button[aria-label="More actions"]'));
  const menu = [...document.querySelectorAll<HTMLElement>('[role="dialog"]')].at(-1);
  if (!menu) throw new Error("More actions opened nothing");
  await click(byText(menu, "button", label));
}

/** The menu floats over the page, so its alerts are in the document, not in `root`. */
function alerts(): string[] {
  return [...document.querySelectorAll('[role="alert"]')].map((node) => node.textContent ?? "");
}

describe("a ticket request the API refuses", () => {
  it("says why an exit failed", async () => {
    vi.spyOn(api, "exitTicket").mockRejectedValue(
      new ApiError(409, "ticket 5204 is done; there is nothing to exit"),
    );
    const root = await page();
    await confirm(root, "Exit", "Exit ticket");
    expect(alerts()).toContain("ticket 5204 is done; there is nothing to exit");
  });

  it("says why a re-entry failed", async () => {
    vi.spyOn(api, "reenterTicket").mockRejectedValue(
      new ApiError(409, "ticket 5204 has not exited"),
    );
    const root = await page(
      { status: "exited", current_step: "plan", step_runs: [run(1, "plan", 1, "cancelled")] },
      "open",
    );
    await confirm(root, "Re-enter", "Re-enter ticket");
    expect(alerts()).toContain("ticket 5204 has not exited");
  });

  it("says why a requeue failed", async () => {
    vi.spyOn(api, "requeueTicket").mockRejectedValue(
      new ApiError(409, "ticket 5204 is not quarantined"),
    );
    const root = await page({ quarantined_at: "2026-08-25T11:00:00Z" });
    await confirm(root, "Requeue", "Requeue ticket");
    expect(alerts()).toContain("ticket 5204 is not quarantined");
  });

  it("draws a refused refresh as an error, not as a status line", async () => {
    vi.spyOn(api, "refreshTicket").mockRejectedValue(
      new ApiError(409, "ticket 5204's last 2 pass(es) failed"),
    );
    const root = await page();
    await press(root, "Refresh");
    await settle();
    expect(alerts()).toContain("ticket 5204's last 2 pass(es) failed");
    const status = [...document.querySelectorAll('[role="status"]')].map((n) => n.textContent);
    expect(status).not.toContain("ticket 5204's last 2 pass(es) failed");
  });
});
