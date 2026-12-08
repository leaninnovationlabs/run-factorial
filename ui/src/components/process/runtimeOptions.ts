import type { Runtime } from "../../api/types/runtimes";

export function runtimeLabel(runtime: Runtime): string {
  return runtime.name === runtime.slug ? runtime.slug : `${runtime.name} · ${runtime.slug}`;
}

export function runtimeOptions(runtimes: readonly Runtime[]): { value: string; label: string }[] {
  return runtimes.map((rt) => ({ value: rt.slug, label: runtimeLabel(rt) }));
}
