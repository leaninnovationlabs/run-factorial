import { useEffect, useId, useState } from "react";
import type { TrackerDisplay } from "../../api/types/projects";
import type { TimelineEntry } from "../../api/types/tickets";
import { type ForgeHost, forgeName } from "../../forge";
import { formatAbsolute, formatElapsed, formatRelative } from "../../format";
import {
  type ConditionTone,
  ROLE_BOLD,
  ROLE_DOT,
  ROLE_ICON,
  ROLE_SUBTLE,
  ROLE_TEXT,
  TONE_ROLE,
} from "../../status";
import { capitalized } from "../../ticketKey";
import { AssistantText } from "../assistant/items/AssistantText";
import { cx, Disclosure, Icon, InlineMessage, RelativeTime } from "../ui";
import { str } from "./details";
import type { EventFacts } from "./eventFacts/shared";
import { factsFor } from "./facts";
import { type EventLink, type LinkPulse, linkFor, linkPulse } from "./links";
import type { Held } from "./segments";

export function EventRow({
  entry,
  repo,
  forge,
  tracker = null,
  held,
  current = false,
  cancelled,
  tidy = false,
}: {
  entry: TimelineEntry;
  repo: string | null | undefined;
  forge: ForgeHost;
  tracker?: TrackerDisplay | null;
  /** Non-null only on the block the ticket is stopped at, for the link's pulse. */
  held: Held | null;
  /** This row is still true of the ticket, so it may tell the reader what to do (`factsFor`). */
  current?: boolean;
  /** What overtook the attempt this row booked (`cancelledRetries`), which ends its countdown. */
  cancelled?: string;
  /** The workspace's audit log: no branch chip, a branch named in the fact instead, a capital
   *  first letter, no raw field or timestamp, and an agent's closing words not folded in. */
  tidy?: boolean;
}) {
  const booked = factsFor(entry, current, forge);
  const counted: EventFacts = cancelled
    ? { ...booked, primary: `Canceled: ${cancelled}`, dueAt: undefined, tone: "neutral" }
    : booked;
  const facts = tidy ? tidied(counted, entry) : counted;
  const found = linkFor(entry, repo, forge, tracker);
  const link = tidy && found && found.label === str(entry.details.branch) ? null : found;
  const [open, setOpen] = useState(false);
  const longId = useId();

  return (
    <li className="px-4 py-1.5 text-body">
      <div className="flex items-center gap-3">
        <ToneMark tone={facts.tone} />
        <span className={cx("shrink-0", facts.significant ? "text-default" : "text-subtle")}>
          {facts.label}
        </span>
        {facts.long && (
          <Disclosure
            controls={longId}
            open={open}
            onToggle={() => setOpen((was) => !was)}
            label={facts.long.title}
            className="-ml-2 shrink-0"
          />
        )}
        {/* Always rendered, empty or not: it is the flexible column that holds every row's link
          and timestamp at the same margin, and a row with no fact of its own to print (a bare
          rejection, say) would otherwise pull its link left to sit against the label. */}
        <span
          className={cx("min-w-0 flex-1 truncate text-body-sm", ROLE_TEXT[TONE_ROLE[facts.tone]])}
        >
          {/* A row with a long text says what it is in that text; its preview would repeat it, and
            the tone mark already says whether it worked. */}
          {facts.long ? null : facts.dueAt ? <RetryDue at={facts.dueAt} /> : facts.primary}
        </span>
        {link && (
          <RowLink
            link={link}
            host={forgeName(forge)}
            tone={facts.tone}
            pulse={linkPulse(held, facts.significant)}
          />
        )}
        <span className="ml-auto shrink-0 text-body-sm text-subtlest tabular-nums">
          <RelativeTime iso={entry.created_at} />
        </span>
      </div>
      {facts.long && (
        <div
          id={longId}
          hidden={!open}
          className="mt-1 ml-6 border-l border-default pl-3 text-body-sm break-words text-default"
        >
          {open && <AssistantText text={facts.long.body} plainLinks />}
        </div>
      )}
    </li>
  );
}

const ISO_TIME = /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

