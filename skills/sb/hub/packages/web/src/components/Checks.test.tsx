import { render, screen, within } from "@testing-library/react";
import { CheckRun } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { Checks } from "./bits.tsx";

/** The checks of a ticket as the hub records them (tests/test_hub_integrator.py CompileOnceTest). */
const checks = [
  { cmd: "python3 .sb/compile-here.py", code: 0, secs: 0.1, tail: "compile-here: NOT JUDGED: an .asmdef changed", not_judged: "compile-here: NOT JUDGED: an .asmdef changed" },
  { cmd: "python3 .sb/checks-compile.py", code: 0, secs: 0, tail: "", skipped: "the integrator of repo/one#1 already compiled dd5fced089a7 clean at 01:00" },
  { cmd: "pnpm test", code: 0, secs: 12, tail: "" },
].map((c) => CheckRun.parse(c));

describe("a ticket's checks", () => {
  it("never call a skipped or unjudged compile passed", () => {
    render(<Checks checks={checks} />);
    expect(screen.getByText("1 check passed, 1 not judged, 1 skipped")).toBeTruthy();
    const [unjudged, skipped, passed] = screen.getAllByRole("listitem");
    if (!unjudged || !skipped || !passed) throw new Error("three checks expected");
    expect(within(unjudged).getByRole("img", { name: "not judged" })).toBeTruthy();
    expect(within(skipped).getByText("skipped: the integrator of repo/one#1 already compiled dd5fced089a7 clean at 01:00")).toBeTruthy();
    expect(within(passed).getByRole("img", { name: "passed" })).toBeTruthy();
  });
});
