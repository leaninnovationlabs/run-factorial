/** The E2B template row. The template is not a credential, which is why it is the one value
 *  shown; it is picked from the team's own builds. */

import { useState } from "react";
import { useRuntimeTemplates, useUpdateRuntime } from "../../api/queries";
import type { Runtime } from "../../api/types/runtimes";
import { Button, Code, ErrorMessage, FormFooter, Icon, Select, showFlag } from "../ui";
import { Row, SetLozenge } from "./CredentialRows";
import {
  buildVerdict,
  defaultBuild,
  E2B_CREDENTIAL,
  recentBuilds,
  smokeKeyOf,
  templateOf,
  templateOptions,
  usableBuild,
} from "./runtimes";

/** The build an E2B runtime boots. Chosen from the ready builds of the team the runtime's key
 *  names, and only once it holds one: a template is private to the team that built it. Not a
 *  secret, so the row shows it. */
export function TemplateRow({ runtime }: { runtime: Runtime }) {
  const current = templateOf(runtime.details);
  const keyed = runtime.credential_names.includes(E2B_CREDENTIAL);
  const [editing, setEditing] = useState(false);
  const choosing = keyed && (current === "" || editing);

  return (
    <Row
      title="Sandbox template"
      status={<SetLozenge set={current !== ""} />}
      meta={
        current ? (
          <Code>{current}</Code>
        ) : keyed ? (
          "Choose one of this team's builds."
        ) : (
          "Chosen from the team's builds once its sandbox API key is stored."
        )
      }
      actions={
        keyed &&
        current &&
        !editing && (
          <Button spacing="compact" onClick={() => setEditing(true)}>
            Change
          </Button>
        )
      }
    >
      {choosing ? (
        <TemplatePicker
          runtime={runtime}
          current={current}
          onCancel={current ? () => setEditing(false) : undefined}
          onSaved={() => setEditing(false)}
        />
      ) : (
        keyed && current !== "" && <BuildVerdict runtime={runtime} />
      )}
    </Row>
  );
}

/** The worker refuses a build that has not passed the session smoke (decision 25), so the row
 *  says so before a ticket blocks on it. The verdict comes from the team's build list, which
 *  the picker reads too. */
function BuildVerdict({ runtime }: { runtime: Runtime }) {
  const pin = templateOf(runtime.details);
  const builds = useRuntimeTemplates(runtime.id, { enabled: true });
  const verdict = buildVerdict(builds.data, pin);
  if (verdict === null || verdict === "passed") return null;
  return (
    <p className="flex items-start gap-1 text-body-sm text-warning">
      <Icon glyph="status-warning" size="small" className="mt-0.5" />
      {verdict === "unlisted" ? (
        <span>
          This template isn&apos;t among the team&apos;s builds, so no run can start on it. Choose
          another build.
        </span>
      ) : verdict === "other_cli" ? (
        <span>
          This template is built for the other CLI, so no run can start on it. Choose a build under
          Ready.
        </span>
      ) : (
        <span>
          This template hasn&apos;t passed the interactive test, so no run can start on it. Choose a
          build under Ready, or test it:{" "}
          <Code>
            E2B_API_KEY=YOUR_E2B_KEY {smokeKeyOf(runtime.type)}=YOUR_MODEL_KEY uv run python -m
            orchestrator.e2b_template --interactive-smoke {pin}
          </Code>{" "}
          or, from the image:{" "}
          <Code>
            docker exec -it -e E2B_API_KEY -e {smokeKeyOf(runtime.type)} factorial python -m
            orchestrator.e2b_template --interactive-smoke {pin}
          </Code>
        </span>
      )}
    </p>
  );
}

/** Under a template picker: the older builds E2B still lists, behind one click. */
export function OlderBuildsToggle({
  hidden,
  showing,
  onToggle,
}: {
  hidden: number;
  showing: boolean;
  onToggle: () => void;
}) {
  if (hidden === 0) return null;
  return (
    <Button appearance="link" spacing="compact" aria-expanded={showing} onClick={onToggle}>
      {showing ? "Hide older builds" : `Show older builds (${hidden})`}
    </Button>
  );
}

