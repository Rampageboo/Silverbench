import { message } from "@tauri-apps/plugin-dialog";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { useEffect, useRef, type RefObject } from "react";
import { inTauri } from "../../app/splashscreen";
import { runtimeStatus } from "../../lib/appRuntime";
import { cancelDesktopStop, prepareDesktopStop } from "./desktopLifecycle";

export function useDesktopClose(installing: RefObject<boolean>) {
  const closing = useRef(false);
  useEffect(() => {
    if (!inTauri()) return;
    const nativeWindow = getCurrentWindow();
    const unlisten = nativeWindow.onCloseRequested(async (event) => {
      event.preventDefault();
      if (closing.current) return;
      closing.current = true;
      let token: string | undefined;
      try {
        if (installing.current) throw new Error("Wait for the update to finish before closing Silverbench.");
        // A runtime that failed to start has no active work; leave a way to
        // close its recovery screen even though no HTTP backend is available.
        if ((await runtimeStatus())?.phase !== "failed") token = await prepareDesktopStop();
        await nativeWindow.destroy();
      } catch (error) {
        if (token) await cancelDesktopStop(token).catch(() => {});
        const description = error instanceof Error ? error.message : String(error);
        await message(description, { title: "Silverbench stayed open", kind: "warning" }).catch(() => {});
      } finally {
        closing.current = false;
      }
    });
    return () => { void unlisten.then((dispose) => dispose()).catch(() => {}); };
  }, [installing]);
}
