/**
 * Onboarding's first step: a project's agents have nothing to run on until one of the
 * organization's runtimes has its credential connected, so Projects asks for that before it
 * offers Create project. The API refuses a create without one too (`create_project`); this is
 * the page saying so before the reader fills in a form.
 */

import { useCan } from "../../api/organizationQueries";
import { useRuntimes } from "../../api/runtimeQueries";
import { Button, LinkButton, SectionMessage } from "../ui";
import { credentialState } from "./runtimes";

export type RuntimeReadiness = "ready" | "none" | "unconnected";

const MESSAGE_ID = "runtime-first";

/** Ready until the list says otherwise: a reader who cannot list runtimes, a list still loading
 *  or one that failed blocks nothing here, and the API's own refusal stays the backstop. */
export function useRuntimeReadiness(): RuntimeReadiness {
  const canRuntimes = useCan("runtimes:manage");
  const runtimes = useRuntimes({ enabled: canRuntimes }).data;
  if (!canRuntimes || runtimes === undefined) return "ready";
  if (runtimes.length === 0) return "none";
  return runtimes.some(
    (runtime) =>
      credentialState(runtime.type, runtime.credential_names, runtime.details) === "connected",
  )
    ? "ready"
    : "unconnected";
}

export function RuntimeFirstMessage({
  readiness,
}: {
  readiness: Exclude<RuntimeReadiness, "ready">;
}) {
  return (
    <div id={MESSAGE_ID}>
      {readiness === "none" ? (
        <SectionMessage
          appearance="warning"
          title="Set up a runtime first"
          actions={[{ text: "Create runtime", to: "/runtimes/new" }]}
        >
          Projects need a runtime to run their agents. Create a runtime and connect its credential,
          then come back to create your first project.
        </SectionMessage>
      ) : (
        <SectionMessage
          appearance="warning"
          title="Connect a runtime's credential first"
          actions={[{ text: "Open runtimes", to: "/runtimes" }]}
        >
          None of your runtimes has a connected credential yet, so agents have nothing to run on.
          Open a runtime and connect its credential, then come back to create a project.
        </SectionMessage>
      )}
    </div>
  );
}

/** Create project. While no runtime is ready it cannot act, and the page's `RuntimeFirstMessage`
 *  is its reason. */
export function CreateProjectButton({
  blocked = false,
  iconBefore,
}: {
  blocked?: boolean;
  iconBefore?: "plus";
}) {
  if (blocked) {
    return (
      <Button
        appearance="primary"
        iconBefore={iconBefore}
        aria-disabled
        aria-describedby={MESSAGE_ID}
      >
        Create project
      </Button>
    );
  }
  return (
    <LinkButton to="/projects/new" appearance="primary" iconBefore={iconBefore}>
      Create project
    </LinkButton>
  );
}
