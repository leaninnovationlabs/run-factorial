/**
 * Which tracker user each code-host login is, for a ticket source on a tracker that is not the
 * code host. The processes name people by login; the tracker assigns, and reads back, its own
 * users. Each change is one PATCH against the map as it stands, and a person is found by name,
 * since a tracker user is an id nobody types.
 */

import { useEffect, useId, useState } from "react";
import { useCan } from "../../api/organizationQueries";
import {
  PEOPLE_QUERY_MIN,
  usePatchTrackerUsers,
  useTrackerPeopleSearch,
  useTrackerUsers,
} from "../../api/queries";
import type { ReadinessItem } from "../../api/types/config";
import type { TrackerOut, TrackerUsersChange } from "../../api/types/requests";
import {
  Button,
  Code,
  ErrorMessage,
  Form,
  FormFooter,
  QueryBoundary,
  RadioGroup,
  SkeletonRows,
  TextField,
} from "../ui";
import { FIELD_WIDTH, INTRO } from "./RowMessage";

/** How long typing must pause before a search goes to the tracker. */
const SEARCH_PAUSE_MS = 300;

export function TrackerUsersEditor({
  projectId,
  tracker,
  row,
}: {
  projectId: number;
  tracker: TrackerOut;
  /** The `tracker_users` readiness row: the logins it names as missing are offered. */
  row?: ReadinessItem | null;
}) {
  const users = useTrackerUsers(projectId);
  const patch = usePatchTrackerUsers(projectId);
  const canManage = useCan("projects:manage");
  const change = (body: TrackerUsersChange, onSuccess?: () => void) =>
    patch.mutate(body, { onSuccess });
  return (
    <div className="space-y-4">
      <p className={INTRO}>
        The processes name people by their code-host login. {tracker.name} assigns its own users, so
        each login needs one here.
      </p>
      <ErrorMessage error={patch.error} title="Couldn't change the tracker users" />
      <QueryBoundary
        query={users}
        loading={<SkeletonRows rows={2} columns={2} />}
        errorTitle="Couldn't load the tracker users"
      >
        {({ entries }) =>
          entries.length === 0 ? (
            <p className={INTRO}>No login has a {tracker.name} user yet.</p>
          ) : (
            <ul
              aria-label="Tracker users"
              className="divide-y divide-default rounded-md border border-default"
            >
              {entries.map((entry) => (
                <li key={entry.login} className="flex items-center gap-3 px-3 py-1.5 text-body">
                  <Code>{entry.login}</Code>
                  {/* The tracker's name for the user, or its id when the tracker gave none. */}
                  <span className="min-w-0 flex-1 truncate text-subtle">
                    {entry.name ?? entry.user}
                  </span>
                  {canManage && (
                    <Button
                      spacing="compact"
                      aria-label={`Remove ${entry.login}`}
                      isDisabled={patch.isPending}
                      onClick={() => change({ remove: [entry.login] })}
                    >
                      Remove
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )
        }
      </QueryBoundary>
      {canManage && (
        <AddTrackerUser
          projectId={projectId}
          tracker={tracker}
          missing={row?.missing_logins ?? []}
          isSaving={patch.isPending}
          onAdd={(login, user, onSuccess) => change({ set: { [login]: user } }, onSuccess)}
        />
      )}
    </div>
  );
}

function AddTrackerUser({
  projectId,
  tracker,
  missing,
  isSaving,
  onAdd,
}: {
  projectId: number;
  tracker: TrackerOut;
  missing: string[];
  isSaving: boolean;
  onAdd: (login: string, user: string, onSuccess: () => void) => void;
}) {
  const [login, setLogin] = useState("");
  const [query, setQuery] = useState("");
  const [person, setPerson] = useState("");
  const paused = useDebounced(query, SEARCH_PAUSE_MS).trim();
  const found = useTrackerPeopleSearch(projectId, paused);
  const group = useId();
  const typed = login.trim();
  return (
    <Form
      aria-label="Add a tracker user"
      onSubmit={() =>
        onAdd(typed, person, () => {
          setLogin("");
          setQuery("");
          setPerson("");
        })
      }
      validate={() => typed !== "" && person !== ""}
      className="space-y-3"
    >
      {({ attempted }) => (
        <>
          <TextField
            label="Login"
            className={FIELD_WIDTH.name}
            isRequired
            isMonospaced
            value={login}
            onChange={(event) => setLogin(event.target.value)}
            helperMessage="A login the processes name, as it is on the code host."
            errorMessage={attempted && typed === "" ? "Login is required." : undefined}
          />
          {missing.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-body-sm text-subtle">With no {tracker.name} user:</span>
              {missing.map((each) => (
                <Button
                  key={each}
                  spacing="compact"
                  aria-label={`Use ${each}`}
                  onClick={() => setLogin(each)}
                >
                  {each}
                </Button>
              ))}
            </div>
          )}
          <TextField
            label="Find a person"
            className={FIELD_WIDTH.name}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setPerson("");
            }}
            helperMessage={`Search ${tracker.name} by name: type at least ${PEOPLE_QUERY_MIN} characters.`}
          />
          {paused.length >= PEOPLE_QUERY_MIN && (
            <QueryBoundary
              query={found}
              loading={<SkeletonRows rows={2} columns={1} />}
              errorTitle={`Couldn't search ${tracker.name}`}
            >
              {(people) =>
                people.length === 0 ? (
                  <p className={INTRO}>
                    No one in {tracker.name} matches {paused}.
                  </p>
                ) : (
                  <RadioGroup
                    label="Person"
                    name={group}
                    isRequired
                    options={people.map((each) => ({
                      value: each.id,
                      label: each.name,
                      description: each.id,
                    }))}
                    value={person}
                    onChange={setPerson}
                  />
                )
              }
            </QueryBoundary>
          )}
          {attempted && person === "" && (
            <p className="text-body-sm text-danger">Find a person and choose one.</p>
          )}
          <FormFooter>
            <Button type="submit" isLoading={isSaving}>
              Add
            </Button>
          </FormFooter>
        </>
      )}
    </Form>
  );
}

/** `value` once it has held still for `ms`. */
function useDebounced(value: string, ms: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}
