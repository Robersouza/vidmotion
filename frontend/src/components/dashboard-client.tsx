"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Coins, Loader2, LogOut } from "lucide-react";

import { JobList } from "@/components/job-list";
import { UploadDropzone } from "@/components/upload-dropzone";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  ApiError,
  JobListResponse,
  JobStatus,
  UserPublic,
  api,
} from "@/lib/api";

const PAGE_LIMIT = 10;

export function DashboardClient() {
  const router = useRouter();
  const [user, setUser] = useState<UserPublic | null>(null);
  const [deepstripCredits, setDeepstripCredits] = useState<number | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [loggingOut, setLoggingOut] = useState(false);

  const [page, setPage] = useState(1);
  const [jobsData, setJobsData] = useState<JobListResponse | null>(null);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);

  const fetchJobs = useCallback(async (targetPage: number) => {
    setJobsLoading(true);
    setPageError(null);
    try {
      const response = await api.listJobs(targetPage, PAGE_LIMIT);
      setJobsData(response);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login");
        return;
      }
      setPageError(
        err instanceof ApiError
          ? err.detail
          : "Erro ao carregar a lista de jobs."
      );
    } finally {
      setJobsLoading(false);
    }
  }, [router]);

  useEffect(() => {
    let active = true;
    async function loadSession() {
      try {
        const me = await api.getMe();
        if (!active) {
          return;
        }
        setUser(me);
        if (me.role === "admin") {
          api
            .getDeepStripBalance()
            .then((b) => {
              if (active) setDeepstripCredits(b.credits);
            })
            .catch(() => undefined);
        }
        await fetchJobs(1);
      } catch (err) {
        if (!active) {
          return;
        }
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setPageError("Não foi possível verificar sua sessão.");
      } finally {
        if (active) {
          setAuthLoading(false);
        }
      }
    }
    void loadSession();
    return () => {
      active = false;
    };
  }, [fetchJobs, router]);

  async function handlePageChange(nextPage: number) {
    setPage(nextPage);
    await fetchJobs(nextPage);
  }

  async function handleJobCreated() {
    setPage(1);
    await Promise.all([
      fetchJobs(1),
      api
        .getMe()
        .then(setUser)
        .catch(() => undefined),
    ]);
  }

  function handleStatusUpdate(jobId: string, nextStatus: JobStatus | "deleted") {
    if (nextStatus === "deleted") {
      setJobsData((prev) =>
        prev
          ? {
              ...prev,
              total: Math.max(0, prev.total - 1),
              items: prev.items.filter((item) => item.id !== jobId),
            }
          : prev
      );
      return;
    }

    setJobsData((prev) =>
      prev
        ? {
            ...prev,
            items: prev.items.map((item) =>
              item.id === jobId ? { ...item, status: nextStatus } : item
            ),
          }
        : prev
    );
  }

  async function handleLogout() {
    setLoggingOut(true);
    try {
      await api.logout();
      router.replace("/login");
      router.refresh();
    } catch {
      router.replace("/login");
    } finally {
      setLoggingOut(false);
    }
  }

  if (authLoading) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-5 w-5 animate-spin" />
          Verificando sessão...
        </div>
      </main>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b border-border/60">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-4 px-6 py-4">
          <Link
            href="/dashboard"
            className="flex items-center gap-2 font-semibold tracking-tight"
          >
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground text-sm font-bold">
              VM
            </span>
            <span>VidMotion</span>
            <Badge variant="outline" className="ml-1 text-[11px]">
              Fase 2
            </Badge>
          </Link>

          {user && (
            <div className="flex flex-wrap items-center gap-3">
              {deepstripCredits !== null && (
                <Badge variant="outline" className="gap-1.5 py-1">
                  DeepStrip: {deepstripCredits} cr
                </Badge>
              )}
              <Badge variant="secondary" className="gap-1.5 py-1">
                <Coins className="h-3.5 w-3.5 text-amber-400" />
                {user.credits} créditos
              </Badge>
              <span className="text-sm text-muted-foreground">{user.email}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void handleLogout()}
                disabled={loggingOut}
              >
                {loggingOut ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <LogOut className="h-4 w-4" />
                )}
                Sair
              </Button>
            </div>
          )}
        </div>
      </header>

      <main className="mx-auto max-w-5xl space-y-6 px-6 py-8">
        {pageError && <Alert variant="destructive">{pageError}</Alert>}

        <UploadDropzone onJobCreated={handleJobCreated} />

        <JobList
          data={jobsData}
          loading={jobsLoading}
          page={page}
          onPageChange={(nextPage) => void handlePageChange(nextPage)}
          onRefresh={() => fetchJobs(page)}
          onStatusUpdate={handleStatusUpdate}
        />
      </main>
    </div>
  );
}
