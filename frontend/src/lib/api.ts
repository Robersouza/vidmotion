export type JobStatus =
  | "queued"
  | "running"
  | "needs_person_choice"
  | "awaiting_frame_approval"
  | "needs_review"
  | "ready"
  | "failed"
  | "expired"
  | "cancelled";

export type JobMode =
  | "template"
  | "manual"
  | "undress_still"
  | "undress_video"
  | "face_swap_photo"
  | "face_swap_video"
  | "head_swap_video"
  | "animate_photo";

export interface UserPublic {
  id: string;
  email: string;
  credits: number;
  role?: string;
}

export interface UploadResponse {
  key: string;
}

export interface TemplateItem {
  id: number;
  slug: string;
  name_pt: string;
  category?: string;
  frame_fit?: "full_body" | "medium" | "close";
  duration_s: number;
  credit_cost: number;
  tags?: string[];
  badge?: string | null;
  likes_count?: number;
  liked?: boolean;
  favorited?: boolean;
  preview_key?: string | null;
  preview_url?: string | null;
  reference_video_key?: string | null;
  prompt_base?: string | null;
  verified?: boolean;
  generation_count?: number;
  success_rate?: number | null;
}

export interface AdminPromptTemplate {
  id: number;
  slug: string;
  name_pt: string;
  category: string;
  tags: string[];
  block_1: string;
  block_2: string;
  block_3: string;
  block_4: string;
  block_5: string;
  negative: string;
  negative_extra: string;
  duration_s: number;
  credit_cost: number;
  is_active: boolean;
  verified: boolean;
  verified_at: string | null;
  generation_count: number;
  success_rate: number | null;
  created_at: string | null;
}

export interface AdminPromptTemplateInput {
  slug: string;
  name_pt: string;
  category: string;
  tags: string[];
  block_1: string;
  block_2: string;
  block_3: string;
  block_4: string;
  block_5: string;
  negative: string;
  negative_extra: string;
  duration_s: number;
  credit_cost: number;
}

export interface AdminPromptImportError {
  index: number;
  slug: string;
  field: string;
  message: string;
}

export interface AdminPromptImportResponse {
  created: number;
  updated?: number;
  conflicts?: string[];
  errors: AdminPromptImportError[];
}

export interface TemplateAdminCreateInput {
  slug: string;
  name_pt: string;
  prompt_base: string;
  negative_prompt?: string | null;
  duration_s?: number;
  credit_cost?: number;
  tags?: string[];
  badge?: string | null;
  preview_key?: string | null;
  reference_video_key?: string | null;
  is_active?: boolean;
}

export interface AdminMediaUploadResponse {
  key: string;
  url: string;
  media_type: "image" | "video";
}

export interface TemplateInteractionResponse {
  template_id: number;
  liked: boolean;
  favorited: boolean;
  likes_count: number;
}

export interface GalleryItem {
  id: string;
  key: string;
  url: string;
  media_type: "image" | "video";
  filename: string | null;
  created_at: string;
}

export interface AnimationTemplateItem {
  id: number;
  name: string;
  name_pt?: string | null;
  duration_seconds?: number;
  price: number;
  price_hd: number;
  undress_before_animation: boolean;
  preview_key?: string | null;
  preview_url?: string | null;
  thumbnail_url?: string | null;
}

export interface AnimationTemplatePreviewResponse {
  template_id: number;
  preview_key: string;
  preview_url: string;
}

export interface FaceSwapVideoAnalyzeResponse {
  price: number;
  duration: number;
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
  params?: Record<string, unknown>;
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

export interface JobRegenerateResponse {
  job_id: string;
  status: JobStatus;
  result_frame_url: string | null;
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
  source_fit?: "full_body" | "medium" | "close" | null;
  estimated_age: number | null;
  consent_at: string | null;
  credits_held: number;
  frame_reject_count?: number;
  video_seed: number | null;
  compiled_prompt: string | null;
  params: Record<string, unknown>;
  steps: Record<string, Record<string, unknown>>;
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
  progress?: number | null;
  stage_label?: string | null;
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

