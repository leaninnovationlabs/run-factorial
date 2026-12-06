/**
 * The ticket as people name it: `#123` for a number. The API's key is text: the bare number for a
 * GitHub or GitLab issue, whatever the tracker calls it otherwise. A key already carrying a repo
 * is cut to its number, the repo being the row's project suffix already. Any other key is shown
 * whole rather than mangled.
 */
export function ticketLabel(key: string): string {
  if (/^\d+$/.test(key)) return `#${key}`;
  const hash = key.lastIndexOf("#");
  return hash === -1 ? key : key.slice(hash);
}

/** A tracker's word for a ticket at the start of a sentence: `Issue`, `Ticket`. */
export function capitalized(noun: string): string {
  return noun.charAt(0).toUpperCase() + noun.slice(1);
}
