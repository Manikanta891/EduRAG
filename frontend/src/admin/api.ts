export const schedulesUrl = "/api/admin/schedules";
export const noticesUrl = "/api/admin/notices";

export function itemUrl(collection: string, id: string) {
  return `${collection}/${encodeURIComponent(id)}`;
}

class AdminApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function request<T>(
  url: string,
  options: { method?: "POST" | "PUT" | "DELETE"; body?: FormData | string; signal?: AbortSignal } = {},
): Promise<T> {
  const { method, body, signal } = options;
  const timeout = AbortSignal.timeout(method ? 120_000 : 15_000);
  const response = await fetch(url, {
    method,
    body,
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    cache: "no-store",
    headers: method ? {
      "X-EduRAG-CSRF": "1",
      ...(typeof body === "string" ? { "Content-Type": "application/json" } : {}),
    } : undefined,
  });

  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const detail = payload?.detail;
    let message = `The server returned HTTP ${response.status}.`;
    if (response.status === 401) {
      message = "Your session has expired. Sign in again.";
    } else if (response.status === 403) {
      message = "Your account does not have access to this admin action.";
    } else if (typeof detail === "string" && detail.trim()) {
      message = detail;
    } else if (Array.isArray(detail) && detail.length) {
      message = detail.map(({ loc, msg }: { loc?: string[]; msg?: string }) => {
        const field = loc?.at(-1)?.toString().replaceAll("_", " ");
        return field ? `${field}: ${msg}` : msg;
      }).filter(Boolean).join(". ") || message;
    }
    throw new AdminApiError(message, response.status);
  }

  return response.status === 204 ? undefined as T : await response.json();
}

export function errorMessage(error: unknown) {
  if (error instanceof AdminApiError) return error.message;
  if (error instanceof DOMException && error.name === "TimeoutError") {
    return "The request took too long. Refresh the list to check whether the change completed, then try again.";
  }
  return "The server response could not be read. Check your connection.";
}

export function formatDate(value: string) {
  // SQLite timestamps lack an offset and are recorded in UTC.
  const timestamp = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(value)
    ? new Date(value.replace(" ", "T") + "Z")
    : new Date(value);
  return Number.isNaN(timestamp.getTime()) ? value : timestamp.toLocaleString();
}
