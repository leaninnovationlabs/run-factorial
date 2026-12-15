import type { TimelineEntry } from "../../api/types/tickets";
import { type ForgeHost, inForgeTerms } from "../../forge";
import type { ConditionTone } from "../../status";
import { newest, str } from "./details";
import { ADMISSION_FACTS } from "./eventFacts/admission";
import { FORGE_FACTS } from "./eventFacts/forge";
import { GATES_FACTS } from "./eventFacts/gates";
import { RUNS_FACTS } from "./eventFacts/runs";
import { SESSIONS_FACTS } from "./eventFacts/sessions";
import type { EventFacts, Handler, Say } from "./eventFacts/shared";
import { HUMANISED, POSITIONAL, snippet } from "./words";

/**
 * A row that tells the reader how to release a parked ticket: a human interrupt, an idle park, a
 * session a person ended from its terminal, a session at its ceiling, or a rollover whose resume
 * was refused.
 */
function parks(entry: TimelineEntry): boolean {
  return (
    entry.type === "agent_interrupted" ||
    (entry.type === "agent_parked" &&
      (entry.details.reason === "idle" ||
        entry.details.reason === "exited" ||
        entry.details.reason === "ceiling" ||
        entry.details.reason === "rollover"))
  );
}

/**
 * Which rows of the block the ticket is stopped at are still true of it. One attempt can park
 * more than once — idle, released, then interrupted — and only the newest park is the one in
 * force: an earlier one's instruction names a label the issue no longer carries.
 */
export function currentRows(entries: readonly TimelineEntry[]): (entry: TimelineEntry) => boolean {
  // By id, not position: the panel hands the rows newest first by default.
  const park = newest(entries, parks);
  // A rollover resumes on its own tick; only one no resume followed is still holding the run.
  const resumed =
    park?.details.reason === "rollover" &&
    entries.some((entry) => entry.type === "agent_resumed" && entry.id > park.id);
  const newestPark = resumed ? undefined : park?.id;
  return (entry) => !parks(entry) || entry.id === newestPark;
}

const QUIET: ReadonlySet<ConditionTone> = new Set(["neutral", "active", "success"]);

/**
 * A row the activity's Focused switch leaves out: bookkeeping (`significant: false`) in a quiet
 * tone. A routine row that warns or fails, such as a preview that failed, stays, so Focused never
 * hides trouble.
 */
export function isRoutine(facts: Pick<EventFacts, "significant" | "tone">): boolean {
  return !facts.significant && QUIET.has(facts.tone);
}

const HANDLERS: Record<string, Handler> = {
  ...ADMISSION_FACTS,
  ...RUNS_FACTS,
  ...GATES_FACTS,
  ...SESSIONS_FACTS,
  ...FORGE_FACTS,
};

/**
 * `current` marks the one block the ticket is stopped at (`heldAt`). Only an event that is still
 * true of the ticket may tell the reader to go and do something: the same `gate_waiting` read as
 * history is a record that someone was asked, not a second asking.
 */
export function factsFor(entry: TimelineEntry, current = false, forge?: ForgeHost): EventFacts {
  const d = entry.details;
  // Only ever over Factorial's own words, never beside a branch name or an agent's text.
  const say: Say = (text) => inForgeTerms(text, forge);
  const known = (text: string | undefined) => (text === undefined ? undefined : say(text));
  const label = say(HUMANISED[entry.type] ?? entry.type.replace(/_/g, " "));

  const handler = Object.hasOwn(HANDLERS, entry.type) ? HANDLERS[entry.type] : undefined;
  if (handler) return handler(d, { entry, label, say, known, current, forge });

  // An unknown type still renders. `event.type` is TEXT with no CHECK precisely so the log can
  // record a type an older deployment does not know (`events/types.py`), and this is the
  // reader that must not fall over when it meets one.
  const first = Object.entries(d).find(([key]) => !POSITIONAL.has(key));
  const value = first ? (str(first[1]) ?? JSON.stringify(first[1])) : null;
  return {
    label,
    primary: value && `${first?.[0]}: ${snippet(value, 60)}`,
    long: null,
    tone: "neutral",
    significant: false,
    raw: true,
  };
}
