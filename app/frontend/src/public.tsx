import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { PublicBoundary } from "./PublicBoundary";
import "./public.css";

createRoot(document.getElementById("root")!).render(<StrictMode><PublicBoundary><App /></PublicBoundary></StrictMode>);
