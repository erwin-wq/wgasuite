import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OFFBOARDING_PROGRESS_KEY } from "./offboardingContract";
import {
  clearOffboardingProgress,
  parseOffboardingProgress,
  readOffboardingProgress,
  writeOffboardingProgress
} from "./offboardingProgress";

const valid = { version: 1, organizationId: "org-1", userId: "user-1", skipped: ["apps"] };

describe("offboarding progress", () => {
  beforeEach(() => window.sessionStorage.clear());
  afterEach(() => vi.restoreAllMocks());

  it("stores only the version, both IDs and the skipped steps", () => {
    writeOffboardingProgress("org-1", "user-1", ["license", "apps"]);
    expect(JSON.parse(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY) ?? "")).toEqual({
      ...valid,
      skipped: ["apps", "license"]
    });
    expect(readOffboardingProgress("org-1")?.userId).toBe("user-1");
  });

  it.each([
    ["no JSON", "{"],
    ["null", "null"],
    ["a list", "[]"],
    ["another version", JSON.stringify({ ...valid, version: 2 })],
    ["an address as user", JSON.stringify({ ...valid, userId: "person@example.test" })],
    ["an empty organization", JSON.stringify({ ...valid, organizationId: "" })],
    ["an unknown step", JSON.stringify({ ...valid, skipped: ["everything"] })],
    ["a repeated step", JSON.stringify({ ...valid, skipped: ["apps", "apps"] })],
    ["an extra field", JSON.stringify({ ...valid, name: "Person" })],
    ["a missing field", JSON.stringify({ version: 1, organizationId: "org-1", userId: "user-1" })]
  ])("rejects and removes %s", (_label, raw) => {
    expect(parseOffboardingProgress(raw)).toBeNull();
    window.sessionStorage.setItem(OFFBOARDING_PROGRESS_KEY, raw);
    expect(readOffboardingProgress("org-1")).toBeNull();
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).toBeNull();
  });

  it("drops the progress of another organization", () => {
    writeOffboardingProgress("org-1", "user-1", []);
    expect(readOffboardingProgress("org-2")).toBeNull();
    expect(readOffboardingProgress("org-1")).toBeNull();
  });

  it("tolerates unavailable storage", () => {
    vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    expect(() => writeOffboardingProgress("org-1", "user-1", [])).not.toThrow();
    expect(readOffboardingProgress("org-1")).toBeNull();
    expect(() => clearOffboardingProgress()).not.toThrow();
  });
});
