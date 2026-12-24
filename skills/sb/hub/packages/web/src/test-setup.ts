import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// 15 s, not 1: a findBy that draws the whole board ran out beside the hub's full check (2026-12-24); it still returns at once
configure({ asyncUtilTimeout: 15_000 });

afterEach(cleanup);
