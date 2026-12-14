import { defineConfig } from "vitest/config";

// Plain Node is enough: every module that touches the network, the model or KV takes it as an
// argument, so the tests pass fakes and need no Workers runtime.
export default defineConfig({
  test: {
    environment: "node",
    include: ["scheduler/test/**/*.test.ts", "api/test/**/*.test.ts"],
  },
});
