import { afterEach, describe, expect, it, vi } from "vitest";
import { registerLabelNavigationGuard } from "../box-label/labelNavigation";
import { installPreparedUpdate, prepareDesktopStop } from "./desktopLifecycle";

describe("desktop close and update safety", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("does not ask to stop the backend if a pending label save fails", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const unregister = registerLabelNavigationGuard(async () => false);
    try {
      await expect(prepareDesktopStop()).rejects.toThrow("Image labels are not saved");
      expect(fetch).not.toHaveBeenCalled();
    } finally {
      unregister();
    }
  });

  it("explains which job is running", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: false, blockers: ["A dataset export is still running."] })
    }));
    await expect(prepareDesktopStop()).rejects.toThrow("A dataset export is still running");
  });

  const makeSteps = () => ({
    prepare: vi.fn().mockResolvedValue("ticket"),
    stop: vi.fn().mockResolvedValue(undefined),
    install: vi.fn().mockResolvedValue(undefined),
    relaunch: vi.fn().mockResolvedValue(undefined),
    recover: vi.fn().mockResolvedValue(undefined),
    cancel: vi.fn().mockResolvedValue(undefined)
  });

  it("does not stop or install if a job starts during the download", async () => {
    const steps = makeSteps();
    steps.prepare.mockRejectedValue(new Error("Training is still running."));
    await expect(installPreparedUpdate(steps)).rejects.toThrow("Training is still running");
    expect(steps.stop).not.toHaveBeenCalled();
    expect(steps.install).not.toHaveBeenCalled();
  });

  it("restores the old runtime and cancels the token if installation fails", async () => {
    const steps = makeSteps();
    steps.install.mockRejectedValue(new Error("disk full"));
    await expect(installPreparedUpdate(steps)).rejects.toThrow("disk full");
    expect(steps.stop).toHaveBeenCalledOnce();
    expect(steps.recover).toHaveBeenCalledOnce();
    expect(steps.cancel).toHaveBeenCalledWith("ticket");
    expect(steps.relaunch).not.toHaveBeenCalled();
  });

  it("restarts only after a successful installer", async () => {
    const steps = makeSteps();
    await installPreparedUpdate(steps);
    expect(steps.stop.mock.invocationCallOrder[0]).toBeGreaterThan(steps.prepare.mock.invocationCallOrder[0]);
    expect(steps.install.mock.invocationCallOrder[0]).toBeGreaterThan(steps.stop.mock.invocationCallOrder[0]);
    expect(steps.relaunch.mock.invocationCallOrder[0]).toBeGreaterThan(steps.install.mock.invocationCallOrder[0]);
    expect(steps.recover).not.toHaveBeenCalled();
  });
});
