import { relaunch } from "@tauri-apps/plugin-process";
import { check, type Update } from "@tauri-apps/plugin-updater";
import { useCallback, useEffect, useRef, useState } from "react";
import { appInfo, prepareForUpdate, retryRuntime, type AppInfo } from "../../lib/appRuntime";
import { cancelDesktopStop, installPreparedUpdate, prepareDesktopStop } from "./desktopLifecycle";
import { useDesktopClose } from "./useDesktopClose";

const RECHECK_MS = 6 * 60 * 60 * 1000;

export type UpdateState = {
  info: AppInfo | null;
  update: Update | null;
  checking: boolean;
  /** Bytes downloaded / total while installing; null when idle. */
  progress: { done: number; total: number | null } | null;
  error: string;
  lastChecked: Date | null;
  check: () => Promise<void>;
  install: () => Promise<void>;
};

/**
 * GitHub Release updates for the installed app: checks at start and every six
 * hours. Install = download and verify the signed installer first, then stop
 * the backend, run the installer and restart; a failed download leaves the app
 * running as it was.
 */
export function useAppUpdate(): UpdateState {
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [update, setUpdate] = useState<Update | null>(null);
  const [checking, setChecking] = useState(false);
  const [progress, setProgress] = useState<UpdateState["progress"]>(null);
  const [error, setError] = useState("");
  const [lastChecked, setLastChecked] = useState<Date | null>(null);
  const busy = useRef(false);
  const installing = useRef(false);
  useDesktopClose(installing);

  const runCheck = useCallback(async (packaged: boolean) => {
    if (!packaged || busy.current) return;
    busy.current = true;
    setChecking(true);
    setError("");
    try {
      setUpdate(await check());
      setLastChecked(new Date());
    } catch (reason) {
      setError(`Update check failed: ${reason instanceof Error ? reason.message : String(reason)}`);
    } finally {
      busy.current = false;
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    let timer = 0;
    void appInfo().then((value) => {
      setInfo(value);
      if (!value?.packaged) return;
      void runCheck(true);
      timer = window.setInterval(() => void runCheck(true), RECHECK_MS);
    });
    return () => window.clearInterval(timer);
  }, [runCheck]);

  const install = useCallback(async () => {
    if (!update || busy.current) return;
    busy.current = true;
    setError("");
    setProgress({ done: 0, total: null });
    installing.current = true;
    try {
      await update.download((event) => {
        if (event.event === "Started") setProgress({ done: 0, total: event.data.contentLength ?? null });
        else if (event.event === "Progress")
          setProgress((current) => ({
            done: (current?.done ?? 0) + event.data.chunkLength,
            total: current?.total ?? null
          }));
      });
      // Downloads may take minutes; new work could have started since the click.
      await installPreparedUpdate({
        prepare: prepareDesktopStop,
        stop: prepareForUpdate,
        install: () => update.install(),
        relaunch,
        recover: retryRuntime,
        cancel: cancelDesktopStop
      });
    } catch (reason) {
      setError(`Update failed: ${reason instanceof Error ? reason.message : String(reason)}`);
      setProgress(null);
    } finally {
      busy.current = false;
      installing.current = false;
    }
  }, [update]);

  return {
    info,
    update,
    checking,
    progress,
    error,
    lastChecked,
    check: () => runCheck(!!info?.packaged),
    install
  };
}
