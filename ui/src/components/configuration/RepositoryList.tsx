/** Repositories to pick from: the ones a GitHub sign-in proved, or the ones a credential lists. */

import { type ReactNode, useEffect, useRef, useState } from "react";
import { useRepositorySearch } from "../../api/projectQueries";
import type { RepositorySearch, RepositorySearchIn } from "../../api/types/config";
import { Button, ErrorMessage, Select } from "../ui";

const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

/** The list's own spelling of a repository. */
export const listed = (names: readonly string[], name: string) =>
  names.find((each) => same(each, name));

export function RepositorySelect({
  label,
  names,
  value,
  onChange,
  strict = false,
  isRequired,
  disabled,
  helperMessage,
  errorMessage,
}: {
  label: string;
  names: readonly string[];
  value: string;
  onChange: (name: string) => void;
  /** Nothing off the list may be chosen, so a value that is not on it is drawn as such. */
  strict?: boolean;
  isRequired?: boolean;
  disabled?: boolean;
  helperMessage?: ReactNode;
  errorMessage?: string;
}) {
  const chosen = listed(names, value);
  const missing = strict && value !== "" && !chosen;
  return (
    <Select
      label={label}
      isRequired={isRequired}
      disabled={disabled}
      value={missing ? value : (chosen ?? "")}
      onChange={(event) => onChange(event.target.value)}
      options={[
        { value: "", label: "Choose a repository", isDisabled: true },
        ...(missing ? [{ value, label: `${value} (not on the list)`, isDisabled: true }] : []),
        ...names.map((name) => ({ value: name, label: name })),
      ]}
      helperMessage={helperMessage}
      errorMessage={errorMessage}
    />
  );
}

/** The repository field, as a dropdown of a credential's repositories. A stored credential's list
 *  loads once on its own. A typed one's waits for "List repositories", because a GitHub
 *  Enterprise token typed before its server URL would otherwise be sent to github.com. The typed
 *  field is the fallback: when the list failed, came back empty or cut short, or when the project
 *  needs no credential of its own (`optional`).
 *  Loading changes nothing in the form: only a choice calls `onPick`. */
export function RepositoryPicker({
  label,
  request,
  problem,
  optional = false,
  value,
  onPick,
  field,
}: {
  label: string;
  request: RepositorySearchIn;
  /** What the form still needs before it can ask. */
  problem: string | null;
  /** The project can be saved without a credential, so a missing one leaves the typed field. */
  optional?: boolean;
  /** The repository the field holds, as a path. */
  value: string;
  onPick: (name: string) => void;
  /** The typed field. */
  field: ReactNode;
}) {
  const search = useRepositorySearch();
  const asked = JSON.stringify(request);
  const stored = "project_id" in request && request.project_id !== undefined;
  const [answer, setAnswer] = useState<{ asked: string; data: RepositorySearch } | null>(null);
  const [failed, setFailed] = useState<{ asked: string; error: unknown } | null>(null);
  // Once per credential, whatever re-renders: the search counts against the API's rate limit.
  const autoLoaded = useRef<string | null>(null);
  const load = () => {
    search.mutate(request, {
      onSuccess: (data) => setAnswer({ asked, data }),
      onError: (error) => setFailed({ asked, error }),
    });
  };
  useEffect(() => {
    if (stored && problem === null && autoLoaded.current !== asked) {
      autoLoaded.current = asked;
      load();
    }
  });
  const data = answer?.asked === asked ? answer.data : undefined;
  const error = failed?.asked === asked && !data ? failed.error : null;
  const names = data?.repositories.map((each) => each.full_name) ?? [];
  const listed = data !== undefined && names.length > 0 && !data.truncated;
  if (listed) {
    return (
      <div data-repository-picker>
        <RepositorySelect label={label} names={names} value={value} onChange={onPick} strict />
      </div>
    );
  }
  if (data === undefined && error === null && !(optional && problem !== null)) {
    const waiting = problem === null && (stored || search.isPending);
    const why =
      problem ?? (waiting ? "Loading repositories…" : "List the repositories to choose one.");
    // A saved repository stays in view while there is no list to choose it from.
    return (
      <div className="space-y-2" data-repository-picker>
        <Select
          label={label}
          disabled
          value={value}
          onChange={() => undefined}
          options={[{ value, label: value || why }]}
          helperMessage={value ? why : undefined}
        />
        {problem === null && !stored && (
          <Button type="button" spacing="compact" isLoading={search.isPending} onClick={load}>
            List repositories
          </Button>
        )}
      </div>
    );
  }
  return (
    <div className="space-y-2" data-repository-picker>
      {field}
      <div className="space-y-2" data-load-repositories>
        <p role="status" className="text-body-sm text-subtle">
          {data
            ? names.length === 0
              ? "This connection reaches no repository. Type it instead."
              : `Only ${names.length} repositories are listed, and there are more. Type it instead.`
            : ""}
        </p>
        <ErrorMessage error={error} title="Couldn't load the repositories">
          Type the repository instead.
        </ErrorMessage>
        {problem === null && (data !== undefined || error !== null) && (
          <Button type="button" spacing="compact" isLoading={search.isPending} onClick={load}>
            Try again
          </Button>
        )}
      </div>
    </div>
  );
}
