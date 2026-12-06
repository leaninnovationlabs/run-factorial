/**
 * One project's band of the factory board, small enough for a project's card.
 *
 * The lanes, their order and their names, the square a ticket becomes and the look it takes are
 * the board's own (`lanes.ts`, `factory-board.css`), so a card and the Overview cannot disagree
 * about where a ticket is. What changes is the size: five squares across where the board has
 * ten, three rows, and no number over a lane.
 *
 * A square is a picture and never a control. Its GROUP is the target, as on the board: a lane
 * that holds tickets is one link to them, and an empty lane is nothing to press. The group says
 * every count in words, because a square says none, and a full lane says how many it could not
 * draw.
 */

import { Link } from "react-router-dom";
import { plural } from "../../format";
import { Tooltip } from "../ui";
import { type IssueNode, LANE_HINTS, LANE_LABELS, LANES, type Lane, laneOf } from "./lanes";

/** Five across, three down. A lane holding more lights them all. */
export const SLOTS_PER_LANE = 15;

const SLOTS = Array.from({ length: SLOTS_PER_LANE }, (_, index) => index);

function Squares({ lane, held, isLoading }: { lane: Lane; held: number; isLoading: boolean }) {
  return (
    <span className="factory-board__mini-group" aria-hidden="true">
      {SLOTS.map((index) =>
        isLoading ? (
          // Hollow, as a band no project occupies: not read yet is not the same as empty.
          <span key={index} className="factory-board__slot factory-board__slot--vacant" />
        ) : (
          <span
            key={index}
            className="factory-board__slot"
            data-look={index < held ? lane : undefined}
          />
        ),
      )}
    </span>
  );
}

export function MiniBand({
  nodes,
  project,
  hrefOf,
  isLoading = false,
}: {
  /** One project's nodes, from `toBoard`. */
  nodes: IssueNode[];
  /** The project's name, for each group's accessible name. */
  project: string;
  /** Where a lane's group goes. */
  hrefOf: (lane: Lane) => string;
  isLoading?: boolean;
}) {
  const held: Record<Lane, number> = {
    admitted: 0,
    running: 0,
    gate: 0,
    error: 0,
    retrying: 0,
    done: 0,
  };
  for (const node of nodes) held[laneOf(node)] += 1;
  const summary = `Tickets by state: ${LANES.map((lane) => `${held[lane]} ${LANE_LABELS[lane].toLowerCase()}`).join(", ")}`;

  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is a form's grouping; this groups six links under one name
    <div
      role="group"
      aria-label={isLoading ? "Tickets by state" : summary}
      className="factory-board__mini"
    >
      {LANES.map((lane) => {
        const count = held[lane];
        const face = (
          <>
            <span className="factory-board__mini-name">{LANE_LABELS[lane]}</span>
            <Squares lane={lane} held={count} isLoading={isLoading} />
          </>
        );
        if (isLoading || count === 0) {
          return (
            <span key={lane} className="factory-board__mini-column">
              {face}
            </span>
          );
        }
        const tickets = plural(count, "ticket");
        return (
          <Tooltip key={lane} content={`${LANE_LABELS[lane]}: ${tickets}. ${LANE_HINTS[lane]}.`}>
            <Link
              to={hrefOf(lane)}
              className="factory-board__mini-column"
              aria-label={`${project}, ${LANE_LABELS[lane]}, ${tickets}`}
            >
              {face}
            </Link>
          </Tooltip>
        );
      })}
    </div>
  );
}
