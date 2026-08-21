import assert from "node:assert/strict";
import { test } from "node:test";

import {
  proxyGateConfigFromEnv,
  proxyGateRedirect,
  publicUrlFor,
} from "../src/lib/proxyGate.ts";

const enabled = { secret: "s3cret", publicOrigin: "https://oddish.example" };

test("gate is inert without a secret or a public origin", () => {
  assert.equal(
    proxyGateRedirect(
      { secret: undefined, publicOrigin: "https://x" },
      null,
      "/a"
    ),
    null
  );
  assert.equal(
    proxyGateRedirect({ secret: "s", publicOrigin: undefined }, null, "/a"),
    null
  );
});

test("matching proxy secret serves the request", () => {
  assert.equal(proxyGateRedirect(enabled, "s3cret", "/dashboard"), null);
});

test("missing or wrong secret redirects to the public origin, path preserved", () => {
  assert.equal(
    proxyGateRedirect(enabled, null, "/settings?tab=api-keys"),
    "https://oddish.example/settings?tab=api-keys"
  );
  assert.equal(
    proxyGateRedirect(enabled, "wrong", "/"),
    "https://oddish.example/"
  );
});

test("config reads the two env vars and treats empty as unset", () => {
  assert.deepEqual(proxyGateConfigFromEnv({}), {
    secret: undefined,
    publicOrigin: undefined,
  });
  assert.deepEqual(
    proxyGateConfigFromEnv({
      ODDISH_PROXY_SECRET: "",
      NEXT_PUBLIC_APP_URL: "https://p",
    }),
    { secret: undefined, publicOrigin: "https://p" }
  );
});

test("app redirects use the public origin behind the proxy, request url otherwise", () => {
  assert.equal(
    publicUrlFor(enabled, "/dashboard", "https://0.0.0.0:3000/"),
    "https://oddish.example/dashboard"
  );
  assert.equal(
    publicUrlFor(
      { secret: undefined, publicOrigin: undefined },
      "/dashboard",
      "http://localhost:3000/?x=1"
    ),
    "http://localhost:3000/dashboard"
  );
});
