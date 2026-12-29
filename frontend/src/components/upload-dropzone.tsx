"use client";

import { ChangeEvent, useEffect, useRef, useState } from "react";
import {
  Film,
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
  JobCreateInput,
  TemplateItem,
  api,
} from "@/lib/api";

type StudioTab =
  | "fal_i2v"
  | "animate_photo"
  | "video_swap"
  | "undress"
  | "photo_swap";

const MAX_IMAGE_BYTES = 12 * 1024 * 1024;
const MAX_VIDEO_BYTES = 100 * 1024 * 1024;
const MIN_DIMENSION_PX = 512;
const ALLOWED_IMAGE_MIME = new Set(["image/jpeg", "image/png", "image/webp"]);
const ALLOWED_VIDEO_MIME = new Set(["video/mp4", "video/quicktime", "video/webm"]);

const TABS: { id: StudioTab; label: string; desc: string }[] = [
  { id: "fal_i2v", label: "Foto → Vídeo (fal.ai)", desc: "Template ou Prompt Manual (480p/720p)" },
  { id: "animate_photo", label: "Animate Photo", desc: "Templates animados DeepStrip (SD/HD)" },
  { id: "video_swap", label: "Swap em Vídeo", desc: "Vídeo referência + rosto (Face/Head Swap)" },
  { id: "undress", label: "Undress Foto/Vídeo", desc: "DeepStrip v3, v2, Standard ou Vídeo" },
  { id: "photo_swap", label: "Swap em Foto", desc: "Face Swap ou Head Swap entre 2 fotos" },
];

interface UploadDropzoneProps {
  onJobCreated: () => Promise<void> | void;
}

function readImageDimensions(
  file: File
): Promise<{ width: number; height: number }> {
  return new Promise((resolve, reject) => {
    const objectUrl = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(objectUrl);
      resolve({ width: img.naturalWidth, height: img.naturalHeight });
    };
    img.onerror = () => {
      URL.revokeObjectURL(objectUrl);
      reject(new Error("Não foi possível ler as dimensões da imagem."));
    };
    img.src = objectUrl;
  });
}

