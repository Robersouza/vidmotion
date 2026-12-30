"use client";

import { useEffect, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  Film,
  Loader2,
  Radio,
  RefreshCw,
  Trash2,
  Users,
} from "lucide-react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ApiError, JobItem, JobListResponse, JobStatus, api } from "@/lib/api";

interface JobListProps {
  data: JobListResponse | null;
  loading: boolean;
  page: number;
  onPageChange: (nextPage: number) => void;
  onRefresh: () => Promise<void> | void;
  onStatusUpdate: (jobId: string, nextStatus: JobStatus | "deleted") => void;
}

const MODE_ETA: Record<string, { expectedSec: number; label: string }> = {
  undress_still: { expectedSec: 45, label: "30s–1 min" },
  face_swap_photo: { expectedSec: 45, label: "30s–1 min" },
  animate_photo: { expectedSec: 120, label: "1–3 min" },
  undress_video: { expectedSec: 120, label: "1–3 min" },
  template: { expectedSec: 180, label: "2–4 min" },
  manual: { expectedSec: 180, label: "2–4 min" },
  face_swap_video: { expectedSec: 210, label: "2–5 min" },
  head_swap_video: { expectedSec: 300, label: "3–7 min" },
};

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return mins > 0 ? `${mins}m ${String(rem).padStart(2, "0")}s` : `${rem}s`;
}
const STATUS_META: Record<
  JobStatus,
  {
    label: string;
    variant: "queued" | "running" | "review" | "ready" | "destructive";
  }
> = {
  queued: { label: "queued", variant: "queued" },
  running: { label: "running", variant: "running" },
  needs_person_choice: { label: "needs_person_choice", variant: "review" },
  awaiting_frame_approval: { label: "aguardando aprovação", variant: "review" },
  needs_review: { label: "needs_review", variant: "review" },
  ready: { label: "ready", variant: "ready" },
  failed: { label: "failed", variant: "destructive" },
  expired: { label: "expired", variant: "destructive" },
  cancelled: { label: "cancelled", variant: "destructive" },
};

