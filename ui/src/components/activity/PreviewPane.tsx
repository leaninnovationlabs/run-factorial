/**
 * A run's live preview, and the form that sends an attempt back for changes while its review gate
 * is deciding it. The preview frames the first published URL with a link for each other service,
 * with Start and Stop when the run's own sandbox serves it (decision 54); on the latest attempt it
 * starts by itself the first time its tab opens, warns before an idle close with Keep running, and
 * offers Restart. A page that loads is not evidence that the step worked, so the run's status is
 * the caller's to show.
 *
 * The frame allows scripts, same-origin and forms. That is only safe because the API refuses a
 * URL on the dashboard's own origin (`events/previews.py`, design.md §7.9). No referrer is sent,
 * nothing of the dashboard's is forwarded, and nothing here probes the page: a site that refuses
 * framing or asks for a sign-in still opens in a new tab.
 */

import { useEffect, useRef, useState } from "react";
import { newIdempotencyKey } from "../../api/idempotency";
import { usePreviewAction, useRequestChanges, useRunPreview } from "../../api/queries";
import type { StepRun } from "../../api/types/tickets";
import { type ForgeHost, forgeName, pullName } from "../../forge";
import { shortSha } from "../../format";
import { useNow } from "../../useNow";
import {
  Button,
  Code,
  EmptyState,
  ErrorMessage,
  Form,
  LinkButton,
  SectionMessage,
  Spinner,
  TextArea,
} from "../ui";
import { hasEnded } from "./runs";
import { asSentence, changesRefused, previewStop } from "./words";

/** What the frame may do. Top navigation, downloads, popups and modal dialogs stay out: a
 *  preview must not take the dashboard's tab somewhere else or draw over it (design.md §7.9). */
const SANDBOX = "allow-scripts allow-same-origin allow-forms";

/** The API's own limit (`api/schemas/tickets.py::ChangeRequestIn`). */
const MAX_FEEDBACK = 8000;

/** How long before an idle close the pane warns, and offers Keep running. */
const WARN_MS = 5 * 60_000;

/**
 * A run's live preview on its own, for the workspace's Live preview tab: it mounts only while
 * that tab is open, so on the latest attempt opening the tab is what starts the preview.
 */
export function LivePreviewTab({
  run,
  forge,
  autoStart,
}: {
  run: StepRun;
  forge: ForgeHost;
  autoStart: boolean;
}) {
  const preview = useRunPreview(run.id);
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <LivePreview
        preview={preview}
        run={run}
        step={run.step_name}
        autoStart={autoStart}
        forge={forge}
      />
    </div>
  );
}

