/**
 * What the operator permits this project (tech-stack decision 25, design.md §7.5): the E2B
 * runtimes it may name, the extra hosts its sandboxes may reach, and the MCP servers it may run.
 * The repo's `.factorial/` selects; these permit. They are operator state in `project.settings`,
 * and the repo can never write them — which is why they are set here and not read from the repo.
 *
 * Every change saves on its own, with an Undo: a list with a Save button left a ticked box that
 * might or might not be permitted yet. A change is sent as what changed and applied on the server
 * (`PATCH /projects/{id}/permits`), so a save built from a stale page cannot drop another, and an
 * Undo is the reverse change rather than an old copy of the settings.
 *
 * A reader without `projects:manage` sees every permit and changes none. The runtimes themselves
 * are listed only for one who holds `runtimes:manage`; anyone else sees the permitted slugs alone.
 */

import { useState } from "react";
import { useCan } from "../../api/organizationQueries";
import { useChangePermits, useRuntimes } from "../../api/queries";
import type { ReadinessItem } from "../../api/types/config";
import type { ProjectDetail } from "../../api/types/projects";
import type { ListChange, PermitsChange } from "../../api/types/requests";
import type { Runtime } from "../../api/types/runtimes";
import { DOCS } from "../../docs";
import { NO_VALUE, plural } from "../../format";
import { unpermitted } from "../process/commitGate";
import { isolationOf, RUNTIME_TYPE_LABELS } from "../runtimes/runtimes";
import {
  Button,
  Checkbox,
  Code,
  CodeBlock,
  DataTable,
  DropdownMenu,
  ErrorMessage,
  Icon,
  IconButton,
  type MenuEntry,
  showFlag,
  Tag,
  TagGroup,
  TextField,
} from "../ui";
import { isWorse, READINESS, readinessOf } from "./readiness";

export const RUNTIME_ALLOWLIST = "runtime_allowlist";
export const EGRESS_ALLOWLIST = "egress_allowlist";
const MCP_ALLOWLIST = "mcp_allowlist";

//: The server's rule (`runtime_policy._HOST`), so a bad host is flagged as it is typed rather
//: than by a 422 after it is sent. The server still decides.
const HOST = /^(\*\.)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?$/;

