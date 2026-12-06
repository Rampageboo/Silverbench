import { useCallback, useEffect, useRef, useState } from "react";
import { useBackend } from "../hooks/useBackend";
import { ToastProvider } from "../components/ToastProvider";
import { ConfirmProvider } from "../components/ConfirmProvider";
import { WorkspaceCacheProvider } from "../features/shared/WorkspaceCacheProvider";
import { AppUpdateProvider } from "../features/update/AppUpdate";
import { retryRuntime, runtimeStatus, type RuntimeStatus } from "../lib/appRuntime";
import { readStartupOverlayMode } from "./startupOverlayMode";
import { inTauri, revealMainWindow } from "./splashscreen";
import { StartupOverlay } from "./StartupOverlay";
import { WorkspaceProvider } from "./WorkspaceProvider";
import { WorkbenchBody } from "./WorkbenchBody";
import "./app.css";

type StartupPhase = "active" | "done" | "hidden";

export function App() {
  const { connected, error: backendError } = useBackend();
  const [startupPhase, setStartupPhase] = useState<StartupPhase>("active");
  const [startupProgress, setStartupProgress] = useState(1);
  const [startupStage, setStartupStage] = useState("Preparing the workspace…");
  const [startupDetail, setStartupDetail] = useState("Loading the interface");
  const [startupMode] = useState(readStartupOverlayMode);
  const [workspaceRestored, setWorkspaceRestored] = useState(false);
  const [nativeTabReady, setNativeTabReady] = useState(false);
  const overlayPaintedRef = useRef(false);
  const [overlayPainted, setOverlayPainted] = useState(false);
  const startupActive = startupPhase !== "hidden";
  // Installed app: the first run installs the Python runtime before the backend exists.
  const [runtime, setRuntime] = useState<RuntimeStatus | null>(null);
  const runtimeBusyRef = useRef(false);
  runtimeBusyRef.current = !!runtime?.packaged && runtime.phase !== "running" && !connected;

  useEffect(() => {
    if (!inTauri() || connected) return;
    let cancelled = false;
    const poll = async () => {
      const status = await runtimeStatus();
      if (!cancelled) {
        setRuntime(status);
        timer = window.setTimeout(poll, 1000);
      }
    };
    let timer: number;
    void poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [connected]);

  const notifyNativeTabReady = useCallback(() => {
    setNativeTabReady(true);
  }, []);

  const notifyWorkspaceRestored = useCallback(() => setWorkspaceRestored(true), []);

  const handleOverlayPainted = useCallback(() => {
    if (overlayPaintedRef.current) return;
    overlayPaintedRef.current = true;
    setOverlayPainted(true);
    document.documentElement.classList.add("app-startup-overlay-ready");
  }, []);

  // PS pre-splash stays up until the intro overlay has fully painted in the
  // hidden main webview; then reveal with a short pause for a smooth handoff.
  useEffect(() => {
    if (!inTauri() || !overlayPainted) return;
    const timer = window.setTimeout(() => {
      void revealMainWindow();
    }, 220);
    return () => window.clearTimeout(timer);
  }, [overlayPainted]);

  // Fallback: if painting never signals, reveal when boot finishes.
  useEffect(() => {
    if (!inTauri() || startupPhase !== "hidden") return;
    void revealMainWindow();
  }, [startupPhase]);

  useEffect(() => {
    document.documentElement.classList.toggle("app-startup-active", startupActive);
    document.body.classList.toggle("app-startup-active", startupActive);
    return () => {
      document.documentElement.classList.remove("app-startup-active");
      document.body.classList.remove("app-startup-active");
    };
  }, [startupActive]);

  useEffect(() => {
    if (startupPhase !== "active") return;
    if (!connected && runtime?.packaged && runtime.phase === "failed") {
      setStartupStage("Runtime setup failed");
      setStartupDetail(runtime.detail?.error || runtime.error || "See the log for details");
      return;
    }
    if (!connected && runtime?.packaged && runtime.phase === "preparing" && runtime.detail) {
      setStartupProgress(Math.max(1, Math.min(99, runtime.detail.percent)));
      setStartupStage(runtime.detail.message || "Preparing the runtime…");
      setStartupDetail(
        runtime.detail.log?.[runtime.detail.log.length - 1] ||
          "First launch downloads about 4 GB of dependencies"
      );
      return;
    }
    if (!connected) {
      setStartupProgress((value) => Math.max(value, 12));
      setStartupStage("Connecting to the backend…");
      setStartupDetail(backendError || "Waiting for FastAPI to start");
      return;
    }
    setStartupProgress((value) => Math.max(value, 28));
    setStartupStage("Restoring the workspace…");
    setStartupDetail("Backend connected, opening the last workspace");
  }, [backendError, connected, startupPhase, runtime]);

  useEffect(() => {
    if (startupPhase !== "active" || !connected || !workspaceRestored || !nativeTabReady) return;
    setStartupProgress(100);
    setStartupStage("Ready");
    setStartupDetail("Tools loaded");
    setStartupPhase("done");
  }, [connected, nativeTabReady, startupPhase, workspaceRestored]);

  useEffect(() => {
    if (startupPhase !== "done") return;
    const timer = window.setTimeout(() => setStartupPhase("hidden"), 280);
    return () => window.clearTimeout(timer);
  }, [startupPhase]);

  useEffect(() => {
    if (startupPhase !== "active") return;

    // A first-run runtime install can take many minutes: keep waiting while it runs.
    let fallbackTimer = 0;
    const armFallback = () => {
      fallbackTimer = window.setTimeout(() => {
        if (runtimeBusyRef.current) armFallback();
        else setStartupPhase("hidden");
      }, 90000);
    };
    armFallback();

    return () => window.clearTimeout(fallbackTimer);
  }, [startupPhase]);

  return (
    <>
      <StartupOverlay
        visible={startupActive}
        done={startupPhase === "done"}
        mode={startupMode}
        progress={startupProgress}
        stage={startupStage}
        detail={startupDetail}
        onPainted={handleOverlayPainted}
        failure={
          runtime?.packaged && runtime.phase === "failed" && !connected
            ? { log: runtime.detail?.log ?? [], onRetry: () => void retryRuntime() }
            : undefined
        }
      />
      <div className={`app-workbench-root${startupActive ? " app-workbench-root--booting" : ""}`}>
        <ToastProvider>
          <AppUpdateProvider>
            <ConfirmProvider>
              <WorkspaceCacheProvider>
                <WorkspaceProvider connected={connected} onStartupRestored={notifyWorkspaceRestored}>
                  <WorkbenchBody
                    onNativeTabReady={notifyNativeTabReady}
                    backendConnected={connected}
                  />
                </WorkspaceProvider>
              </WorkspaceCacheProvider>
            </ConfirmProvider>
          </AppUpdateProvider>
        </ToastProvider>
      </div>
    </>
  );
}