export function UploadDropzone({ onJobCreated }: UploadDropzoneProps) {
  const [activeTab, setActiveTab] = useState<StudioTab>("fal_i2v");

  // Primary photo input
  const photoRef = useRef<HTMLInputElement | null>(null);
  const [photoFile, setPhotoFile] = useState<File | null>(null);
  const [photoPreview, setPhotoPreview] = useState<string | null>(null);

  // Secondary face photo input (for photo_swap & video_swap)
  const faceRef = useRef<HTMLInputElement | null>(null);
  const [faceFile, setFaceFile] = useState<File | null>(null);
  const [facePreview, setFacePreview] = useState<string | null>(null);

  // Reference video input (for video_swap)
  const videoRef = useRef<HTMLInputElement | null>(null);
  const [videoFile, setVideoFile] = useState<File | null>(null);
  const [uploadedVideoKey, setUploadedVideoKey] = useState<string | null>(null);
  const [videoAnalysis, setVideoAnalysis] =
    useState<FaceSwapVideoAnalyzeResponse | null>(null);
  const [analyzingVideo, setAnalyzingVideo] = useState(false);

  // Catalogs
  const [templates, setTemplates] = useState<TemplateItem[]>([]);
  const [animTemplates, setAnimTemplates] = useState<AnimationTemplateItem[]>(
    []
  );

  // fal.ai I2V controls
  const [falMode, setFalMode] = useState<"template" | "manual">("template");
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(
    null
  );
  const [manualPrompt, setManualPrompt] = useState("");
  const [resolution, setResolution] = useState<"480p" | "720p">("480p");
  const [durationS, setDurationS] = useState<number>(5);

  // Animate Photo controls
  const [animTemplateId, setAnimTemplateId] = useState<number>(121);
  const [animQuality, setAnimQuality] = useState<"sd" | "hd">("sd");
  const [undressBeforeAnim, setUndressBeforeAnim] = useState<boolean>(false);

  // Video Swap controls
  const [videoSwapKind, setVideoSwapKind] = useState<
    "face_swap_video" | "head_swap_video"
  >("head_swap_video");
  const [trimStart, setTrimStart] = useState<number>(0);
  const [trimEnd, setTrimEnd] = useState<number>(5);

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
  const [selectingPersonId, setSelectingPersonId] = useState<string | null>(
    null
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function loadCatalogs() {
      const [tplRes, animRes] = await Promise.allSettled([
        api.listTemplates(),
        api.listAnimationTemplates(),
      ]);
      if (!active) {
        return;
      }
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

  async function pickImage(
    file: File,
    setter: (f: File | null) => void,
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
      const dims = await readImageDimensions(file);
      if (Math.min(dims.width, dims.height) < MIN_DIMENSION_PX) {
        setError(
          `Dimensão mínima: 512px no lado menor (atual: ${dims.width}×${dims.height}px).`
        );
        return;
      }
      if (currentPreview) {
        URL.revokeObjectURL(currentPreview);
      }
      setter(file);
      previewSetter(URL.createObjectURL(file));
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
    if (!ALLOWED_VIDEO_MIME.has(file.type) && !file.name.match(/\.(mp4|mov|webm)$/i)) {
      setError("Formato de vídeo não suportado. Envie MP4, MOV ou WEBM.");
      return;
    }
    if (file.size > MAX_VIDEO_BYTES) {
      setError("Vídeo excede o limite de 100 MB.");
      return;
    }
    setVideoFile(file);
  }

  async function handleAnalyzeVideo() {
    if (!videoFile) return;
    setAnalyzingVideo(true);
    setError(null);
    try {
      let key = uploadedVideoKey;
      if (!key) {
        const up = await api.uploadVideo(videoFile);
        key = up.key;
        setUploadedVideoKey(key);
      }
      const res = await api.analyzeFaceSwapVideo(key);
      setVideoAnalysis(res);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Falha ao analisar vídeo.");
    } finally {
      setAnalyzingVideo(false);
    }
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
        if (!photoFile) throw new Error("Selecione uma foto.");
        const { key } = await api.uploadPhoto(photoFile);
        payload = {
          source_key: key,
          mode: falMode,
          template_id: falMode === "template" ? selectedTemplateId : null,
          user_prompt: falMode === "manual" ? manualPrompt.trim() : null,
          params: { resolution, duration_s: durationS },
          consent: true,
        };
      } else if (activeTab === "animate_photo") {
        if (!photoFile) throw new Error("Selecione uma foto.");
        const { key } = await api.uploadPhoto(photoFile);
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
        if (!videoFile || !faceFile) {
          throw new Error("Selecione o vídeo de referência e a foto do rosto.");
        }
        const vidKey =
          uploadedVideoKey ?? (await api.uploadVideo(videoFile)).key;
        setUploadedVideoKey(vidKey);
        const { key: faceKey } = await api.uploadPhoto(faceFile);
        payload = {
          source_key: vidKey,
          mode: videoSwapKind,
          params:
            videoSwapKind === "head_swap_video"
              ? {
                  video_key: vidKey,
                  face_key: faceKey,
                  trim_start: trimStart,
                  trim_end: trimEnd,
                  auto_start: true,
                }
              : {
                  video_key: vidKey,
                  face_key: faceKey,
                },
          consent: true,
        };
      } else if (activeTab === "undress") {
        if (!photoFile) throw new Error("Selecione uma foto.");
        const { key } = await api.uploadPhoto(photoFile);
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
        // photo_swap
        if (!photoFile || !faceFile) {
          throw new Error("Selecione a foto destino e a foto do rosto.");
        }
        const [{ key: imgKey }, { key: fKey }] = await Promise.all([
          api.uploadPhoto(photoFile),
          api.uploadPhoto(faceFile),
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

  const selectedAnimTpl = animTemplates.find((t) => t.id === animTemplateId);
  const canSubmit =
    consent &&
    !submitting &&
    (activeTab === "video_swap"
      ? Boolean(videoFile && faceFile)
      : activeTab === "photo_swap"
        ? Boolean(photoFile && faceFile)
        : Boolean(photoFile));

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          <Sparkles className="h-5 w-5 text-primary" />
          Estúdio de Geração (DeepStrip + fal.ai)
        </CardTitle>
        <CardDescription>
          Escolha a ferramenta abaixo, envie sua mídia (EXIF removido automaticamente)
          e acompanhe em tempo real.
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
                className={`rounded-lg border p-2.5 text-left transition-colors ${
                  active
                    ? "border-primary bg-primary/10 text-foreground"
                    : "border-border bg-card text-muted-foreground hover:border-primary/50"
                }`}
              >
                <div className="text-xs font-semibold leading-tight">
                  {tab.label}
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
            <div
              onClick={() => videoRef.current?.click()}
              className="flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed border-border p-6 text-center hover:border-primary/60"
            >
              <input
                ref={videoRef}
                type="file"
                accept="video/mp4,video/quicktime,video/webm"
                className="hidden"
                onChange={handleVideoSelect}
              />
              <Film className="h-8 w-8 text-muted-foreground" />
              <p className="mt-2 text-xs font-medium">
                {videoFile
                  ? `${videoFile.name} (${(videoFile.size / (1024 * 1024)).toFixed(1)} MB)`
                  : "Selecionar vídeo referência (MP4/MOV/WEBM até 100 MB)"}
              </p>
            </div>
          ) : (
            <div
              onClick={() => photoRef.current?.click()}
              className={`flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed border-border p-6 text-center hover:border-primary/60 ${
                activeTab !== "photo_swap" ? "sm:col-span-2" : ""
              }`}
            >
              <input
                ref={photoRef}
                type="file"
                accept="image/jpeg,image/png,image/webp"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void pickImage(f, setPhotoFile, setPhotoPreview, photoPreview);
                }}
              />
              {photoPreview && photoFile ? (
                <div className="flex flex-col items-center gap-2">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={photoPreview}
                    alt="Foto principal"
                    className="max-h-40 rounded-md border border-border object-contain"
                  />
                  <span className="text-xs text-muted-foreground">
                    {photoFile.name}
                  </span>
                </div>
              ) : (
                <>
                  <ImagePlus className="h-8 w-8 text-muted-foreground" />
                  <p className="mt-2 text-xs font-medium">
                    {activeTab === "photo_swap"
                      ? "Foto destino (corpo/cena)"
                      : "Selecionar foto principal (JPEG/PNG/WEBP ≥ 512px)"}
                  </p>
                </>
              )}
            </div>
          )}

          {(activeTab === "video_swap" || activeTab === "photo_swap") && (
            <div
              onClick={() => faceRef.current?.click()}
              className="flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed border-border p-6 text-center hover:border-primary/60"
            >
              <input
                ref={faceRef}
                type="file"
                accept="image/jpeg,image/png,image/webp"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void pickImage(f, setFaceFile, setFacePreview, facePreview);
                }}
              />
              {facePreview && faceFile ? (
                <div className="flex flex-col items-center gap-2">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={facePreview}
                    alt="Foto do rosto"
                    className="max-h-40 rounded-md border border-border object-contain"
                  />
                  <span className="text-xs text-muted-foreground">
                    Rosto: {faceFile.name}
                  </span>
                </div>
              ) : (
                <>
                  <UserCheck className="h-8 w-8 text-muted-foreground" />
                  <p className="mt-2 text-xs font-medium">
                    Foto do rosto para aplicar (JPEG/PNG/WEBP ≥ 512px)
                  </p>
                </>
              )}
            </div>
          )}
        </div>

        {/* Tab-specific controls */}
        {activeTab === "fal_i2v" && (
          <div className="space-y-3 rounded-lg border border-border p-4">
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
              <div className="space-y-1">
                <label className="text-xs font-medium">Cena (Template)</label>
                <select
                  value={selectedTemplateId ?? ""}
                  onChange={(e) =>
                    setSelectedTemplateId(e.target.value ? Number(e.target.value) : null)
                  }
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                >
                  {templates.map((tpl) => (
                    <option key={tpl.id} value={tpl.id}>
                      {tpl.name_pt} — {tpl.duration_s}s ({tpl.credit_cost} créditos)
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              <div className="space-y-1">
                <label className="text-xs font-medium">
                  Prompt Manual (máx. 600 caracteres)
                </label>
                <textarea
                  rows={3}
                  maxLength={600}
                  value={manualPrompt}
                  onChange={(e) => setManualPrompt(e.target.value)}
                  placeholder="Descreva o movimento e enquadramento desejados..."
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                />
              </div>
            )}

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium">Resolução</label>
                <select
                  value={resolution}
                  onChange={(e) => setResolution(e.target.value as "480p" | "720p")}
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                >
                  <option value={5}>5 segundos</option>
                  <option value={10}>10 segundos</option>
                </select>
              </div>
            </div>
          </div>
        )}

        {activeTab === "animate_photo" && (
          <div className="space-y-3 rounded-lg border border-border p-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium">Template DeepStrip</label>
                <select
                  value={animTemplateId}
                  onChange={(e) => setAnimTemplateId(Number(e.target.value))}
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                Aplicar Undress Premium v3 antes de animar (+3 créditos DeepStrip)
              </label>
            )}
          </div>
        )}

        {activeTab === "video_swap" && (
          <div className="space-y-3 rounded-lg border border-border p-4">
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

            {videoSwapKind === "head_swap_video" ? (
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-medium">Início do recorte (s)</label>
                  <input
                    type="number"
                    min={0}
                    step={1}
                    value={trimStart}
                    onChange={(e) => setTrimStart(Number(e.target.value))}
                    className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                    className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                  />
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!videoFile || analyzingVideo}
                  onClick={() => void handleAnalyzeVideo()}
                >
                  {analyzingVideo && <Loader2 className="h-4 w-4 animate-spin" />}
                  Analisar preço e duração
                </Button>
                {videoAnalysis && (
                  <span className="text-xs text-muted-foreground">
                    Duração: {videoAnalysis.duration}s • Estimativa DeepStrip:{" "}
                    {videoAnalysis.price} créditos
                  </span>
                )}
              </div>
            )}
          </div>
        )}

        {activeTab === "undress" && (
          <div className="space-y-3 rounded-lg border border-border p-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium">Estilo DeepStrip</label>
                <select
                  value={undressStyle}
                  onChange={(e) =>
                    setUndressStyle(
                      e.target.value as "premium_v3" | "premium_v2" | "standard" | "video"
                    )
                  }
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                    className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                    className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
                    className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                  >
                    <option value="">Padrão da foto</option>
                    <option value="small">Pequenos</option>
                    <option value="large">Grandes</option>
                    {undressStyle === "premium_v3" && <option value="huge">Muito grandes</option>}
                  </select>
                </div>
                {undressStyle === "premium_v2" && (
                  <div className="space-y-1">
                    <label className="text-xs font-medium">Pelos (v2)</label>
                    <select
                      value={hair}
                      onChange={(e) => setHair(e.target.value)}
                      className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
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
          <div className="flex flex-wrap gap-2 rounded-lg border border-border p-4">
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
          <div className="rounded-lg border border-primary/40 bg-primary/5 p-4 space-y-3">
            <div className="flex items-center gap-2 text-sm font-medium">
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

        <div className="flex items-center justify-end gap-3">
          <Button
            type="button"
            onClick={() => void handleSubmit()}
            disabled={!canSubmit}
          >
            {submitting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <UploadCloud className="h-4 w-4" />
            )}
            Enviar e gerar
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