function LivePreview({
  preview,
  run,
  step,
  autoStart,
  forge,
}: {
  /** The pane's own query: a second observer mounting later would refetch on mount. */
  preview: ReturnType<typeof useRunPreview>;
  run: StepRun;
  step: string;
  forge: ForgeHost;
  /** The step's latest attempt: showing it starts its preview without a click. */
  autoStart: boolean;
}) {
  const action = usePreviewAction(run.id);
  const [reloads, setReloads] = useState(0);
  const data = preview.data;

  // Decided once per mount, on the first answer: a Stop, an idle close or a renewal seen later
  // is not overruled, and a start the cap refuses is not asked again.
  const decided = useRef(false);
  useEffect(() => {
    if (!autoStart || decided.current || !data) return;
    decided.current = true;
    if (!data.served_by_runtime || !data.startable || data.renewing) return;
    if (data.status !== "none" && data.status !== "stopped") return;
    action.start.mutate();
  }, [autoStart, data, action.start]);

  const now = useNow(15_000, true);
  const stopsAt = data?.stops_at ? new Date(data.stops_at) : null;
  const stoppingSoon =
    data?.status === "ready" && stopsAt !== null && stopsAt.getTime() - now <= WARN_MS;

  if (preview.isPending) return <Spinner label="Checking for a preview" />;
  if (preview.error && !preview.data) {
    return (
      <ErrorMessage
        error={preview.error}
        title="Couldn't check for a preview"
        onRetry={() => preview.refetch()}
        className="m-4"
      />
    );
  }
  const [framed, ...others] = data?.urls ?? [];
  const awake = data?.status === "starting" || data?.status === "ready";

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 border-b border-default px-4 py-2">
        <span className="min-w-0 flex-1 truncate font-mono text-body-sm text-subtle">
          {framed?.url ?? "No preview published"}
        </span>
        {framed && (
          <>
            <Button
              spacing="compact"
              iconBefore="refresh"
              onClick={() => setReloads((count) => count + 1)}
            >
              Reload
            </Button>
            {/* `LinkButton` opens with `rel="noreferrer"`, which implies `noopener`. */}
            <LinkButton href={framed.url} spacing="compact">
              Open in new tab
            </LinkButton>
          </>
        )}
        {others.map((link) => (
          <LinkButton key={link.url} href={link.url} spacing="compact">
            Open {link.service ?? "link"}
          </LinkButton>
        ))}
        {data?.served_by_runtime && data.startable && (
          <Button
            appearance="primary"
            spacing="compact"
            isLoading={action.start.isPending}
            onClick={() => action.start.mutate()}
          >
            Start preview
          </Button>
        )}
        {data?.restartable && (
          <Button
            spacing="compact"
            isLoading={action.restart.isPending}
            onClick={() => action.restart.mutate()}
          >
            Restart
          </Button>
        )}
        {data?.served_by_runtime && awake && (
          <Button
            spacing="compact"
            isLoading={action.stop.isPending}
            onClick={() => action.stop.mutate()}
          >
            Stop preview
          </Button>
        )}
      </div>
      {/* The last answer stays framed through a failed poll; this only says it may be stale. */}
      <ErrorMessage
        error={preview.error}
        title="Couldn't check for a newer preview"
        className="m-4"
      />
      <ErrorMessage
        error={action.start.error ?? action.restart.error ?? action.keep.error ?? action.stop.error}
        title="Couldn't send the request"
        className="m-4"
      />
      {stoppingSoon && stopsAt && (
        <SectionMessage
          appearance="warning"
          title={`Stopping at ${stopsAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`}
          actions={[{ text: "Keep running", onClick: () => action.keep.mutate() }]}
          className="m-4"
        >
          The preview stops then because nobody is using it. Press Keep running to keep it on, or
          start it again later.
        </SectionMessage>
      )}
      {data?.beside_session && data.status === "ready" && (
        <SectionMessage appearance="information" title="The agent is still working" className="m-4">
          Until it finishes, the app can't call outside services. The page works as normal in your
          browser.
        </SectionMessage>
      )}
      {data?.status === "ready" && data.uncommitted && (
        <SectionMessage
          appearance="warning"
          title="The sandbox has uncommitted changes"
          className="m-4"
        >
          This preview can show files that are not in the {pullName(forge)}
          {data.head_sha && (
            <>
              {" "}
              (sandbox at <Code>{shortSha(data.head_sha)}</Code>)
            </>
          )}
          . The {pullName(forge)}'s diff is what merges.
        </SectionMessage>
      )}
      {data?.status === "failed" && data.reason && (
        <SectionMessage appearance="warning" title="The preview couldn't start" className="m-4">
          {data.code === "no_hours" || data.code === "no_plan" ? (
            asSentence(data.reason)
          ) : (
            <>
              {data.restartable
                ? "Press Restart to try again."
                : data.startable
                  ? "Press Start preview to try again."
                  : null}
              <details className="mt-2">
                <summary className="cursor-pointer text-body-sm">Details</summary>
                <pre className="mt-1 whitespace-pre-wrap font-mono text-body-sm">{data.reason}</pre>
              </details>
            </>
          )}
        </SectionMessage>
      )}
      {framed ? (
        <iframe
          key={`${framed.url}-${reloads}`}
          src={framed.url}
          title={`${step} preview, attempt ${run.attempt}`}
          sandbox={SANDBOX}
          referrerPolicy="no-referrer"
          className="min-h-0 w-full flex-1 border-0"
        />
      ) : data?.renewing ? (
        <Spinner label="Restarting the preview" />
      ) : data?.status === "starting" ? (
        <Spinner label="Starting the preview" />
      ) : data?.served_by_runtime ? (
        <EmptyState
          headingLevel={3}
          header="The preview is not running"
          description={
            data.unavailable ??
            (data.status === "stopped" && data.reason === "idle" ? (
              "Stopped after it sat idle. Start it again when you need it."
            ) : data.status === "stopped" && data.reason ? (
              previewStop(data.reason).said
            ) : (
              <>
                Start it to serve attempt {run.attempt} of <Code>{step}</Code> from its sandbox.
              </>
            ))
          }
        />
      ) : hasEnded(run) ? (
        <EmptyState
          headingLevel={3}
          header="No preview"
          description={`Attempt ${run.attempt} didn't publish a preview.`}
        />
      ) : (
        <EmptyState
          headingLevel={3}
          header="No preview yet"
          description="The preview appears here when the agent publishes one."
        />
      )}
    </>
  );
}

