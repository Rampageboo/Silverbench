import { describe, expect, it, vi } from "vitest";
import { beforeLabelNavigation, registerLabelNavigationGuard, saveBeforeNavigate, unreviewedNavigation } from "./labelNavigation";

describe("failed label saves protect navigation", () => {
  it("does not navigate on failure, but retries with the same draft", async () => {
    const navigate = vi.fn();
    const save = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    expect(await saveBeforeNavigate(save, navigate)).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(await saveBeforeNavigate(save, navigate)).toBe(true);
    expect(navigate).toHaveBeenCalledTimes(1);
  });
  it("never navigates after a thrown persistence failure", async () => {
    const navigate = vi.fn();
    await expect(
      saveBeforeNavigate(async () => {
        throw new Error("read-only disk");
      }, navigate)
    ).rejects.toThrow("read-only disk");
    expect(navigate).not.toHaveBeenCalled();
  });
  it("shares the save barrier across media, tabs and workspace switches", async () => {
    const save = vi.fn().mockResolvedValue(false);
    const unregister = registerLabelNavigationGuard(save);
    const first = beforeLabelNavigation();
    expect(beforeLabelNavigation()).toBe(first);
    expect(await first).toBe(false);
    expect(save).toHaveBeenCalledTimes(1);
    save.mockResolvedValue(true);
    expect(await beforeLabelNavigation()).toBe(true);
    unregister();
    expect(await beforeLabelNavigation()).toBe(true);
  });
});

describe("unreviewed image navigation", () => {
  const entries = ["frame1", "frame2", "frame3", "frame4", "frame5"].map((basename) => ({ basename }));
  const reviewed = (name: string) => name === "frame2" || name === "frame4";
  it("skips only reviewed images within the filtered order and never wraps", () => {
    expect(unreviewedNavigation(entries, "frame1", reviewed)).toEqual({ reviewed: 2, total: 5, previous: undefined, next: "frame3" });
    expect(unreviewedNavigation(entries, "frame3", reviewed)).toMatchObject({ previous: "frame1", next: "frame5" });
    expect(unreviewedNavigation(entries, "frame5", reviewed).next).toBeUndefined();
    expect(unreviewedNavigation(entries.slice(1, 4), "frame3", reviewed)).toEqual({
      reviewed: 2, total: 3, previous: undefined, next: undefined
    });
  });
});
