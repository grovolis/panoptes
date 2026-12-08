import { generateKeyPairSync } from "node:crypto";
import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

// A key made for this run only, so that no signing key is ever kept in the repository.
const { privateKey, publicKey } = generateKeyPairSync("ec", {
  namedCurve: "P-256",
});

const secrets = {
  APNS_KEY: privateKey.export({ type: "pkcs8", format: "pem" }),
  APNS_KEY_ID: "TESTKEY001",
  APNS_TEAM_ID: "TESTTEAM01",
};
// Wrangler looks for the required secrets in the environment and warns when they are missing.
Object.assign(process.env, secrets);

export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: "./wrangler.jsonc" },
      remoteBindings: false,
      miniflare: {
        bindings: {
          ...secrets,
          TEST_PUBLIC_JWK: JSON.stringify(publicKey.export({ format: "jwk" })),
        },
      },
    }),
  ],
});
