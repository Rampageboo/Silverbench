import { API_BASE_URL } from "../../api";
import { beforeLabelNavigation } from "../box-label/labelNavigation";

type StopReply = { ok?: boolean; token?: string; blockers?: string[] };

export async function prepareDesktopStop(): Promise<string> {
  if (!(await beforeLabelNavigation())) {
    throw new Error("Image labels are not saved. Retry or discard the draft in Box Label first.");
  }
  const response = await fetch(API_BASE_URL + "/api/lifecycle/prepare-stop", {
    method: "POST",
    signal: AbortSignal.timeout(5000)
  });
  if (!response.ok) throw new Error("Could not check Silverbench’s background work.");
  const result = (await response.json()) as StopReply;
  if (!result.ok || !result.token) {
    throw new Error(result.blockers?.join("\n") || "Could not check Silverbench’s background work.");
  }
  return result.token;
}

export async function cancelDesktopStop(token: string): Promise<void> {
  await fetch(API_BASE_URL + "/api/lifecycle/cancel-stop", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
    signal: AbortSignal.timeout(4000)
  });
}

type UpdateSteps = {
  prepare: () => Promise<string>;
  stop: () => Promise<unknown>;
  install: () => Promise<unknown>;
  relaunch: () => Promise<unknown>;
  recover: () => Promise<unknown>;
  cancel: (token: string) => Promise<unknown>;
};

export async function installPreparedUpdate(steps: UpdateSteps) {
  const token = await steps.prepare();
  let stopped = false;
  try {
    await steps.stop();
    stopped = true;
    await steps.install();
    await steps.relaunch();
  } catch (error) {
    // Start the old backend before releasing the lock; if it is gone, the
    // new process already has a fresh lock. Preserve the actionable error.
    if (stopped) await steps.recover().catch(() => {});
    await steps.cancel(token).catch(() => {});
    throw error;
  }
}
