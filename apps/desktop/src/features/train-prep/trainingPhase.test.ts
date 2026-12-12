import { describe, expect, it } from "vitest";
import { trainingPhase } from "./trainPrepApi";

describe("training phase from the authoritative backend status", () => {
  it("waits for termination after Stop has been requested", () => {
    expect(trainingPhase({ running: true, stopped: true, exitCode: null })).toBe("running");
  });
  it("shows Stopped after an intentional nonzero process exit", () => {
    expect(trainingPhase({ running: false, stopped: true, exitCode: 1 })).toBe("stopped");
  });
  it("distinguishes idle, completion and unexpected failure", () => {
    expect(trainingPhase({ running: false, stopped: false, exitCode: null })).toBe("idle");
    expect(trainingPhase({ running: false, stopped: false, exitCode: 0 })).toBe("done");
    expect(trainingPhase({ running: false, stopped: false, exitCode: 127 })).toBe("error");
  });
});
