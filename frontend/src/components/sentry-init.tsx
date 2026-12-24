"use client";

import * as Sentry from "@sentry/browser";
import { useEffect } from "react";

let initialized = false;

export function SentryInit() {
  useEffect(() => {
    const dsn =
      (typeof window !== "undefined" &&
        window.__VIDMOTION_CONFIG__?.sentryDsn) ||
      process.env.NEXT_PUBLIC_SENTRY_DSN;
    if (!dsn || initialized) {
      return;
    }
    Sentry.init({
      dsn,
      tracesSampleRate: 0.1,
      sendDefaultPii: false,
    });
    initialized = true;
  }, []);

  return null;
}
