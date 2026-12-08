declare namespace Cloudflare {
  interface Env {
    // the public half of the key vitest.config.ts makes for each run
    TEST_PUBLIC_JWK: string;
  }
}
