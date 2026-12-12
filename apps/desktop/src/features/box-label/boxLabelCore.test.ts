import { describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import {
  detectLabelPathForMediaFilename,
  loadEntryLabels,
  saveEntryLabels,
  mediaBoxLabelEntry
} from "./boxLabelCore";

vi.mock("../../api", () => ({
  readLabelFile: vi.fn(),
  writeLabelFile: vi.fn()
}));

describe("media box label entries", () => {
  it("maps media filenames to workspace media images and detect label files", () => {
    expect(mediaBoxLabelEntry("media", "sample.image.png")).toEqual({
      imagePath: "media/sample.image.png",
      labelPath: "labels/images/sample.image.txt",
      basename: "sample.image.png"
    });
  });

  it("normalizes media dir slashes", () => {
    expect(mediaBoxLabelEntry("/custom_media/", "a.jpg").imagePath).toBe("custom_media/a.jpg");
  });

  it("builds detect label paths from basenames", () => {
    expect(detectLabelPathForMediaFilename("nested/a.webp")).toBe("labels/images/a.txt");
  });

  it("returns empty labels when a media image has no label file yet", async () => {
    vi.mocked(api.readLabelFile).mockResolvedValueOnce({ exists: false, text: "", version: null });

    await expect(loadEntryLabels("D:/Workspace", mediaBoxLabelEntry("media", "new.png"))).resolves.toEqual(
      []
    );
  });

  it("propagates read failures and blocks a later empty overwrite", async () => {
    const entry = mediaBoxLabelEntry("media", "a.png");
    vi.mocked(api.readLabelFile).mockRejectedValueOnce(new Error("access denied"));
    await expect(loadEntryLabels("D:/Workspace", entry)).rejects.toThrow("access denied");
    await expect(saveEntryLabels("D:/Workspace", entry, [])).rejects.toThrow("not loaded");
    expect(api.writeLabelFile).not.toHaveBeenCalled();
  });

  it("sends the successful read version and keeps a failed-write draft", async () => {
    const entry = mediaBoxLabelEntry("media", "a.png");
    const boxes = [{ classId: 0, x: 0.5, y: 0.5, w: 0.2, h: 0.2 }];
    vi.mocked(api.readLabelFile).mockResolvedValueOnce({
      exists: true,
      text: "0 0.5 0.5 0.2 0.2",
      version: "v1"
    });
    await loadEntryLabels("D:/Workspace", entry);
    vi.mocked(api.writeLabelFile).mockRejectedValueOnce(new Error("disk full"));
    await expect(saveEntryLabels("D:/Workspace", entry, boxes)).rejects.toThrow("disk full");
    expect(entry.labelSnapshot?.version).toBe("v1");
    expect(boxes).toHaveLength(1);
    vi.mocked(api.writeLabelFile).mockResolvedValueOnce({ exists: true, text: "", version: "v2" });
    await saveEntryLabels("D:/Workspace", entry, boxes);
    expect(api.writeLabelFile).toHaveBeenLastCalledWith("D:/Workspace", "a.png", expect.any(String), "v1");
    expect(entry.labelSnapshot?.version).toBe("v2");
  });
});
