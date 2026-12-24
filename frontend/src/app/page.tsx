import Link from "next/link";
import { ArrowRight, Layers, ShieldCheck, UploadCloud } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

export default function HomePage() {
  return (
    <main className="min-h-screen bg-gradient-to-b from-background via-background to-slate-950">
      <header className="border-b border-border/60">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-2 font-semibold tracking-tight">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground text-sm font-bold">
              VM
            </span>
            <span>VidMotion</span>
          </div>
          <nav className="flex items-center gap-3">
            <Button variant="ghost" asChild>
              <Link href="/login">Entrar</Link>
            </Button>
            <Button asChild>
              <Link href="/register">Criar conta</Link>
            </Button>
          </nav>
        </div>
      </header>

      <section className="mx-auto max-w-5xl px-6 py-20">
        <div className="mx-auto max-w-2xl text-center">
          <span className="inline-flex items-center rounded-full border border-primary/30 bg-primary/10 px-3 py-1 text-xs font-medium text-primary">
            Fase 1 — Fundação de Contas, Upload e Fila
          </span>
          <h1 className="mt-6 text-4xl font-bold tracking-tight sm:text-5xl">
            Envie fotos com validação rigorosa e acompanhe seus jobs ao vivo
          </h1>
          <p className="mt-4 text-base text-muted-foreground sm:text-lg">
            Autenticação segura com Argon2id e cookies protegidos, armazenamento
            direto em bucket S3 sem EXIF e acompanhamento em tempo real via SSE.
          </p>
          <div className="mt-8 flex flex-wrap items-center justify-center gap-4">
            <Button size="lg" asChild>
              <Link href="/register">
                Começar agora
                <ArrowRight className="h-4 w-4" />
              </Link>
            </Button>
            <Button size="lg" variant="outline" asChild>
              <Link href="/dashboard">Ir para o painel</Link>
            </Button>
          </div>
        </div>

        <div className="mt-16 grid gap-6 sm:grid-cols-3">
          <Card>
            <CardHeader>
              <ShieldCheck className="h-6 w-6 text-primary" />
              <CardTitle className="mt-2 text-base">Segurança por padrão</CardTitle>
              <CardDescription>
                Argon2id, sessões em Redis com cookie httpOnly + SameSite=Lax e
                proteção CSRF double-submit.
              </CardDescription>
            </CardHeader>
            <CardContent />
          </Card>

          <Card>
            <CardHeader>
              <UploadCloud className="h-6 w-6 text-primary" />
              <CardTitle className="mt-2 text-base">Upload higienizado</CardTitle>
              <CardDescription>
                Aceita apenas JPEG, PNG e WEBP até 12 MB, mínimo 512px no lado
                menor, com EXIF removido antes de gravar no bucket S3.
              </CardDescription>
            </CardHeader>
            <CardContent />
          </Card>

          <Card>
            <CardHeader>
              <Layers className="h-6 w-6 text-primary" />
              <CardTitle className="mt-2 text-base">Fila e SSE</CardTitle>
              <CardDescription>
                Enfileiramento rápido via Redis + arq, lista paginada com URLs
                assinadas de 15 min e eventos SSE em tempo real.
              </CardDescription>
            </CardHeader>
            <CardContent />
          </Card>
        </div>
      </section>
    </main>
  );
}
