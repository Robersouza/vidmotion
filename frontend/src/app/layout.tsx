import type { Metadata } from "next";
import { Inter } from "next/font/google";

import { SentryInit } from "@/components/sentry-init";
import "./globals.css";

const inter = Inter({ subsets: ["latin"] });

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "VidMotion — Contas, Upload e Fila",
  description:
    "Plataforma de envio de fotos e acompanhamento em tempo real de jobs.",
};

function getRuntimeConfigScript(): string {
  const apiUrl = (
    process.env.API_PUBLIC_URL ||
    process.env.SERVICE_URL_API_8000 ||
    process.env.NEXT_PUBLIC_API_URL ||
    ""
  ).replace(/\/+$/, "");

  const sentryDsn =
    process.env.SENTRY_PUBLIC_DSN ||
    process.env.NEXT_PUBLIC_SENTRY_DSN ||
    "";

  const serialized = JSON.stringify({ apiUrl, sentryDsn }).replace(
    /</g,
    "\\u003c"
  );
  return `window.__VIDMOTION_CONFIG__ = ${serialized};`;
}

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const runtimeScript = getRuntimeConfigScript();

  return (
    <html lang="pt-BR" className="dark">
      <head>
        <script dangerouslySetInnerHTML={{ __html: runtimeScript }} />
      </head>
      <body className={inter.className}>
        <SentryInit />
        {children}
      </body>
    </html>
  );
}
