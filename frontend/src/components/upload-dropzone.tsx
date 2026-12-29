"use client";

import { ChangeEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  Film,
  FolderOpen,
  ImagePlus,
  Loader2,
  Sparkles,
  UploadCloud,
  UserCheck,
  Users,
  Video,
} from "lucide-react";

import { Alert } from "@/components/ui/alert";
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
  DetectedPerson,
  FaceSwapVideoAnalyzeResponse,
  GalleryItem,
  JobCreateInput,
  TemplateItem,
  api,
} from "@/lib/api";

export type StudioTab =
  | "fal_i2v"
  | "animate_photo"
  | "video_swap"
  | "undress"
  | "photo_swap";

const MAX_IMAGE_BYTES = 12 * 1024 * 1024;
const MAX_VIDEO_BYTES = 100 * 1024 * 1024;
const MIN_DIMENSION_PX = 512;
const CANVAS_MAX_SIDE = 1920;
const ALLOWED_IMAGE_MIME = new Set(["image/jpeg", "image/png", "image/webp"]);
const ALLOWED_VIDEO_MIME = new Set([
  "video/mp4",
  "video/quicktime",
  "video/webm",
  "audio/webm",
]);

const PROMPT_EXAMPLES = [
  "câmera lenta aproximando, olhar intenso, respiração suave",
  "movimento natural de quadril, iluminação quente de quarto",
  "giro lento de corpo inteiro, luz suave lateral, foco nítido",
  "close sensual no rosto e colo, expressão relaxada",
];

const TABS: { id: StudioTab; label: string; desc: string; badge?: string }[] = [
  { id: "fal_i2v", label: "Foto → Vídeo", desc: "RunPod Wan 2.2 / Novo Cenário", badge: "HOT" },
  { id: "animate_photo", label: "Animate Photo", desc: "Templates DeepStrip SD/HD", badge: "NOVO" },
  { id: "video_swap", label: "Swap em Vídeo", desc: "Vídeo MP4 + Rosto/Cabeça", badge: "NOVO" },
  { id: "undress", label: "Undress", desc: "v3, v2, Standard ou Vídeo" },
  { id: "photo_swap", label: "Swap em Foto", desc: "Face ou Head Swap" },
];

interface UploadDropzoneProps {
  onJobCreated: () => Promise<void> | void;
  userCredits: number;
  activeTab?: StudioTab;
  onTabChange?: (tab: StudioTab) => void;
  initialTemplateId?: number | null;
  initialAnimTemplateId?: number | null;
  initialRefVideoKey?: string | null;
}

async function compressImageIfNeeded(file: File): Promise<File> {
  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Não foi possível ler a imagem."));
      el.src = objectUrl;
    });

    const w = img.naturalWidth;
    const h = img.naturalHeight;
    if (Math.min(w, h) < MIN_DIMENSION_PX) {
      throw new Error(
        `Dimensão mínima: 512px no lado menor (atual: ${w}×${h}px).`
      );
    }

    // Only compress/resize if larger than 1920px or > 2 MB
    if (Math.max(w, h) <= CANVAS_MAX_SIDE && file.size <= 2 * 1024 * 1024) {
      return file;
    }

    const scale = Math.min(1, CANVAS_MAX_SIDE / Math.max(w, h));
    const targetW = Math.max(MIN_DIMENSION_PX, Math.round(w * scale));
    const targetH = Math.max(MIN_DIMENSION_PX, Math.round(h * scale));

    const canvas = document.createElement("canvas");
    canvas.width = targetW;
    canvas.height = targetH;
    const ctx = canvas.getContext("2d");
    if (!ctx) return file;
    ctx.drawImage(img, 0, 0, targetW, targetH);

    const blob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, "image/jpeg", 0.9)
    );
    if (!blob) return file;
    const baseName = file.name.replace(/\.[^.]+$/, "");
    return new File([blob], `${baseName}.jpg`, { type: "image/jpeg" });
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

