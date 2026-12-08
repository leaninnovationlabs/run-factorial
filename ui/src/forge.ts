/**
 * Where a project's tickets and code live on the web. Prefer the `forge` payload the API
 * sends; the fallback keeps older payloads working, and reads the host as the API does: a
 * GitHub or GitLab ticket source, else the Git source's `settings.forge`.
 */

import type { TrackerDisplay } from "./api/types/projects";

export interface ForgeHost {
  kind: string;
  origin: string;
  name?: string;
  pull_noun?: string;
  /** The request in words, where `pull_noun` is its abbreviation. */
  pull_name?: string;
  pull_path?: string;
  tree_path?: string;
  commit_path?: string;
}

const GITHUB: Required<ForgeHost> = {
  kind: "github",
  origin: "https://github.com",
  name: "GitHub",
  pull_noun: "PR",
  pull_name: "pull request",
  pull_path: "/pull/{number}",
  tree_path: "/tree/{branch}",
  commit_path: "/commit/{sha}",
};

const GITLAB: Required<ForgeHost> = {
  kind: "gitlab",
  origin: "https://gitlab.com",
  name: "GitLab",
  pull_noun: "MR",
  pull_name: "merge request",
  pull_path: "/-/merge_requests/{number}",
  tree_path: "/-/tree/{branch}",
  commit_path: "/-/commit/{sha}",
};

/** The built-in templates for a payload that predates the API's own. */
function defaults(forge: ForgeHost): Required<ForgeHost> {
  return forge.kind === "gitlab" ? GITLAB : GITHUB;
}

function format(template: string, values: Record<string, string>): string {
  return template.replace(/\{(\w+)\}/g, (_, name: string) => values[name] ?? "");
}

/** An empty `origin` from the API is the forge's public host. */
export function forgeHost(
  source: { kind: string } | null | undefined,
  settings: Record<string, unknown> | undefined,
  display?: ForgeHost | null,
): ForgeHost {
  if (display?.pull_path)
    return display.origin ? display : { ...display, origin: defaults(display).origin };
  const kind =
    source?.kind === "github" || source?.kind === "gitlab" ? source.kind : settings?.forge;
  const base = kind === "gitlab" ? GITLAB : GITHUB;
  const bag = settings?.[base.kind];
  const raw =
    bag !== null && typeof bag === "object" && "base_url" in bag && typeof bag.base_url === "string"
      ? bag.base_url.trim()
      : "";
  return { ...base, origin: (raw || base.origin).replace(/\/$/, "") };
}

export function repoHref(repo: string, forge: ForgeHost): string {
  return `${forge.origin}/${repo}`;
}

/** Where a project's tickets live, as the API's `tracker` payload says it. */
export function trackerHost(project: {
  tracker?: TrackerDisplay | null;
  ticket_source?: { kind: string; external_ref?: string } | null;
  settings?: Record<string, unknown>;
  github_repo?: string;
  forge?: ForgeHost | null;
}): TrackerDisplay | null {
  if (project.tracker) return project.tracker;
  const kind = project.ticket_source?.kind;
  if (kind !== undefined && kind !== "github" && kind !== "gitlab") return null;
  const forge = forgeHost(project.ticket_source, project.settings, project.forge);
  const repo = project.ticket_source?.external_ref || project.github_repo;
  if (!repo) return null;
  const base = `${forge.origin}/${repo}${forge.kind === "gitlab" ? "/-" : ""}/issues`;
  return {
    kind: forge.kind,
    name: forgeName(forge),
    ticket_noun: "issue",
    ticket_url: `${base}/{key}`,
    new_ticket_url: `${base}/new`,
  };
}

/** The ticket's page at its tracker; null where there is no tracker to link to. */
export function ticketHref(key: string, tracker: TrackerDisplay | null | undefined): string | null {
  if (!tracker) return null;
  return format(tracker.ticket_url, { key: encodeURIComponent(key) });
}

export function newTicketHref(tracker: TrackerDisplay | null | undefined): string | null {
  return tracker?.new_ticket_url ?? null;
}

export function pullHref(repo: string, number: string, forge: ForgeHost): string {
  const path = forge.pull_path ?? defaults(forge).pull_path;
  return `${forge.origin}/${repo}${format(path, { number })}`;
}

export function treeHref(repo: string, branchPath: string, forge: ForgeHost): string {
  const path = forge.tree_path ?? defaults(forge).tree_path;
  return `${forge.origin}/${repo}${format(path, { branch: branchPath })}`;
}

export function commitHref(repo: string, sha: string, forge: ForgeHost): string {
  const path = forge.commit_path ?? defaults(forge).commit_path;
  return `${forge.origin}/${repo}${format(path, { sha })}`;
}

/** The word the forge uses for the request a gate waits on. */
export function pullNoun(forge: ForgeHost = GITHUB): string {
  return forge.pull_noun ?? defaults(forge).pull_noun;
}

export function pullName(forge: ForgeHost = GITHUB): string {
  return forge.pull_name ?? defaults(forge).pull_name;
}

export function forgeName(forge: ForgeHost = GITHUB): string {
  return forge.name ?? defaults(forge).name;
}

/** `text` with "pull request" said as the forge says it. For Factorial's own words alone:
 *  what a person or an agent wrote stays as they wrote it. */
export function inForgeTerms(text: string, forge: ForgeHost = GITHUB): string {
  const name = pullName(forge);
  if (name === GITHUB.pull_name) return text;
  return text
    .replaceAll("Pull request", name.charAt(0).toUpperCase() + name.slice(1))
    .replaceAll("pull request", name);
}
