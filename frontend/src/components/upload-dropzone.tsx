"use client";

import { ChangeEvent, DragEvent, useRef, useState } from "react";
import { ImagePlus, Loader2, UploadCloud } from "lucide-react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ApiError, api } from "@/lib/api";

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
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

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
    if (!selectedFile) {
      return;
    }
    setUploading(true);
    setError(null);
    setSuccess(null);

    try {
      const { key } = await api.uploadPhoto(selectedFile);
      const { job_id } = await api.createJob(key);
      clearSelection();
      setSuccess(`Foto enviada e job ${job_id.slice(0, 8)} enfileirado (queued).`);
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
            disabled={!selectedFile || uploading}
          >
            {uploading && <Loader2 className="h-4 w-4 animate-spin" />}
            Enviar e enfileirar job
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
