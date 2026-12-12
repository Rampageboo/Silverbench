import { describe, expect, it, vi } from "vitest";
import { mergeDatasets } from "./mergeLogic";
import { labelSourceForImage } from "./mergePlan";
import { listDatasetFiles, readFileBase64, readTextFile, writeTextFile } from "../../api";

vi.mock("../../api", () => ({
  listDatasetFiles: vi.fn(),
  readFileBase64: vi.fn(),
  readTextFile: vi.fn(),
  writeTextFile: vi.fn(),
  writeFileBase64: vi.fn()
}));

describe("dataset merge", () => {
  it("does not borrow labels from another split", () => {
    const files = new Map([["labels/train/cat.txt", true]]);
    expect(labelSourceForImage("images/val/cat.png", files)).toBe("");
    expect(labelSourceForImage("images/train/cat.png", files)).toBe("labels/train/cat.txt");
    files.set("val/labels/cat.txt", true);
    expect(labelSourceForImage("val/images/cat.png", files)).toBe("val/labels/cat.txt");
  });

  it("keeps existing config and adds only complete pairs to train.txt", async () => {
    vi.mocked(listDatasetFiles)
      .mockResolvedValueOnce(["data.yaml", "train.txt"])
      .mockResolvedValueOnce(["data.yaml", "images/train/one.png", "images/train/two.png", "labels/train/one.txt"]);
    vi.mocked(readFileBase64).mockImplementation(async (_, path) => {
      if (path.includes("two")) throw new Error("Image offline");
      return "YQ==";
    });
    vi.mocked(readTextFile).mockResolvedValueOnce("images/train/previous.png");
    const result = await mergeDatasets({
      sources: [{ kind: "folder", root: "source", name: "batch" }],
      targetRoot: "target", task: "detect", autoRename: true
    });
    expect(result.stats.failed).toBe(1);
    expect(writeTextFile).toHaveBeenCalledWith("target", "train.txt", "images/train/previous.png\nimages/train/d1_one.png\n");
    expect(writeTextFile).not.toHaveBeenCalledWith("target", "data.yaml", expect.anything());
  });
});
