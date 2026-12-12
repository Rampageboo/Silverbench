import { describe, expect, it } from "vitest";
import { destinationFor, MODULES, TOOL_DESTINATIONS } from "./navigation";
import { filterPaletteCommands } from "./shell/CommandPalette";
import { ALL_TOOLS } from "../types/tools";

describe("cross-module navigation", () => {
  it("has a unique, resumable destination for every tool and subview", () => {
    const keys = TOOL_DESTINATIONS.map(({ id }) => id);
    expect(new Set(keys).size).toBe(keys.length);
    for (const { module, item, id } of TOOL_DESTINATIONS) {
      expect(destinationFor(module.id, item.target.tab, item.target.imageTab ?? "image-pool")?.id).toBe(id);
    }
    for (const tool of ALL_TOOLS) {
      expect(TOOL_DESTINATIONS.some(({ item }) => item.target.tab === tool.tab)).toBe(true);
    }
    for (const module of MODULES) {
      expect(destinationFor(module.id, module.landing.tab, "image-pool")).toBeDefined();
    }
  });

  it("ranks the exact tool ahead of keyword matches and supports multiword searches", () => {
    const commands = [
      { id: "more", section: "图库", label: "图片", keywords: "标签", run() {} },
      { id: "labels", section: "LoRA", label: "标签", searchOnly: true, run() {} }
    ];
    expect(filterPaletteCommands(commands, "")).toEqual([commands[0]]);
    expect(filterPaletteCommands(commands, "标签")[0].id).toBe("labels");
    expect(filterPaletteCommands(commands, "lora 标签")).toEqual([commands[1]]);
  });
});