export function JobList({
  data,
  loading,
  page,
  onPageChange,
  onRefresh,
  onStatusUpdate,
}: JobListProps) {
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [approvalActionId, setApprovalActionId] = useState<string | null>(null);
  const [regeneratingId, setRegeneratingId] = useState<string | null>(null);
  const [reanimating, setReanimating] = useState(false);
  const [reanimatePrompt, setReanimatePrompt] = useState("");
  const [reanimateNegative, setReanimateNegative] = useState("");
  const [reanimateRecreateScene, setReanimateRecreateScene] = useState(false);
  const [reanimateResolution, setReanimateResolution] = useState<"480p" | "720p">("480p");
  const [reanimateDuration, setReanimateDuration] = useState<number>(5);
  const [videoAspectRatios, setVideoAspectRatios] = useState<Record<string, string>>({});
  const [selectingPersonId, setSelectingPersonId] = useState<string | null>(null);
  const [selectedJob, setSelectedJob] = useState<JobItem | null>(null);
  const [detailLoadingId, setDetailLoadingId] = useState<string | null>(null);
  const [liveIds, setLiveIds] = useState<Record<string, boolean>>({});
  const [progressByJob, setProgressByJob] = useState<
    Record<string, { progress?: number | null; stage_label?: string | null }>
  >({});
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [error, setError] = useState<string | null>(null);

  const items = data?.items ?? [];
  const hasInFlight = items.some(
    (j) => j.status === "queued" || j.status === "running"
  );

  // Tick every second while any job is running/queued so the elapsed timer & bar stay smooth.
  useEffect(() => {
    if (!hasInFlight) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasInFlight]);

  // Subscribe to SSE for active/queued jobs on the current page.
  useEffect(() => {
    const sources: EventSource[] = [];
    const activeJobs = items.filter(
      (job) => job.status !== "ready" && job.status !== "failed"
    );

    for (const job of activeJobs) {
      const source = api.subscribeJobEvents(
        job.id,
        (payload) => {
          setLiveIds((prev) => ({ ...prev, [job.id]: true }));
          if (payload.progress != null || payload.stage_label) {
            setProgressByJob((prev) => ({
              ...prev,
              [payload.job_id]: {
                progress: payload.progress ?? prev[payload.job_id]?.progress,
                stage_label:
                  payload.stage_label ?? prev[payload.job_id]?.stage_label,
              },
            }));
          }
          onStatusUpdate(payload.job_id, payload.status);
          if (payload.status === "deleted") {
            source.close();
          }
        },
        () => {
          setLiveIds((prev) => ({ ...prev, [job.id]: false }));
        }
      );
      sources.push(source);
    }

    return () => {
      for (const source of sources) {
        source.close();
      }
    };
    // Re-subscribe when the set of active job IDs on the page changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items.map((j) => `${j.id}:${j.status}`).join(",")]);

  async function handleInspect(jobId: string) {
    setError(null);
    setDetailLoadingId(jobId);
    try {
      const fresh = await api.getJob(jobId);
      setSelectedJob(fresh);
      setReanimatePrompt(fresh.compiled_prompt ?? "");
      setReanimateNegative(
        typeof fresh.params?.negative_prompt === "string"
          ? fresh.params.negative_prompt
          : ""
      );
      setReanimateRecreateScene(Boolean(fresh.params?.recreate_scene));
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível carregar os detalhes do job."
      );
    } finally {
      setDetailLoadingId(null);
    }
  }

  async function handleSelectPerson(jobId: string, personId: string) {
    setError(null);
    setSelectingPersonId(personId);
    try {
      await api.selectJobPerson(jobId, personId);
      const fresh = await api.getJob(jobId);
      setSelectedJob(fresh);
      await onRefresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível confirmar a pessoa escolhida."
      );
    } finally {
      setSelectingPersonId(null);
    }
  }

  async function handleReanimate(jobId: string, rebuildBaseFrame = false) {
    setError(null);
    setReanimating(true);
    try {
      await api.reanimateJob(jobId, {
        prompt: reanimatePrompt.trim() || undefined,
        negative_prompt: reanimateNegative.trim() || undefined,
        resolution: reanimateResolution,
        duration_s: reanimateDuration,
        recreate_scene: reanimateRecreateScene,
        raw_prompt: true,
        rebuild_base_frame: rebuildBaseFrame,
      });
      setSelectedJob(null);
      await onRefresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível reanimar o frame."
      );
    } finally {
      setReanimating(false);
    }
  }

  async function handleFrameApprovalAction(
    jobId: string,
    action: "approve" | "reject" | "cancel"
  ) {
    setError(null);
    setApprovalActionId(`${jobId}:${action}`);
    try {
      if (action === "approve") {
        await api.approveJob(jobId);
      } else if (action === "reject") {
        await api.rejectJob(jobId);
      } else {
        await api.cancelJob(jobId);
      }
      if (selectedJob?.id === jobId) {
        const fresh = await api.getJob(jobId);
        setSelectedJob(fresh);
      }
      await onRefresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível processar a ação no frame."
      );
    } finally {
      setApprovalActionId(null);
    }
  }

  async function handleRegenerateV3(jobId: string) {
    setError(null);
    setRegeneratingId(jobId);
    try {
      await api.regenerateJobV3(jobId);
      const fresh = await api.getJob(jobId);
      setSelectedJob(fresh);
      await onRefresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível regenerar a imagem v3."
      );
    } finally {
      setRegeneratingId(null);
    }
  }

  async function handleDelete(jobId: string) {
    setError(null);
    setDeletingId(jobId);
    try {
      await api.deleteJob(jobId);
      if (selectedJob?.id === jobId) {
        setSelectedJob(null);
      }
      await onRefresh();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível excluir o job."
      );
    } finally {
      setDeletingId(null);
    }
  }

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.limit)) : 1;

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between space-y-0">
        <div>
          <CardTitle className="text-lg">Seus jobs</CardTitle>
          <CardDescription>
            {data
              ? `${data.total} ${data.total === 1 ? "job" : "jobs"} no total • atualização ao vivo via SSE`
              : "Carregando fila..."}
          </CardDescription>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => void onRefresh()}
          disabled={loading}
        >
          <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          Atualizar
        </Button>
      </CardHeader>

      <CardContent className="space-y-4">
        {error && <Alert variant="destructive">{error}</Alert>}

        {selectedJob && (
          <div className="rounded-lg border border-primary/30 bg-primary/5 p-4 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-foreground">
                Detalhes do job {selectedJob.id}
              </span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setSelectedJob(null)}
              >
                Fechar
              </Button>
            </div>
            <dl className="mt-2 grid gap-1 sm:grid-cols-2">
              <div>
                <dt className="text-muted-foreground">Status / Step</dt>
                <dd className="font-mono">
                  {selectedJob.status} ({selectedJob.current_step})
                </dd>
              </div>
              <div>
                <dt className="text-muted-foreground">Chave no bucket</dt>
                <dd className="truncate font-mono">{selectedJob.source_key}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">Criado em</dt>
                <dd>{new Date(selectedJob.created_at).toLocaleString("pt-BR")}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">URL assinada (15 min)</dt>
                <dd className="flex flex-wrap gap-3">
                  <a
                    href={selectedJob.source_url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-primary underline"
                  >
                    Imagem original
                  </a>
                  {selectedJob.result_frame_url && (
                    <a
                      href={selectedJob.result_frame_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-primary underline"
                    >
                      Frame editado
                    </a>
                  )}
                  {selectedJob.result_video_url && (
                    <a
                      href={selectedJob.result_video_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-primary underline"
                    >
                      Baixar MP4
                    </a>
                  )}
                </dd>
              </div>
              {selectedJob.error_code && (
                <div>
                  <dt className="text-muted-foreground">Código de erro</dt>
                  <dd className="font-mono text-destructive">
                    {selectedJob.error_code}
                  </dd>
                </div>
              )}
              {selectedJob.video_seed !== null && (
                <div>
                  <dt className="text-muted-foreground">Seed do vídeo</dt>
                  <dd className="font-mono">{selectedJob.video_seed}</dd>
                </div>
              )}
              {selectedJob.compiled_prompt && (
                <div className="sm:col-span-2">
                  <dt className="text-muted-foreground">Prompt compilado</dt>
                  <dd className="text-foreground/90">
                    {selectedJob.compiled_prompt}
                  </dd>
                </div>
              )}
            </dl>
            {selectedJob.status === "needs_person_choice" && (() => {
              const rawPersons =
                (selectedJob.steps?.head_swap_video?.persons as
                  | Array<{ id: string; age?: number | null; gender?: string }>
                  | undefined) ??
                (selectedJob.steps?.edit_frame?.persons as
                  | Array<{ id: string; age?: number | null; gender?: string }>
                  | undefined) ??
                [];
              if (!Array.isArray(rawPersons) || rawPersons.length === 0) return null;
              return (
                <div className="mt-3 rounded-xl border border-primary/50 bg-secondary/70 p-3 space-y-2.5">
                  <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
                    <Users className="h-4 w-4 text-primary" />
                    Foram detectadas {rawPersons.length} pessoas — escolha qual substituir:
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {rawPersons.map((p, idx) => (
                      <Button
                        key={p.id}
                        type="button"
                        size="sm"
                        variant="outline"
                        className="justify-between"
                        disabled={selectingPersonId !== null}
                        onClick={() => void handleSelectPerson(selectedJob.id, p.id)}
                      >
                        <span>
                          Pessoa #{idx + 1}
                          {p.gender ? ` (${p.gender}` : ""}
                          {p.age != null ? `${p.gender ? ", " : " ("}~${Math.round(p.age)} anos)` : p.gender ? ")" : ""}
                        </span>
                        {selectingPersonId === p.id && (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        )}
                      </Button>
                    ))}
                  </div>
                </div>
              );
            })()}
            {selectedJob.result_frame_url && !selectedJob.result_video_url && (
              <div className="mt-3 space-y-3">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={selectedJob.result_frame_url}
                  alt="Frame gerado"
                  className="max-h-96 rounded-md border border-border object-contain"
                />
                {selectedJob.status === "awaiting_frame_approval" && (
                  <div className="flex flex-wrap items-center gap-2 rounded-xl border border-primary/40 bg-secondary/70 p-3">
                    <span className="w-full text-xs font-semibold text-foreground">
                      Preview do frame pronto (nenhum crédito debitado ainda):
                    </span>
                    <button
                      type="button"
                      disabled={approvalActionId !== null}
                      onClick={() =>
                        void handleFrameApprovalAction(selectedJob.id, "approve")
                      }
                      className="btn-neon-cta inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs disabled:opacity-50"
                    >
                      {approvalActionId === `${selectedJob.id}:approve` && (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      )}
                      Aprovar e gerar vídeo
                    </button>
                    {(selectedJob.frame_reject_count ?? 0) < 2 && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={approvalActionId !== null}
                        onClick={() =>
                          void handleFrameApprovalAction(selectedJob.id, "reject")
                        }
                      >
                        {approvalActionId === `${selectedJob.id}:reject` && (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        )}
                        Gerar outro ({2 - (selectedJob.frame_reject_count ?? 0)} grátis)
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={approvalActionId !== null}
                      onClick={() =>
                        void handleFrameApprovalAction(selectedJob.id, "cancel")
                      }
                    >
                      Cancelar (sem débito)
                    </Button>
                  </div>
                )}
              </div>
            )}
            {selectedJob.result_video_url && (
              <div className="mt-3 flex justify-center">
                <video
                  src={selectedJob.result_video_url}
                  controls
                  playsInline
                  onLoadedMetadata={(e) => {
                    const v = e.currentTarget;
                    if (v.videoWidth > 0 && v.videoHeight > 0) {
                      setVideoAspectRatios((prev) => ({
                        ...prev,
                        [selectedJob.id]: `${v.videoWidth} / ${v.videoHeight}`,
                      }));
                    }
                  }}
                  style={
                    videoAspectRatios[selectedJob.id]
                      ? { aspectRatio: videoAspectRatios[selectedJob.id] }
                      : undefined
                  }
                  className="max-h-[540px] w-auto max-w-full rounded-md border border-border bg-black object-contain"
                />
              </div>
            )}
            {selectedJob.result_frame_url && (
              <div className="mt-3 rounded-xl border border-primary/40 bg-secondary/70 p-3 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-foreground">
                    Reanimar este frame (0 créditos DeepStrip — pula o edit_frame)
                  </span>
                  <span className="text-[10px] text-muted-foreground">
                    {reanimatePrompt.length}/2500
                  </span>
                </div>
                <textarea
                  rows={4}
                  maxLength={2500}
                  value={reanimatePrompt}
                  onChange={(e) => setReanimatePrompt(e.target.value)}
                  placeholder="Descreva o prompt completo da cena e movimento (sem sufixo fixo)..."
                  className="w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-xs leading-relaxed"
                />
                <input
                  type="text"
                  maxLength={1000}
                  value={reanimateNegative}
                  onChange={(e) => setReanimateNegative(e.target.value)}
                  placeholder="Prompt negativo opcional (ex.: blurry, distorted face, watermark)"
                  className="w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-xs"
                />
                <label className="flex items-center gap-2 text-xs text-foreground cursor-pointer">
                  <input
                    type="checkbox"
                    checked={reanimateRecreateScene}
                    onChange={(e) => setReanimateRecreateScene(e.target.checked)}
                    className="h-3.5 w-3.5 accent-primary"
                  />
                  <span>
                    Recriar em novo cenário mantendo rosto/corpo (2 etapas no RunPod)
                  </span>
                </label>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <select
                      value={reanimateResolution}
                      onChange={(e) =>
                        setReanimateResolution(e.target.value as "480p" | "720p")
                      }
                      className="rounded-lg border border-input bg-background px-2.5 py-1 text-xs"
                    >
                      <option value="480p">480p (econômico)</option>
                      <option value="720p">720p</option>
                    </select>
                    <select
                      value={reanimateDuration}
                      onChange={(e) => setReanimateDuration(Number(e.target.value))}
                      className="rounded-lg border border-input bg-background px-2.5 py-1 text-xs"
                    >
                      <option value={5}>5s</option>
                      <option value={10}>10s</option>
                    </select>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={reanimating}
                      onClick={() => void handleReanimate(selectedJob.id, true)}
                    >
                      Refazer o frame
                    </Button>
                    <button
                      type="button"
                      disabled={reanimating}
                      onClick={() => void handleReanimate(selectedJob.id, false)}
                      className="btn-neon-cta inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs disabled:opacity-50"
                    >
                      {reanimating && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                      Reanimar vídeo agora
                    </button>
                  </div>
                </div>
              </div>
            )}
            {selectedJob.steps?.edit_frame?.provider_mode === "v3" &&
              !selectedJob.steps?.edit_frame?.regenerated && (
                <div className="mt-3 flex justify-end">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={regeneratingId === selectedJob.id}
                    onClick={() => void handleRegenerateV3(selectedJob.id)}
                  >
                    {regeneratingId === selectedJob.id && (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    )}
                    Regenerar grátis (DeepStrip v3)
                  </Button>
                </div>
              )}
          </div>
        )}

        {loading && items.length === 0 ? (
          <div className="flex items-center justify-center py-12 text-sm text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            Carregando jobs...
          </div>
        ) : items.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border py-12 text-center text-sm text-muted-foreground">
            Nenhum job ainda. Envie uma foto acima para criar o primeiro.
          </div>
        ) : (
          <div className="divide-y divide-border rounded-lg border border-border">
            {items.map((job) => {
              const statusMeta = STATUS_META[job.status];
              const isLive = Boolean(liveIds[job.id]);
              return (
                <div
                  key={job.id}
                  className="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="flex items-center gap-4 min-w-0">
                    {/\.(mp4|webm|mov)$/i.test(job.source_key) ? (
                      <div className="flex h-14 w-14 flex-shrink-0 items-center justify-center rounded-md border border-border bg-secondary">
                        <Film className="h-6 w-6 text-primary" />
                      </div>
                    ) : (
                      /* eslint-disable-next-line @next/next/no-img-element */
                      <img
                        src={job.source_url}
                        alt={`Miniatura do job ${job.id}`}
                        className="h-14 w-14 flex-shrink-0 rounded-md border border-border bg-muted object-cover"
                      />
                    )}
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-sm font-medium">
                          {job.id.slice(0, 8)}...
                        </span>
                        <Badge variant={statusMeta.variant}>
                          {statusMeta.label}
                        </Badge>
                        <Badge variant="outline" className="text-[10px]">
                          {job.mode}
                        </Badge>
                        {isLive && (
                          <span className="inline-flex items-center gap-1 text-xs text-emerald-400">
                            <Radio className="h-3 w-3" />
                            SSE
                          </span>
                        )}
                      </div>
                      <p className="truncate font-mono text-xs text-muted-foreground">
                        {job.source_key}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        Criado em{" "}
                        {new Date(job.created_at).toLocaleString("pt-BR")}
                      </p>
                      {(job.status === "queued" || job.status === "running") && (() => {
                        const eta = MODE_ETA[job.mode] ?? {
                          expectedSec: 180,
                          label: "2–5 min",
                        };
                        const elapsedSec = Math.max(
                          0,
                          (nowMs - new Date(job.created_at).getTime()) / 1000
                        );
                        const liveProg = progressByJob[job.id];
                        const fallbackPct =
                          job.status === "queued"
                            ? 8
                            : Math.min(
                                95,
                                Math.max(
                                  12,
                                  Math.round((elapsedSec / eta.expectedSec) * 85) + 10
                                )
                              );
                        const pct =
                          liveProg?.progress != null
                            ? Math.min(99, Math.max(fallbackPct, liveProg.progress))
                            : fallbackPct;
                        const stageLabel =
                          liveProg?.stage_label ||
                          (job.status === "queued"
                            ? "Aguardando fila..."
                            : "Processando na GPU...");
                        return (
                          <div className="mt-2 max-w-md space-y-1">
                            <div className="flex items-center justify-between text-[11px]">
                              <span className="font-medium text-foreground">
                                {stageLabel}
                              </span>
                              <span className="font-mono text-[#FF2D95]">
                                {pct}%
                              </span>
                            </div>
                            <div className="h-2 w-full overflow-hidden rounded-full bg-secondary">
                              <div
                                className="h-full rounded-full bg-gradient-to-r from-[#A855F7] to-[#FF2D95] transition-all duration-700"
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                            <div className="flex items-center justify-between text-[10px] text-muted-foreground">
                              <span>Decorrido: {formatElapsed(elapsedSec)}</span>
                              <span>Estimativa: {eta.label}</span>
                            </div>
                          </div>
                        );
                      })()}
                    </div>
                  </div>

                  <div className="flex items-center gap-2 self-end sm:self-center">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => void handleInspect(job.id)}
                      disabled={detailLoadingId === job.id}
                    >
                      {detailLoadingId === job.id ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Eye className="h-4 w-4" />
                      )}
                      Detalhes
                    </Button>
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      onClick={() => void handleDelete(job.id)}
                      disabled={deletingId === job.id}
                    >
                      {deletingId === job.id ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Trash2 className="h-4 w-4" />
                      )}
                      Excluir
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {data && data.total > data.limit && (
          <div className="flex items-center justify-between pt-2 text-sm">
            <span className="text-muted-foreground">
              Página {page} de {totalPages}
            </span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => onPageChange(Math.max(1, page - 1))}
                disabled={page <= 1 || loading}
              >
                <ChevronLeft className="h-4 w-4" />
                Anterior
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => onPageChange(page + 1)}
                disabled={!data.has_next || loading}
              >
                Próxima
                <ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
