import React from "react";
import { createRoot } from "react-dom/client";
import "@fontsource/inter/latin-400.css";
import "@fontsource/inter/latin-500.css";
import "@fontsource/inter/latin-600.css";
import "@fontsource/inter/latin-700.css";
import "@fontsource/jetbrains-mono/latin-400.css";
import "@fontsource/jetbrains-mono/latin-500.css";
import "@fontsource/jetbrains-mono/latin-700.css";
import { AppProvider } from "./state/AppContext";
import { AppShell } from "./components/layout/AppShell";
import { registerServiceWorker } from "./service-worker";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("App root (#root) fehlt");

createRoot(root).render(<React.StrictMode><AppProvider><AppShell /></AppProvider></React.StrictMode>);

if ("serviceWorker" in navigator && !import.meta.env.DEV && !navigator.webdriver) {
  window.addEventListener("load", () => registerServiceWorker());
}