export function UploadDropzone({
  onJobCreated,
  userCredits,
  activeTab: controlledTab,
  onTabChange,
  initialTemplateId,
  initialAnimTemplateId,
  initialRefVideoKey,
}: UploadDropzoneProps) {
  const [internalTab, setInternalTab] = useState<StudioTab>("fal_i2v");
  const activeTab = controlledTab ?? internalTab;
  const setActiveTab = (tab: StudioTab) => {
    setInternalTab(tab);
    onTabChange?.(tab);
  };

  // Primary photo input (file OR reused gallery key)
  const photoRef = useRef<HTMLInputElement | null>(null);
  const [photoFile, setPhotoFile] = useState<File | null>(null);
  const [photoKeyFromGallery, setPhotoKeyFromGallery] = useState<string | null>(null);
  const [photoPreview, setPhotoPreview] = useState<string | null>(null);

  // Secondary face photo input
  const faceRef = useRef<HTMLInputElement | null>(null);
  const [faceFile, setFaceFile] = useState<File | null>(null);
  const [faceKeyFromGallery, setFaceKeyFromGallery] = useState<string | null>(null);
  const [facePreview, setFacePreview] = useState<string | null>(null);

  // Reference video input
  const videoRef = useRef<HTMLInputElement | null>(null);
  const [videoFile, setVideoFile] = useState<File | null>(null);
  const [videoPreview, setVideoPreview] = useState<string | null>(null);
  const [uploadedVideoKey, setUploadedVideoKey] = useState<string | null>(null);
  const [videoAnalysis, setVideoAnalysis] =
    useState<FaceSwapVideoAnalyzeResponse | null>(null);
  const [analyzingVideo, setAnalyzingVideo] = useState(false);

  // Reusable gallery picker modal
  const [galleryPickerTarget, setGalleryPickerTarget] = useState<
    "photo" | "face" | "video" | null
  >(null);
  const [galleryItems, setGalleryItems] = useState<GalleryItem[]>([]);
  const [loadingGallery, setLoadingGallery] = useState(false);

  // Catalogs
  const [templates, setTemplates] = useState<TemplateItem[]>([]);
  const [animTemplates, setAnimTemplates] = useState<AnimationTemplateItem[]>([]);

  // Video I2V controls (RunPod Wan 2.2 + 2-Stage Identity Scene)
  const [falMode, setFalMode] = useState<"template" | "manual">("template");
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(
    initialTemplateId ?? null
  );
  const [templatePromptDraft, setTemplatePromptDraft] = useState("");
  const [manualPrompt, setManualPrompt] = useState("");
  const [manualNegativePrompt, setManualNegativePrompt] = useState("");
  const [recreateScene, setRecreateScene] = useState<boolean>(true);
  const [identityStrength, setIdentityStrength] = useState<number>(0.75);
  const [resolution, setResolution] = useState<"480p" | "720p">("480p");
  const [durationS, setDurationS] = useState<number>(5);

  // Animate Photo controls
  const [animTemplateId, setAnimTemplateId] = useState<number>(121);
  const [animQuality, setAnimQuality] = useState<"sd" | "hd">("sd");
  const [undressBeforeAnim, setUndressBeforeAnim] = useState<boolean>(false);

  // Video Swap controls
  const [videoSwapProvider, setVideoSwapProvider] = useState<"runpod" | "deepstrip">(
    "runpod"
  );
  const [videoSwapKind, setVideoSwapKind] = useState<
    "face_swap_video" | "head_swap_video"
  >("head_swap_video");
  const [trimStart, setTrimStart] = useState<number>(0);
  const [trimEnd, setTrimEnd] = useState<number>(5);
  const [enhanceSwapFace, setEnhanceSwapFace] = useState<boolean>(true);
  const [swapPrompt, setSwapPrompt] = useState<string>(
    "exact real facial identity preserved, zero alteration to eyes nose mouth or face shape, photorealistic raw photo, seamless natural hair and neck integration, matching scene lighting and shadows, natural skin texture, sharp focus"
  );
  const [swapNegativePrompt, setSwapNegativePrompt] = useState<string>(
    "altered face, different person, beautified face, plastic skin, airbrushed, pasted head, visible seam, harsh edge, blurry, deformed face, distorted eyes, watermark"
  );
  const [swapDenoiseStrength, setSwapDenoiseStrength] = useState<number>(0.38);

  // Undress controls
  const [undressStyle, setUndressStyle] = useState<
    "premium_v3" | "premium_v2" | "standard" | "video"
  >("premium_v3");
  const [personGender, setPersonGender] = useState<string>("");
  const [bodyShape, setBodyShape] = useState<string>("");
  const [boobs, setBoobs] = useState<string>("");
  const [hair, setHair] = useState<string>("");
  const [faceSwapAfterVideo, setFaceSwapAfterVideo] = useState<boolean>(false);

  // Photo Swap controls
  const [photoSwapMode, setPhotoSwapMode] = useState<"face_swap" | "head_swap">(
    "face_swap"
  );

  // Shared state
  const [consent, setConsent] = useState(false);
  const [pendingPersonChoice, setPendingPersonChoice] = useState<{
    jobId: string;
    persons: DetectedPerson[];
  } | null>(null);
  const [selectingPersonId, setSelectingPersonId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  useEffect(() => {
    if (initialTemplateId) {
      setSelectedTemplateId(initialTemplateId);
      setFalMode("template");
    }
  }, [initialTemplateId]);

  useEffect(() => {
    if (initialAnimTemplateId) {
      setAnimTemplateId(initialAnimTemplateId);
    }
  }, [initialAnimTemplateId]);

  useEffect(() => {
    const current = templates.find((t) => t.id === selectedTemplateId);
    if (current?.prompt_base) {
      setTemplatePromptDraft(current.prompt_base);
    }
  }, [selectedTemplateId, templates]);

  useEffect(() => {
    if (initialRefVideoKey) {
      setVideoFile(null);
      setUploadedVideoKey(initialRefVideoKey);
    }
  }, [initialRefVideoKey]);

  useEffect(() => {
    let active = true;
    async function loadCatalogs() {
      const [tplRes, animRes] = await Promise.allSettled([
        api.listTemplates(),
        api.listAnimationTemplates(),
      ]);
      if (!active) return;
      if (tplRes.status === "fulfilled") {
        setTemplates(tplRes.value);
        if (tplRes.value.length > 0) {
          setSelectedTemplateId((prev) => prev ?? tplRes.value[0].id);
        }
      }
      if (animRes.status === "fulfilled") {
        setAnimTemplates(animRes.value);
        if (animRes.value.length > 0) {
          setAnimTemplateId((prev) => prev || animRes.value[0].id);
        }
      }
    }
    void loadCatalogs();
    return () => {
      active = false;
    };
  }, []);

  async function openGalleryPicker(target: "photo" | "face" | "video") {
    setGalleryPickerTarget(target);
    setLoadingGallery(true);
    try {
      const list = await api.listGallery(target === "video" ? "video" : "image");
      setGalleryItems(list);
    } catch {
      setGalleryItems([]);
    } finally {
      setLoadingGallery(false);
    }
  }

  function applyGalleryItem(item: GalleryItem) {
    if (galleryPickerTarget === "photo") {
      setPhotoFile(null);
      setPhotoKeyFromGallery(item.key);
      setPhotoPreview(item.url);
    } else if (galleryPickerTarget === "face") {
      setFaceFile(null);
      setFaceKeyFromGallery(item.key);
      setFacePreview(item.url);
    } else if (galleryPickerTarget === "video") {
      if (videoPreview && videoPreview.startsWith("blob:")) {
        URL.revokeObjectURL(videoPreview);
      }
      setVideoFile(null);
      setUploadedVideoKey(item.key);
      setVideoPreview(item.url);
      setVideoAnalysis(null);
    }
    setGalleryPickerTarget(null);
  }

  async function pickImage(
    file: File,
    fileSetter: (f: File | null) => void,
    keySetter: (k: string | null) => void,
    previewSetter: (u: string | null) => void,
    currentPreview: string | null
  ) {
    setError(null);
    setSuccess(null);
    if (!ALLOWED_IMAGE_MIME.has(file.type)) {
      setError("Formato inválido. Envie apenas JPEG, PNG ou WEBP.");
      return;
    }
    if (file.size > MAX_IMAGE_BYTES) {
      setError("Imagem excede o limite de 12 MB.");
      return;
    }
    try {
      const optimized = await compressImageIfNeeded(file);
      if (currentPreview && currentPreview.startsWith("blob:")) {
        URL.revokeObjectURL(currentPreview);
      }
      keySetter(null);
      fileSetter(optimized);
      previewSetter(URL.createObjectURL(optimized));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Imagem inválida.");
    }
  }

  function handleVideoSelect(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setError(null);
    setSuccess(null);
    setUploadedVideoKey(null);
    setVideoAnalysis(null);
    if (
      !ALLOWED_VIDEO_MIME.has(file.type) &&
      !file.name.match(/\.(mp4|mov|webm)$/i)
    ) {
      setError("Formato de vídeo não suportado. Envie MP4, MOV ou WEBM.");
      return;
    }
    if (file.size > MAX_VIDEO_BYTES) {
      setError("Vídeo excede o limite de 100 MB.");
      return;
    }
    if (videoPreview && videoPreview.startsWith("blob:")) {
      URL.revokeObjectURL(videoPreview);
    }
    setVideoFile(file);
    setVideoPreview(URL.createObjectURL(file));
  }

  async function handleAnalyzeVideo() {
    if (!videoFile && !uploadedVideoKey) return;
    setAnalyzingVideo(true);
    setError(null);
    try {
      let key = uploadedVideoKey;
      if (!key && videoFile) {
        const up = await api.uploadVideo(videoFile);
        key = up.key;
        setUploadedVideoKey(key);
      }
      if (key) {
        const res = await api.analyzeFaceSwapVideo(key);
        setVideoAnalysis(res);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Falha ao analisar vídeo.");
    } finally {
      setAnalyzingVideo(false);
    }
  }

  // Real-time cost estimate
  const selectedAnimTpl = animTemplates.find((t) => t.id === animTemplateId);
  const estimatedCost = useMemo(() => {
    if (activeTab === "fal_i2v") {
      if (falMode === "template") {
        const tpl = templates.find((t) => t.id === selectedTemplateId);
        return tpl?.credit_cost ?? 10;
      }
      return durationS >= 10 ? 20 : 10;
    }
    if (activeTab === "animate_photo") {
      const base =
        animQuality === "hd"
          ? (selectedAnimTpl?.price_hd ?? 14)
          : (selectedAnimTpl?.price ?? 7);
      return base + (undressBeforeAnim ? 3 : 0);
    }
    if (activeTab === "video_swap") {
      if (videoSwapKind === "head_swap_video") {
        const secs = Math.max(1, trimEnd - trimStart);
        return Math.ceil(secs / 5) * 10;
      }
      return videoAnalysis ? Math.ceil(videoAnalysis.price) : 5;
    }
    if (activeTab === "undress") {
      if (undressStyle === "standard") return 1;
      if (undressStyle === "premium_v2") return 3;
      if (undressStyle === "video") return 7;
      return 5;
    }
    return photoSwapMode === "head_swap" ? 5 : 3;
  }, [
    activeTab,
    falMode,
    templates,
    selectedTemplateId,
    durationS,
    animQuality,
    selectedAnimTpl,
    undressBeforeAnim,
    videoSwapKind,
    trimStart,
    trimEnd,
    videoAnalysis,
    undressStyle,
    photoSwapMode,
  ]);

  const balanceAfter = userCredits - estimatedCost;

  async function resolvePhotoKey(): Promise<string> {
    if (photoKeyFromGallery) return photoKeyFromGallery;
    if (!photoFile) throw new Error("Selecione uma foto.");
    return (await api.uploadPhoto(photoFile)).key;
  }

  async function resolveFaceKey(): Promise<string> {
    if (faceKeyFromGallery) return faceKeyFromGallery;
    if (!faceFile) throw new Error("Selecione a foto do rosto.");
    return (await api.uploadPhoto(faceFile)).key;
  }

  async function resolveVideoKey(): Promise<string> {
    if (uploadedVideoKey) return uploadedVideoKey;
    if (!videoFile) throw new Error("Selecione o vídeo de referência.");
    const up = await api.uploadVideo(videoFile);
    setUploadedVideoKey(up.key);
    return up.key;
  }

  async function handleSubmit() {
    if (!consent) return;
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    setPendingPersonChoice(null);

    try {
      let payload: JobCreateInput;

      if (activeTab === "fal_i2v") {
        const key = await resolvePhotoKey();
        const selectedTpl = templates.find((t) => t.id === selectedTemplateId);
        const trimmedDraft = templatePromptDraft.trim();
        const customizedTemplatePrompt =
          falMode === "template" &&
          trimmedDraft &&
          trimmedDraft !== (selectedTpl?.prompt_base ?? "").trim()
            ? trimmedDraft
            : null;
        const manualParams: Record<string, unknown> = {
          resolution,
          duration_s: durationS,
          raw_prompt: falMode === "manual",
          recreate_scene: falMode === "manual" ? recreateScene : false,
          identity_strength: identityStrength,
        };
        if (falMode === "manual" && manualNegativePrompt.trim()) {
          manualParams.negative_prompt = manualNegativePrompt.trim();
        }
        payload = {
          source_key: key,
          mode: falMode,
          template_id: falMode === "template" ? selectedTemplateId : null,
          user_prompt:
            falMode === "manual"
              ? manualPrompt.trim()
              : customizedTemplatePrompt,
          params: manualParams,
          consent: true,
        };
      } else if (activeTab === "animate_photo") {
        const key = await resolvePhotoKey();
        payload = {
          source_key: key,
          mode: "animate_photo",
          params: {
            animation_template_id: animTemplateId,
            quality: animQuality,
            undress_before_animation: undressBeforeAnim,
          },
          consent: true,
        };
      } else if (activeTab === "video_swap") {
        const [vidKey, faceKey] = await Promise.all([
          resolveVideoKey(),
          resolveFaceKey(),
        ]);
        payload = {
          source_key: vidKey,
          mode: videoSwapKind,
          user_prompt:
            videoSwapProvider === "runpod" && videoSwapKind === "head_swap_video"
              ? swapPrompt.trim() || null
              : null,
          params:
            videoSwapProvider === "runpod"
              ? {
                  provider: "runpod",
                  video_key: vidKey,
                  face_key: faceKey,
                  trim_start: trimStart,
                  trim_end: trimEnd,
                  enhance_face: enhanceSwapFace,
                  ...(videoSwapKind === "head_swap_video"
                    ? {
                        prompt: swapPrompt.trim() || undefined,
                        negative_prompt: swapNegativePrompt.trim() || undefined,
                        denoise_strength: swapDenoiseStrength,
                      }
                    : {}),
                }
              : videoSwapKind === "head_swap_video"
                ? {
                    provider: "deepstrip",
                    video_key: vidKey,
                    face_key: faceKey,
                    trim_start: trimStart,
                    trim_end: trimEnd,
                    auto_start: true,
                  }
                : { provider: "deepstrip", video_key: vidKey, face_key: faceKey },
          consent: true,
        };
      } else if (activeTab === "undress") {
        const key = await resolvePhotoKey();
        if (undressStyle === "video") {
          payload = {
            source_key: key,
            mode: "undress_video",
            params: { face_swap_after: faceSwapAfterVideo },
            consent: true,
          };
        } else {
          payload = {
            source_key: key,
            mode: "undress_still",
            params: {
              style: undressStyle,
              person_gender: personGender || undefined,
              body_shape: bodyShape || undefined,
              boobs: boobs || undefined,
              hair: hair || undefined,
            },
            consent: true,
          };
        }
      } else {
        const [imgKey, fKey] = await Promise.all([
          resolvePhotoKey(),
          resolveFaceKey(),
        ]);
        payload = {
          source_key: imgKey,
          mode: "face_swap_photo",
          params: { face_key: fKey, swap_mode: photoSwapMode },
          consent: true,
        };
      }

      const created = await api.createJob(payload);

      if (
        created.status === "needs_person_choice" &&
        created.persons &&
        created.persons.length > 1
      ) {
        setPendingPersonChoice({
          jobId: created.job_id,
          persons: created.persons,
        });
        setSuccess(
          "Foram detectadas múltiplas pessoas. Escolha abaixo quem deve ser usada."
        );
        await onJobCreated();
        return;
      }

      if (created.status === "failed") {
        setError(`Job rejeitado (${created.error_code ?? "erro"}).`);
        await onJobCreated();
        return;
      }

      setSuccess(
        `Job ${created.job_id.slice(0, 8)} enfileirado com sucesso (${created.status}).`
      );
      await onJobCreated();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : err instanceof Error
            ? err.message
            : "Falha ao enviar job."
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleChoosePerson(personId: string) {
    if (!pendingPersonChoice) return;
    setSelectingPersonId(personId);
    setError(null);
    try {
      await api.selectJobPerson(pendingPersonChoice.jobId, personId);
      const shortId = pendingPersonChoice.jobId.slice(0, 8);
      setPendingPersonChoice(null);
      setSuccess(`Pessoa confirmada e job ${shortId} enfileirado.`);
      await onJobCreated();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Não foi possível confirmar a pessoa."
      );
    } finally {
      setSelectingPersonId(null);
    }
  }

  const hasPhoto = Boolean(photoFile || photoKeyFromGallery);
  const hasFace = Boolean(faceFile || faceKeyFromGallery);
  const hasVideo = Boolean(videoFile || uploadedVideoKey);

  const canSubmit =
    consent &&
    !submitting &&
    (activeTab === "video_swap"
      ? hasVideo && hasFace
      : activeTab === "photo_swap"
        ? hasPhoto && hasFace
        : hasPhoto);

  return (
    <Card className="rounded-2xl border-border bg-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          <Sparkles className="h-5 w-5 text-[#FF2D95]" />
          Estúdio de Geração
        </CardTitle>
        <CardDescription>
          Compressão automática em Canvas + remoção de EXIF + reutilização pela Minha Galeria.
        </CardDescription>
      </CardHeader>

      <CardContent className="space-y-5">
        {/* Tool selector tabs */}
        <div className="grid gap-2 sm:grid-cols-5">
          {TABS.map((tab) => {
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setActiveTab(tab.id);
                  setError(null);
                  setSuccess(null);
                }}
                className={`rounded-xl border p-2.5 text-left transition-all ${
                  active
                    ? "border-primary bg-primary/15 text-foreground shadow-[0_0_16px_rgba(168,85,247,0.2)]"
                    : "border-border bg-secondary/70 text-muted-foreground hover:border-primary/50"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="text-xs font-bold leading-tight">
                    {tab.label}
                  </span>
                  {tab.badge && (
                    <span
                      className={`rounded-full px-1.5 py-0.5 text-[9px] font-extrabold ${
                        tab.badge === "HOT"
                          ? "bg-red-500 text-white"
                          : "bg-[#3B82F6] text-white"
                      }`}
                    >
                      {tab.badge}
                    </span>
                  )}
                </div>
                <div className="mt-1 text-[11px] opacity-80 leading-snug">
                  {tab.desc}
                </div>
              </button>
            );
          })}
        </div>

        {error && <Alert variant="destructive">{error}</Alert>}
        {success && <Alert variant="success">{success}</Alert>}

        {/* Media inputs */}
        <div className="grid gap-4 sm:grid-cols-2">
          {activeTab === "video_swap" ? (
            <div className="space-y-2">
              <div
                onClick={() => videoRef.current?.click()}
                className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-border bg-secondary/40 p-6 text-center hover:border-primary/60"
              >
                <input
                  ref={videoRef}
                  type="file"
                  accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
                  className="hidden"
                  onChange={handleVideoSelect}
                />
                {videoPreview ? (
                  <div className="flex flex-col items-center gap-2">
                    <video
                      src={videoPreview}
                      autoPlay
                      loop
                      muted
                      playsInline
                      className="max-h-40 rounded-lg border border-border bg-black object-contain"
                    />
                    <span className="text-xs text-muted-foreground">
                      {videoFile
                        ? `${videoFile.name} (${(videoFile.size / (1024 * 1024)).toFixed(1)} MB)`
                        : "Vídeo selecionado da Galeria"}
                    </span>
                  </div>
                ) : (
                  <>
                    <Film className="h-8 w-8 text-primary" />
                    <p className="mt-2 text-xs font-medium">
                      {videoFile
                        ? `${videoFile.name} (${(videoFile.size / (1024 * 1024)).toFixed(1)} MB)`
                        : uploadedVideoKey
                          ? "Vídeo da Galeria selecionado"
                          : "Selecionar vídeo referência (MP4/MOV/WEBM até 100 MB)"}
                    </p>
                  </>
                )}
              </div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="w-full"
                onClick={() => void openGalleryPicker("video")}
              >
                <FolderOpen className="h-3.5 w-3.5" />
                Escolher vídeo da Galeria
              </Button>
            </div>
          ) : (
            <div
              className={`space-y-2 ${
                activeTab !== "photo_swap" ? "sm:col-span-2" : ""
              }`}
            >
              <div
                onClick={() => photoRef.current?.click()}
                className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-border bg-secondary/40 p-6 text-center hover:border-primary/60"
              >
                <input
                  ref={photoRef}
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f)
                      void pickImage(
                        f,
                        setPhotoFile,
                        setPhotoKeyFromGallery,
                        setPhotoPreview,
                        photoPreview
                      );
                  }}
                />
                {photoPreview ? (
                  <div className="flex flex-col items-center gap-2">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img
                      src={photoPreview}
                      alt="Foto principal"
                      className="max-h-40 rounded-lg border border-border object-contain"
                    />
                    <span className="text-xs text-muted-foreground">
                      {photoFile ? photoFile.name : "Foto selecionada da Galeria"}
                    </span>
                  </div>
                ) : (
                  <>
                    <ImagePlus className="h-8 w-8 text-primary" />
                    <p className="mt-2 text-xs font-medium">
                      {activeTab === "photo_swap"
                        ? "Foto destino (corpo/cena)"
                        : "Selecionar foto principal (JPEG/PNG/WEBP ≥ 512px)"}
                    </p>
                  </>
                )}
              </div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="w-full"
                onClick={() => void openGalleryPicker("photo")}
              >
                <FolderOpen className="h-3.5 w-3.5" />
                Escolher foto da Galeria
              </Button>
            </div>
          )}

          {(activeTab === "video_swap" || activeTab === "photo_swap") && (
            <div className="space-y-2">
              <div
                onClick={() => faceRef.current?.click()}
                className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-border bg-secondary/40 p-6 text-center hover:border-primary/60"
              >
                <input
                  ref={faceRef}
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f)
                      void pickImage(
                        f,
                        setFaceFile,
                        setFaceKeyFromGallery,
                        setFacePreview,
                        facePreview
                      );
                  }}
                />
                {facePreview ? (
                  <div className="flex flex-col items-center gap-2">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img
                      src={facePreview}
                      alt="Foto do rosto"
                      className="max-h-40 rounded-lg border border-border object-contain"
                    />
                    <span className="text-xs text-muted-foreground">
                      {faceFile ? `Rosto: ${faceFile.name}` : "Rosto da Galeria"}
                    </span>
                  </div>
                ) : (
                  <>
                    <UserCheck className="h-8 w-8 text-[#FF2D95]" />
                    <p className="mt-2 text-xs font-medium">
                      Foto do rosto para aplicar (≥ 512px)
                    </p>
                  </>
                )}
              </div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="w-full"
                onClick={() => void openGalleryPicker("face")}
              >
                <FolderOpen className="h-3.5 w-3.5" />
                Escolher rosto da Galeria
              </Button>
            </div>
          )}
        </div>

        {/* Inline Gallery Picker Drawer */}
        {galleryPickerTarget && (
          <div className="rounded-xl border border-primary/50 bg-secondary p-4 space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-bold">
                Minha Galeria ({galleryPickerTarget === "video" ? "Vídeos" : "Fotos"})
              </span>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => setGalleryPickerTarget(null)}
              >
                Fechar
              </Button>
            </div>
            {loadingGallery ? (
              <div className="flex items-center gap-2 py-4 text-xs text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin" /> Carregando galeria...
              </div>
            ) : galleryItems.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                Nenhum arquivo salvo ainda nesta categoria.
              </p>
            ) : (
              <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
                {galleryItems.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => applyGalleryItem(item)}
                    className="group overflow-hidden rounded-lg border border-border bg-card p-1 text-left hover:border-primary"
                  >
                    {item.media_type === "image" ? (
                      /* eslint-disable-next-line @next/next/no-img-element */
                      <img
                        src={item.url}
                        alt={item.filename ?? "upload"}
                        className="h-16 w-full rounded object-cover"
                      />
                    ) : (
                      <div className="flex h-16 items-center justify-center rounded bg-secondary">
                        <Film className="h-6 w-6 text-primary" />
                      </div>
                    )}
                    <p className="mt-1 truncate text-[10px] text-muted-foreground">
                      {item.filename ?? item.key.slice(-10)}
                    </p>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Tab-specific controls */}
        {activeTab === "fal_i2v" && (
          <div className="space-y-3 rounded-xl border border-border bg-secondary/40 p-4">
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant={falMode === "template" ? "default" : "outline"}
                onClick={() => setFalMode("template")}
              >
                Modo Template
              </Button>
              <Button
                type="button"
                size="sm"
                variant={falMode === "manual" ? "default" : "outline"}
                onClick={() => setFalMode("manual")}
              >
                Modo Prompt Manual
              </Button>
            </div>

            {falMode === "template" ? (
              <div className="space-y-3">
                <div className="space-y-1">
                  <label className="text-xs font-medium">Cena (Template)</label>
                  <select
                    value={selectedTemplateId ?? ""}
                    onChange={(e) =>
                      setSelectedTemplateId(
                        e.target.value ? Number(e.target.value) : null
                      )
                    }
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                  >
                    {templates.map((tpl) => (
                      <option key={tpl.id} value={tpl.id}>
                        {tpl.name_pt} — {tpl.duration_s}s ({tpl.credit_cost} créditos)
                      </option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium">
                      Prompt da cena (editável — personalize à vontade)
                    </label>
                    <button
                      type="button"
                      onClick={() => {
                        const orig = templates.find(
                          (t) => t.id === selectedTemplateId
                        )?.prompt_base;
                        if (orig) setTemplatePromptDraft(orig);
                      }}
                      className="text-[11px] text-primary hover:underline"
                    >
                      Restaurar padrão
                    </button>
                  </div>
                  <textarea
                    rows={4}
                    maxLength={2500}
                    value={templatePromptDraft}
                    onChange={(e) => setTemplatePromptDraft(e.target.value)}
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-xs leading-relaxed"
                  />
                  <div className="flex items-center justify-between text-[10px] text-muted-foreground">
                    <span>
                      Dica: mantenha {"{body_desc}"} se quiser interpolar o gênero detectado automaticamente.
                    </span>
                    <span>{templatePromptDraft.length}/2500</span>
                  </div>
                </div>
              </div>
            ) : (
              <div className="space-y-3">
                <label className="flex items-start gap-2.5 rounded-lg border border-primary/35 bg-primary/10 p-3 text-xs cursor-pointer">
                  <input
                    type="checkbox"
                    checked={recreateScene}
                    onChange={(e) => setRecreateScene(e.target.checked)}
                    className="mt-0.5 h-4 w-4 accent-primary"
                  />
                  <div className="space-y-0.5">
                    <div className="font-semibold text-foreground">
                      Recriar em novo cenário mantendo rosto/corpo (2 etapas no RunPod — 0 créditos DeepStrip)
                    </div>
                    <p className="text-[11px] text-muted-foreground">
                      Usa a foto enviada como referência de identidade para gerar um novo frame completo no cenário do seu prompt e depois anima o vídeo no Wan 2.2.
                    </p>
                  </div>
                </label>

                {recreateScene && (
                  <div className="space-y-1">
                    <div className="flex items-center justify-between text-xs">
                      <label className="font-medium">
                        Fidelidade ao rosto/identidade
                      </label>
                      <span className="font-mono text-muted-foreground">
                        {Math.round(identityStrength * 100)}%
                      </span>
                    </div>
                    <input
                      type="range"
                      min={0.4}
                      max={1.0}
                      step={0.05}
                      value={identityStrength}
                      onChange={(e) => setIdentityStrength(Number(e.target.value))}
                      className="w-full accent-primary"
                    />
                    <p className="text-[10px] text-muted-foreground">
                      70%–85% equilibra semelhança facial com liberdade total para o novo cenário e pose.
                    </p>
                  </div>
                )}

                <div className="space-y-1">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium">
                      Prompt Completo da Cena e Movimento (sem corte nem sufixo fixo)
                    </label>
                    <span className="text-[10px] text-muted-foreground">
                      {manualPrompt.length}/2500
                    </span>
                  </div>
                  <textarea
                    rows={5}
                    maxLength={2500}
                    value={manualPrompt}
                    onChange={(e) => setManualPrompt(e.target.value)}
                    placeholder="Descreva em detalhes o cenário, iluminação, enquadramento, pose, roupas/estilo e o movimento desejado (em inglês funciona ainda melhor no Wan 2.2)..."
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm leading-relaxed"
                  />
                </div>

                <div className="space-y-1">
                  <label className="text-xs font-medium text-muted-foreground">
                    Prompt Negativo (opcional — o que evitar na cena)
                  </label>
                  <input
                    type="text"
                    maxLength={1000}
                    value={manualNegativePrompt}
                    onChange={(e) => setManualNegativePrompt(e.target.value)}
                    placeholder="Ex.: blurry, distorted face, extra limbs, watermark, low quality"
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-xs"
                  />
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {PROMPT_EXAMPLES.map((ex) => (
                    <button
                      key={ex}
                      type="button"
                      onClick={() => setManualPrompt(ex)}
                      className="rounded-full border border-border bg-card px-2.5 py-1 text-[11px] text-muted-foreground hover:border-primary hover:text-foreground"
                    >
                      + {ex}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium">Resolução</label>
                <select
                  value={resolution}
                  onChange={(e) => setResolution(e.target.value as "480p" | "720p")}
                  className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                >
                  <option value="480p">480p (padrão rápido)</option>
                  <option value="720p">720p (alta definição)</option>
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium">Duração</label>
                <select
                  value={durationS}
                  onChange={(e) => setDurationS(Number(e.target.value))}
                  className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                >
                  <option value={5}>5 segundos</option>
                  <option value={10}>10 segundos</option>
                </select>
              </div>
            </div>
          </div>
        )}

        {activeTab === "animate_photo" && (
          <div className="space-y-3 rounded-xl border border-border bg-secondary/40 p-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium">Template DeepStrip</label>
                <select
                  value={animTemplateId}
                  onChange={(e) => setAnimTemplateId(Number(e.target.value))}
                  className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                >
                  {animTemplates.map((t) => (
                    <option key={t.id} value={t.id}>
                      #{t.id} — {t.name} ({t.price} cr SD / {t.price_hd} cr HD)
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium">Qualidade</label>
                <select
                  value={animQuality}
                  onChange={(e) => setAnimQuality(e.target.value as "sd" | "hd")}
                  className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                >
                  <option value="sd">SD (480×640)</option>
                  <option value="hd">HD (720×1280 — 2× créditos)</option>
                </select>
              </div>
            </div>
            {selectedAnimTpl?.undress_before_animation && (
              <label className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  checked={undressBeforeAnim}
                  onChange={(e) => setUndressBeforeAnim(e.target.checked)}
                />
                Aplicar Undress Premium v3 antes de animar (+3 créditos)
              </label>
            )}
          </div>
        )}

        {activeTab === "video_swap" && (
          <div className="space-y-3 rounded-xl border border-border bg-secondary/40 p-4">
            <div className="space-y-1.5">
              <label className="text-xs font-medium text-muted-foreground">
                Motor de Processamento
              </label>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant={videoSwapProvider === "runpod" ? "default" : "outline"}
                  onClick={() => setVideoSwapProvider("runpod")}
                >
                  RunPod GPU (Centavos • 0 cr DeepStrip)
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={videoSwapProvider === "deepstrip" ? "default" : "outline"}
                  onClick={() => setVideoSwapProvider("deepstrip")}
                >
                  DeepStrip (Original)
                </Button>
              </div>
            </div>

            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant={videoSwapKind === "head_swap_video" ? "default" : "outline"}
                onClick={() => setVideoSwapKind("head_swap_video")}
              >
                <Video className="h-4 w-4" />
                Head Swap Vídeo (Cabeça inteira)
              </Button>
              <Button
                type="button"
                size="sm"
                variant={videoSwapKind === "face_swap_video" ? "default" : "outline"}
                onClick={() => setVideoSwapKind("face_swap_video")}
              >
                Face Swap Vídeo (Rosto)
              </Button>
            </div>

            {videoSwapProvider === "runpod" || videoSwapKind === "head_swap_video" ? (
              <div className="space-y-3">
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1">
                    <label className="text-xs font-medium">Início do recorte (s)</label>
                    <input
                      type="number"
                      min={0}
                      step={1}
                      value={trimStart}
                      onChange={(e) => setTrimStart(Number(e.target.value))}
                      className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-medium">
                      Fim do recorte (1–30s de duração)
                    </label>
                    <input
                      type="number"
                      min={1}
                      step={1}
                      value={trimEnd}
                      onChange={(e) => setTrimEnd(Number(e.target.value))}
                      className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                    />
                  </div>
                </div>
                {videoSwapProvider === "runpod" && videoSwapKind === "head_swap_video" && (
                  <div className="space-y-2.5 rounded-lg border border-primary/35 bg-primary/10 p-3">
                    <div className="flex items-center justify-between">
                      <label className="text-xs font-semibold text-foreground">
                        Prompt de Integração da Cabeça (Difusão RealVisXL + IP-Adapter)
                      </label>
                      <span className="text-[10px] text-muted-foreground">
                        {swapPrompt.length}/2500
                      </span>
                    </div>
                    <textarea
                      rows={3}
                      maxLength={2500}
                      value={swapPrompt}
                      onChange={(e) => setSwapPrompt(e.target.value)}
                      placeholder="Descreva cabelo, iluminação, textura de pele e integração natural com o vídeo..."
                      className="w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-xs leading-relaxed"
                    />
                    <input
                      type="text"
                      maxLength={1000}
                      value={swapNegativePrompt}
                      onChange={(e) => setSwapNegativePrompt(e.target.value)}
                      placeholder="Prompt negativo (ex.: pasted head, visible seam, blurry, distorted eyes)"
                      className="w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-xs"
                    />
                    <div className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <label className="font-medium">
                          Força da difusão (redesenho de cabelo, luz e contorno)
                        </label>
                        <span className="font-mono text-muted-foreground">
                          {Math.round(swapDenoiseStrength * 100)}%
                        </span>
                      </div>
                      <input
                        type="range"
                        min={0.25}
                        max={0.75}
                        step={0.05}
                        value={swapDenoiseStrength}
                        onChange={(e) => setSwapDenoiseStrength(Number(e.target.value))}
                        className="w-full accent-primary"
                      />
                      <p className="text-[10px] text-muted-foreground">
                        Motor HyperSwap 256×256 + XSeg-3 ativo! Use 35%–45% para integrar suavemente ou 60%–75% (descrevendo o cabelo no prompt) para mudar cor/estilo do cabelo mantendo o rosto protegido.
                      </p>
                    </div>
                  </div>
                )}
                {videoSwapProvider === "runpod" && (
                  <label className="flex items-center gap-2 text-xs text-foreground cursor-pointer">
                    <input
                      type="checkbox"
                      checked={enhanceSwapFace}
                      onChange={(e) => setEnhanceSwapFace(e.target.checked)}
                      className="h-3.5 w-3.5 accent-primary"
                    />
                    <span>
                      Restauração facial HD 512px (GPEN-BFR-512 suave — máxima fidelidade ao rosto real)
                    </span>
                  </label>
                )}
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!hasVideo || analyzingVideo}
                  onClick={() => void handleAnalyzeVideo()}
                >
                  {analyzingVideo && <Loader2 className="h-4 w-4 animate-spin" />}
                  Analisar preço e duração
                </Button>
                {videoAnalysis && (
                  <span className="text-xs text-muted-foreground">
                    Duração: {videoAnalysis.duration}s • Estimativa:{" "}
                    {videoAnalysis.price} créditos
                  </span>
                )}
              </div>
            )}
          </div>
        )}

        {activeTab === "undress" && (
          <div className="space-y-3 rounded-xl border border-border bg-secondary/40 p-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium">Estilo DeepStrip</label>
                <select
                  value={undressStyle}
                  onChange={(e) =>
                    setUndressStyle(
                      e.target.value as
                        | "premium_v3"
                        | "premium_v2"
                        | "standard"
                        | "video"
                    )
                  }
                  className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                >
                  <option value="premium_v3">Premium v3 (Foto máxima qualidade — 5 cr)</option>
                  <option value="premium_v2">Premium v2 (Foto customizável — 3 cr)</option>
                  <option value="standard">Standard (Foto rápida — 1 cr)</option>
                  <option value="video">Undress Vídeo MP4 (7 cr)</option>
                </select>
              </div>
              {undressStyle === "premium_v3" && (
                <div className="space-y-1">
                  <label className="text-xs font-medium">Gênero (opcional)</label>
                  <select
                    value={personGender}
                    onChange={(e) => setPersonGender(e.target.value)}
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                  >
                    <option value="">Automático</option>
                    <option value="female">Feminino</option>
                    <option value="male">Masculino</option>
                  </select>
                </div>
              )}
            </div>

            {(undressStyle === "premium_v3" || undressStyle === "premium_v2") && (
              <div className="grid gap-3 sm:grid-cols-3">
                <div className="space-y-1">
                  <label className="text-xs font-medium">Biotipo</label>
                  <select
                    value={bodyShape}
                    onChange={(e) => setBodyShape(e.target.value)}
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                  >
                    <option value="">Padrão da foto</option>
                    <option value="skinny">Magra</option>
                    <option value="athletic">Atlética</option>
                    <option value="fat">Curvilínea</option>
                    {undressStyle === "premium_v2" && <option value="old">Madura</option>}
                  </select>
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-medium">Seios</label>
                  <select
                    value={boobs}
                    onChange={(e) => setBoobs(e.target.value)}
                    className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                  >
                    <option value="">Padrão da foto</option>
                    <option value="small">Pequenos</option>
                    <option value="large">Grandes</option>
                    {undressStyle === "premium_v3" && (
                      <option value="huge">Muito grandes</option>
                    )}
                  </select>
                </div>
                {undressStyle === "premium_v2" && (
                  <div className="space-y-1">
                    <label className="text-xs font-medium">Pelos (v2)</label>
                    <select
                      value={hair}
                      onChange={(e) => setHair(e.target.value)}
                      className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
                    >
                      <option value="">Automático</option>
                      <option value="shaved">Depilada</option>
                      <option value="hairy">Natural</option>
                    </select>
                  </div>
                )}
              </div>
            )}

            {undressStyle === "video" && (
              <label className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  checked={faceSwapAfterVideo}
                  onChange={(e) => setFaceSwapAfterVideo(e.target.checked)}
                />
                Aplicar Face Swap grátis sobre o vídeo gerado (+60–120s)
              </label>
            )}
          </div>
        )}

        {activeTab === "photo_swap" && (
          <div className="flex flex-wrap gap-2 rounded-xl border border-border bg-secondary/40 p-4">
            <Button
              type="button"
              size="sm"
              variant={photoSwapMode === "face_swap" ? "default" : "outline"}
              onClick={() => setPhotoSwapMode("face_swap")}
            >
              Face Swap (3 cr)
            </Button>
            <Button
              type="button"
              size="sm"
              variant={photoSwapMode === "head_swap" ? "default" : "outline"}
              onClick={() => setPhotoSwapMode("head_swap")}
            >
              Head Swap — Cabeça inteira (5 cr)
            </Button>
          </div>
        )}

        <label className="flex items-start gap-2 text-xs text-muted-foreground cursor-pointer select-none">
          <input
            type="checkbox"
            checked={consent}
            onChange={(e) => setConsent(e.target.checked)}
            className="mt-0.5 h-4 w-4 rounded border-border"
          />
          <span>
            Confirmo que todas as pessoas retratadas têm mais de 18 anos e possuo
            autorização para gerar este conteúdo.
          </span>
        </label>

        {pendingPersonChoice && (
          <div className="rounded-xl border border-primary/50 bg-primary/10 p-4 space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <Users className="h-4 w-4 text-primary" />
              Selecione a pessoa para continuar o job{" "}
              {pendingPersonChoice.jobId.slice(0, 8)}
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              {pendingPersonChoice.persons.map((person, idx) => (
                <Button
                  key={person.id}
                  type="button"
                  variant="outline"
                  className="justify-between"
                  disabled={selectingPersonId !== null}
                  onClick={() => void handleChoosePerson(person.id)}
                >
                  <span>
                    Pessoa #{idx + 1} ({person.gender || "indefinido"}
                    {person.age !== null ? `, ~${Math.round(person.age)} anos` : ""})
                  </span>
                  {selectingPersonId === person.id && (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  )}
                </Button>
              ))}
            </div>
          </div>
        )}

        {/* Cost Summary + High-contrast Yellow CTA */}
        <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-border bg-secondary/70 px-4 py-3">
          <div className="space-y-0.5 text-xs">
            <div>
              Custo estimado:{" "}
              <span className="font-bold text-[#FF2D95]">
                {estimatedCost} créditos
              </span>
            </div>
            <div
              className={
                balanceAfter < 0 ? "text-destructive font-semibold" : "text-muted-foreground"
              }
            >
              Saldo após geração: {balanceAfter} créditos
            </div>
          </div>
          <button
            type="button"
            onClick={() => void handleSubmit()}
            disabled={!canSubmit}
            className="btn-neon-cta inline-flex items-center gap-2 rounded-xl px-5 py-2.5 text-sm disabled:opacity-45 disabled:shadow-none"
          >
            {submitting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <UploadCloud className="h-4 w-4" />
            )}
            Gerar agora
          </button>
        </div>
      </CardContent>
    </Card>
  );
}
