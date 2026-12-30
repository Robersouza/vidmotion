"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  Bell,
  Bookmark,
  Coins,
  Film,
  FolderOpen,
  Heart,
  History,
  Home,
  Loader2,
  LogOut,
  Settings2,
  Sparkles,
  Trash2,
  Wand2,
} from "lucide-react";

import { AdminCatalogPanel } from "@/components/admin-catalog-panel";
import { JobList } from "@/components/job-list";
import { StudioTab, UploadDropzone } from "@/components/upload-dropzone";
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
import {
  AnimationTemplateItem,
  ApiError,
  GalleryItem,
  JobListResponse,
  JobStatus,
  TemplateItem,
  UserPublic,
  api,
} from "@/lib/api";

type DashboardSection = "studio" | "catalog" | "gallery" | "history" | "admin_catalog";

const PAGE_LIMIT = 10;

export function DashboardClient() {
  const router = useRouter();
  const [user, setUser] = useState<UserPublic | null>(null);
  const [deepstripCredits, setDeepstripCredits] = useState<number | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [loggingOut, setLoggingOut] = useState(false);

  const [section, setSection] = useState<DashboardSection>("studio");
  const [studioTab, setStudioTab] = useState<StudioTab>("fal_i2v");
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(null);
  const [selectedAnimTemplateId, setSelectedAnimTemplateId] = useState<number | null>(null);
  const [selectedRefVideoKey, setSelectedRefVideoKey] = useState<string | null>(null);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const [page, setPage] = useState(1);
  const [jobsData, setJobsData] = useState<JobListResponse | null>(null);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);

  const [templates, setTemplates] = useState<TemplateItem[]>([]);
  const [animTemplates, setAnimTemplates] = useState<AnimationTemplateItem[]>([]);
  const [uploadingAnimPreviewId, setUploadingAnimPreviewId] = useState<number | null>(
    null
  );
  const [catalogFilter, setCatalogFilter] = useState<
    "all" | "fal" | "animate" | "swap" | "liked" | "favorited"
  >("all");

  const [gallery, setGallery] = useState<GalleryItem[]>([]);
  const [galleryLoading, setGalleryLoading] = useState(false);

  const [notifOpen, setNotifOpen] = useState(false);
  const [notifications, setNotifications] = useState<string[]>([]);

  // Parse ?tab= and ?template= query params on mount
  useEffect(() => {
    if (typeof window === "undefined") return;
    const sp = new URLSearchParams(window.location.search);
    const tab = sp.get("tab") as StudioTab | null;
    if (
      tab &&
      ["fal_i2v", "animate_photo", "video_swap", "undress", "photo_swap"].includes(tab)
    ) {
      setStudioTab(tab);
      setSection("studio");
    }
    const tpl = sp.get("template");
    if (tpl && /^\d+$/.test(tpl)) {
      setSelectedTemplateId(Number(tpl));
      setStudioTab("fal_i2v");
      setSection("studio");
    }
  }, []);

  const fetchJobs = useCallback(
    async (targetPage: number) => {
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
    },
    [router]
  );

  const fetchGallery = useCallback(async () => {
    setGalleryLoading(true);
    try {
      const items = await api.listGallery();
      setGallery(items);
    } catch {
      // ignore
    } finally {
      setGalleryLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    async function loadSession() {
      try {
        const me = await api.getMe();
        if (!active) return;
        setUser(me);
        if (me.role === "admin") {
          api
            .getDeepStripBalance()
            .then((b) => {
              if (active) setDeepstripCredits(b.credits);
            })
            .catch(() => undefined);
        }
        api
          .listTemplates()
          .then((list) => {
            if (active) setTemplates(list);
          })
          .catch(() => undefined);
        api
          .listAnimationTemplates()
          .then((list) => {
            if (active) setAnimTemplates(list);
          })
          .catch(() => undefined);
        await fetchJobs(1);
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setPageError("Não foi possível verificar sua sessão.");
      } finally {
        if (active) setAuthLoading(false);
      }
    }
    void loadSession();
    return () => {
      active = false;
    };
  }, [fetchJobs, router]);

  useEffect(() => {
    if (section === "gallery" && user) {
      void fetchGallery();
    }
  }, [section, user, fetchGallery]);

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
    if (nextStatus === "ready" || nextStatus === "failed") {
      setNotifications((prev) => [
        `Job ${jobId.slice(0, 8)} finalizou (${nextStatus})`,
        ...prev.slice(0, 9),
      ]);
    }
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

  async function handleToggleLike(tplId: number) {
    try {
      const res = await api.toggleTemplateLike(tplId);
      setTemplates((prev) =>
        prev.map((t) =>
          t.id === tplId
            ? { ...t, liked: res.liked, likes_count: res.likes_count }
            : t
        )
      );
    } catch {
      // ignore
    }
  }

  async function handleToggleFavorite(tplId: number) {
    try {
      const res = await api.toggleTemplateFavorite(tplId);
      setTemplates((prev) =>
        prev.map((t) =>
          t.id === tplId ? { ...t, favorited: res.favorited } : t
        )
      );
    } catch {
      // ignore
    }
  }

  async function handleUploadAnimPreview(templateId: number, file: File) {
    setUploadingAnimPreviewId(templateId);
    setPageError(null);
    try {
      const res = await api.uploadAnimationTemplatePreview(templateId, file);
      setAnimTemplates((prev) =>
        prev.map((t) =>
          t.id === templateId
            ? { ...t, preview_key: res.preview_key, preview_url: res.preview_url }
            : t
        )
      );
    } catch (err) {
      setPageError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível enviar o preview da cena."
      );
    } finally {
      setUploadingAnimPreviewId(null);
    }
  }

  async function handleDeleteGalleryItem(uploadId: string) {
    try {
      await api.deleteGalleryItem(uploadId);
      setGallery((prev) => prev.filter((item) => item.id !== uploadId));
    } catch {
      // ignore
    }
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
      <main className="flex min-h-screen items-center justify-center bg-background">
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-5 w-5 animate-spin text-primary" />
          Carregando estúdio...
        </div>
      </main>
    );
  }

  const filteredTemplates = templates.filter((t) => {
    if (catalogFilter === "animate") return false;
    if (catalogFilter === "swap") return Boolean(t.reference_video_key);
    if (catalogFilter === "liked") return Boolean(t.liked);
    if (catalogFilter === "favorited") return Boolean(t.favorited);
    return true;
  });

  const showAnimTemplates =
    catalogFilter === "all" || catalogFilter === "animate";

  const studioShortcuts: { id: StudioTab; label: string; badge?: string }[] = [
    { id: "fal_i2v", label: "Imagem → Vídeo", badge: "HOT" },
    { id: "video_swap", label: "Swap em Vídeo", badge: "NOVO" },
    { id: "animate_photo", label: "Animate Photo", badge: "NOVO" },
    { id: "undress", label: "Undress v3/v2" },
    { id: "photo_swap", label: "Swap em Foto" },
  ];

  return (
    <div className="flex min-h-screen bg-background pb-20 lg:pb-0">
      {/* Desktop Left Sidebar */}
      <aside className="hidden lg:flex lg:w-64 lg:flex-col lg:sticky lg:top-0 lg:h-screen border-r border-border bg-secondary/90 p-4 justify-between">
        <div className="space-y-6">
          <Link href="/" className="flex items-center gap-2.5 px-2">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-[#FF2D95] to-[#A855F7] text-xs font-extrabold text-white">
              VM
            </span>
            <span className="text-lg font-extrabold italic neon-brand-text">
              VidMotion
            </span>
          </Link>

          <div className="space-y-1">
            <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
              Gerar
            </div>
            {studioShortcuts.map((item) => {
              const active = section === "studio" && studioTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => {
                    setSection("studio");
                    setStudioTab(item.id);
                  }}
                  className={`flex w-full items-center justify-between rounded-xl px-3 py-2 text-xs font-medium transition-colors ${
                    active
                      ? "border border-primary/60 bg-primary/15 text-foreground"
                      : "text-muted-foreground hover:bg-card hover:text-foreground"
                  }`}
                >
                  <span>{item.label}</span>
                  {item.badge && (
                    <span
                      className={`rounded-full px-1.5 py-0.5 text-[9px] font-bold ${
                        item.badge === "HOT"
                          ? "bg-red-500 text-white"
                          : "bg-[#3B82F6] text-white"
                      }`}
                    >
                      {item.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          <div className="space-y-1">
            <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
              Navegação
            </div>
            {[
              { id: "catalog" as const, label: "Catálogo de Cenas", icon: Sparkles },
              { id: "gallery" as const, label: "Minha Galeria", icon: FolderOpen },
              { id: "history" as const, label: "Histórico de Jobs", icon: History },
              ...(user?.role === "admin"
                ? [{ id: "admin_catalog" as const, label: "Admin Catálogo", icon: Settings2 }]
                : []),
            ].map((nav) => {
              const active = section === nav.id;
              return (
                <button
                  key={nav.id}
                  type="button"
                  onClick={() => setSection(nav.id)}
                  className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-xs font-medium transition-colors ${
                    active
                      ? "border border-primary/60 bg-primary/15 text-foreground"
                      : "text-muted-foreground hover:bg-card hover:text-foreground"
                  }`}
                >
                  <nav.icon className="h-4 w-4" />
                  {nav.label}
                </button>
              );
            })}
            {user?.role === "admin" && (
              <Link
                href="/admin/prompts"
                className="flex w-full items-center gap-2.5 rounded-xl border border-primary/40 bg-primary/10 px-3 py-2 text-xs font-semibold text-primary transition-colors hover:bg-primary/20"
              >
                <Wand2 className="h-4 w-4" />
                Prompts &amp; Importar em Lote
              </Link>
            )}
          </div>
        </div>

        {/* Sidebar Footer Credits */}
        {user && (
          <div className="space-y-3 rounded-xl border border-border bg-card p-3">
            <div className="flex items-center justify-between text-xs">
              <span className="text-muted-foreground">Saldo</span>
              <span className="inline-flex items-center gap-1 font-bold text-[#3B82F6]">
                <Coins className="h-3.5 w-3.5 text-[#F5C518]" />
                {user.credits} cr
              </span>
            </div>
            {deepstripCredits !== null && (
              <div className="flex items-center justify-between text-[11px]">
                <span className="text-muted-foreground">DeepStrip API</span>
                <span className="font-mono text-[#FF2D95]">{deepstripCredits} cr</span>
              </div>
            )}
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="w-full"
              onClick={() => void handleLogout()}
              disabled={loggingOut}
            >
              {loggingOut ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <LogOut className="h-3.5 w-3.5" />
              )}
              Sair
            </Button>
          </div>
        )}
      </aside>

      {/* Main Content Area */}
      <div className="flex-1 min-w-0">
        {/* Sticky Translucent Topbar */}
        <header className="sticky top-0 z-20 border-b border-border/70 bg-background/80 backdrop-blur-md">
          <div className="mx-auto flex max-w-5xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
            <Link href="/" className="flex items-center gap-2 lg:hidden">
              <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-[#FF2D95] to-[#A855F7] text-[11px] font-extrabold text-white">
                VM
              </span>
              <span className="font-extrabold italic neon-brand-text">
                VidMotion
              </span>
            </Link>

            <div className="hidden lg:block text-xs text-muted-foreground">
              Estúdio unificado • DeepStrip + fal.ai
            </div>

            {user && (
              <div className="flex items-center gap-2.5">
                {/* Notifications Bell */}
                <div className="relative">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setNotifOpen((o) => !o)}
                    className="relative"
                  >
                    <Bell className="h-4 w-4" />
                    {notifications.length > 0 && (
                      <span className="absolute right-1 top-1 h-2 w-2 rounded-full bg-[#FF2D95]" />
                    )}
                  </Button>
                  {notifOpen && (
                    <div className="absolute right-0 mt-2 w-64 rounded-xl border border-border bg-card p-3 shadow-xl z-40">
                      <div className="flex items-center justify-between pb-2 text-xs font-semibold">
                        <span>Notificações</span>
                        {notifications.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setNotifications([])}
                            className="text-[11px] text-primary"
                          >
                            Limpar
                          </button>
                        )}
                      </div>
                      {notifications.length === 0 ? (
                        <p className="text-xs text-muted-foreground">
                          Sem notificações novas.
                        </p>
                      ) : (
                        <ul className="space-y-1.5 text-xs">
                          {notifications.map((n, i) => (
                            <li
                              key={`${n}-${i}`}
                              className="rounded-lg bg-secondary px-2.5 py-1.5"
                            >
                              {n}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}
                </div>

                <Badge variant="secondary" className="gap-1.5 py-1">
                  <Coins className="h-3.5 w-3.5 text-[#F5C518]" />
                  {user.credits} cr
                </Badge>
                <span className="hidden sm:inline text-xs text-muted-foreground">
                  {user.email}
                </span>
              </div>
            )}
          </div>
        </header>

        <main className="mx-auto max-w-5xl space-y-6 px-4 py-6 sm:px-6">
          {pageError && <Alert variant="destructive">{pageError}</Alert>}

          {section === "studio" && (
            <>
              <UploadDropzone
                onJobCreated={handleJobCreated}
                userCredits={user?.credits ?? 0}
                activeTab={studioTab}
                onTabChange={setStudioTab}
                initialTemplateId={selectedTemplateId}
                initialAnimTemplateId={selectedAnimTemplateId}
                initialRefVideoKey={selectedRefVideoKey}
              />
              <JobList
                data={jobsData}
                loading={jobsLoading}
                page={page}
                onPageChange={(nextPage) => void handlePageChange(nextPage)}
                onRefresh={() => fetchJobs(page)}
                onStatusUpdate={handleStatusUpdate}
              />
            </>
          )}

          {section === "catalog" && (
            <Card className="rounded-2xl">
              <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0">
                <div>
                  <CardTitle className="text-lg">Catálogo de Cenas</CardTitle>
                  <CardDescription>
                    Curta, favorite ou clique em qualquer cena para abrir direto no estúdio.
                  </CardDescription>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {(
                    [
                      ["all", "Todos"],
                      ["fal", `fal.ai I2V (${templates.length})`],
                      ["animate", `DeepStrip Animate (${animTemplates.length})`],
                      ["swap", "Swap em Vídeo"],
                      ["liked", "Curtidas"],
                      ["favorited", "Favoritos"],
                    ] as const
                  ).map(([f, label]) => (
                    <Button
                      key={f}
                      type="button"
                      size="sm"
                      variant={catalogFilter === f ? "default" : "outline"}
                      onClick={() => setCatalogFilter(f)}
                    >
                      {label}
                    </Button>
                  ))}
                </div>
              </CardHeader>
              <CardContent className="space-y-6">
                {filteredTemplates.length > 0 && (
                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {filteredTemplates.map((tpl) => {
                      const isVideoPreview = Boolean(
                        tpl.preview_key && /\.(mp4|webm|mov)$/i.test(tpl.preview_key)
                      );
                      return (
                        <div
                          key={tpl.id}
                          className="flex flex-col justify-between overflow-hidden rounded-xl border border-border bg-secondary/50"
                        >
                          {tpl.preview_url && (
                            <div className="relative h-44 w-full bg-black">
                              {isVideoPreview ? (
                                <video
                                  src={tpl.preview_url}
                                  autoPlay
                                  loop
                                  muted
                                  playsInline
                                  className="h-full w-full object-cover"
                                />
                              ) : (
                                /* eslint-disable-next-line @next/next/no-img-element */
                                <img
                                  src={tpl.preview_url}
                                  alt={tpl.name_pt}
                                  className="h-full w-full object-cover"
                                />
                              )}
                            </div>
                          )}
                          <div className="flex flex-1 flex-col justify-between p-4">
                            <div>
                              <div className="flex items-center justify-between">
                                <span className="text-xs font-semibold text-[#FF2D95]">
                                  {tpl.credit_cost} cr • {tpl.duration_s}s
                                </span>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    onClick={() => void handleToggleLike(tpl.id)}
                                    className="inline-flex items-center gap-1 rounded-full bg-card px-2 py-1 text-xs hover:text-[#FF2D95]"
                                  >
                                    <Heart
                                      className={`h-3.5 w-3.5 ${
                                        tpl.liked ? "fill-[#FF2D95] text-[#FF2D95]" : ""
                                      }`}
                                    />
                                    {tpl.likes_count ?? 0}
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => void handleToggleFavorite(tpl.id)}
                                    className="inline-flex items-center rounded-full bg-card p-1 hover:text-[#F5C518]"
                                  >
                                    <Bookmark
                                      className={`h-3.5 w-3.5 ${
                                        tpl.favorited
                                          ? "fill-[#F5C518] text-[#F5C518]"
                                          : ""
                                      }`}
                                    />
                                  </button>
                                </div>
                              </div>
                              <h3 className="mt-2 font-bold text-sm">{tpl.name_pt}</h3>
                              <div className="mt-2 flex flex-wrap gap-1">
                                {(tpl.tags ?? []).map((tag) => (
                                  <span
                                    key={tag}
                                    className="rounded bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground"
                                  >
                                    #{tag}
                                  </span>
                                ))}
                              </div>
                            </div>
                            <Button
                              type="button"
                              size="sm"
                              className="mt-4 w-full"
                              onClick={() => {
                                if (tpl.reference_video_key) {
                                  setSelectedRefVideoKey(tpl.reference_video_key);
                                  setStudioTab("video_swap");
                                } else {
                                  setSelectedTemplateId(tpl.id);
                                  setStudioTab("fal_i2v");
                                }
                                setSection("studio");
                              }}
                            >
                              <Wand2 className="h-3.5 w-3.5" />
                              {tpl.reference_video_key
                                ? "Usar no Swap em Vídeo"
                                : "Usar no Estúdio"}
                            </Button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {showAnimTemplates && animTemplates.length > 0 && (
                  <div className="space-y-3">
                    <h3 className="text-sm font-bold text-muted-foreground">
                      DeepStrip Animate Photo ({animTemplates.length} cenas prontas)
                    </h3>
                    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                      {animTemplates.map((at) => {
                        const mediaUrl = at.preview_url || at.thumbnail_url || null;
                        const isVideo = Boolean(
                          (at.preview_key && /\.(mp4|webm|mov)$/i.test(at.preview_key)) ||
                            (mediaUrl && /\.(mp4|webm|mov)(\?|$)/i.test(mediaUrl))
                        );
                        return (
                          <div
                            key={at.id}
                            className="flex flex-col justify-between overflow-hidden rounded-xl border border-border bg-secondary/50"
                          >
                            {mediaUrl && (
                              <div className="relative h-44 w-full bg-black">
                                {isVideo ? (
                                  <video
                                    src={mediaUrl}
                                    poster={at.thumbnail_url ?? undefined}
                                    autoPlay
                                    loop
                                    muted
                                    playsInline
                                    className="h-full w-full object-cover"
                                  />
                                ) : (
                                  /* eslint-disable-next-line @next/next/no-img-element */
                                  <img
                                    src={mediaUrl}
                                    alt={at.name_pt || at.name}
                                    loading="lazy"
                                    className="h-full w-full object-cover"
                                  />
                                )}
                              </div>
                            )}
                            <div className="flex flex-1 flex-col justify-between p-3.5">
                              <div>
                                <div className="flex items-center justify-between text-[11px]">
                                  <span className="font-mono text-muted-foreground">
                                    #{at.id} • {at.duration_seconds ?? 5}s
                                  </span>
                                  <span className="font-semibold text-[#FF2D95]">
                                    {at.price} cr SD / {at.price_hd} cr HD
                                  </span>
                                </div>
                                <div className="mt-1.5 font-bold text-sm">
                                  {at.name_pt || at.name}
                                </div>
                                {at.undress_before_animation && (
                                  <span className="mt-1 inline-block rounded bg-primary/15 px-1.5 py-0.5 text-[10px] text-primary">
                                    Suporta Undress v3 prévio
                                  </span>
                                )}
                              </div>
                              <div className="mt-3 space-y-1.5">
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  className="w-full"
                                  onClick={() => {
                                    setSelectedAnimTemplateId(at.id);
                                    setStudioTab("animate_photo");
                                    setSection("studio");
                                  }}
                                >
                                  Animar foto
                                </Button>
                                {user?.role === "admin" && (
                                  <label className="block w-full cursor-pointer rounded-lg border border-dashed border-border bg-card py-1 text-center text-[10px] text-muted-foreground hover:border-primary hover:text-foreground">
                                    {uploadingAnimPreviewId === at.id
                                      ? "Enviando preview..."
                                      : at.preview_url
                                        ? "Trocar preview (Admin)"
                                        : "+ Enviar preview (Admin)"}
                                    <input
                                      type="file"
                                      accept="image/jpeg,image/png,image/webp,video/mp4,video/webm,video/quicktime,.jpg,.jpeg,.png,.webp,.mp4,.webm,.mov"
                                      className="hidden"
                                      onChange={(e) => {
                                        const f = e.target.files?.[0];
                                        if (f) void handleUploadAnimPreview(at.id, f);
                                      }}
                                    />
                                  </label>
                                )}
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {section === "admin_catalog" && user?.role === "admin" && (
            <AdminCatalogPanel
              templates={templates}
              onChanged={async () => {
                const fresh = await api.listTemplates();
                setTemplates(fresh);
              }}
            />
          )}

          {section === "gallery" && (
            <Card className="rounded-2xl">
              <CardHeader>
                <CardTitle className="text-lg">Minha Galeria</CardTitle>
                <CardDescription>
                  Fotos, rostos e vídeos enviados ficam disponíveis para reutilização rápida nos estúdios.
                </CardDescription>
              </CardHeader>
              <CardContent>
                {galleryLoading ? (
                  <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
                    <Loader2 className="h-4 w-4 animate-spin" /> Carregando...
                  </div>
                ) : gallery.length === 0 ? (
                  <p className="py-8 text-center text-sm text-muted-foreground">
                    Nenhum arquivo enviado ainda. Envie uma foto ou vídeo no Estúdio.
                  </p>
                ) : (
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    {gallery.map((item) => (
                      <div
                        key={item.id}
                        className="rounded-xl border border-border bg-secondary/50 p-2 space-y-2"
                      >
                        {item.media_type === "image" ? (
                          /* eslint-disable-next-line @next/next/no-img-element */
                          <img
                            src={item.url}
                            alt={item.filename ?? "upload"}
                            className="h-32 w-full rounded-lg object-cover"
                          />
                        ) : (
                          <div className="flex h-32 items-center justify-center rounded-lg bg-card">
                            <Film className="h-8 w-8 text-primary" />
                          </div>
                        )}
                        <div className="flex items-center justify-between gap-1">
                          <span className="truncate text-[11px] text-muted-foreground">
                            {item.filename ?? item.media_type}
                          </span>
                          <button
                            type="button"
                            onClick={() => void handleDeleteGalleryItem(item.id)}
                            className="text-muted-foreground hover:text-destructive"
                            title="Excluir da galeria"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {section === "history" && (
            <JobList
              data={jobsData}
              loading={jobsLoading}
              page={page}
              onPageChange={(nextPage) => void handlePageChange(nextPage)}
              onRefresh={() => fetchJobs(page)}
              onStatusUpdate={handleStatusUpdate}
            />
          )}
        </main>
      </div>

      {/* Mobile Fixed Bottom Dock */}
      <nav className="fixed bottom-0 inset-x-0 z-30 flex items-center justify-around border-t border-border bg-secondary/95 px-2 py-2 backdrop-blur-md lg:hidden">
        <Link
          href="/"
          className="flex flex-col items-center text-[10px] text-muted-foreground"
        >
          <Home className="h-4 w-4" />
          Início
        </Link>
        <button
          type="button"
          onClick={() => setSection("catalog")}
          className={`flex flex-col items-center text-[10px] ${
            section === "catalog" ? "text-primary" : "text-muted-foreground"
          }`}
        >
          <Sparkles className="h-4 w-4" />
          Catálogo
        </button>
        <button
          type="button"
          onClick={() => setMobileMenuOpen((v) => !v)}
          className="btn-neon-cta -mt-5 flex h-12 w-12 items-center justify-center rounded-full"
          aria-label="Gerar"
        >
          <Wand2 className="h-5 w-5" />
        </button>
        <button
          type="button"
          onClick={() => setSection("gallery")}
          className={`flex flex-col items-center text-[10px] ${
            section === "gallery" ? "text-primary" : "text-muted-foreground"
          }`}
        >
          <FolderOpen className="h-4 w-4" />
          Galeria
        </button>
        <button
          type="button"
          onClick={() => setSection("history")}
          className={`flex flex-col items-center text-[10px] ${
            section === "history" ? "text-primary" : "text-muted-foreground"
          }`}
        >
          <History className="h-4 w-4" />
          Histórico
        </button>
      </nav>

      {/* Mobile Quick Generate Popover */}
      {mobileMenuOpen && (
        <div className="fixed bottom-16 inset-x-4 z-40 rounded-2xl border border-primary/50 bg-card p-3 shadow-2xl lg:hidden">
          <div className="grid grid-cols-2 gap-2">
            {studioShortcuts.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setStudioTab(item.id);
                  setSection("studio");
                  setMobileMenuOpen(false);
                }}
                className="rounded-xl border border-border bg-secondary p-2.5 text-left text-xs font-semibold"
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
