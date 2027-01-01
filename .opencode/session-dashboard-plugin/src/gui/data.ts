import type { ModelInfo, SessionInfo, SessionMessageInfo } from "@opencode/client"
import type { DashboardDataSource } from "../shared/model.js"

/**
 * The shared model's data source, read from the server. `Server.Resource` is a
 * cached GET: it answers at once, and the window redraws when the reply lands.
 * A new `version` fetches again; the last answer is shown meanwhile.
 */
export function createData(server: ServerService, version: () => string) {
  const last = new Map<string, unknown>()

  function read<T>(path: string): T | undefined {
    const resource = server.Resource<T>(path, version())
    if (resource.json !== undefined && resource.json !== null) last.set(path, resource.json)
    return last.get(path) as T | undefined
  }

  const url = (id: string) => `/api/session/${server.EncodeUri(id)}`
  const get = (id: string) => read<{ data: SessionInfo }>(url(id))?.data

  const children = (id: string) =>
    read<{ data: SessionInfo[] }>(`/api/session?parentID=${server.EncodeUri(id)}&limit=100`)?.data ?? []

  function root(id: string): string {
    let current = id
    for (let step = 0; step < 10; step++) {
      const parent = get(current)?.parentID
      if (!parent) break
      current = parent
    }
    return current
  }

  function family(id: string): string[] {
    const ids: string[] = []
    let level = [id]
    for (let depth = 0; depth < 4 && level.length > 0; depth++) {
      level = level.flatMap((parent) => children(parent).map((child) => child.id))
      ids.push(...level)
    }
    return ids
  }

  const source: DashboardDataSource = {
    session: {
      // A child's listing carries the same information as reading it alone.
      get,
      root,
      family,
      status: (id) =>
        read<{ data: Record<string, unknown> }>("/api/session/active")?.data?.[id] ? "running" : "idle",
      message: {
        list(id) {
          const page = read<{ data: SessionMessageInfo[] }>(`${url(id)}/message?limit=200&order=desc`)
          return [...(page?.data ?? [])].reverse()
        },
      },
    },
    location: {
      model: {
        list(location) {
          const query = location?.directory
            ? `?location[directory]=${server.EncodeUri(location.directory)}`
            : ""
          return read<{ data: ModelInfo[] }>(`/api/model${query}`)?.data
        },
      },
    },
  }

  return source
}
