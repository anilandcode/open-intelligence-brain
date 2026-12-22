import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "@fontsource/figtree/latin-400.css";
import "@fontsource/figtree/latin-500.css";
import "@fontsource/figtree/latin-600.css";
import "@fontsource/geist-sans/latin-400.css";
import "@fontsource/geist-sans/latin-500.css";
import "@fontsource/inter/latin-400.css";
import "@fontsource/inter/latin-500.css";
import "@fontsource/inter/latin-600.css";
import "@fontsource/inter/latin-700.css";
import "@fontsource/playfair-display/latin-400.css";
import "@fontsource/playfair-display/latin-400-italic.css";
import "@fontsource/source-serif-4/latin-400.css";
import "@fontsource/source-serif-4/latin-400-italic.css";
import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-600.css";
import "./tokens.css";
import "./primitives.css";
import "./shell.css";
import "./views.css";
import "./flows.css";
import "./system.css";
import "./refine.css";
import "./product.css";
import "./console-theme.css";
import "./caret.css";
import "./landing.css";
// Arc loads before the console design system, which maps its semantic tokens.
import "./components/arc/foundation.css";
import "./arc-theme.css";
import "./gate.css";
import "./console-arc.css";
import "./design-system/index.css";

// A tab left open across a release asks for files that are gone. Load the new
// page once; if that fails too, let the error show instead of looping.
window.addEventListener("vite:preloadError", (event) => {
  const last = Number(sessionStorage.getItem("brain.reloaded") ?? 0);
  if (Date.now() - last < 60_000) return;
  event.preventDefault();
  sessionStorage.setItem("brain.reloaded", String(Date.now()));
  window.location.reload();
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
