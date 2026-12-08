/** The writer seat as this viewer sees it, and the words for it. */

import { asSentence } from "../activity/words";
import type { SocketState } from "./socket";
import type { Typing } from "./XtermView";

/** The gateway's sentence for an open session (`events/terminals.py::READ_ONLY_VIEW`), for when
 *  the route could not be read. */
const READ_ONLY_VIEW = "an open session is read-only";

/** What this viewer may do with the writer seat now. */
export type SeatView =
  | { kind: "unattached" }
  | { kind: "read-only"; why: string }
  | { kind: "free"; notice: string | null }
  | { kind: "claiming"; dropped: boolean }
  | { kind: "yours"; dropped: boolean }
  | { kind: "elsewhere" }
  | { kind: "held"; holder: string; taken: boolean };

export function seatView(state: SocketState, readOnly: string | null, me: string): SeatView {
  if (state.phase !== "open") return { kind: "unattached" };
  const { seat } = state;
  const why = readOnly ?? (state.target === "inspect" ? READ_ONLY_VIEW : null);
  if (why !== null) return { kind: "read-only", why };
  if (seat.yours) return { kind: "yours", dropped: seat.dropped };
  if (seat.claiming) return { kind: "claiming", dropped: seat.dropped };
  if (seat.holder === null) return { kind: "free", notice: seat.notice };
  // The gateway names a person, not a connection: the same person in another tab.
  if (seat.holder === me) return { kind: "elsewhere" };
  return { kind: "held", holder: seat.holder, taken: seat.takenBy === seat.holder };
}

export function typingFor(seat: SeatView): Typing {
  switch (seat.kind) {
    case "free":
    // An Escape held for a slow claim would reach the agent on the grant.
    case "claiming":
      return "free";
    case "yours":
      return "seated";
    default:
      return "off";
  }
}

const NOT_SENT = "Some keys you typed while taking over weren't sent.";

export function seatLine(seat: SeatView): string {
  switch (seat.kind) {
    case "read-only":
      return asSentence(seat.why);
    case "free":
      return seat.notice ? asSentence(seat.notice) : "";
    case "claiming":
      return seat.dropped ? `Taking over typing. ${NOT_SENT}` : "Taking over typing…";
    case "yours":
      return seat.dropped ? NOT_SENT : "";
    case "elsewhere":
      return "You're typing in another tab";
    case "held":
      return seat.taken ? `${seat.holder} took over typing` : `${seat.holder} is typing`;
    default:
      return "";
  }
}
