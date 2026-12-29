"use client";

import { ChangeEvent, DragEvent, useEffect, useRef, useState } from "react";
import { ImagePlus, Loader2, UploadCloud, Users } from "lucide-react";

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
  ApiError,
  DetectedPerson,
  TemplateItem,
  api,
} from "@/lib/api";

const MAX_BYTES = 12 * 1024 * 1024;
const MIN_DIMENSION_PX = 512;
const ALLOWED_MIME = new Set(["image/jpeg", "image/png", "image/webp"]);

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
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [dimensions, setDimensions] = useState<{
    width: number;
    height: number;
  } | null>(null);
  const [templates, setTemplates] = useState<TemplateItem[]>([]);
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(
    null
  );
  const [consent, setConsent] = useState(false);
  const [pendingPersonChoice, setPendingPersonChoice] = useState<{
    jobId: string;
    persons: DetectedPerson[];
  } | null>(null);
  const [selectingPersonId, setSelectingPersonId] = useState<string | null>(
    null
  );
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function loadTemplates() {
      try {
        const list = await api.listTemplates();
        if (!active) {
          return;
        }
        setTemplates(list);
        if (list.length > 0) {
          setSelectedTemplateId((prev) => prev ?? list[0].id);
        }
      } catch {
        // Keep form usable even if templates fail to load temporarily
      }
    }
    void loadTemplates();
    return () => {
      active = false;
    };
  }, []);

  function clearSelection() {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
    setSelectedFile(null);
    setPreviewUrl(null);
    setDimensions(null);
    if (inputRef.current) {
      inputRef.current.value = "";
    }
  }

  async function selectFile(file: File) {
    setError(null);
    setSuccess(null);

    if (!ALLOWED_MIME.has(file.type)) {
      setError("Formato inválido. Envie apenas JPEG, PNG ou WEBP.");
      return;
    }

    if (file.size > MAX_BYTES) {
      setError("Arquivo excede o limite máximo de 12 MB.");
      return;
    }

    try {
      const dims = await readImageDimensions(file);
      if (Math.min(dims.width, dims.height) < MIN_DIMENSION_PX) {
        setError(
          `Dimensão mínima exigida: 512px no lado menor (arquivo atual: ${dims.width}x${dims.height}px).`
        );
        return;
      }

      if (previewUrl) {
        URL.revokeObjectURL(previewUrl);
      }
      setSelectedFile(file);
      setDimensions(dims);
      setPreviewUrl(URL.createObjectURL(file));
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Imagem inválida ou corrompida."
      );
    }
  }

  function handleFileInput(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file) {
      void selectFile(file);
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files?.[0];
    if (file) {
      void selectFile(file);
    }
  }

  async function handleUploadAndQueue() {
    if (!selectedFile || !consent) {
      return;
    }
    setUploading(true);
    setError(null);
    setSuccess(null);
    setPendingPersonChoice(null);

    try {
      const { key } = await api.uploadPhoto(selectedFile);
      const created = await api.createJob({
        source_key: key,
        mode: "template",
        template_id: selectedTemplateId,
        consent: true,
      });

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
          "Foram detectadas múltiplas pessoas na foto. Escolha abaixo quem deve ser usada na geração."
        );
        await onJobCreated();
        return;
      }

      if (created.status === "failed") {
        setError(
          `Job rejeitado automaticamente (${created.error_code ?? "erro"}).`
        );
        await onJobCreated();
        return;
      }

      clearSelection();
      setSuccess(
        `Foto enviada e job ${created.job_id.slice(0, 8)} enfileirado (${created.status}).`
      );
      await onJobCreated();
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail);
      } else {
        setError("Falha ao enviar a foto. Tente novamente.");
      }
    } finally {
      setUploading(false);
    }
  }

  async function handleChoosePerson(personId: string) {
    if (!pendingPersonChoice) {
      return;
    }
    setSelectingPersonId(personId);
    setError(null);
    try {
      await api.selectJobPerson(pendingPersonChoice.jobId, personId);
      const shortId = pendingPersonChoice.jobId.slice(0, 8);
      setPendingPersonChoice(null);
      clearSelection();
      setSuccess(`Pessoa selecionada e job ${shortId} enfileirado.`);
      await onJobCreated();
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

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          <UploadCloud className="h-5 w-5 text-primary" />
          Enviar nova foto
        </CardTitle>
        <CardDescription>
          JPEG, PNG ou WEBP • até 12 MB • mínimo 512px no lado menor • EXIF
          removido automaticamente.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        {success && <Alert variant="success">{success}</Alert>}

        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
          onClick={() => inputRef.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              inputRef.current?.click();
            }
          }}
          className={`flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed p-8 text-center transition-colors ${
            dragging
              ? "border-primary bg-primary/10"
              : "border-border hover:border-primary/60 hover:bg-muted/40"
          }`}
        >
          <input
            ref={inputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            className="hidden"
            onChange={handleFileInput}
          />
          {previewUrl && selectedFile ? (
            <div className="flex flex-col items-center gap-3">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={previewUrl}
                alt="Prévia selecionada"
                className="max-h-48 rounded-md border border-border object-contain"
              />
              <div className="text-xs text-muted-foreground">
                {selectedFile.name} •{" "}
                {(selectedFile.size / (1024 * 1024)).toFixed(2)} MB
                {dimensions ? ` • ${dimensions.width}×${dimensions.height}px` : ""}
              </div>
            </div>
          ) : (
            <>
              <ImagePlus className="h-10 w-10 text-muted-foreground" />
              <p className="mt-3 text-sm font-medium">
                Arraste uma foto aqui ou clique para selecionar
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                Limite de taxa: 10 uploads/hora e 5 jobs/hora por conta
              </p>
            </>
          )}
        </div>

        {templates.length > 0 && (
          <div className="space-y-2">
            <label
              htmlFor="template-select"
              className="text-sm font-medium text-foreground"
            >
              Cena (Template)
            </label>
            <select
              id="template-select"
              value={selectedTemplateId ?? ""}
              onChange={(e) =>
                setSelectedTemplateId(
                  e.target.value ? Number(e.target.value) : null
                )
              }
              className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm text-foreground"
            >
              {templates.map((tpl) => (
                <option key={tpl.id} value={tpl.id}>
                  {tpl.name_pt} — {tpl.duration_s}s ({tpl.credit_cost} créditos)
                </option>
              ))}
            </select>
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
            Confirmo que a pessoa retratada na foto tem mais de 18 anos e possuo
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
          {selectedFile && (
            <Button
              type="button"
              variant="outline"
              onClick={clearSelection}
              disabled={uploading}
            >
              Limpar
            </Button>
          )}
          <Button
            type="button"
            onClick={handleUploadAndQueue}
            disabled={!selectedFile || !consent || uploading}
          >
            {uploading && <Loader2 className="h-4 w-4 animate-spin" />}
            Enviar e enfileirar job
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