function TemplatePicker({
  runtime,
  current,
  onCancel,
  onSaved,
}: {
  runtime: Runtime;
  current: string;
  onCancel?: () => void;
  onSaved: () => void;
}) {
  const builds = useRuntimeTemplates(runtime.id, { enabled: true });
  const update = useUpdateRuntime(runtime.id);
  const listed = builds.data ?? [];
  const [picked, setPicked] = useState<string | null>(null);
  const [older, setOlder] = useState(false);
  // A pick a refetch no longer lists falls back, so Save never writes a build the team lost.
  const kept = listed.some((build) => build.pin === picked) ? picked : null;
  const choice = kept ?? defaultBuild(listed, current)?.pin ?? current;

  if (builds.isPending) {
    return <p className="text-body-sm text-subtle">Loading this team's builds…</p>;
  }
  if (builds.error) {
    return <ErrorMessage error={builds.error} onRetry={() => builds.refetch()} />;
  }
  if (listed.length === 0) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-neutral p-3">
        <p className="text-body-sm text-subtle">
          This team has no ready builds. Build them with its key:{" "}
          <Code>E2B_API_KEY=YOUR_E2B_KEY make e2b-template</Code> or, from the image:{" "}
          <Code>
            docker exec -it -e E2B_API_KEY -e ANTHROPIC_API_KEY factorial python -m
            orchestrator.e2b_template claude
          </Code>{" "}
          (codex: <Code>-e OPENAI_API_KEY</Code> and <Code>codex</Code>)
        </p>
        <Button spacing="compact" isLoading={builds.isFetching} onClick={() => builds.refetch()}>
          Look again
        </Button>
      </div>
    );
  }
  const noneReady = !listed.some(usableBuild);
  const recent = recentBuilds(listed, [current, choice]);
  return (
    <form
      className="space-y-2"
      onSubmit={(event) => {
        event.preventDefault();
        update.mutate(
          { details: { ...runtime.details, template: choice } },
          {
            onSuccess: () => {
              onSaved();
              showFlag({ appearance: "success", title: "Saved the template" });
            },
          },
        );
      }}
    >
      <Select
        id="field-template"
        label="Template build"
        labelHidden
        width="full"
        value={choice}
        onChange={(event) => setPicked(event.target.value)}
        options={[
          // The current pin when the team no longer lists it, or a prompt when there is none.
          ...(listed.some((build) => build.pin === choice)
            ? []
            : [
                {
                  value: choice,
                  label: choice
                    ? `${choice} (current, not among the team's builds)`
                    : "Choose a build",
                  isDisabled: true,
                },
              ]),
          ...templateOptions(older ? listed : recent, current),
        ]}
      />
      <OlderBuildsToggle
        hidden={listed.length - recent.length}
        showing={older}
        onToggle={() => setOlder((now) => !now)}
      />
      {noneReady && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-neutral p-3">
          <p className="text-body-sm text-subtle">
            None of this team&apos;s builds is ready: a build is ready once it passes the
            interactive test for this runtime&apos;s CLI. Test one with its pin:{" "}
            <Code>
              E2B_API_KEY=YOUR_E2B_KEY {smokeKeyOf(runtime.type)}=YOUR_MODEL_KEY uv run python -m
              orchestrator.e2b_template --interactive-smoke PIN
            </Code>
          </p>
          <Button spacing="compact" isLoading={builds.isFetching} onClick={() => builds.refetch()}>
            Look again
          </Button>
        </div>
      )}
      <ErrorMessage error={update.error} />
      <FormFooter>
        {onCancel && <Button onClick={onCancel}>Cancel</Button>}
        <Button
          type="submit"
          appearance="primary"
          isLoading={update.isPending}
          isDisabled={choice === current || !listed.some((b) => b.pin === choice && usableBuild(b))}
        >
          Save template
        </Button>
      </FormFooter>
    </form>
  );
}
