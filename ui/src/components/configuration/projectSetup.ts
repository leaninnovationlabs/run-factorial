/**
 * Initialize project: the steps an operator would otherwise take one page at a time after a
 * create, run in order through the same routes those pages call. The first failure stops the
 * run: each step after it depends on the one before, and the project's own pages finish what is
 * left.
 *
 * Branch protection is not a step. It needs `administration: write`, which the App never holds
 * (`protection_item`), so the readiness ledger asks the person for it.
 */

import { api } from "../../api/client";
import { importLanes } from "../../api/processQueries";
import type { GalleryChoice } from "../process/ConfigGallery";
import { permitting } from "../process/runtimePermit";
import type { Glyph } from "../ui";

export const SETUP_STEPS = [
  {
    key: "branch",
    title: "Create the factorial branch",
    description: "Where the project's config lives, apart from your code",
    glyph: "branch",
    failure: "Couldn't create the factorial branch",
  },
  {
    key: "process",
    title: "Add the process",
    description: "The steps a ticket goes through, from the template you pick",
    glyph: "lane",
    failure: "Couldn't add the process",
  },
  {
    key: "runtime",
    title: "Enable the runtime",
    description: "Where the agents run",
    glyph: "runtimes",
    failure: "Couldn't enable the runtime",
  },
  {
    key: "labels",
    title: "Create the ticket labels",
    description: "The labels that show where each ticket is",
    glyph: "tickets",
    failure: "Couldn't create the ticket labels",
  },
  {
    key: "activate",
    title: "Activate the project",
    description: "Start taking tickets",
    glyph: "sparkles",
    failure: "Couldn't activate the project",
  },
] as const satisfies readonly {
  key: string;
  title: string;
  description: string;
  glyph: Glyph;
  failure: string;
}[];

export type SetupStepKey = (typeof SETUP_STEPS)[number]["key"];

export type SetupStepState =
  | { status: "pending" | "running" | "done" }
  | { status: "failed"; error: unknown };

export type SetupProgress = Record<SetupStepKey, SetupStepState>;

export function initialProgress(): SetupProgress {
  return Object.fromEntries(
    SETUP_STEPS.map((step) => [step.key, { status: "pending" }]),
  ) as SetupProgress;
}

/** A template's name as a sentence uses it: its title says "Simple template", and "the Simple
 *  template process" reads twice. */
export function templateName(title: string): string {
  return title.replace(/\s+template$/i, "");
}

/** The process step's title for what was picked: the template's name. */
export function processStepTitle(choice: GalleryChoice): string {
  const name = templateName(choice.title);
  return choice.lanes.length === 1 ? `Add the ${name} process` : `Add the ${name} processes`;
}

type Report = (key: SetupStepKey, state: SetupStepState) => void;

/** Runs every step in order, reporting each one as it starts and as it ends, and stops at the
 *  first that fails. */
export async function runProjectSetup(
  id: number,
  choice: GalleryChoice,
  report: Report,
): Promise<void> {
  const run: Record<SetupStepKey, () => Promise<unknown>> = {
    branch: () => api.createConfigBranch(id),
    process: async () => {
      await importLanes(id, choice.lanes, true);
      const [first] = choice.lanes;
      if (first) await api.setDefaultProcess(id, first.name);
    },
    runtime: async () => {
      if (choice.permit.length > 0) await api.changePermits(id, permitting(choice.permit));
    },
    labels: () => api.createLabels(id),
    activate: () => api.setProjectActive(id, true),
  };
  for (const { key } of SETUP_STEPS) {
    report(key, { status: "running" });
    try {
      await run[key]();
    } catch (error) {
      report(key, { status: "failed", error });
      return;
    }
    report(key, { status: "done" });
  }
}
