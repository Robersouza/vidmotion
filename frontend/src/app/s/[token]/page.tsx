import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

interface ShareData {
  token: string;
  job_id: string;
  thumb_url: string;
  video_url: string;
  expires_at: string;
}

async function fetchShare(token: string): Promise<ShareData | null> {
  const apiUrl = (
    process.env.API_INTERNAL_URL ||
    process.env.NEXT_PUBLIC_API_URL ||
    "http://localhost:8000"
  ).replace(/\/+$/, "");
  try {
    const resp = await fetch(`${apiUrl}/v1/share/${encodeURIComponent(token)}`, {
      cache: "no-store",
    });
    if (!resp.ok) return null;
    return (await resp.json()) as ShareData;
  } catch {
    return null;
  }
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ token: string }>;
}): Promise<Metadata> {
  const { token } = await params;
  const data = await fetchShare(token);
  if (!data) {
    return { title: "Link expirado — VidMotion" };
  }
  return {
    title: "Vídeo compartilhado — VidMotion",
    description: "Crie seus próprios vídeos com IA no VidMotion.",
    openGraph: {
      title: "Vídeo compartilhado — VidMotion",
      description: "Crie seus próprios vídeos com IA no VidMotion.",
      images: data.thumb_url ? [{ url: data.thumb_url }] : [],
    },
  };
}

export default async function SharePage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = await params;
  const data = await fetchShare(token);
  if (!data) {
    notFound();
  }

  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col items-center justify-center px-4 py-12 text-center text-foreground">
      <h1 className="text-2xl font-bold">VidMotion</h1>
      <p className="mt-1 text-xs text-muted-foreground">
        Conteúdo compartilhado • expira em{" "}
        {new Date(data.expires_at).toLocaleDateString("pt-BR")}
      </p>

      <div className="mt-6 w-full overflow-hidden rounded-2xl border border-border bg-black">
        {data.video_url ? (
          <video
            src={data.video_url}
            poster={data.thumb_url || undefined}
            controls
            playsInline
            className="mx-auto max-h-[70vh] w-full"
          />
        ) : (
          /* eslint-disable-next-line @next/next/no-img-element */
          <img
            src={data.thumb_url}
            alt="Preview compartilhado"
            className="mx-auto max-h-[70vh] object-contain"
          />
        )}
      </div>

      <div className="mt-6 flex flex-wrap justify-center gap-3">
        <Link
          href="/register"
          className="btn-neon-cta rounded-xl px-6 py-2.5 text-sm font-bold"
        >
          Criar minha conta no VidMotion
        </Link>
        <Link
          href="/"
          className="rounded-xl border border-border bg-secondary px-5 py-2.5 text-sm font-medium hover:border-primary"
        >
          Explorar catálogo
        </Link>
      </div>
    </main>
  );
}
