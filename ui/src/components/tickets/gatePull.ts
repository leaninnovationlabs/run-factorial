/** A gate's pull request that was closed without a merge, which holds the gate (decision 79). */
export function isClosedUnmerged(
  pull: { state?: string | null; merged?: boolean | null } | null | undefined,
): boolean {
  return pull?.state === "closed" && pull.merged === false;
}