/** `facts` as the workspace's audit log words them (`tidy`). */
function tidied(facts: EventFacts, entry: TimelineEntry): EventFacts {
  // The Transcript's Summary holds an agent's closing words; this row only marks the end.
  if (entry.type === "agent_completed") {
    return { ...facts, label: capitalized(facts.label), primary: null, long: null };
  }
  const branch = str(entry.details.branch);
  const said = facts.raw || (facts.primary && ISO_TIME.test(facts.primary)) ? null : facts.primary;
  const primary =
    branch && !said?.includes(branch) ? [said, branch].filter(Boolean).join(" · ") : said;
  return {
    ...facts,
    label: capitalized(facts.label),
    primary,
  };
}

/**
 * How long a scheduled retry still has to wait.
 *
 * The only row on the page whose fact changes without a poll, so it keeps its own second hand
 * rather than waiting for one — a backoff is minutes long and a figure that jumps in ten-second
 * steps reads as broken rather than as counting.
 *
 * "about", never a bare "at": the worker recomputes the due time from the failed run's end and
 * acts on it on its next tick, so the attempt starts somewhere after this, not on it. Once the time
 * has passed the clock stops and the row goes back to reporting, like every other row.
 */
function RetryDue({ at }: { at: string }) {
  const due = new Date(at).getTime();
  const [now, setNow] = useState(() => Date.now());
  const waiting = now < due;

  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [waiting]);

  return (
    <span className="inline-flex items-center gap-1">
      {waiting ? `in ${formatElapsed((due - now) / 1000)}` : `due ${formatRelative(at)}`}
      <InlineMessage iconLabel="When the retry runs" title="When the retry runs">
        Starts at about {formatAbsolute(at)}, possibly a minute later.
      </InlineMessage>
    </span>
  );
}

/**
 * The row's tone, drawn: an icon for the two tones a reader must notice — something failed, or a
 * person is needed — so they are told by shape as well as by colour, and a dot for the rest.
 */
function ToneMark({ tone }: { tone: ConditionTone }) {
  const role = TONE_ROLE[tone];
  if (role === "danger" || role === "warning") {
    const icon = ROLE_ICON[role];
    return (
      <Icon
        glyph={icon.glyph}
        size="small"
        label={role === "danger" ? "Failed" : "Needs attention"}
        className={icon.ink}
      />
    );
  }
  return (
    <span aria-hidden className={cx("mx-0.5 size-1.5 shrink-0 rounded-full", ROLE_DOT[role])} />
  );
}

/**
 * The row's one link to the forge, as a button.
 *
 * Colour and motion go together and mean one thing: this is what the ticket needs from you. The
 * row the ticket is stopped at takes its status colour and the graph's beat; every other row —
 * settled history, however red or green the event itself reads — takes the grey chip, so the page
 * has exactly one call to action on it. A branch name long enough to push the timestamp around
 * would cost the column its alignment, hence the cap and the truncation.
 */
function RowLink({
  link,
  host,
  tone,
  pulse,
}: {
  link: EventLink;
  /** The forge's name, for a link with nothing to open there yet. */
  host: string;
  tone: ConditionTone;
  pulse: LinkPulse;
}) {
  // The link to what stopped the ticket on a failure does not flash; it takes the bold danger role
  // and the error icon, which say "this is what failed" without an alarm.
  const failed = pulse === "error";
  const className = cx(
    "inline-flex max-w-[12rem] shrink-0 items-center gap-1 truncate rounded-sm px-1.5 py-0.5 text-body-sm",
    failed ? ROLE_BOLD.danger : ROLE_SUBTLE[TONE_ROLE[pulse === "none" ? "neutral" : tone]],
    pulse === "blink" && "flow-blink",
  );
  const mark = failed && <Icon glyph="status-error" size="small" label="Failed" />;

  // Same chip either way: an unaddressable name is still the name of the thing this row is about,
  // and demoting it out of the column would move every other row's timestamp. It just does not
  // pretend to go anywhere — an anchor to a ref that does not exist is worse than no anchor.
  if (link.href === null) {
    return (
      <span className="inline-flex shrink-0 items-center gap-1">
        <span className={className}>
          {mark}
          {link.label}
        </span>
        <InlineMessage iconLabel={`About ${link.label}`} title="Not a link yet">
          The agent had not chosen this name yet, so there is nothing on {host} to open.
        </InlineMessage>
      </span>
    );
  }

  return (
    <a href={link.href} target="_blank" rel="noreferrer" className={className}>
      {mark}
      {link.label}
    </a>
  );
}
