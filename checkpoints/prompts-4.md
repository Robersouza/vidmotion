# Checkpoint — Prompts Fase 4 (UI Admin `/admin/prompts` e UI Pública)

## Mudanças
- `frontend/src/lib/api.ts`: tipagens `AdminPromptTemplate`, `AdminPromptTemplateInput`, `AdminPromptImportResponse` e métodos `listPublicTemplates({ category, tag, sort, favorites })`, `listAdminPromptTemplates`, `createAdminPromptTemplate`, `patchAdminPromptTemplate`, `duplicateAdminPromptTemplate`, `verifyAdminPromptTemplate`, `unpublishAdminPromptTemplate`, `importAdminPromptTemplates`.
- `frontend/src/app/admin/prompts/page.tsx`: rota `/admin/prompts` protegida por `role='admin'`, com:
  - Formulário completo: slug, nome, categoria, tags, 5 `textarea` rotulados (`Câmera`, `Sujeito`, `Detalhes`, `Ação`, `Técnica`), negativo, negativo extra, duração (`3..10`) e custo (`>= 1`).
  - Botões: `Salvar`, `Duplicar`, `Verificar`, `Despublicar`, `Apagar`.
  - Lista com filtro `Todos / Pendentes / Verificados` e coluna `Acerto` (`success_rate` + `generation_count`).
  - Aba `Colar em lote` com `textarea` grande, preview em tempo real dos slugs `### slug: ...` reconhecidos e relatório de erros por item/campo.
- `frontend/src/components/home-catalog.tsx`: catálogo público filtrado por categoria, tags e favoritos (`template_interactions`), ordenado por `success_rate` (default) ou `recent`, exibindo nome, categoria, duração, custo, taxa de acerto, botão favoritar e botão `Usar este`.

## Build de produção Next.js (saída literal)
```text
> vidmotion-web@0.1.0 build
> next build

   ▲ Next.js 15.5.31
   - Experiments (use with caution):
     · cpus: 2

   Creating an optimized production build ...
 ✓ Compiled successfully in 3.2s
   Linting and checking validity of types ...
   Collecting page data ...
   Generating static pages (0/3) ...
 ✓ Generating static pages (3/3)
   Finalizing page optimization ...
   Collecting build traces ...

Route (app)                                 Size  First Load JS
┌ ƒ /                                    8.04 kB         123 kB
├ ƒ /_not-found                            993 B         104 kB
├ ƒ /admin/prompts                       5.54 kB         124 kB
├ ƒ /api/health                            123 B         103 kB
├ ƒ /dashboard                             23 kB         138 kB
├ ƒ /login                               1.55 kB         120 kB
├ ƒ /privacidade                           165 B         106 kB
├ ƒ /register                            1.55 kB         120 kB
└ ƒ /s/[token]                             165 B         106 kB
```
