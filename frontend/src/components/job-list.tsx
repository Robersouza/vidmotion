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
  needs_review: { label: "needs_review", variant: "review" },
  ready: { label: "ready", variant: "ready" },
  failed: { label: "failed", variant: "destructive" },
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
  const [regeneratingId, setRegeneratingId] = useState<string | null>(null);
  const [selectingPersonId, setSelectingPersonId] = useState<string | null>(null);
  const [selectedJob, setSelectedJob] = useState<JobItem | null>(null);
  const [detailLoadingId, setDetailLoadingId] = useState<string | null>(null);
  const [liveIds, setLiveIds] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);

  const items = data?.items ?? [];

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
              <div className="mt-3">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={selectedJob.result_frame_url}
                  alt="Frame gerado"
                  className="max-h-96 rounded-md border border-border object-contain"
                />
              </div>
            )}
            {selectedJob.result_video_url && (
              <div className="mt-3">
                <video
                  src={selectedJob.result_video_url}
                  controls
                  playsInline
                  className="max-h-96 w-full rounded-md border border-border bg-black"
                />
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
