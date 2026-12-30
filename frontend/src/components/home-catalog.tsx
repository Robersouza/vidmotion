"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  Bookmark,
  CheckCircle2,
  ChevronDown,
  Film,
  Flame,
  Heart,
  Lock,
  ShieldCheck,
  Sparkles,
  Trash2,
  UploadCloud,
  Wand2,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { TemplateItem, api } from "@/lib/api";

const STUDIO_HIGHLIGHTS = [
  {
    id: "fal_i2v",
    title: "Imagem → Vídeo (fal.ai)",
    badge: "HOT",
    badgeClass: "bg-red-500/90 text-white",
    desc: "Wan I2V em 480p ou 720p, modo Template ou Prompt Manual livre.",
    cost: "10 cr",
  },
  {
    id: "video_swap",
    title: "Swap em Vídeo (Movimento Real)",
    badge: "NOVO",
    badgeClass: "bg-blue-500/90 text-white",
    desc: "Envie um vídeo referência MP4 e troque o rosto ou a cabeça inteira.",
    cost: "5–10 cr",
  },
  {
    id: "animate_photo",
    title: "Animate Photo (DeepStrip)",
    badge: "NOVO",
    badgeClass: "bg-purple-500/90 text-white",
    desc: "19 cenas animadas prontas em SD ou HD com opção Undress prévio.",
    cost: "7–14 cr",
  },
  {
    id: "undress",
    title: "Undress v3 / v2 / Vídeo",
    badge: "PRO",
    badgeClass: "bg-pink-500/90 text-white",
    desc: "Controle de biotipo, seios, regeneração grátis v3 e vídeo animado.",
    cost: "1–7 cr",
  },
];

const FAQ_ITEMS = [
  {
    q: "Como funciona a privacidade das fotos e vídeos enviados?",
    a: "Todas as imagens têm metadados EXIF removidos automaticamente em memória antes de ir para o bucket privado S3. As URLs de acesso expiram em 15 minutos e você pode excluir qualquer job ou item da galeria imediatamente.",
  },
  {
    q: "Qual a diferença entre Imagem → Vídeo e Swap em Vídeo?",
    a: "Em Imagem → Vídeo, a IA anima sua foto a partir de um template ou prompt manual (480p/720p). Em Swap em Vídeo, você envia um vídeo real em MP4 como referência e aplica o rosto ou a cabeça inteira da sua foto com movimento 100% real.",
  },
  {
    q: "O que acontece se a foto tiver mais de uma pessoa?",
    a: "Nosso detector identifica cada pessoa automaticamente e pausa o job para que você escolha exatamente qual pessoa deseja usar antes de iniciar a geração.",
  },
  {
    q: "Se o provedor falhar, perco meus créditos?",
    a: "Não. Em falhas técnicas ou indisponibilidade do provedor, o sistema tenta novamente automaticamente e, se ainda falhar, devolve os créditos retidos no seu extrato (credit_ledger).",
  },
  {
    q: "Posso reutilizar fotos já enviadas sem fazer upload toda vez?",
    a: "Sim. Toda foto ou vídeo enviado fica salvo na sua aba Minha Galeria dentro do estúdio para reutilização com 1 clique e exclusão quando desejar.",
  },
];

