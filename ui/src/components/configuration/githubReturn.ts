/**
 * The trip to GitHub and back that proves which repositories a person administers. It is a full
 * navigation, so what the form held waits in `sessionStorage` until it returns.
 *
 * Only what the form shows in that mode is kept, and no field that takes a credential: a pasted
 * repository URL may carry one, so a repository is kept as its path or not at all.
 */

import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { inOrganization, useOrg } from "../../org";
import { APP_PREFIX } from "../../prefix";

/** What the API's callback adds to the address it returns to. */
const PARAM = "github_app";
const OUTCOMES = ["connected", "denied", "refused", "failed", "retry"] as const;
export type GitHubOutcome = (typeof OUTCOMES)[number];

const KEY = "sf-ui:github-return";
const KEPT_MS = 30 * 60_000;

export type GitSourceDraft = {
  name: string;
  description: string;
  /** The project a Create press already made. */
  created: number | null;
  repo: string;
  /** The project's own two places as the form knew them, so a move during the trip is seen. Null
   *  before a project exists. */
  places: Places | null;
};

/** A project's code repository, and its ticket source's when it has one. */
export type Places = { code: string; issues: string | null };

type Stored = GitSourceDraft & { org: string; path: string; at: number };

const PATH = /^[\w.-]+\/[\w.-]+$/;
const pathOnly = (repo: string) => (PATH.test(repo) ? repo : "");

function stored(): Stored | null {
  try {
    const found = JSON.parse(window.sessionStorage.getItem(KEY) ?? "null") as Stored | null;
    return found && Date.now() - found.at < KEPT_MS ? found : null;
  } catch {
    return null;
  }
}

/** Also at sign-out: the next person on this tab is not given this one's form. */
export function forgetGitHubReturn(): void {
  try {
    window.sessionStorage.removeItem(KEY);
  } catch {
    // ignored: nothing was stored either
  }
}

/** Leave for GitHub, keeping `draft` for the return. With `install`, GitHub's install page comes
 *  before the sign-in, in the same trip. */
export function leaveForGitHub(
  org: string,
  path: string,
  draft: GitSourceDraft,
  install = false,
): void {
  const kept: Stored = {
    name: draft.name,
    description: draft.description,
    created: draft.created,
    repo: pathOnly(draft.repo),
    places: draft.places,
    org,
    path,
    at: Date.now(),
  };
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify(kept));
  } catch {
    // ignored: the sign-in works without it, and the form opens as it was stored
  }
  const query = new URLSearchParams({ org, next: inOrganization(org, path) });
  if (install) query.set("install", "true");
  window.location.assign(`${APP_PREFIX}/auth/github-app/start?${query}`);
}

export function githubOutcomeOf(search: string): GitHubOutcome | null {
  const value = new URLSearchParams(search).get(PARAM);
  return OUTCOMES.find((each) => each === value) ?? null;
}

/** The form's path, for a return that lost its flow and came back to the app's root. */
export function formToReturnTo(org: string): string | null {
  const found = stored();
  return found && found.org === org ? `${found.path}?${PARAM}=retry` : null;
}

export type GitHubReturn = { outcome: GitHubOutcome | null; draft: GitSourceDraft | null };

/** What the trip that ended on this page brought back, taken once. */
export function useGitHubReturn(): GitHubReturn {
  const org = useOrg();
  const { pathname, search, hash } = useLocation();
  const navigate = useNavigate();
  const [back] = useState<GitHubReturn>(() => {
    const outcome = githubOutcomeOf(search);
    const found = outcome ? stored() : null;
    return { outcome, draft: found?.org === org && found.path === pathname ? found : null };
  });
  useEffect(() => {
    const params = new URLSearchParams(search);
    if (!params.has(PARAM)) return;
    params.delete(PARAM);
    forgetGitHubReturn();
    // So a reload, or the link shared, does not say it again.
    navigate({ pathname, search: params.toString(), hash }, { replace: true });
  }, [pathname, search, hash, navigate]);
  return back;
}

export const OUTCOME_WORDS: Record<Exclude<GitHubOutcome, "connected">, string> = {
  denied: "GitHub was not given permission. Connect to GitHub to try again.",
  refused:
    "Your Factorial sign-in or your role changed while you were on GitHub. Connect to GitHub to try again.",
  failed: "GitHub could not complete the sign-in. Try again in a moment.",
  retry:
    "The GitHub sign-in took too long, or ended in another browser. Connect to GitHub to try again.",
};