export function listSetting(settings: Record<string, unknown>, key: string): string[] {
  const value = settings[key];
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

/** Whether `entry` lets a run reach `host`: the server's rule (`runtime_policy.egress_covers`). */
function covers(entry: string, host: string): boolean {
  return host === entry || (entry.startsWith("*.") && host.endsWith(entry.slice(1)));
}

/** Why `typed` cannot join the project's list, which holds `hosts` (the row being edited left
 *  out), or undefined when it can. */
function hostProblem(project: ProjectDetail, hosts: string[], typed: string): string | undefined {
  if (!HOST.test(typed)) {
    return "Enter a host such as api.example.com or *.example.com. Addresses and ranges are refused.";
  }
  if (project.allowed_egress.some((entry) => covers(entry, typed))) {
    return "Always reachable for every project.";
  }
  if (project.always_egress.some((row) => covers(row.host, typed))) {
    return "A sandbox run always reaches this host.";
  }
  return hosts.includes(typed) ? "Already permitted." : undefined;
}

/** The server's cap (`runtime_policy.EGRESS_NOTE_MAX`). */
const NOTE_MAX = 80;

function noteProblem(note: string): string | undefined {
  return note.trim().length > NOTE_MAX ? `Keep the note to ${NOTE_MAX} characters.` : undefined;
}

/** The note change that leaves `host` with `note`, an empty note deleting it. */
function noteChange(host: string, note: string): PermitsChange["egress_notes"] {
  return note ? { set: { [host]: note } } : { remove: [host] };
}

/** Every host a header secret may name: the project's own first, then the deployment's. */
export function egressHostsOf(project: ProjectDetail): string[] {
  return [
    ...new Set([...listSetting(project.settings, EGRESS_ALLOWLIST), ...project.allowed_egress]),
  ];
}

/** The Add menu's entries other than "Another host": defaults not on the list, then common hosts. */
export function egressOffers(project: ProjectDetail) {
  const hosts = listSetting(project.settings, EGRESS_ALLOWLIST);
  const missingDefaults = project.default_egress.filter((host) => !hosts.includes(host));
  const catalog = project.egress_menu
    .map((entry) => ({
      ...entry,
      hosts: entry.hosts.filter((host) => !hosts.includes(host)),
    }))
    .filter((entry) => entry.hosts.length > 0);
  return { missingDefaults, catalog };
}

function reversed(change: PermitsChange): PermitsChange {
  const flip = (list?: ListChange) => list && { add: list.remove, remove: list.add };
  return {
    runtime_allowlist: flip(change.runtime_allowlist),
    egress_allowlist: flip(change.egress_allowlist),
  };
}

/** Apply one permit change; its confirmation's Undo applies the reverse. Shared with the
 *  runtime row's one-click permit, so both save the same way. */
export function usePermitChange(projectId: number) {
  const mutation = useChangePermits(projectId);
  // `undo` for a change that drops a note, which its reverse cannot bring back.
  const apply = (
    change: PermitsChange,
    title: string,
    description?: string,
    undo: PermitsChange = reversed(change),
  ) =>
    mutation.mutate(change, {
      onSuccess: () =>
        showFlag({
          appearance: "success",
          title,
          description,
          actions: [{ text: "Undo", onClick: () => mutation.mutate(undo) }],
        }),
    });
  return { apply, isPending: mutation.isPending, error: mutation.error };
}

/** Lanes by the runtime slug they name, off the project's own runtime readiness rows. */
function lanesBySlug(project: ProjectDetail): Map<string, string[]> {
  const lanes = new Map<string, string[]>();
  for (const row of project.readiness) {
    if (row.key !== "runtime" || !row.runtime_slug || !row.process) continue;
    lanes.set(row.runtime_slug, [...(lanes.get(row.runtime_slug) ?? []), row.process]);
  }
  return lanes;
}

/** The section's header line: what is permitted, and a warning when a lane names an E2B runtime
 *  this project does not permit — the runtime row's refusal, seen from this side. `runtimes` is
 *  null for a reader who may not list them. */
export function permitsStatus(
  project: ProjectDetail,
  runtimes: Runtime[] | null | undefined,
): { state: ReadinessItem["state"]; summary: string } {
  // Which permitted slugs are E2B, and which lanes need one, is unknowable without the runtimes.
  if (runtimes === undefined) return { state: "unknown", summary: "Loading the runtimes…" };
  const allowed = listSetting(project.settings, RUNTIME_ALLOWLIST);
  const hosts = listSetting(project.settings, EGRESS_ALLOWLIST);
  const unpermittedSlugs =
    runtimes === null ? [] : unpermitted([...lanesBySlug(project).keys()], runtimes, allowed);
  if (unpermittedSlugs.length > 0) {
    return {
      state: "warn",
      summary: `${unpermittedSlugs.join(", ")} ${
        unpermittedSlugs.length === 1 ? "is used by a process" : "are used by processes"
      } but not permitted`,
    };
  }
  const parts = [
    allowed.length === 0
      ? "No cloud sandbox runtime"
      : plural(allowed.length, "cloud sandbox runtime"),
    hosts.length === 0 ? "no extra hosts" : plural(hosts.length, "extra host"),
  ];
  return { state: runtimes === null ? "unknown" : "ok", summary: parts.join(" · ") };
}

/** The Runtime page's state: the worse of its runtime row and the permits, so a runtime that
 *  cannot run and a lane naming one the project does not permit both reach the page's header and
 *  the overview. */
export function runTimeStatus(
  project: ProjectDetail,
  row: ReadinessItem | null,
  runtimes: Runtime[] | null | undefined,
) {
  const permits = permitsStatus(project, runtimes);
  if (row && !isWorse(permits.state, row.state)) {
    return { ...readinessOf(row.key, row.state), summary: row.summary };
  }
  return { ...READINESS[permits.state], summary: permits.summary };
}

function Subsection({
  title,
  note,
  actions,
  children,
}: {
  title: string;
  note: string;
  actions?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-2 px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="flex flex-wrap items-center gap-3">
          <h3 className="text-body-sm font-semibold text-subtle">{title}</h3>
          {actions}
        </div>
        <p className="text-body-sm text-subtlest">{note}</p>
      </div>
      {children}
    </section>
  );
}

export function PermitsBody({ project }: { project: ProjectDetail }) {
  const canManage = useCan("projects:manage");
  const canRuntimes = useCan("runtimes:manage");
  const runtimes = useRuntimes({ enabled: canRuntimes });
  const permits = usePermitChange(project.id);
  const [host, setHost] = useState("");
  const [addNote, setAddNote] = useState("");
  const [typing, setTyping] = useState(false);
  const [edit, setEdit] = useState<{ from: string; host: string; note: string } | null>(null);

  const allowed = listSetting(project.settings, RUNTIME_ALLOWLIST);
  const hosts = listSetting(project.settings, EGRESS_ALLOWLIST);
  const lanes = lanesBySlug(project);
  const e2b = (runtimes.data ?? []).filter((rt) => isolationOf(rt.details) === "e2b");
  // A slug permitted earlier whose runtime was since deleted stays listed, so it can be removed
  // on purpose rather than lingering unseen. Only once the runtimes have loaded: before that,
  // every permitted slug would look deleted.
  const orphaned = runtimes.data
    ? allowed.filter((slug) => !e2b.some((rt) => rt.slug === slug))
    : [];
  const mcp = project.settings[MCP_ALLOWLIST];

  const notes = project.egress_notes ?? {};
  const typed = host.trim().toLowerCase();
  const hostError = typed === "" ? undefined : hostProblem(project, hosts, typed);
  const addNoteError = noteProblem(addNote);

  const editTo = edit ? edit.host.trim().toLowerCase() : "";
  const [editTried, setEditTried] = useState(false);
  const editHostError =
    !edit || editTo === edit.from
      ? undefined
      : editTo === ""
        ? editTried
          ? "Enter a host."
          : undefined
        : hostProblem(
            project,
            hosts.filter((name) => name !== edit.from),
            editTo,
          );
  const editNoteError = edit ? noteProblem(edit.note) : undefined;

  const setRuntime = (slug: string, on: boolean) =>
    permits.apply(
      { runtime_allowlist: on ? { add: [slug] } : { remove: [slug] } },
      on ? `Permitted ${slug}` : `No longer permitting ${slug}`,
    );

  const addHosts = (names: string[], title: string) =>
    permits.apply({ egress_allowlist: { add: names } }, title);

  const addHost = () => {
    if (typed === "" || hostError || addNoteError) return;
    const note = addNote.trim();
    permits.apply(
      {
        egress_allowlist: { add: [typed] },
        ...(note && { egress_notes: noteChange(typed, note) }),
      },
      `Added ${typed}`,
    );
    setHost("");
    setAddNote("");
    setTyping(false);
  };

  const closeEdit = () => {
    setEdit(null);
    setEditTried(false);
  };

  const saveEdit = () => {
    if (!edit) return;
    const { from } = edit;
    const note = edit.note.trim();
    const was = notes[from] ?? "";
    if (editTo === from && note === was) {
      closeEdit();
      return;
    }
    if (editTo === "") setEditTried(true);
    if (editTo === "" || editHostError || editNoteError) return;
    if (editTo === from) {
      permits.apply(
        { egress_notes: noteChange(from, note) },
        `Changed the note on ${from}`,
        undefined,
        { egress_notes: noteChange(from, was) },
      );
    } else {
      permits.apply(
        {
          egress_allowlist: { add: [editTo], remove: [from] },
          ...(note && { egress_notes: noteChange(editTo, note) }),
        },
        `Changed ${from} to ${editTo}`,
        undefined,
        {
          egress_allowlist: { add: [from], remove: [editTo] },
          ...(was && { egress_notes: noteChange(from, was) }),
        },
      );
    }
    closeEdit();
  };

  const editKeys = (event: React.KeyboardEvent) => {
    if (event.key === "Enter") {
      event.preventDefault();
      saveEdit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeEdit();
    }
  };

  const egress = egressOffers(project);
  const addMenu: MenuEntry[] = [
    ...(egress.missingDefaults.length > 0
      ? [
          {
            group: "Defaults not on this list",
            items: egress.missingDefaults.map((name) => ({
              label: name,
              description: project.egress_purposes[name],
              onClick: () => addHosts([name], `Added ${name}`),
            })),
          },
        ]
      : []),
    ...(egress.catalog.length > 0
      ? [
          {
            group: "Common hosts",
            items: egress.catalog.map((entry) => ({
              label: entry.label,
              description: entry.hosts.join(", "),
              onClick: () => addHosts(entry.hosts, `Added ${entry.hosts.join(", ")}`),
            })),
          },
        ]
      : []),
    { label: "Another host", onClick: () => setTyping(true) },
  ];

  const removeHost = (name: string) =>
    permits.apply({ egress_allowlist: { remove: [name] } }, `Removed ${name}`, undefined, {
      egress_allowlist: { add: [name] },
      ...(notes[name] && { egress_notes: noteChange(name, notes[name]) }),
    });

  return (
    <div className="divide-y divide-default">
      <p className="px-4 py-3 text-body text-subtle">
        The repository names a runtime in <Code>.factorial/</Code>. A cloud sandbox runs only once
        it is permitted here.
      </p>

      <Subsection title="Cloud sandbox runtimes" note="Host runtimes need no permit">
        {!canRuntimes ? (
          allowed.length === 0 ? (
            <p className="text-body-sm text-subtle">None permitted.</p>
          ) : (
            <TagGroup label="Permitted cloud sandbox runtimes">
              {allowed.map((slug) => (
                <Tag key={slug}>{slug}</Tag>
              ))}
            </TagGroup>
          )
        ) : runtimes.isPending ? (
          <p className="text-body-sm text-subtle">Loading the runtimes…</p>
        ) : runtimes.error ? (
          <ErrorMessage error={runtimes.error} />
        ) : e2b.length === 0 && orphaned.length === 0 ? (
          <p className="text-body-sm text-subtle">
            No runtime runs in a cloud sandbox yet. Create one on the Runtimes page to permit it
            here.
          </p>
        ) : (
          <ul className="space-y-1.5">
            {e2b.map((rt) => {
              const usedBy = lanes.get(rt.slug) ?? [];
              const needed = usedBy.length > 0 && !allowed.includes(rt.slug);
              return (
                <li key={rt.slug} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <Checkbox
                    label={rt.slug}
                    isChecked={allowed.includes(rt.slug)}
                    isDisabled={!canManage || permits.isPending}
                    onChange={(on) => setRuntime(rt.slug, on)}
                  />
                  <span className="text-body-sm text-subtle">{RUNTIME_TYPE_LABELS[rt.type]}</span>
                  <span className="inline-flex items-center gap-1 text-body-sm text-subtlest">
                    {needed && (
                      <Icon
                        glyph="status-warning"
                        label="Used by a process but not permitted"
                        className="text-icon-warning"
                      />
                    )}
                    {usedBy.length > 0 ? (
                      <>
                        used by{" "}
                        {usedBy.map((lane) => (
                          <Code key={lane}>{lane}</Code>
                        ))}
                      </>
                    ) : (
                      "not used"
                    )}
                  </span>
                </li>
              );
            })}
            {orphaned.map((slug) => (
              <li key={slug} className="flex flex-wrap items-center gap-x-3">
                <Checkbox
                  label={slug}
                  isChecked
                  isDisabled={!canManage || permits.isPending}
                  onChange={(on) => setRuntime(slug, on)}
                />
                <span className="text-body-sm text-subtlest">no longer exists</span>
              </li>
            ))}
          </ul>
        )}
      </Subsection>

      <Subsection
        title="Egress hosts"
        note="What a cloud sandbox run may reach"
        actions={
          canManage && (
            <div className="flex flex-wrap items-center gap-2">
              <DropdownMenu
                placement="bottom-start"
                trigger={{ label: "Add host", icon: "plus" }}
                items={addMenu}
              />
              {egress.missingDefaults.length > 0 && (
                <Button
                  appearance="default"
                  isDisabled={permits.isPending}
                  onClick={() =>
                    addHosts(
                      egress.missingDefaults,
                      `Restored ${plural(egress.missingDefaults.length, "default host")}`,
                    )
                  }
                >
                  Add defaults ({egress.missingDefaults.length})
                </Button>
              )}
            </div>
          )
        }
      >
        {hosts.length === 0 &&
        project.always_egress.length === 0 &&
        project.allowed_egress.length === 0 ? (
          <p className="text-body-sm text-subtle">None added.</p>
        ) : (
          <DataTable
            label="Permitted egress hosts"
            head={[
              { key: "host", content: "Host" },
              { key: "purpose", content: "For" },
              { key: "source", content: "Source" },
              ...(canManage
                ? [{ key: "remove" as const, content: "", align: "end" as const }]
                : []),
            ]}
            rows={[
              ...project.always_egress.map((row) => ({
                host: row.host,
                purpose: row.purpose as string | undefined,
                source: row.when_used ? "When used" : "Always",
              })),
              ...project.allowed_egress.map((name) => ({
                host: name,
                purpose: undefined,
                source: "Deployment",
              })),
              ...hosts.map((name) => ({
                host: name,
                purpose: notes[name],
                source: project.default_egress.includes(name) ? "Default" : "Added",
              })),
            ]}
            rowKey={(row) => `${row.source}:${row.host}`}
            cells={({ host: name, purpose, source }) => {
              const editable = canManage && (source === "Default" || source === "Added");
              if (editable && edit?.from === name) {
                return {
                  host: (
                    <TextField
                      label="Host"
                      labelHidden
                      autoFocus
                      spacing="compact"
                      isMonospaced
                      value={edit.host}
                      onChange={(event) => setEdit({ ...edit, host: event.target.value })}
                      onKeyDown={editKeys}
                      errorMessage={editHostError}
                    />
                  ),
                  purpose: (
                    <TextField
                      label="For"
                      labelHidden
                      spacing="compact"
                      maxLength={NOTE_MAX}
                      value={edit.note}
                      placeholder={project.egress_purposes[editTo] ?? ""}
                      onChange={(event) => setEdit({ ...edit, note: event.target.value })}
                      onKeyDown={editKeys}
                      errorMessage={editNoteError}
                    />
                  ),
                  source,
                  remove: (
                    <span className="inline-flex gap-1">
                      <Button spacing="compact" isDisabled={permits.isPending} onClick={saveEdit}>
                        Save
                      </Button>
                      <Button appearance="ghost" spacing="compact" onClick={() => closeEdit()}>
                        Cancel
                      </Button>
                    </span>
                  ),
                };
              }
              return {
                host: <span className="font-mono">{name}</span>,
                purpose: purpose ?? project.egress_purposes[name] ?? NO_VALUE,
                source,
                remove: editable && (
                  <span className="inline-flex gap-1">
                    <IconButton
                      icon="edit"
                      label={`Edit ${name}`}
                      spacing="compact"
                      onClick={() => setEdit({ from: name, host: name, note: notes[name] ?? "" })}
                    />
                    <IconButton
                      icon="trash"
                      label={`Remove ${name}`}
                      spacing="compact"
                      onClick={() => removeHost(name)}
                    />
                  </span>
                ),
              };
            }}
            emptyView={null}
          />
        )}
        {canManage && typing && (
          <form
            className="flex items-start gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              addHost();
            }}
          >
            <div className="min-w-0 max-w-sm flex-1">
              <TextField
                label="Add a host"
                labelHidden
                autoFocus
                value={host}
                onChange={(event) => setHost(event.target.value)}
                placeholder="Add a host, such as api.example.com"
                errorMessage={hostError}
              />
            </div>
            <div className="min-w-0 max-w-xs flex-1">
              <TextField
                label="Note for the new host"
                labelHidden
                maxLength={NOTE_MAX}
                value={addNote}
                onChange={(event) => setAddNote(event.target.value)}
                placeholder={`For (optional)${
                  project.egress_purposes[typed] ? `: ${project.egress_purposes[typed]}` : ""
                }`}
                errorMessage={addNoteError}
              />
            </div>
            <Button
              type="submit"
              isDisabled={typed === "" || !!hostError || !!addNoteError || permits.isPending}
            >
              Add
            </Button>
            <Button
              appearance="ghost"
              onClick={() => {
                setTyping(false);
                setHost("");
                setAddNote("");
              }}
            >
              Cancel
            </Button>
          </form>
        )}
      </Subsection>

      <Subsection title="MCP servers" note="Read-only here">
        {Array.isArray(mcp) && mcp.length > 0 ? (
          <CodeBlock text={JSON.stringify(mcp, null, 2)} label="The project's MCP allowlist" />
        ) : (
          <p className="text-body-sm text-subtle">
            No MCP servers are permitted. Add them through the API. See{" "}
            <a
              href={`${DOCS}/mcp-servers/#permit`}
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-2"
            >
              MCP servers
            </a>{" "}
            in the docs.
          </p>
        )}
      </Subsection>

      {permits.error && (
        <div className="px-4 py-3">
          <ErrorMessage error={permits.error} />
        </div>
      )}
    </div>
  );
}