export function HomeCatalog() {
  const [templates, setTemplates] = useState<TemplateItem[]>([]);
  const [activeCategory, setActiveCategory] = useState<string>("all");
  const [activeTag, setActiveTag] = useState<string>("all");
  const [sortBy, setSortBy] = useState<"success_rate" | "recent">("success_rate");
  const [onlyFavorites, setOnlyFavorites] = useState<boolean>(false);
  const [openFaq, setOpenFaq] = useState<number | null>(0);

  useEffect(() => {
    api
      .listPublicTemplates({
        sort: sortBy,
        favorites: onlyFavorites || undefined,
      })
      .then(setTemplates)
      .catch(() => undefined);
  }, [sortBy, onlyFavorites]);

  async function handleToggleFavorite(e: React.MouseEvent, templateId: number) {
    e.preventDefault();
    e.stopPropagation();
    try {
      const res = await api.toggleTemplateFavorite(templateId);
      setTemplates((prev) =>
        prev.map((t) =>
          t.id === templateId ? { ...t, favorited: res.favorited } : t
        )
      );
    } catch {
      // Unauthenticated users can log in to save favorites
    }
  }

  const allCategories = useMemo(() => {
    const counts = new Map<string, number>();
    for (const tpl of templates) {
      const cat = tpl.category || "geral";
      counts.set(cat, (counts.get(cat) ?? 0) + 1);
    }
    return Array.from(counts.entries());
  }, [templates]);

  const allTags = useMemo(() => {
    const counts = new Map<string, number>();
    for (const tpl of templates) {
      for (const tag of tpl.tags ?? []) {
        counts.set(tag, (counts.get(tag) ?? 0) + 1);
      }
    }
    return Array.from(counts.entries());
  }, [templates]);

  const filtered = useMemo(() => {
    return templates.filter((t) => {
      const cat = t.category || "geral";
      if (activeCategory !== "all" && cat !== activeCategory) return false;
      if (activeTag !== "all" && !(t.tags ?? []).includes(activeTag)) return false;
      return true;
    });
  }, [templates, activeCategory, activeTag]);

  return (
    <div className="min-h-screen bg-background text-foreground">
      {/* Topbar */}
      <header className="sticky top-0 z-30 border-b border-border/70 bg-background/80 backdrop-blur-md">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-3.5">
          <Link href="/" className="flex items-center gap-2">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-[#FF2D95] to-[#A855F7] text-xs font-extrabold text-white">
              VM
            </span>
            <span className="text-lg font-extrabold italic tracking-tight neon-brand-text">
              VidMotion
            </span>
          </Link>
          <nav className="flex items-center gap-3">
            <Button variant="ghost" size="sm" asChild>
              <Link href="/login">Entrar</Link>
            </Button>
            <Link
              href="/register"
              className="btn-neon-cta inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs"
            >
              Criar conta grátis
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          </nav>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-16 px-6 py-12">
        {/* Hero */}
        <section className="text-center space-y-5">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-[#FF2D95]/40 bg-[#FF2D95]/10 px-3.5 py-1 text-xs font-semibold text-[#FF2D95]">
            <Flame className="h-3.5 w-3.5" />
            Estúdio Unificado DeepStrip + fal.ai
          </span>
          <h1 className="mx-auto max-w-3xl text-4xl font-extrabold tracking-tight sm:text-5xl">
            Transforme fotos em vídeos realistas ou faça Swap em vídeo de referência
          </h1>
          <p className="mx-auto max-w-2xl text-sm text-muted-foreground sm:text-base">
            Escolha um estilo pronto, escreva seu prompt manual em 480p/720p ou
            envie um vídeo MP4 de referência para trocar rosto ou cabeça inteira —
            tudo com acompanhamento ao vivo.
          </p>
          <div className="flex flex-wrap items-center justify-center gap-3 pt-2">
            <Link
              href="/dashboard"
              className="btn-neon-cta inline-flex items-center gap-2 rounded-xl px-6 py-3 text-sm"
            >
              <Sparkles className="h-4 w-4" />
              Abrir Estúdio agora
            </Link>
            <Button size="lg" variant="outline" asChild>
              <Link href="/register">Criar conta</Link>
            </Button>
          </div>
        </section>

        {/* 4 Studio Highlights */}
        <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {STUDIO_HIGHLIGHTS.map((item) => (
            <Link
              key={item.id}
              href={`/dashboard?tab=${item.id}`}
              className="group rounded-2xl border border-border bg-card p-5 transition-all hover:border-primary/70 hover:shadow-[0_0_25px_rgba(168,85,247,0.18)]"
            >
              <div className="flex items-center justify-between">
                <span
                  className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider ${item.badgeClass}`}
                >
                  {item.badge}
                </span>
                <span className="text-xs font-semibold text-[#FF2D95]">
                  {item.cost}
                </span>
              </div>
              <h3 className="mt-3 text-sm font-bold text-foreground group-hover:text-primary">
                {item.title}
              </h3>
              <p className="mt-1.5 text-xs text-muted-foreground leading-relaxed">
                {item.desc}
              </p>
            </Link>
          ))}
        </section>

        {/* Public Filterable Catalog */}
        <section className="space-y-5">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div>
              <h2 className="text-2xl font-bold tracking-tight">
                Catálogo de Cenas (Templates)
              </h2>
              <p className="text-xs text-muted-foreground">
                Ordenado por taxa de acerto. Filtre por categoria, tags ou favoritos.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setSortBy("success_rate")}
                className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  sortBy === "success_rate"
                    ? "border-primary bg-primary/20 text-foreground"
                    : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                }`}
              >
                Maior acerto
              </button>
              <button
                type="button"
                onClick={() => setSortBy("recent")}
                className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  sortBy === "recent"
                    ? "border-primary bg-primary/20 text-foreground"
                    : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                }`}
              >
                Recentes
              </button>
              <button
                type="button"
                onClick={() => setOnlyFavorites((v) => !v)}
                className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  onlyFavorites
                    ? "border-[#FF2D95] bg-[#FF2D95]/20 text-foreground"
                    : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                }`}
              >
                <Bookmark className="h-3 w-3" />
                Favoritos
              </button>
            </div>
          </div>

          {allCategories.length > 0 && (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => setActiveCategory("all")}
                className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  activeCategory === "all"
                    ? "border-primary bg-primary/20 text-foreground"
                    : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                }`}
              >
                Todas categorias ({templates.length})
              </button>
              {allCategories.map(([cat, count]) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setActiveCategory(cat)}
                  className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                    activeCategory === cat
                      ? "border-primary bg-primary/20 text-foreground"
                      : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                  }`}
                >
                  {cat} ({count})
                </button>
              ))}
            </div>
          )}

          {allTags.length > 0 && (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => setActiveTag("all")}
                className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  activeTag === "all"
                    ? "border-primary bg-primary/20 text-foreground"
                    : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                }`}
              >
                Todas tags
              </button>
              {allTags.map(([tag, count]) => (
                <button
                  key={tag}
                  type="button"
                  onClick={() => setActiveTag(tag)}
                  className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                    activeTag === tag
                      ? "border-primary bg-primary/20 text-foreground"
                      : "border-border bg-secondary text-muted-foreground hover:border-primary/50"
                  }`}
                >
                  #{tag} ({count})
                </button>
              ))}
            </div>
          )}

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {filtered.map((tpl) => (
              <div
                key={tpl.id}
                className="group flex flex-col justify-between rounded-2xl border border-border bg-card p-5 transition-all hover:border-primary/70 hover:shadow-[0_0_24px_rgba(168,85,247,0.2)]"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Film className="h-4 w-4 text-primary" />
                      <span className="text-xs font-medium text-muted-foreground">
                        {tpl.duration_s}s • {tpl.category || "geral"}
                      </span>
                    </div>
                    <div className="flex items-center gap-2">
                      {tpl.success_rate !== null && tpl.success_rate !== undefined && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-semibold text-emerald-400">
                          <CheckCircle2 className="h-3 w-3" />
                          {Math.round(tpl.success_rate * 100)}%
                        </span>
                      )}
                      <button
                        type="button"
                        aria-label="Favoritar template"
                        onClick={(e) => handleToggleFavorite(e, tpl.id)}
                        className="rounded-lg p-1 text-muted-foreground hover:bg-secondary hover:text-[#FF2D95]"
                      >
                        <Bookmark
                          className={`h-4 w-4 ${
                            tpl.favorited ? "fill-[#FF2D95] text-[#FF2D95]" : ""
                          }`}
                        />
                      </button>
                    </div>
                  </div>
                  <h3 className="mt-3 text-base font-bold group-hover:text-primary">
                    {tpl.name_pt}
                  </h3>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {(tpl.tags ?? []).map((tag) => (
                      <span
                        key={tag}
                        className="rounded-md bg-secondary px-2 py-0.5 text-[11px] text-muted-foreground"
                      >
                        #{tag}
                      </span>
                    ))}
                  </div>
                </div>
                <div className="mt-4 flex items-center justify-between border-t border-border/60 pt-3 text-xs">
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-[#FF2D95]">
                      {tpl.credit_cost} créditos
                    </span>
                    <span className="inline-flex items-center gap-1 text-muted-foreground">
                      <Heart className="h-3 w-3 text-[#FF2D95]" />
                      {tpl.likes_count ?? 0}
                    </span>
                  </div>
                  <Link
                    href={`/dashboard?tab=fal_i2v&template=${tpl.id}`}
                    className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
                  >
                    Usar este
                    <ArrowRight className="h-3.5 w-3.5" />
                  </Link>
                </div>
              </div>
            ))}
          </div>
        </section>

        {/* How it works (3 steps) */}
        <section className="space-y-6">
          <h2 className="text-center text-2xl font-bold">Como funciona</h2>
          <div className="grid gap-4 sm:grid-cols-3">
            {[
              {
                icon: UploadCloud,
                step: "1. Envie sua mídia",
                desc: "Suba uma foto (ou vídeo MP4 de referência). Otimizamos e removemos EXIF automaticamente.",
              },
              {
                icon: Wand2,
                step: "2. Escolha o estúdio",
                desc: "Selecione Template, Prompt Manual, Animate Photo, Undress ou Face/Head Swap em vídeo.",
              },
              {
                icon: Sparkles,
                step: "3. Acompanhe e baixe",
                desc: "Acompanhe cada etapa ao vivo por SSE e baixe seu MP4 ou imagem com URL assinada privada.",
              },
            ].map((s) => (
              <div
                key={s.step}
                className="rounded-2xl border border-border bg-card p-6 space-y-2"
              >
                <s.icon className="h-6 w-6 text-primary" />
                <h3 className="font-bold text-sm">{s.step}</h3>
                <p className="text-xs text-muted-foreground leading-relaxed">
                  {s.desc}
                </p>
              </div>
            ))}
          </div>
        </section>

        {/* Privacy is priority (4 cards) */}
        <section className="space-y-6">
          <h2 className="text-center text-2xl font-bold">
            Privacidade é prioridade
          </h2>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {[
              {
                icon: ShieldCheck,
                title: "EXIF removido",
                desc: "Localização, câmera e metadados são removidos em memória antes do upload.",
              },
              {
                icon: Lock,
                title: "Bucket privado HTTPS",
                desc: "Seus arquivos ficam em storage privado com URLs assinadas de curta duração.",
              },
              {
                icon: Trash2,
                title: "Exclusão imediata",
                desc: "Apague jobs e itens da sua galeria a qualquer momento direto do painel.",
              },
              {
                icon: ShieldCheck,
                title: "Sem disco local",
                desc: "Nenhuma mídia fica gravada no disco do servidor da aplicação.",
              },
            ].map((p) => (
              <div
                key={p.title}
                className="rounded-2xl border border-border bg-secondary/70 p-5 space-y-2"
              >
                <p.icon className="h-5 w-5 text-[#3B82F6]" />
                <h3 className="text-sm font-bold">{p.title}</h3>
                <p className="text-xs text-muted-foreground">{p.desc}</p>
              </div>
            ))}
          </div>
        </section>

        {/* FAQ Accordion */}
        <section className="mx-auto max-w-3xl space-y-4">
          <h2 className="text-center text-2xl font-bold">
            Perguntas frequentes
          </h2>
          <div className="divide-y divide-border rounded-2xl border border-border bg-card">
            {FAQ_ITEMS.map((item, idx) => {
              const isOpen = openFaq === idx;
              return (
                <div key={item.q} className="p-4">
                  <button
                    type="button"
                    onClick={() => setOpenFaq(isOpen ? null : idx)}
                    className="flex w-full items-center justify-between text-left text-sm font-semibold"
                  >
                    <span>{item.q}</span>
                    <ChevronDown
                      className={`h-4 w-4 text-muted-foreground transition-transform ${
                        isOpen ? "rotate-180" : ""
                      }`}
                    />
                  </button>
                  {isOpen && (
                    <p className="mt-2.5 text-xs text-muted-foreground leading-relaxed">
                      {item.a}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      </main>
    </div>
  );
}
