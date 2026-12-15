import { useParams } from "react-router-dom";
import { TicketWorkspace } from "../components/tickets/TicketWorkspace";
import { EmptyState, LinkButton, PageHeader } from "../components/ui";

export function TicketPage() {
  const ticketId = Number(useParams().ticketId);
  if (!Number.isInteger(ticketId) || ticketId <= 0) {
    return (
      <div className="space-y-6">
        <PageHeader title="Ticket not found" />
        <EmptyState
          header="Factorial can't find this ticket"
          description="The link is wrong."
          primaryAction={<LinkButton to="/projects">Back to projects</LinkButton>}
        />
      </div>
    );
  }
  return <TicketWorkspace ticketId={ticketId} />;
}
