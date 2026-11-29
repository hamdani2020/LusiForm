import type { AuthClient } from "@/auth/client";

/** One field-level message from a 422 response, e.g. { field: "name", msg: "name: ..." }. */
export interface FieldMessage {
  field: string;
  msg: string;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    /** Field messages when the API rejected the input (422), otherwise empty. */
    readonly fields: FieldMessage[] = [],
    /** A machine-readable code when the API sent `{code, message}` (for example STATE_CHANGED). */
    readonly code: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface Api {
  get<T>(path: string): Promise<T>;
  /** Write requests carry an `Idempotency-Key`, so a retried request is not applied twice. */
  post<T>(path: string, body?: unknown): Promise<T>;
  put<T>(path: string, body?: unknown): Promise<T>;
  /** A text response, such as a CSV file. */
  getText(path: string): Promise<string>;
}

type Method = "GET" | "POST" | "PUT";

/** The API wants a sign-in within the last few minutes (setup details). */
export const REAUTH_REQUIRED = "REAUTH_REQUIRED";

function isFieldMessage(value: unknown): value is FieldMessage {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as FieldMessage).field === "string" &&
    typeof (value as FieldMessage).msg === "string"
  );
}

/** Reads the API's 422 detail: a list of field messages, or a single string. */
async function errorFrom(response: Response): Promise<ApiError> {
  let detail: unknown;
  try {
    detail = ((await response.json()) as { detail?: unknown }).detail;
  } catch {
    detail = undefined;
  }
  if (Array.isArray(detail)) {
    const fields = detail.filter(isFieldMessage);
    if (fields.length > 0) {
      return new ApiError(response.status, fields.map((f) => f.msg).join("; "), fields);
    }
  }
  if (typeof detail === "object" && detail !== null && !Array.isArray(detail)) {
    const { code, message } = detail as { code?: unknown; message?: unknown };
    if (typeof code === "string" && typeof message === "string") {
      return new ApiError(response.status, message, [], code);
    }
  }
  const message =
    typeof detail === "string" ? detail : `Request failed (${response.status})`;
  return new ApiError(response.status, message);
}

/**
 * Calls the Lusiform API with `Authorization: Bearer <access token>`.
 * On a 401 it refreshes the token once and retries; a second 401 means the session is over.
 */
export function createApi(
  auth: AuthClient,
  fetchImpl: typeof fetch = (...args) => globalThis.fetch(...args),
  baseUrl = "",
  newKey: () => string = () => crypto.randomUUID(),
): Api {
  async function send(
    method: Method,
    path: string,
    body: unknown,
    idempotencyKey: string | null,
  ): Promise<Response> {
    const token = await auth.getAccessToken();
    if (!token) throw new ApiError(401, "Not signed in");
    const headers: Record<string, string> = {
      Authorization: `Bearer ${token}`,
      Accept: "application/json",
    };
    const init: RequestInit = { headers };
    if (method !== "GET") {
      init.method = method;
      headers["Content-Type"] = "application/json";
      if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
      if (body !== undefined) init.body = JSON.stringify(body);
    }
    return fetchImpl(`${baseUrl}${path}`, init);
  }

  async function request(method: Method, path: string, body?: unknown): Promise<Response> {
    // One key per call, reused if the call is retried after a token refresh.
    const key = method === "GET" ? null : newKey();
    let response = await send(method, path, body, key);
    if (response.status === 401) {
      // A fresh sign-in is needed for this one action. The session itself is fine, so do not
      // refresh or clear it: the caller sends the user through sign-in with a prompt.
      const asked = await errorFrom(response.clone());
      if (asked.code === REAUTH_REQUIRED) throw asked;
    }
    if (response.status === 401 && (await auth.refresh())) {
      response = await send(method, path, body, key);
    }
    if (response.status === 401) {
      auth.clear();
      throw new ApiError(401, "Your session has ended");
    }
    if (!response.ok) throw await errorFrom(response);
    return response;
  }

  const json = async <T>(method: Method, path: string, body?: unknown): Promise<T> =>
    (await (await request(method, path, body)).json()) as T;

  return {
    get: <T>(path: string) => json<T>("GET", path),
    post: <T>(path: string, body?: unknown) => json<T>("POST", path, body),
    put: <T>(path: string, body?: unknown) => json<T>("PUT", path, body),
    getText: async (path: string) => (await request("GET", path)).text(),
  };
}
