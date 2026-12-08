/**
 * The model behind the ticket page's activity region: what a reader is shown, and what is folded
 * away behind a click.
 *
 * Two jobs:
 *
 * 1. `segmentsFrom` — turn the flat event log into one block per ATTEMPT. A step that ran three
 *    times (a postcondition retry, then a rerun after a gate rejection) is three blocks, not one:
 *    collapsing them hides the reason the ticket needed a human. Every block still points at a
 *    single graph node, because the graph is drawn from the pinned config and knows nothing about
 *    attempts.
 *
 * 2. `factsFor` — decide, per event type, the ONE fact that earns space in a row, and what has to
 *    go in a modal instead. `agent_completed.summary` is whatever the adapter reported, with no
 *    length bound (`worker/agent_steps.py`), so rendering `details` verbatim lets a single event
 *    own the page.
 *
 * Where each part lives: `facts.ts` (factsFor, currentRows, isRoutine) over `eventFacts/`, `segments.ts`
 * (segmentsFrom, sortSegments, heldAt), `runs.ts` (spawnsFrom, totalsFrom, isWorking),
 * `links.ts` (linkFor, gatePullNumber, waitingGatePr), `details.ts`, and `words.ts` (snippet).
 */

export { ActivityPanel } from "./ActivityPanel";
export type { LongContent } from "./eventFacts/shared";
export { type ForceOffer, forceOffer, nextNeeds } from "./force";
export { gatePullNumber, waitingGatePr } from "./links";
export { type NamedSection, OutputDrawer } from "./OutputDrawer";
export {
  declaresFiles,
  type GateReview,
  gateReview,
  hasPreview,
  reviewTarget,
} from "./preview";
export { type RedoOffer, RedoStep } from "./RedoStep";
export { retryOffer } from "./retry";
export { stepAwaitsReview, useReviewOffer } from "./review";
export { type ActivityTotals, isWorking, type Spawn, spawnsFrom, totalsFrom } from "./runs";
export {
  type ActivityOrder,
  type ActivitySegment,
  attemptKeyForNode,
  heldAt,
  segmentsFrom,
  sortSegments,
} from "./segments";
