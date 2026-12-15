/**
 * What the ticket route itself decides: a bad address is not found, and a good one draws the
 * workspace. The workspace's parts have their own tests beside them.
 */

import { QueryClientProvider } from "@tanstack/react-query";
import { renderToString } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { TicketPage } from "./TicketPage";
import { seeded, TICKET_ID } from "./TicketPage.fixture";

function render(path: string): string {
  return renderToString(
    <QueryClientProvider client={seeded()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/tickets/:ticketId" element={<TicketPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("TicketPage", () => {
  it("says a ticket address that is not a number is not found, and reads nothing", () => {
    const html = render("/tickets/abc");
    expect(html).toContain("Ticket not found");
    expect(html).not.toContain("Remit-to address");
  });

  it("draws the workspace for a ticket", () => {
    const html = render(`/tickets/${TICKET_ID}`);
    expect(html).not.toContain("Ticket not found");
    expect(html).toContain("Remit-to address is dropped on re-issued invoices");
  });
});
