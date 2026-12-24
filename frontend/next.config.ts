import type { NextConfig } from "next";

const buildCpus = Number(process.env.NEXT_BUILD_CPUS || 2);

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  images: {
    unoptimized: true,
  },
  experimental: {
    cpus: Number.isFinite(buildCpus) && buildCpus > 0 ? buildCpus : 2,
    workerThreads: false,
  },
};

export default nextConfig;
