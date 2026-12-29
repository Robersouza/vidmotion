export type JobStatus =
  | "queued"
  | "running"
  | "needs_person_choice"
  | "needs_review"
  | "ready"
  | "failed";

export type JobMode = "template" | "manual";

export interface UserPublic {
  id: string;
  email: string;
  credits: number;
}

export interface UploadResponse {
  key: string;
}

export interface TemplateItem {
  id: number;
  slug: string;
  name_pt: string;
  duration_s: number;
  credit_cost: number;
}

export interface DetectedPerson {
  id: string;
  bbox: number[];
  age: number | null;
  gender: string;
}

export interface JobCreateInput {
  source_key: string;
  mode?: JobMode;
  template_id?: number | null;
  user_prompt?: string | null;
  consent: boolean;
}

export interface JobCreateResponse {
  job_id: string;
  status: JobStatus;
  error_code?: string | null;
  persons?: DetectedPerson[] | null;
}

export interface JobSelectPersonResponse {
  job_id: string;
  status: JobStatus;
  person_id: string;
}

export interface JobItem {
  id: string;
  source_key: string;
  source_url: string;
  mode: JobMode;
  template_id: number | null;
  current_step: string;
  source_faces: number;
  person_id: string | null;
  estimated_age: number | null;
  consent_at: string | null;
  credits_held: number;
  video_seed: number | null;
  compiled_prompt: string | null;
  result_frame_url: string | null;
  result_video_url: string | null;
  status: JobStatus;
  error_code: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface JobListResponse {
  items: JobItem[];
  total: number;
  page: number;
  limit: number;
  has_next: boolean;
  next_cursor: string | null;
}

export interface JobEventPayload {
  job_id: string;
  status: JobStatus | "deleted";
  current_step?: string;
  error_code: string | null;
  created_at?: string;
  finished_at?: string | null;
  updated_at?: string;
}

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

declare global {
  interface Window {
    __VIDMOTION_CONFIG__?: {
      apiUrl?: string;
      sentryDsn?: string;
    };
  }
}

export function getApiBaseUrl(): string {
  if (typeof window !== "undefined" && window.__VIDMOTION_CONFIG__?.apiUrl) {
    return window.__VIDMOTION_CONFIG__.apiUrl.replace(/\/+$/, "");
  }
  return (
    process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"
  ).replace(/\/+$/, "");
}

const CSRF_COOKIE_NAME = "vidmotion_csrf";
const CSRF_HEADER_NAME = "X-CSRF-Token";

export function readCookie(name: string): string | null {
  if (typeof document === "undefined") {
    return null;
  }
  const encodedPrefix = `${encodeURIComponent(name)}=`;
  const parts = document.cookie.split(";");
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(encodedPrefix)) {
      return decodeURIComponent(trimmed.slice(encodedPrefix.length));
    }
  }
  return null;
}

async function parseErrorDetail(response: Response): Promise<string> {
  try {
    const data = await response.json();
    if (typeof data?.detail === "string") {
      return data.detail;
    }
    if (Array.isArray(data?.detail) && data.detail.length > 0) {
      const first = data.detail[0];
      if (typeof first?.msg === "string") {
        return first.msg;
      }
    }
  } catch {
    // Non-JSON error body
  }
  return `Erro HTTP ${response.status}`;
}

async function apiRequest<T>(
  path: string,
  options: RequestInit & { requireCsrf?: boolean } = {}
): Promise<T> {
  const { requireCsrf = false, headers: rawHeaders, ...rest } = options;
  const headers = new Headers(rawHeaders);

  if (requireCsrf) {
    const csrfToken = readCookie(CSRF_COOKIE_NAME);
    if (csrfToken) {
      headers.set(CSRF_HEADER_NAME, csrfToken);
    }
  }

  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    ...rest,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    const detail = await parseErrorDetail(response);
    throw new ApiError(response.status, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const api = {
  getBaseUrl: getApiBaseUrl,

  register(email: string, password: string): Promise<UserPublic> {
    return apiRequest<UserPublic>("/v1/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
  },

  login(email: string, password: string): Promise<UserPublic> {
    return apiRequest<UserPublic>("/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
  },

  logout(): Promise<{ status: string }> {
    return apiRequest<{ status: string }>("/v1/auth/logout", {
      method: "POST",
      requireCsrf: true,
    });
  },

  getMe(): Promise<UserPublic> {
    return apiRequest<UserPublic>("/v1/me", {
      method: "GET",
      cache: "no-store",
    });
  },

  listTemplates(): Promise<TemplateItem[]> {
    return apiRequest<TemplateItem[]>("/v1/templates", {
      method: "GET",
      cache: "no-store",
    });
  },

  uploadPhoto(file: File): Promise<UploadResponse> {
    const formData = new FormData();
    formData.append("file", file);
    return apiRequest<UploadResponse>("/v1/uploads", {
      method: "POST",
      body: formData,
      requireCsrf: true,
    });
  },

  createJob(input: JobCreateInput): Promise<JobCreateResponse> {
    return apiRequest<JobCreateResponse>("/v1/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_key: input.source_key,
        mode: input.mode ?? "template",
        template_id: input.template_id ?? null,
        user_prompt: input.user_prompt ?? null,
        consent: input.consent,
      }),
      requireCsrf: true,
    });
  },

  selectJobPerson(
    jobId: string,
    personId: string
  ): Promise<JobSelectPersonResponse> {
    return apiRequest<JobSelectPersonResponse>(`/v1/jobs/${jobId}/person`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ person_id: personId }),
      requireCsrf: true,
    });
  },

  listJobs(page = 1, limit = 10): Promise<JobListResponse> {
    const params = new URLSearchParams({
      page: String(page),
      limit: String(limit),
    });
    return apiRequest<JobListResponse>(`/v1/jobs?${params.toString()}`, {
      method: "GET",
      cache: "no-store",
    });
  },

  getJob(jobId: string): Promise<JobItem> {
    return apiRequest<JobItem>(`/v1/jobs/${jobId}`, {
      method: "GET",
      cache: "no-store",
    });
  },

  deleteJob(jobId: string): Promise<void> {
    return apiRequest<void>(`/v1/jobs/${jobId}`, {
      method: "DELETE",
      requireCsrf: true,
    });
  },

  subscribeJobEvents(
    jobId: string,
    onEvent: (payload: JobEventPayload) => void,
    onError?: () => void
  ): EventSource {
    const source = new EventSource(
      `${getApiBaseUrl()}/v1/jobs/${jobId}/events`,
      {
        withCredentials: true,
      }
    );

    source.addEventListener("status", (event) => {
      try {
        const parsed = JSON.parse((event as MessageEvent).data) as JobEventPayload;
        onEvent(parsed);
      } catch {
        // Ignore malformed event
      }
    });

    source.onerror = () => {
      if (onError) {
        onError();
      }
    };

    return source;
  },
};
