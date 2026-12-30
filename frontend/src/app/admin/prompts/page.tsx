"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  CheckCircle2,
  Copy,
  EyeOff,
  FileText,
  Layers,
  Plus,
  Save,
  Trash2,
  Upload,
} from "lucide-react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  AdminPromptImportError,
  AdminPromptTemplate,
  AdminPromptTemplateInput,
  ApiError,
  UserPublic,
  api,
} from "@/lib/api";

interface FormState {
  id: number | null;
  slug: string;
  name_pt: string;
  category: string;
  tags: string;
  block_1: string;
  block_2: string;
  block_3: string;
  block_4: string;
  block_5: string;
  negative: string;
  negative_extra: string;
  duration_s: number;
  credit_cost: number;
  verified: boolean;
}

const EMPTY_FORM: FormState = {
  id: null,
  slug: "",
  name_pt: "",
  category: "geral",
  tags: "",
  block_1: "",
  block_2: "",
  block_3: "",
  block_4: "",
  block_5: "",
  negative: "",
  negative_extra: "",
  duration_s: 5,
  credit_cost: 10,
  verified: false,
};

function extractPreviewSlugs(text: string): string[] {
  const slugs: string[] = [];
  for (const line of text.split(/\r?\n/)) {
    const m = line.match(/^\s*###\s*slug\s*:\s*(.*?)\s*$/i);
    if (m) {
      slugs.push(m[1].trim() || "(vazio)");
    }
  }
  return slugs;
}

function formatSuccessRate(rate: number | null): string {
  if (rate === null || rate === undefined) return "—";
  return `${Math.round(rate * 100)}%`;
}

export default function AdminPromptsPage() {
  const [user, setUser] = useState<UserPublic | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  const [activeTab, setActiveTab] = useState<"editor" | "bulk">("editor");
  const [filterVerified, setFilterVerified] = useState<"all" | "pending" | "verified">("all");
  const [items, setItems] = useState<AdminPromptTemplate[]>([]);
  const [loadingList, setLoadingList] = useState(false);

  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ kind: "ok" | "err"; msg: string } | null>(null);

  const [bulkText, setBulkText] = useState("");
  const [importing, setImporting] = useState(false);
  const [importErrors, setImportErrors] = useState<AdminPromptImportError[]>([]);
  const [pendingConflicts, setPendingConflicts] = useState<string[]>([]);

  const previewSlugs = useMemo(() => extractPreviewSlugs(bulkText), [bulkText]);

  const loadTemplates = useCallback(async () => {
    setLoadingList(true);
    try {
      const verifiedParam =
        filterVerified === "pending"
          ? false
          : filterVerified === "verified"
            ? true
            : null;
      const rows = await api.listAdminPromptTemplates(verifiedParam);
      setItems(rows);
    } catch (err) {
      setFeedback({
        kind: "err",
        msg: err instanceof Error ? err.message : "Erro ao carregar templates.",
      });
    } finally {
      setLoadingList(false);
    }
  }, [filterVerified]);

  useEffect(() => {
    api
      .getMe()
      .then((u) => setUser(u))
      .catch(() => setUser(null))
      .finally(() => setAuthChecked(true));
  }, []);

  useEffect(() => {
    if (user?.role === "admin") {
      void loadTemplates();
    }
  }, [user, loadTemplates]);

  function selectItem(tpl: AdminPromptTemplate) {
    setForm({
      id: tpl.id,
      slug: tpl.slug,
      name_pt: tpl.name_pt,
      category: tpl.category,
      tags: (tpl.tags ?? []).join(", "),
      block_1: tpl.block_1,
      block_2: tpl.block_2,
      block_3: tpl.block_3,
      block_4: tpl.block_4,
      block_5: tpl.block_5,
      negative: tpl.negative,
      negative_extra: tpl.negative_extra,
      duration_s: tpl.duration_s,
      credit_cost: tpl.credit_cost,
      verified: tpl.verified,
    });
    setFeedback(null);
    setActiveTab("editor");
  }

  function buildPayload(): AdminPromptTemplateInput {
    return {
      slug: form.slug.trim(),
      name_pt: form.name_pt.trim(),
      category: form.category.trim() || "geral",
      tags: form.tags
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean),
      block_1: form.block_1,
      block_2: form.block_2,
      block_3: form.block_3,
      block_4: form.block_4,
      block_5: form.block_5,
      negative: form.negative,
      negative_extra: form.negative_extra,
      duration_s: Number(form.duration_s) || 5,
      credit_cost: Number(form.credit_cost) || 10,
    };
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setFeedback(null);
    try {
      const payload = buildPayload();
      const saved =
        form.id === null
          ? await api.createAdminPromptTemplate(payload)
          : await api.patchAdminPromptTemplate(form.id, payload);
      selectItem(saved);
      setFeedback({
        kind: "ok",
        msg:
          form.id === null
            ? `Template "${saved.slug}" criado (pendente de verificação).`
            : `Template "${saved.slug}" salvo com sucesso.`,
      });
      await loadTemplates();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Erro ao salvar template.";
      setFeedback({ kind: "err", msg });
    } finally {
      setSaving(false);
    }
  }

  async function handleDuplicate(id: number) {
    setFeedback(null);
    try {
      const copy = await api.duplicateAdminPromptTemplate(id);
      selectItem(copy);
      setFeedback({ kind: "ok", msg: `Duplicado como "${copy.slug}" (não verificado).` });
      await loadTemplates();
    } catch (err) {
      setFeedback({
        kind: "err",
        msg: err instanceof Error ? err.message : "Erro ao duplicar.",
      });
    }
  }

  async function handleVerify(id: number) {
    setFeedback(null);
    try {
      const updated = await api.verifyAdminPromptTemplate(id);
      if (form.id === id) selectItem(updated);
      setFeedback({ kind: "ok", msg: `"${updated.slug}" verificado e visível no catálogo.` });
      await loadTemplates();
    } catch (err) {
      setFeedback({
        kind: "err",
        msg: err instanceof Error ? err.message : "Erro ao verificar.",
      });
    }
  }

  async function handleUnpublish(id: number) {
    setFeedback(null);
    try {
      const updated = await api.unpublishAdminPromptTemplate(id);
      if (form.id === id) selectItem(updated);
      setFeedback({ kind: "ok", msg: `"${updated.slug}" despublicado do catálogo.` });
      await loadTemplates();
    } catch (err) {
      setFeedback({
        kind: "err",
        msg: err instanceof Error ? err.message : "Erro ao despublicar.",
      });
    }
  }

  async function handleDelete(id: number) {
    setFeedback(null);
    try {
      await api.deleteAdminTemplate(id);
      if (form.id === id) setForm(EMPTY_FORM);
      setFeedback({ kind: "ok", msg: "Template removido (soft delete)." });
      await loadTemplates();
    } catch (err) {
      setFeedback({
        kind: "err",
        msg: err instanceof Error ? err.message : "Erro ao apagar.",
      });
    }
  }

  async function handleBulkImport(overwrite = false) {
    setImporting(true);
    setFeedback(null);
    setImportErrors([]);
    setPendingConflicts([]);
    try {
      const res = await api.importAdminPromptTemplates(bulkText, overwrite);
      const conflicts = res.conflicts ?? [];
      if (res.errors.length > 0) {
        if (!overwrite && conflicts.length > 0 && conflicts.length === res.errors.length) {
          setPendingConflicts(conflicts);
          setFeedback({
            kind: "err",
            msg: `${conflicts.length} template(s) já existem no banco. Confirme abaixo se deseja substituir.`,
          });
        } else {
          setImportErrors(res.errors);
          setFeedback({
            kind: "err",
            msg: `Importação abortada: ${res.errors.length} erro(s) encontrado(s). Nenhum item foi gravado.`,
          });
        }
      } else {
        setBulkText("");
        const updatedCount = res.updated ?? 0;
        setFeedback({
          kind: "ok",
          msg:
            updatedCount > 0
              ? `${res.created} criado(s) e ${updatedCount} substituído(s) com sucesso (todos pendentes de verificação).`
              : `${res.created} template(s) importado(s) com sucesso (todos pendentes de verificação).`,
        });
        await loadTemplates();
      }
    } catch (err) {
      setFeedback({
        kind: "err",
        msg: err instanceof Error ? err.message : "Erro ao importar lote.",
      });
    } finally {
      setImporting(false);
    }
  }

  if (!authChecked) {
    return (
      <div className="min-h-screen bg-background p-8 text-sm text-muted-foreground">
        Verificando sessão...
      </div>
    );
  }

  if (!user || user.role !== "admin") {
    return (
      <div className="min-h-screen bg-background p-8">
        <div className="mx-auto max-w-lg space-y-4 rounded-2xl border border-border bg-card p-6">
          <h1 className="text-lg font-bold">Acesso restrito</h1>
          <p className="text-sm text-muted-foreground">
            Esta área é exclusiva para administradores autenticados.
          </p>
          <div className="flex gap-2">
            <Button asChild size="sm">
              <Link href="/login">Entrar</Link>
            </Button>
            <Button asChild size="sm" variant="outline">
              <Link href="/dashboard">Voltar ao estúdio</Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b border-border bg-card/60 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <Layers className="h-5 w-5 text-primary" />
            <h1 className="text-lg font-bold">Admin — Cadastro de Prompts</h1>
          </div>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant={activeTab === "editor" ? "default" : "outline"}
              onClick={() => setActiveTab("editor")}
            >
              <FileText className="mr-1.5 h-4 w-4" />
              Editor &amp; Lista
            </Button>
            <Button
              size="sm"
              variant={activeTab === "bulk" ? "default" : "outline"}
              onClick={() => setActiveTab("bulk")}
            >
              <Upload className="mr-1.5 h-4 w-4" />
              Colar em lote
            </Button>
            <Button asChild size="sm" variant="ghost">
              <Link href="/dashboard">Estúdio</Link>
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-6 px-6 py-6">
        {feedback && (
          <Alert variant={feedback.kind === "err" ? "destructive" : "default"}>
            {feedback.msg}
          </Alert>
        )}

        {activeTab === "bulk" ? (
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Colar em lote</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-xs text-muted-foreground">
                Separe cada item com uma linha <code>### slug: meu-slug</code> seguida de{" "}
                <code>name:</code>, <code>category:</code>, <code>tags:</code>,{" "}
                <code>duration:</code>, <code>credit:</code>, <code>bloco1:</code>..
                <code>bloco5:</code> e <code>negativo:</code>. Se qualquer item falhar na
                validação, nada é gravado.
              </p>

              <textarea
                value={bulkText}
                onChange={(e) => setBulkText(e.target.value)}
                rows={16}
                placeholder={`### slug: exemplo-1\nname: Nome do template\ncategory: geral\ntags: tag1, tag2\nduration: 5\ncredit: 10\nbloco1: bloco 1\nbloco2: bloco 2\nbloco3: bloco 3\nbloco4: bloco 4\nbloco5: bloco 5\nnegativo: negativo base`}
                className="w-full rounded-xl border border-border bg-secondary/40 p-3 font-mono text-xs focus:border-primary focus:outline-none"
              />

              <div className="rounded-xl border border-border bg-secondary/30 p-3 space-y-2">
                <div className="text-xs font-semibold">
                  Preview de slugs reconhecidos ({previewSlugs.length})
                </div>
                {previewSlugs.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    Nenhum cabeçalho <code>### slug: ...</code> detectado ainda.
                  </p>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {previewSlugs.map((slug, idx) => (
                      <Badge key={`${slug}-${idx}`} variant="outline">
                        {slug}
                      </Badge>
                    ))}
                  </div>
                )}
              </div>

              {pendingConflicts.length > 0 && (
                <div className="rounded-xl border border-amber-500/50 bg-amber-500/10 p-4 space-y-3 text-xs">
                  <div className="font-semibold text-amber-300">
                    Os seguintes templates já existem no banco ({pendingConflicts.length}). Deseja substituir?
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {pendingConflicts.map((slug) => (
                      <Badge key={slug} variant="outline" className="border-amber-500/50 text-amber-200">
                        {slug}
                      </Badge>
                    ))}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      type="button"
                      size="sm"
                      disabled={importing}
                      onClick={() => handleBulkImport(true)}
                    >
                      {importing ? "Substituindo..." : "Sim, substituir existentes"}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={importing}
                      onClick={() => {
                        setPendingConflicts([]);
                        setFeedback(null);
                      }}
                    >
                      Cancelar
                    </Button>
                  </div>
                </div>
              )}

              {importErrors.length > 0 && (
                <div className="rounded-xl border border-destructive/50 bg-destructive/10 p-3 space-y-1 text-xs">
                  <div className="font-semibold text-destructive">
                    Erros de validação ({importErrors.length}):
                  </div>
                  <ul className="list-disc pl-5 space-y-0.5">
                    {importErrors.map((err, i) => (
                      <li key={i}>
                        Item #{err.index} (<code>{err.slug || "sem-slug"}</code>) —{" "}
                        <strong>{err.field}</strong>: {err.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="flex justify-end">
                <Button
                  type="button"
                  disabled={importing || previewSlugs.length === 0}
                  onClick={() => handleBulkImport(false)}
                >
                  <Upload className="mr-1.5 h-4 w-4" />
                  {importing
                    ? "Importando..."
                    : `Confirmar importação (${previewSlugs.length})`}
                </Button>
              </div>
            </CardContent>
          </Card>
        ) : (
          <div className="grid gap-6 lg:grid-cols-12">
            {/* Formulário */}
            <Card className="lg:col-span-7">
              <CardHeader className="flex flex-row items-center justify-between space-y-0">
                <CardTitle className="text-base">
                  {form.id ? `Editando #${form.id} (${form.slug})` : "Novo template"}
                </CardTitle>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setForm(EMPTY_FORM);
                    setFeedback(null);
                  }}
                >
                  <Plus className="mr-1 h-3.5 w-3.5" />
                  Novo
                </Button>
              </CardHeader>
              <CardContent>
                <form onSubmit={handleSave} className="space-y-4">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="space-y-1">
                      <Label htmlFor="tpl-slug">Slug</Label>
                      <Input
                        id="tpl-slug"
                        value={form.slug}
                        onChange={(e) => setForm({ ...form, slug: e.target.value })}
                        placeholder="ex: cena-exemplo-1"
                        required
                      />
                    </div>
                    <div className="space-y-1">
                      <Label htmlFor="tpl-name">Nome</Label>
                      <Input
                        id="tpl-name"
                        value={form.name_pt}
                        onChange={(e) => setForm({ ...form, name_pt: e.target.value })}
                        placeholder="Nome exibido no catálogo"
                        required
                      />
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-4">
                    <div className="space-y-1">
                      <Label htmlFor="tpl-cat">Categoria</Label>
                      <Input
                        id="tpl-cat"
                        value={form.category}
                        onChange={(e) => setForm({ ...form, category: e.target.value })}
                        placeholder="geral"
                      />
                    </div>
                    <div className="space-y-1 sm:col-span-1">
                      <Label htmlFor="tpl-tags">Tags (vírgula)</Label>
                      <Input
                        id="tpl-tags"
                        value={form.tags}
                        onChange={(e) => setForm({ ...form, tags: e.target.value })}
                        placeholder="tag1, tag2"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label htmlFor="tpl-dur">Duração (3–10s)</Label>
                      <Input
                        id="tpl-dur"
                        type="number"
                        min={3}
                        max={10}
                        value={form.duration_s}
                        onChange={(e) =>
                          setForm({ ...form, duration_s: Number(e.target.value) })
                        }
                      />
                    </div>
                    <div className="space-y-1">
                      <Label htmlFor="tpl-cost">Custo (créditos)</Label>
                      <Input
                        id="tpl-cost"
                        type="number"
                        min={1}
                        value={form.credit_cost}
                        onChange={(e) =>
                          setForm({ ...form, credit_cost: Number(e.target.value) })
                        }
                      />
                    </div>
                  </div>

                  {(
                    [
                      ["block_1", "Câmera"],
                      ["block_2", "Sujeito"],
                      ["block_3", "Detalhes"],
                      ["block_4", "Ação"],
                      ["block_5", "Técnica"],
                    ] as const
                  ).map(([field, label]) => (
                    <div key={field} className="space-y-1">
                      <Label htmlFor={`tpl-${field}`}>{label}</Label>
                      <textarea
                        id={`tpl-${field}`}
                        rows={2}
                        value={form[field]}
                        onChange={(e) => setForm({ ...form, [field]: e.target.value })}
                        placeholder={`Texto do bloco ${label.toLowerCase()}`}
                        required
                        className="w-full rounded-xl border border-border bg-secondary/40 px-3 py-2 text-xs focus:border-primary focus:outline-none"
                      />
                    </div>
                  ))}

                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="space-y-1">
                      <Label htmlFor="tpl-neg">Negativo</Label>
                      <textarea
                        id="tpl-neg"
                        rows={2}
                        value={form.negative}
                        onChange={(e) => setForm({ ...form, negative: e.target.value })}
                        placeholder="Negativo principal"
                        className="w-full rounded-xl border border-border bg-secondary/40 px-3 py-2 text-xs focus:border-primary focus:outline-none"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label htmlFor="tpl-neg-extra">Negativo extra</Label>
                      <textarea
                        id="tpl-neg-extra"
                        rows={2}
                        value={form.negative_extra}
                        onChange={(e) =>
                          setForm({ ...form, negative_extra: e.target.value })
                        }
                        placeholder="Complemento opcional do negativo"
                        className="w-full rounded-xl border border-border bg-secondary/40 px-3 py-2 text-xs focus:border-primary focus:outline-none"
                      />
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 pt-2">
                    <Button type="submit" disabled={saving}>
                      <Save className="mr-1.5 h-4 w-4" />
                      {saving ? "Salvando..." : "Salvar"}
                    </Button>

                    {form.id !== null && (
                      <>
                        <Button
                          type="button"
                          variant="outline"
                          onClick={() => handleDuplicate(form.id!)}
                        >
                          <Copy className="mr-1.5 h-4 w-4" />
                          Duplicar
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          onClick={() => handleVerify(form.id!)}
                        >
                          <CheckCircle2 className="mr-1.5 h-4 w-4 text-emerald-500" />
                          Verificar
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          onClick={() => handleUnpublish(form.id!)}
                        >
                          <EyeOff className="mr-1.5 h-4 w-4" />
                          Despublicar
                        </Button>
                        <Button
                          type="button"
                          variant="destructive"
                          onClick={() => handleDelete(form.id!)}
                        >
                          <Trash2 className="mr-1.5 h-4 w-4" />
                          Apagar
                        </Button>
                      </>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>

            {/* Lista com filtro pendentes/verificados e coluna success_rate */}
            <Card className="lg:col-span-5">
              <CardHeader className="space-y-3">
                <div className="flex items-center justify-between">
                  <CardTitle className="text-base">
                    Templates ({items.length})
                  </CardTitle>
                  <div className="flex gap-1">
                    {(
                      [
                        ["all", "Todos"],
                        ["pending", "Pendentes"],
                        ["verified", "Verificados"],
                      ] as const
                    ).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        onClick={() => setFilterVerified(key)}
                        className={`rounded-lg border px-2.5 py-1 text-xs font-medium ${
                          filterVerified === key
                            ? "border-primary bg-primary/20 text-foreground"
                            : "border-border bg-secondary text-muted-foreground"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
              </CardHeader>
              <CardContent>
                {loadingList ? (
                  <p className="text-xs text-muted-foreground">Carregando...</p>
                ) : items.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    Nenhum template encontrado para este filtro.
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-border text-muted-foreground">
                          <th className="py-2 pr-2">Template</th>
                          <th className="py-2 pr-2">Status</th>
                          <th className="py-2 pr-2 text-right">Acerto</th>
                        </tr>
                      </thead>
                      <tbody>
                        {items.map((tpl) => (
                          <tr
                            key={tpl.id}
                            onClick={() => selectItem(tpl)}
                            className={`cursor-pointer border-b border-border/50 hover:bg-secondary/50 ${
                              form.id === tpl.id ? "bg-primary/10" : ""
                            }`}
                          >
                            <td className="py-2 pr-2">
                              <div className="font-semibold">{tpl.name_pt}</div>
                              <div className="text-[11px] text-muted-foreground">
                                {tpl.slug} • {tpl.category}
                              </div>
                            </td>
                            <td className="py-2 pr-2">
                              <Badge
                                variant={tpl.verified ? "default" : "outline"}
                                className="text-[10px]"
                              >
                                {tpl.verified ? "Verificado" : "Pendente"}
                              </Badge>
                            </td>
                            <td className="py-2 pr-2 text-right font-mono">
                              <div>{formatSuccessRate(tpl.success_rate)}</div>
                              <div className="text-[10px] text-muted-foreground">
                                {tpl.generation_count} exec.
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </CardContent>
            </Card>
          </div>
        )}
      </main>
    </div>
  );
}
