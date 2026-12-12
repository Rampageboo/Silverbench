import { describe, expect, it } from "vitest";
import { filterModels, INITIAL_FILTERS, splitTags, type ModelItem } from "./modelLibrary";

const sample: ModelItem = {
  rootId: "one", id: "1", filename: "Forest10.blend", path: "D:/Tree/Forest10.blend",
  relativePath: "Forest10.blend", format: "blend", preview: true, size: 200, modified: 20,
  tags: ["环境"], notes: "松树", favorite: false
};

describe("model library", () => {
  it("combines root, favorite, format and multi-term searches without mutating indexed order", () => {
    const items = [sample, { ...sample, id: "2", filename: "Forest2.blend", rootId: "two", favorite: true }];
    expect(filterModels(items, { ...INITIAL_FILTERS, order: "name" }).map((item) => item.id)).toEqual(["2", "1"]);
    expect(filterModels(items, { ...INITIAL_FILTERS, favorites: true, query: "tree 环境 松树", format: "blend" })).toEqual([items[1]]);
    expect(filterModels(items, { ...INITIAL_FILTERS, favorites: true, root: "one" })).toEqual([]);
    expect(items[0].id).toBe("1");
  });
  it("handles mixed tag punctuation", () => {
    expect(splitTags("道具， 道具、 tested,角色")).toEqual(["道具", "tested", "角色"]);
  });
});
