import Link from "next/link";

export const metadata = {
  title: "Privacidade e Retenção de Dados — VidMotion",
  description:
    "Prazos de retenção, expurgo automático e exclusão imediata de arquivos no VidMotion.",
};

export default function PrivacidadePage() {
  return (
    <main className="mx-auto max-w-3xl px-4 py-12 text-foreground">
      <div className="mb-8 flex items-center justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-widest text-primary">
            Política de Privacidade &amp; Retenção
          </p>
          <h1 className="mt-1 text-3xl font-bold">
            Retenção e Expurgo de Arquivos
          </h1>
        </div>
        <Link
          href="/dashboard"
          className="rounded-lg border border-border bg-secondary px-3 py-1.5 text-xs font-medium hover:border-primary"
        >
          Voltar ao painel
        </Link>
      </div>

      <section className="space-y-6 rounded-2xl border border-border bg-card p-6 text-sm leading-relaxed text-muted-foreground">
        <div>
          <h2 className="text-base font-semibold text-foreground">
            1. Prazos de Retenção Automática
          </h2>
          <ul className="mt-3 list-disc space-y-2 pl-5">
            <li>
              <strong className="text-foreground">
                Arquivos enviados (<code>src</code> — fotos e vídeos de referência):
              </strong>{" "}
              armazenados por no máximo <strong className="text-foreground">30 dias</strong>{" "}
              a partir do upload (<code>expires_at</code>).
            </li>
            <li>
              <strong className="text-foreground">
                Arquivos gerados (<code>out</code> — frames e vídeos finais):
              </strong>{" "}
              armazenados por no máximo <strong className="text-foreground">90 dias</strong>{" "}
              a partir da criação do job (<code>retention_at</code>).
            </li>
          </ul>
        </div>

        <div>
          <h2 className="text-base font-semibold text-foreground">
            2. Expurgo Diário Automático
          </h2>
          <p className="mt-2">
            Uma rotina diária automática remove definitivamente os objetos expirados
            do armazenamento em nuvem (Backblaze B2), zera as chaves de referência no
            banco de dados e marca os registros como <code>expired</code>.
          </p>
        </div>

        <div>
          <h2 className="text-base font-semibold text-foreground">
            3. Exclusão Imediata pelo Usuário
          </h2>
          <p className="mt-2">
            Você pode apagar qualquer foto ou vídeo enviado imediatamente pela{" "}
            <strong className="text-foreground">Minha Galeria</strong> ou via{" "}
            <code>DELETE /v1/uploads/&#123;id&#125;</code>. O objeto é removido do
            armazenamento na hora.
          </p>
        </div>

        <div>
          <h2 className="text-base font-semibold text-foreground">
            4. Proteção de Metadados e Acesso
          </h2>
          <p className="mt-2">
            Todos os metadados EXIF (localização, câmera e software) são removidos
            automaticamente no momento do upload. Os arquivos nunca ficam em buckets
            públicos: todo acesso ocorre por URLs assinadas de curta duração.
          </p>
        </div>
      </section>
    </main>
  );
}
