import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { viteStaticCopy } from "vite-plugin-static-copy";
import { existsSync, createReadStream, statSync } from "node:fs";
import { resolve } from "node:path";

// @ts-expect-error process is a nodejs global
const host = process.env.TAURI_DEV_HOST;

// Serve VAD assets (ORT .mjs / .wasm + Silero ONNX) via custom middleware that
// runs BEFORE Vite's transform pipeline. Vite otherwise intercepts /vad/*.mjs
// requests and returns index.html (SPA fallback) which breaks ORT's runtime
// dynamic imports.
function vadAssetsMiddleware(): Plugin {
  return {
    name: "vad-assets-middleware",
    configureServer(server) {
      const root = server.config.root;
      const sources: Record<string, string> = {
        "/vad/silero_vad_v5.onnx": "node_modules/@ricky0123/vad-web/dist/silero_vad_v5.onnx",
        "/vad/vad.worklet.bundle.min.js":
          "node_modules/@ricky0123/vad-web/dist/vad.worklet.bundle.min.js",
        "/vad/ort-wasm-simd-threaded.mjs":
          "node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.mjs",
        "/vad/ort-wasm-simd-threaded.jsep.mjs":
          "node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.jsep.mjs",
        "/vad/ort-wasm-simd-threaded.wasm":
          "node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.wasm",
        "/vad/ort-wasm-simd-threaded.jsep.wasm":
          "node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.jsep.wasm",
      };

      server.middlewares.use((req, res, next) => {
        if (!req.url) return next();
        // Strip any query string Vite appended (e.g. ?import).
        const path = req.url.split("?")[0];
        const sourceRel = sources[path];
        if (!sourceRel) return next();

        const file = resolve(root, sourceRel);
        if (!existsSync(file)) return next();

        const stat = statSync(file);
        const contentType = path.endsWith(".mjs")
          ? "text/javascript"
          : path.endsWith(".js")
          ? "text/javascript"
          : path.endsWith(".wasm")
          ? "application/wasm"
          : "application/octet-stream";

        res.setHeader("Content-Type", contentType);
        res.setHeader("Content-Length", stat.size);
        res.setHeader("Cache-Control", "no-cache");
        createReadStream(file).pipe(res);
      });
    },
  };
}

// https://vite.dev/config/
export default defineConfig(async () => ({
  plugins: [
    react(),
    vadAssetsMiddleware(),
    // Keep this for build-time output (so production also gets the files).
    viteStaticCopy({
      targets: [
        {
          src: "node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.{wasm,mjs}",
          dest: "vad",
        },
        {
          src: "node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.jsep.{wasm,mjs}",
          dest: "vad",
        },
        {
          src: "node_modules/@ricky0123/vad-web/dist/vad.worklet.bundle.min.js",
          dest: "vad",
        },
        {
          src: "node_modules/@ricky0123/vad-web/dist/silero_vad_v5.onnx",
          dest: "vad",
        },
      ],
    }),
  ],

  // Vite options tailored for Tauri development and only applied in `tauri dev` or `tauri build`
  //
  // 1. prevent Vite from obscuring rust errors
  clearScreen: false,
  // 2. tauri expects a fixed port, fail if that port is not available
  server: {
    port: 1420,
    strictPort: true,
    host: host || false,
    hmr: host
      ? {
          protocol: "ws",
          host,
          port: 1421,
        }
      : undefined,
    watch: {
      // 3. tell Vite to ignore watching `src-tauri`
      ignored: ["**/src-tauri/**"],
    },
  },

  // INCLUDE both packages so Vite pre-bundles them and converts vad-web's
  // CommonJS require() of onnxruntime-web/wasm into proper ESM. The runtime
  // .mjs/.wasm fetches still hit our /vad/ middleware (which strips ?import).
  optimizeDeps: {
    include: ["@ricky0123/vad-web", "onnxruntime-web", "onnxruntime-web/wasm"],
  },
}));
