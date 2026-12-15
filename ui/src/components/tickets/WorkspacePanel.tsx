import { type ReactNode, useId, useState } from "react";
import { apiUrl } from "../../api/http";
import { useRunInputs, useRunOutputs } from "../../api/queries";
import type { OutputEntry } from "../../api/types/requests";
import type { RunInput, StepRun } from "../../api/types/tickets";
import { type ForgeHost, forgeName, pullHref, pullNoun } from "../../forge";
import { hasPreview } from "../activity/preview";
import { asSentence } from "../activity/words";
import { conditionCalls, type ProcessConfigLike } from "../flow";
import { cx, Disclosure, type Glyph, Icon, IconButton, Pressable } from "../ui";
import { type ExpectedMark, expectedResults } from "./expectedResults";
import { WorkspaceAsk } from "./WorkspaceAsk";
import type { ParkFacts, Scene } from "./workspaceScene";
import { inputDocs, LIVE_PREVIEW } from "./workspaceTabs";

/** The side panel of a step or doc tab: the attempt's park card, then what it produced, what it
 *  was given and which expected results held. */
export function WorkspacePanel({
  ticketId,
  run,
  scene,
  park,
  config,
  latest,
  pull,
  repo,
  forge,
  selectedDoc,
  openDoc,
  pullClosed = false,
}: {
  ticketId: number;
  run: StepRun;
  /** The ticket's scene when `run` is the attempt it stands at, else null. */
  scene: Scene | null;
  park: ParkFacts | null;
  config: ProcessConfigLike | null;
  /** `run` is its step's latest attempt. */
  latest: boolean;
  /** The pull request the run opened (an output) or a gate reviews (an input). */
  pull: string | null;
  repo: string | null | undefined;
  forge: ForgeHost;
  /** `pull` was closed without a merge. */
  pullClosed?: boolean;
  selectedDoc: { runId: number; path: string } | null;
  openDoc: (runId: number, path: string) => void;
}) {
  const live = scene === "running" || scene === "waiting";
  const outputs = useRunOutputs(run.id, live);
  const inputs = useRunInputs(run.id, true);
  const step = config?.steps.find((candidate) => candidate.name === run.step_name);
  const expected = expectedResults(run, conditionCalls(step?.postconditions));
  const succeeded = run.status === "succeeded" || run.status === "approved";
  const failing = succeeded ? 0 : expected.filter((item) => item.mark === "fails").length;
  const parked =
    scene === "waiting"
      ? "question"
      : scene === "parked"
        ? "idle"
        : scene === "interrupted"
          ? "interrupted"
          : null;
  const selected = (path: string) => selectedDoc?.runId === run.id && selectedDoc.path === path;
  const pullRow =
    pull && repo
      ? {
          label: `${pullNoun(forge)} #${pull}`.replace(/^./, (c) => c.toUpperCase()),
          href: pullHref(repo, pull, forge),
        }
      : null;
  const pullIsInput = run.kind === "human_gate";

  const files: {
    path: string;
    servedUrl: string | null;
    unchanged?: boolean;
    add?: number | null;
    del?: number | null;
  }[] = [];
  const entries = outputs.data?.entries ?? [];
  const unready: OutputEntry[] = [];
  for (const entry of entries) {
    if (entry.path && entry.status === "published") {
      files.push({
        path: entry.path,
        servedUrl: entry.too_large ? null : entry.url,
        unchanged: entry.changed === false,
      });
    } else if (entry.status !== "published") {
      unready.push(entry);
    }
  }
  const capped = cappedPatterns(entries);
  const notes = capped.length + (outputs.data?.cut_off ? 1 : 0);
  for (const file of outputs.data?.changed_files ?? []) {
    const known = files.find((item) => item.path === file.path);
    if (known) {
      known.add = file.additions;
      known.del = file.deletions;
    } else {
      files.push({ path: file.path, servedUrl: null, add: file.additions, del: file.deletions });
    }
  }
  const preview = run.kind === "agent" && hasPreview(config, run.step_name);
  const outputCount =
    files.length + unready.length + (preview ? 1 : 0) + (pullRow && !pullIsInput ? 1 : 0);
  const inputItems = inputs.data?.items ?? [];
  const inputCount = inputItems.length + (pullRow && pullIsInput ? 1 : 0);

  return (
    <div className="pb-4">
      {parked && (
        <WorkspaceAsk
          key={run.id}
          run={run}
          ticketId={ticketId}
          question={park?.question ?? null}
          parked={parked}
          at={park?.at ?? null}
        />
      )}
      <Section title="Outputs" count={outputCount}>
        {outputs.data?.cut_off && (
          <Empty>
            This attempt changed more than 300 files, so its record may leave some out. A file named
            exactly still shows. A pattern shows only the files the record holds.
          </Empty>
        )}
        {capped.map((group) => (
          <Empty key={group.pattern}>
            {group.label} matched {group.total} files. The first {group.shown}, by path, show here.
            {group.url && (
              <>
                {" "}
                <a
                  href={group.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-medium hover:underline"
                >
                  Open the folder on {forgeName(forge)}
                </a>
              </>
            )}
          </Empty>
        ))}
        {outputCount === 0 ? (
          notes === 0 && (
            <Empty>
              {live ? "Nothing yet. Outputs appear as the session writes them." : "No outputs."}
            </Empty>
          )
        ) : (
          <ul>
            {pullRow && !pullIsInput && (
              <LinkRow
                glyph="branch"
                label={pullRow.label}
                meta={`Opens on ${forgeName(forge)}`}
                href={pullRow.href}
              />
            )}
            {preview && (
              <Row
                glyph="eye"
                label="Live preview"
                meta={latest ? "Starts when opened" : "This attempt's preview"}
                selected={selected(LIVE_PREVIEW)}
                onOpen={() => openDoc(run.id, LIVE_PREVIEW)}
              />
            )}
            {files.map((file) => (
              <Row
                key={file.path}
                glyph={/\.md$/i.test(file.path) ? "file-markdown" : "file"}
                label={file.path.split("/").pop() ?? file.path}
                meta={
                  [
                    file.path.includes("/")
                      ? file.path.slice(0, file.path.lastIndexOf("/") + 1)
                      : null,
                    file.unchanged ? "unchanged in this attempt" : null,
                  ]
                    .filter(Boolean)
                    .join(" · ") || null
                }
                counts={
                  typeof file.add === "number" && typeof file.del === "number"
                    ? { add: file.add, del: file.del }
                    : null
                }
                selected={selected(file.path)}
                onOpen={() => openDoc(run.id, file.path)}
                outside={file.servedUrl && /\.(html?|md)$/i.test(file.path) ? file.servedUrl : null}
              />
            ))}
            {unready.map((entry) => (
              <li key={entry.key} className="flex min-w-0 items-start gap-2 px-3 py-1.5">
                <Tile glyph="file" warning={entry.status !== "pending"} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-body text-default">
                    {entry.path ?? entry.label}
                  </span>
                  <span className="block break-words text-body-sm text-subtle">
                    {unreadyWords(entry, run, forgeName(forge))}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>
      <Section title="Inputs" count={inputCount}>
        {inputCount === 0 ? (
          <Empty>No inputs.</Empty>
        ) : (
          <ul>
            {pullRow && pullIsInput && (
              <LinkRow
                glyph="branch"
                label={pullRow.label}
                meta={`${pullClosed ? "Closed without merging" : "Under review"} · opens on ${forgeName(forge)}`}
                href={pullRow.href}
              />
            )}
            {inputDocs(inputItems).map(({ item, path }) => (
              <InputRow
                key={`${item.kind}:${path}`}
                item={item}
                selected={selected(path)}
                onOpen={() => openDoc(run.id, path)}
              />
            ))}
          </ul>
        )}
      </Section>
      <Section title="Expected results" count={expected.length} failing={failing}>
        {expected.length === 0 ? (
          <Empty>No expected results.</Empty>
        ) : (
          <ul className="space-y-1 px-3">
            {expected.map((item, i) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: one step may check the same call twice
              <li key={i} className="flex items-start gap-2 py-1">
                <Mark mark={item.mark} />
                <span className="min-w-0 break-words font-mono text-body-sm text-default">
                  {item.call}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}

/** Why a declared file has no row to open, in the words the file's own tab used. */
function unreadyWords(entry: OutputEntry, run: StepRun, host: string): string {
  switch (entry.status) {
    case "pending":
      return `Not ready yet. This file appears here when attempt ${run.attempt} finishes.`;
    case "missing":
      return `File not found. ${
        entry.reason
          ? asSentence(entry.reason)
          : `Attempt ${run.attempt} didn't create or change this file.`
      }`;
    case "ambiguous":
      return `More than one file matches: ${entry.matches.join(", ")}. Make the path in the process config more specific.`;
    case "lookup_failed":
      return `Couldn't load this file from ${host}. ${
        entry.reason ? asSentence(entry.reason) : "Try again in a minute."
      }`;
    default:
      return "";
  }
}

/** The patterns that matched more files than the API shows. */
function cappedPatterns(entries: OutputEntry[]) {
  const groups = new Map<
    string,
    { pattern: string; label: string; total: number; shown: number; url: string | null }
  >();
  for (const entry of entries) {
    if (entry.group === null || entry.group_total === null) continue;
    const pattern = entry.key.split("#")[0] ?? entry.key;
    const group = groups.get(pattern) ?? {
      pattern,
      label: entry.group,
      total: entry.group_total,
      shown: 0,
      url: entry.group_url,
    };
    group.shown += 1;
    groups.set(pattern, group);
  }
  return [...groups.values()].filter((group) => group.total > group.shown);
}

function Section({
  title,
  count,
  failing = 0,
  children,
}: {
  title: string;
  count: number;
  failing?: number;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(true);
  const id = useId();
  return (
    <section className="border-b border-default">
      <h3>
        <Disclosure
          open={open}
          onToggle={() => setOpen(!open)}
          controls={id}
          className="h-10 w-full px-3"
        >
          <span className="min-w-0 flex-1 text-body-sm font-semibold text-default">{title}</span>
          {failing > 0 ? (
            <span className="rounded-full bg-danger px-1.5 text-body-sm font-medium text-danger">
              {failing} failing · {count}
            </span>
          ) : (
            <span className="rounded-full bg-neutral px-1.5 text-body-sm font-medium tabular-nums text-default">
              {count}
            </span>
          )}
        </Disclosure>
      </h3>
      <div id={id} hidden={!open} className="pb-2">
        {children}
      </div>
    </section>
  );
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="px-3 py-1 text-body-sm text-subtle">{children}</p>;
}

function Tile({ glyph, warning = false }: { glyph: Glyph; warning?: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cx(
        "flex size-6 shrink-0 items-center justify-center rounded-sm",
        warning ? "bg-warning text-warning" : "bg-neutral text-subtle",
      )}
    >
      <Icon glyph={glyph} size="small" />
    </span>
  );
}

function RowText({ label, meta }: { label: string; meta: ReactNode }) {
  return (
    <span className="min-w-0 flex-1">
      <span className="block truncate text-body text-default">{label}</span>
      {meta && <span className="block truncate text-body-sm text-subtle">{meta}</span>}
    </span>
  );
}

function Row({
  glyph,
  label,
  meta,
  counts = null,
  selected,
  onOpen,
  outside = null,
  warning = false,
}: {
  glyph: Glyph;
  label: string;
  meta: ReactNode;
  counts?: { add: number; del: number } | null;
  selected: boolean;
  onOpen: () => void;
  /** The signed link that serves the file, for "Open in a new tab". */
  outside?: string | null;
  warning?: boolean;
}) {
  return (
    <li className="flex items-center gap-1 pr-2">
      <Pressable
        appearance="subtle"
        isSelected={selected}
        onClick={onOpen}
        className="flex min-w-0 flex-1 items-center gap-2 rounded-sm px-3 py-1.5"
      >
        <Tile glyph={glyph} warning={warning} />
        <RowText label={label} meta={meta} />
        {counts && (
          <span className="shrink-0 font-mono text-body-sm">
            <span className="text-success">+{counts.add}</span>{" "}
            <span className="text-danger">−{counts.del}</span>
          </span>
        )}
      </Pressable>
      {outside && (
        <IconButton
          icon="link-external"
          label={`Open ${label} in a new tab`}
          spacing="compact"
          onClick={() => window.open(apiUrl(outside), "_blank", "noopener,noreferrer")}
        />
      )}
    </li>
  );
}

function LinkRow({
  glyph,
  label,
  meta,
  href,
}: {
  glyph: Glyph;
  label: string;
  meta: string;
  href: string;
}) {
  return (
    <li className="pr-2">
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        className="flex min-w-0 items-center gap-2 rounded-sm px-3 py-1.5 hover:bg-neutral-subtle-hovered"
      >
        <Tile glyph={glyph} />
        <RowText label={label} meta={meta} />
        <Icon glyph="link-external" size="small" className="shrink-0 text-subtle" />
      </a>
    </li>
  );
}

const INPUT_GLYPH: Record<RunInput["kind"], Glyph> = {
  file: "file",
  ticket_body: "tickets",
  ticket_comments: "tickets",
  pr_review_comments: "approval",
  retry_briefing: "history",
  change_request: "edit",
  redo_note: "undo",
  answer: "send",
};

/** An input: a person's answer opens as a doc tab of its own words; a file the run read opens as
 *  a doc tab; anything else with a link opens where it lives; the rest is its name. */
function InputRow({
  item,
  selected,
  onOpen,
}: {
  item: RunInput;
  selected: boolean;
  onOpen: () => void;
}) {
  const glyph = INPUT_GLYPH[item.kind] ?? "file";
  if (item.kind === "answer") {
    return (
      <Row
        glyph={glyph}
        label="Your answer"
        meta={item.text}
        selected={selected}
        onOpen={onOpen}
        warning
      />
    );
  }
  if (item.path) {
    return (
      <Row glyph={glyph} label={item.name} meta={item.path} selected={selected} onOpen={onOpen} />
    );
  }
  if (item.url) {
    return <LinkRow glyph={glyph} label={item.name} meta="Read live" href={item.url} />;
  }
  return (
    <li className="flex min-w-0 items-center gap-2 px-3 py-1.5">
      <Tile glyph={glyph} />
      <RowText label={item.name} meta={null} />
    </li>
  );
}

const MARK: Record<
  Exclude<ExpectedMark, null>,
  { glyph: Glyph | null; words: string; tone: string }
> = {
  holds: { glyph: "check", words: "holds", tone: "bg-success text-success" },
  fails: { glyph: "close", words: "does not hold", tone: "bg-danger text-danger" },
  unknown: { glyph: null, words: "not yet", tone: "bg-neutral text-subtle" },
};

function Mark({ mark }: { mark: ExpectedMark }) {
  if (mark === null) return <span aria-hidden="true" className="size-4 shrink-0" />;
  const { glyph, words, tone } = MARK[mark];
  return (
    <span
      className={cx("mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full", tone)}
    >
      {glyph ? (
        <Icon glyph={glyph} size="small" />
      ) : (
        <span aria-hidden="true" className="size-2 rounded-full border border-current" />
      )}
      <span className="sr-only">{words}</span>
    </span>
  );
}
