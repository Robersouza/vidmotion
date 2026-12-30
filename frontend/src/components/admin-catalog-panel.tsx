"use client";

import Link from "next/link";
import { useState } from "react";
import { Film, ImagePlus, Loader2, Plus, Trash2, Upload } from "lucide-react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ApiError, TemplateItem, api } from "@/lib/api";

interface AdminCatalogPanelProps {
  templates: TemplateItem[];
  onChanged: () => Promise<void>;
}

export function AdminCatalogPanel({
  templates,
  onChanged,
}: AdminCatalogPanelProps) {
  const [slug, setSlug] = useState("");
  const [namePt, setNamePt] = useState("");
  const [promptBase, setPromptBase] = useState(
    "POV de cima, mulher {body_desc} em movimento natural"
  );
  const [durationS, setDurationS] = useState(5);
  const [creditCost, setCreditCost] = useState(10);
  const [tagsRaw, setTagsRaw] = useState("pov, novo");
  const [badge, setBadge] = useState("new");
  const [previewKey, setPreviewKey] = useState<string | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewMediaType, setPreviewMediaType] = useState<"image" | "video" | null>(
    null
  );
  const [refVideoKey, setRefVideoKey] = useState<string | null>(null);

  const [uploadingPreview, setUploadingPreview] = useState(false);
  const [uploadingRef, setUploadingRef] = useState(false);
  const [saving, setSaving] = useState(false);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [updatingPreviewId, setUpdatingPreviewId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  async function handleUploadMedia(
    file: File,
    kind: "preview" | "reference"
  ) {
    setError(null);
    if (kind === "preview") setUploadingPreview(true);
    else setUploadingRef(true);
    try {
      const res = await api.uploadAdminTemplateMedia(file);
      if (kind === "preview") {
        setPreviewKey(res.key);
        setPreviewUrl(res.url);
        setPreviewMediaType(res.media_type);
      } else {
        setRefVideoKey(res.key);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Falha no upload de mídia.");
    } finally {
      setUploadingPreview(false);
      setUploadingRef(false);
    }
  }

  async function handleCreate() {
    setError(null);
    setSuccess(null);
    setSaving(true);
    try {
      const tags = tagsRaw
        .split(",")
        .map((t) => t.trim().toLowerCase())
        .filter(Boolean);
      await api.createAdminTemplate({
        slug: slug.trim().toLowerCase(),
        name_pt: namePt.trim(),
        prompt_base: promptBase.trim(),
        duration_s: durationS,
        credit_cost: creditCost,
        tags,
        badge: badge || null,
        preview_key: previewKey,
        reference_video_key: refVideoKey,
      });
      setSlug("");
      setNamePt("");
      setPreviewKey(null);
      setPreviewUrl(null);
      setPreviewMediaType(null);
      setRefVideoKey(null);
      setSuccess("Cena adicionada ao catálogo com sucesso!");
      await onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Falha ao salvar cena.");
    } finally {
      setSaving(false);
    }
  }

  async function handleAttachPreview(tplId: number, file: File) {
    setUpdatingPreviewId(tplId);
    setError(null);
    try {
      const uploaded = await api.uploadAdminTemplateMedia(file);
      await api.updateAdminTemplate(tplId, { preview_key: uploaded.key });
      await onChanged();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.detail : "Falha ao atualizar preview."
      );
    } finally {
      setUpdatingPreviewId(null);
    }
  }

  async function handleDelete(id: number) {
    setDeletingId(id);
    setError(null);
    try {
      await api.deleteAdminTemplate(id);
      await onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Falha ao excluir cena.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-primary/40 bg-primary/10 p-4">
        <div>
          <h3 className="text-sm font-bold text-foreground">
            Cadastro de Prompts em 5 Blocos &amp; Importação em Lote
          </h3>
          <p className="text-xs text-muted-foreground">
            Crie templates estruturados (Câmera, Sujeito, Detalhes, Ação, Técnica), importe vários de uma vez ou verifique/despublique do catálogo.
          </p>
        </div>
        <Button asChild size="sm">
          <Link href="/admin/prompts">
            <Upload className="mr-1.5 h-4 w-4" />
            Abrir /admin/prompts
          </Link>
        </Button>
      </div>

      <Card className="rounded-2xl">
        <CardHeader>
          <CardTitle className="text-lg">Admin — Adicionar Nova Cena</CardTitle>
          <CardDescription>
            Cadastre cenas próprias com preview (imagem ou vídeo MP4/WebM) e vídeo referência opcional direto no seu bucket Backblaze B2.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {error && <Alert variant="destructive">{error}</Alert>}
          {success && <Alert variant="success">{success}</Alert>}

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <label className="text-xs font-medium">Slug (único, ex: cena-praia)</label>
              <input
                type="text"
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
                placeholder="minha-nova-cena"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium">Nome exibido (PT-BR)</label>
              <input
                type="text"
                value={namePt}
                onChange={(e) => setNamePt(e.target.value)}
                placeholder="Ex: Cena VIP POV"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              />
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium">
              Prompt base (use {"{body_desc}"} para interpolar o gênero)
            </label>
            <textarea
              rows={3}
              value={promptBase}
              onChange={(e) => setPromptBase(e.target.value)}
              className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-4">
            <div className="space-y-1">
              <label className="text-xs font-medium">Duração (3–10s)</label>
              <input
                type="number"
                min={3}
                max={10}
                value={durationS}
                onChange={(e) => setDurationS(Number(e.target.value))}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium">Créditos</label>
              <input
                type="number"
                min={0}
                value={creditCost}
                onChange={(e) => setCreditCost(Number(e.target.value))}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium">Badge</label>
              <select
                value={badge}
                onChange={(e) => setBadge(e.target.value)}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              >
                <option value="">Nenhum</option>
                <option value="hot">HOT</option>
                <option value="new">NEW</option>
                <option value="popular">POPULAR</option>
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium">Tags (vírgula)</label>
              <input
                type="text"
                value={tagsRaw}
                onChange={(e) => setTagsRaw(e.target.value)}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              />
            </div>
          </div>

          {/* Media uploads to B2 */}
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-xl border border-border bg-secondary/50 p-3 space-y-2">
              <div className="text-xs font-semibold flex items-center gap-1.5">
                <ImagePlus className="h-4 w-4 text-primary" />
                Capa / Preview da cena (Imagem ou MP4/WebM)
              </div>
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp,video/mp4,video/webm,video/quicktime,.jpg,.jpeg,.png,.webp,.mp4,.webm,.mov"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void handleUploadMedia(f, "preview");
                }}
                className="text-xs w-full"
              />
              {uploadingPreview && (
                <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" /> Enviando para o B2...
                </div>
              )}
              {previewUrl && (
                previewMediaType === "video" ? (
                  <video
                    src={previewUrl}
                    autoPlay
                    loop
                    muted
                    playsInline
                    className="h-28 w-full rounded-lg object-cover bg-black"
                  />
                ) : (
                  /* eslint-disable-next-line @next/next/no-img-element */
                  <img
                    src={previewUrl}
                    alt="Preview"
                    className="h-28 w-full rounded-lg object-cover"
                  />
                )
              )}
            </div>

            <div className="rounded-xl border border-border bg-secondary/50 p-3 space-y-2">
              <div className="text-xs font-semibold flex items-center gap-1.5">
                <Film className="h-4 w-4 text-[#FF2D95]" />
                Vídeo Referência para Swap (opcional, MP4)
              </div>
              <input
                type="file"
                accept="video/mp4,video/webm,video/quicktime,.mp4,.webm,.mov"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void handleUploadMedia(f, "reference");
                }}
                className="text-xs w-full"
              />
              {uploadingRef && (
                <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" /> Enviando vídeo...
                </div>
              )}
              {refVideoKey && (
                <p className="truncate font-mono text-[11px] text-emerald-400">
                  OK: {refVideoKey}
                </p>
              )}
            </div>
          </div>

          <div className="flex justify-end">
            <button
              type="button"
              disabled={!slug.trim() || !namePt.trim() || saving}
              onClick={() => void handleCreate()}
              className="btn-neon-cta inline-flex items-center gap-2 rounded-xl px-5 py-2 text-xs disabled:opacity-45"
            >
              {saving ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Plus className="h-4 w-4" />
              )}
              Publicar Cena no Catálogo
            </button>
          </div>
        </CardContent>
      </Card>

      <Card className="rounded-2xl">
        <CardHeader>
          <CardTitle className="text-base">Cenas cadastradas ({templates.length})</CardTitle>
        </CardHeader>
        <CardContent className="divide-y divide-border">
          {templates.map((tpl) => (
            <div
              key={tpl.id}
              className="flex items-center justify-between gap-3 py-3 text-xs"
            >
              <div className="min-w-0">
                <div className="font-bold text-sm">
                  {tpl.name_pt}{" "}
                  <span className="font-mono text-xs text-muted-foreground">
                    ({tpl.slug})
                  </span>
                </div>
                <div className="text-muted-foreground">
                  {tpl.credit_cost} cr • {tpl.duration_s}s
                  {tpl.preview_key ? " • com preview" : ""}
                  {tpl.reference_video_key ? " • com vídeo referência" : ""}
                </div>
              </div>
              <div className="flex items-center gap-2">
                <label className="cursor-pointer rounded-lg border border-border bg-secondary px-2.5 py-1.5 text-[11px] font-medium hover:border-primary">
                  {updatingPreviewId === tpl.id ? "Enviando..." : "Enviar preview"}
                  <input
                    type="file"
                    accept="image/jpeg,image/png,image/webp,video/mp4,video/webm,video/quicktime,.jpg,.jpeg,.png,.webp,.mp4,.webm,.mov"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void handleAttachPreview(tpl.id, f);
                    }}
                  />
                </label>
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  disabled={deletingId === tpl.id}
                  onClick={() => void handleDelete(tpl.id)}
                >
                  {deletingId === tpl.id ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
