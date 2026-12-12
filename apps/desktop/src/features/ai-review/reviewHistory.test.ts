import { describe, expect, it } from "vitest";
import { historyPath } from "./reviewHistory";

describe("targeted AI history URLs", () => {
  it("carries the resource identity safely, not a global ledger query", () => {
    const path = historyPath({ workspaceRoot: "C:\\My Projects & Work", filename: "同一? #.png" }, 210);
    const url = new URL(path, "http://127.0.0.1");
    expect(url.pathname).toBe("/history/box-reviews");
    expect(url.searchParams.get("workspace_root")).toBe("C:\\My Projects & Work");
    expect(url.searchParams.get("filename")).toBe("同一? #.png");
    expect(url.searchParams.get("before")).toBe("210");
  });

  it("scopes gallery history by its own asset, with no initial cursor", () => {
    const url = new URL(historyPath({ assetId: "same&filename" }), "http://127.0.0.1");
    expect(url.pathname).toBe("/history/captions");
    expect([...url.searchParams.entries()]).toEqual([["asset_id", "same&filename"]]);
  });
});
