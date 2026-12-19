import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./index.css";
import "./components/workbench-controls.css";
import "./desktop-workbench.css";

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("ReconcileOS root mount point is missing");
}

createRoot(rootElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
