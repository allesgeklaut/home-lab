export function hasFunctions(value: unknown, names: ReadonlyArray<string>): boolean {
  if (!value || (typeof value !== "object" && typeof value !== "function")) return false
  return names.every((name) => typeof (value as Record<string, unknown>)[name] === "function")
}

export function missingFunctions(value: unknown, names: ReadonlyArray<string>): string[] {
  if (!value || (typeof value !== "object" && typeof value !== "function")) return [...names]
  return names.filter((name) => typeof (value as Record<string, unknown>)[name] !== "function")
}
