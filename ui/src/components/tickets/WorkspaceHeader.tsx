import type { ReactNode } from "react";
import logoUrl from "../../../logo.svg";
import type { TicketDetail } from "../../api/types/tickets";
import { formatCompactCount, formatCost, formatDuration } from "../../format";
import { ticketLabel } from "../../ticketKey";
import { IconButton, LinkButton, Lozenge, Popup, StaleNote, VisuallyHidden } from "../ui";
import { openLayerCount } from "../ui/layers";
import { SCENE_LOZENGE, type Scene, type workspaceTotals } from "./workspaceScene";

/** The workspace's header: where the ticket stands, what its agents have cost, and its actions
 *  behind More actions. */
export function WorkspaceHeader({
  ticket,
  scene,
  totals,
  actions,
  note,
  staleSince,
  menuOpen,
  onMenuOpen,
}: {
  ticket: TicketDetail;
  scene: Scene;
  totals: ReturnType<typeof workspaceTotals>;
  /** The ticket's actions (`TicketActions`), drawn in the More actions popup. */
  actions: ReactNode;
  /** What the last refresh did (`refreshNote`). */
  note: string | null;
  /** When the ticket was last read, if its latest read failed (`staleSince`). */
  staleSince: number | null;
  /** More actions is open; held above, so a message's remedy can arm the action inside it. */
  menuOpen: boolean;
  onMenuOpen: (open: boolean) => void;
}) {
  const setMenuOpen = onMenuOpen;
  const lozenge = SCENE_LOZENGE[scene];
  return (
    <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-default bg-surface px-4 py-2">
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <LinkButton
          to={`/projects/${ticket.project_id}/tickets`}
          iconBefore="arrow-left"
          spacing="compact"
          aria-label="Back to tickets"
        >
          <VisuallyHidden>Back to tickets</VisuallyHidden>
        </LinkButton>
        <img src={logoUrl} alt="" className="size-6 shrink-0" />
        <h1 className="flex min-w-0 gap-x-1.5 text-heading-sm">
          <span className="shrink-0 font-normal text-subtlest">
            {ticketLabel(ticket.external_key)}
          </span>
          {ticket.title && <span className="truncate">{ticket.title}</span>}
        </h1>
        <Lozenge appearance={lozenge.role}>{lozenge.label}</Lozenge>
      </div>
      <div className="flex items-center gap-4 text-body-sm text-subtle tabular-nums">
        {note && <span role="status">{note}</span>}
        <span>
          <strong className="font-semibold text-default">{formatCompactCount(totals.input)}</strong>{" "}
          in /{" "}
          <strong className="font-semibold text-default">
            {formatCompactCount(totals.output)}
          </strong>{" "}
          out
        </span>
        <strong className="font-semibold text-default">
          {formatCost(totals.cost, totals.estimated)}
        </strong>
        <span>
          <strong className="font-semibold text-default">{formatDuration(totals.seconds)}</strong>{" "}
          agent time
        </span>
        <Popup
          isOpen={menuOpen}
          // A confirmation the actions open is a layer of its own: a press in it is not away.
          onClose={(how) => {
            if (how === "escape" || openLayerCount() <= 1) setMenuOpen(false);
          }}
          placement="bottom-end"
          label="More actions"
          trigger={(props) => (
            <IconButton
              {...props}
              icon="more"
              label="More actions"
              onClick={() => setMenuOpen(!menuOpen)}
            />
          )}
        >
          <div className="flex flex-col items-start gap-2 p-3">{actions}</div>
        </Popup>
      </div>
      {staleSince !== null && (
        <div className="basis-full">
          <StaleNote updatedAt={staleSince} />
        </div>
      )}
    </header>
  );
}