/**
 * The key is made once per form and kept through a failed send, so a retry after a lost answer
 * is the same request to the API rather than a second one. A refusal is an answer: the next send
 * gets a new key.
 */
export function ChangeRequestForm({
  ticketId,
  run,
  gate,
  pr = null,
  forge,
  startOpen = false,
  secondary = false,
  onSent,
}: {
  ticketId: number;
  run: StepRun;
  gate: string;
  /** The pull request the gate decides, when known, which the text is also posted to. */
  pr?: string | null;
  forge: ForgeHost;
  /** Open at once: the reviewer pressed Request changes before the form showed. */
  startOpen?: boolean;
  /** Beside another primary action, its button is not one. */
  secondary?: boolean;
  onSent: (run: StepRun) => void;
}) {
  const [open, setOpen] = useState(startOpen);
  const [feedback, setFeedback] = useState("");
  const [key, setKey] = useState(newIdempotencyKey);
  const [refusal, setRefusal] = useState<string | null>(null);
  const request = useRequestChanges(ticketId);

  if (!open) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-body-sm text-subtle">
          Attempt {run.attempt} of <Code>{run.step_name}</Code> is waiting for your review. Approve
          the {pullName(forge)} on {forgeName(forge)}, or request changes here.
        </p>
        <Button appearance={secondary ? "default" : "primary"} onClick={() => setOpen(true)}>
          Request changes
        </Button>
      </div>
    );
  }

  return (
    <Form
      aria-label="Request changes"
      className="space-y-3"
      validate={() => feedback.trim().length > 0}
      onSubmit={() => {
        setRefusal(null);
        request.mutate(
          { stepRunId: run.id, feedback, idempotencyKey: key },
          {
            onSuccess: (result) => {
              setKey(newIdempotencyKey());
              if (result.outcome === "refused") {
                setRefusal(
                  result.reason
                    ? asSentence(changesRefused(result.reason, null, run.step_name, forge))
                    : "No reason was given.",
                );
                return;
              }
              setFeedback("");
              setOpen(false);
              onSent(run);
            },
          },
        );
      }}
    >
      {({ attempted }) => (
        <>
          <TextArea
            label={`What should change in attempt ${run.attempt} of ${run.step_name}?`}
            isRequired
            autoFocus
            minimumRows={4}
            maxLength={MAX_FEEDBACK}
            value={feedback}
            onChange={(event) => setFeedback(event.target.value)}
            errorMessage={attempted && !feedback.trim() ? "Say what should change." : undefined}
            helperMessage={`This rejects ${gate} and starts attempt ${run.attempt + 1} of ${run.step_name}, which receives this text as its change request. The text is also posted, with your email, to ${pr ? `${pullName(forge)} #${pr}` : `the ${pullName(forge)}`}.`}
          />
          <ErrorMessage error={request.error} title="Couldn't send the change request" />
          {refusal && (
            <SectionMessage appearance="warning" title="The change request was refused" isAlert>
              {refusal}
            </SectionMessage>
          )}
          <div className="flex justify-end gap-2">
            <Button onClick={() => setOpen(false)}>Cancel</Button>
            <Button type="submit" appearance="primary" isLoading={request.isPending}>
              Send change request
            </Button>
          </div>
        </>
      )}
    </Form>
  );
}