  getDeepStripBalance(): Promise<{ credits: number }> {
    return apiRequest<{ credits: number }>("/v1/providers/deepstrip/balance", {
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

  listPublicTemplates(params?: {
    category?: string;
    tag?: string;
    sort?: "success_rate" | "recent";
    favorites?: boolean;
  }): Promise<TemplateItem[]> {
    const qs = new URLSearchParams();
    if (params?.category) qs.set("category", params.category);
    if (params?.tag) qs.set("tag", params.tag);
    if (params?.sort) qs.set("sort", params.sort);
    if (params?.favorites) qs.set("favorites", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<TemplateItem[]>(`/v1/templates/public${suffix}`, {
      method: "GET",
      cache: "no-store",
    });
  },

  listAdminPromptTemplates(
    verified?: boolean | null
  ): Promise<AdminPromptTemplate[]> {
    const qs = new URLSearchParams();
    if (verified !== undefined && verified !== null) {
      qs.set("verified", String(verified));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<AdminPromptTemplate[]>(`/v1/admin/templates${suffix}`, {
      method: "GET",
      cache: "no-store",
    });
  },

  createAdminPromptTemplate(
    input: AdminPromptTemplateInput
  ): Promise<AdminPromptTemplate> {
    return apiRequest<AdminPromptTemplate>("/v1/admin/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      requireCsrf: true,
    });
  },

  patchAdminPromptTemplate(
    templateId: number,
    input: Partial<AdminPromptTemplateInput>
  ): Promise<AdminPromptTemplate> {
    return apiRequest<AdminPromptTemplate>(`/v1/admin/templates/${templateId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      requireCsrf: true,
    });
  },

  duplicateAdminPromptTemplate(templateId: number): Promise<AdminPromptTemplate> {
    return apiRequest<AdminPromptTemplate>(
      `/v1/admin/templates/${templateId}/duplicate`,
      {
        method: "POST",
        requireCsrf: true,
      }
    );
  },

  verifyAdminPromptTemplate(templateId: number): Promise<AdminPromptTemplate> {
    return apiRequest<AdminPromptTemplate>(
      `/v1/admin/templates/${templateId}/verify`,
      {
        method: "POST",
        requireCsrf: true,
      }
    );
  },

  unpublishAdminPromptTemplate(templateId: number): Promise<AdminPromptTemplate> {
    return apiRequest<AdminPromptTemplate>(
      `/v1/admin/templates/${templateId}/unpublish`,
      {
        method: "POST",
        requireCsrf: true,
      }
    );
  },

  async importAdminPromptTemplates(
    text: string,
    overwrite = false
  ): Promise<AdminPromptImportResponse> {
    const csrfCookie =
      typeof document !== "undefined"
        ? document.cookie
            .split("; ")
            .find((c) => c.startsWith("vidmotion_csrf="))
            ?.split("=")[1] ?? ""
        : "";
    const resp = await fetch(`${getApiBaseUrl()}/v1/admin/templates/import`, {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...(csrfCookie ? { "X-CSRF-Token": decodeURIComponent(csrfCookie) } : {}),
      },
      body: JSON.stringify({ text, overwrite }),
    });
    const data = (await resp.json()) as AdminPromptImportResponse & {
      detail?: unknown;
    };
    if (!resp.ok && !Array.isArray(data.errors)) {
      throw new ApiError(
        resp.status,
        typeof data.detail === "string"
          ? data.detail
          : "Falha ao importar lote."
      );
    }
    return {
      created: data.created ?? 0,
      updated: data.updated ?? 0,
      conflicts: Array.isArray(data.conflicts) ? data.conflicts : [],
      errors: Array.isArray(data.errors) ? data.errors : [],
    };
  },

  toggleTemplateLike(templateId: number): Promise<TemplateInteractionResponse> {
    return apiRequest<TemplateInteractionResponse>(
      `/v1/templates/${templateId}/like`,
      {
        method: "POST",
        requireCsrf: true,
      }
    );
  },

  toggleTemplateFavorite(
    templateId: number
  ): Promise<TemplateInteractionResponse> {
    return apiRequest<TemplateInteractionResponse>(
      `/v1/templates/${templateId}/favorite`,
      {
        method: "POST",
        requireCsrf: true,
      }
    );
  },

  listGallery(mediaType?: "image" | "video"): Promise<GalleryItem[]> {
    const query = mediaType ? `?media_type=${mediaType}` : "";
    return apiRequest<GalleryItem[]>(`/v1/gallery${query}`, {
      method: "GET",
      cache: "no-store",
    });
  },

  deleteGalleryItem(uploadId: string): Promise<void> {
    return apiRequest<void>(`/v1/gallery/${uploadId}`, {
      method: "DELETE",
      requireCsrf: true,
    });
  },

  uploadAdminTemplateMedia(file: File): Promise<AdminMediaUploadResponse> {
    const formData = new FormData();
    formData.append("file", file);
    return apiRequest<AdminMediaUploadResponse>(
      "/v1/admin/templates/upload-media",
      {
        method: "POST",
        body: formData,
        requireCsrf: true,
      }
    );
  },

  createAdminTemplate(input: TemplateAdminCreateInput): Promise<TemplateItem> {
    return apiRequest<TemplateItem>("/v1/admin/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      requireCsrf: true,
    });
  },

  updateAdminTemplate(
    templateId: number,
    input: Partial<TemplateAdminCreateInput>
  ): Promise<TemplateItem> {
    return apiRequest<TemplateItem>(`/v1/admin/templates/${templateId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      requireCsrf: true,
    });
  },

  deleteAdminTemplate(templateId: number): Promise<void> {
    return apiRequest<void>(`/v1/admin/templates/${templateId}`, {
      method: "DELETE",
      requireCsrf: true,
    });
  },

  listAnimationTemplates(): Promise<AnimationTemplateItem[]> {
    return apiRequest<AnimationTemplateItem[]>(
      "/v1/providers/deepstrip/animation-templates",
      {
        method: "GET",
        cache: "no-store",
      }
    );
  },

  uploadAnimationTemplatePreview(
    templateId: number,
    file: File
  ): Promise<AnimationTemplatePreviewResponse> {
    const formData = new FormData();
    formData.append("file", file);
    return apiRequest<AnimationTemplatePreviewResponse>(
      `/v1/providers/deepstrip/animation-templates/${templateId}/preview`,
      {
        method: "POST",
        body: formData,
        requireCsrf: true,
      }
    );
  },

  analyzeFaceSwapVideo(
    videoKey: string,
    preview = false
  ): Promise<FaceSwapVideoAnalyzeResponse> {
    return apiRequest<FaceSwapVideoAnalyzeResponse>(
      "/v1/providers/deepstrip/face-swap-video/analyze",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_key: videoKey, preview }),
        requireCsrf: true,
      }
    );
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

  uploadVideo(file: File): Promise<UploadResponse> {
    const formData = new FormData();
    formData.append("file", file);
    return apiRequest<UploadResponse>("/v1/uploads/video", {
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
        params: input.params ?? {},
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

  regenerateJobV3(jobId: string): Promise<JobRegenerateResponse> {
    return apiRequest<JobRegenerateResponse>(`/v1/jobs/${jobId}/regenerate`, {
      method: "POST",
      requireCsrf: true,
    });
  },

  reanimateJob(
    jobId: string,
    input: {
      prompt?: string;
      negative_prompt?: string;
      resolution?: "480p" | "720p";
      duration_s?: number;
      recreate_scene?: boolean;
      scene_prompt?: string;
      identity_strength?: number;
      raw_prompt?: boolean;
      rebuild_base_frame?: boolean;
    }
  ): Promise<JobCreateResponse> {
    return apiRequest<JobCreateResponse>(`/v1/jobs/${jobId}/reanimate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      requireCsrf: true,
    });
  },

  approveJob(jobId: string): Promise<JobCreateResponse> {
    return apiRequest<JobCreateResponse>(`/v1/jobs/${jobId}/approve`, {
      method: "POST",
      requireCsrf: true,
    });
  },

  rejectJob(jobId: string): Promise<JobCreateResponse> {
    return apiRequest<JobCreateResponse>(`/v1/jobs/${jobId}/reject`, {
      method: "POST",
      requireCsrf: true,
    });
  },

  cancelJob(jobId: string): Promise<JobCreateResponse> {
    return apiRequest<JobCreateResponse>(`/v1/jobs/${jobId}/cancel`, {
      method: "POST",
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
