import { expect, test, vi } from "vitest";

import { ApiError, api, onSignedOut } from "./api";
import { stubApi } from "./test-helpers";

test("sends the last token any answer gave, as JSON, from this origin", async () => {
  const fetched = stubApi({
    "GET /api/auth/state": { body: { csrf: "token-one" } },
    "POST /api/auth/sign-in": { body: { csrf: "token-two" } },
    "POST /api/auth/sign-out": { status: 204 },
  });
  await api("GET", "/api/auth/state");
  await api("POST", "/api/auth/sign-in", { username: "owner" });
  await api("POST", "/api/auth/sign-out");

  const [, signIn, signOut] = fetched.calls;
  expect(signIn?.headers.get("X-CSRF-Token")).toBe("token-one");
  expect(signIn?.headers.get("Content-Type")).toBe("application/json");
  expect(signIn?.body).toEqual({ username: "owner" });
  expect(signOut?.headers.get("X-CSRF-Token")).toBe("token-two");
  expect(vi.mocked(fetch).mock.calls[0]?.[1]?.credentials).toBe("same-origin");
});

test("an empty answer is undefined", async () => {
  stubApi({ "POST /api/setup/finish": { status: 204 } });
  expect(await api("POST", "/api/setup/finish")).toBeUndefined();
});

test("a refusal carries the server's sentence and its field errors", async () => {
  stubApi({
    "PATCH /api/settings/pipeline": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          interval_seconds: "Must be a whole number from 30 to 86400.",
        },
      },
    },
    "POST /api/account/password": {
      status: 422,
      body: { detail: [{ msg: "not a list the page should show" }] },
    },
    "GET /api/health": { status: 502 },
  });
  const refused = await api("PATCH", "/api/settings/pipeline", {}).catch(
    (e: unknown) => e,
  );
  expect(refused).toBeInstanceOf(ApiError);
  expect(refused).toMatchObject({
    status: 422,
    detail: "Some settings are not valid.",
    fields: { interval_seconds: "Must be a whole number from 30 to 86400." },
  });

  const odd = await api("POST", "/api/account/password", {}).catch(
    (e: unknown) => e,
  );
  expect(odd).toMatchObject({
    status: 422,
    detail: "The request is not valid.",
  });

  const proxy = await api("GET", "/api/health").catch((e: unknown) => e);
  expect(proxy).toMatchObject({
    status: 502,
    detail: "Unexpected response 502",
  });
});

test("a refusal carries the places and sentences of a file's problems", async () => {
  stubApi({
    "POST /api/setup/restore/check": {
      status: 422,
      body: {
        problems: [
          { place: "hosts[2].port", sentence: "The port is 1 to 65535." },
          { place: 3, sentence: "not a place" },
          "not a problem",
        ],
      },
    },
    "POST /api/setup/restore": {
      status: 422,
      body: { detail: "The request is not valid." },
    },
  });
  const refused = await api("POST", "/api/setup/restore/check", {}).catch(
    (e: unknown) => e,
  );
  expect(refused).toMatchObject({
    status: 422,
    detail: "The request is not valid.",
    problems: [{ place: "hosts[2].port", sentence: "The port is 1 to 65535." }],
  });
  const plain = await api("POST", "/api/setup/restore", {}).catch(
    (e: unknown) => e,
  );
  expect(plain).toBeInstanceOf(ApiError);
  expect((plain as ApiError).problems).toBeUndefined();
});

test("a 401 calls the sign-out handler, except from sign-in itself", async () => {
  stubApi({
    "GET /api/settings/pipeline": {
      status: 401,
      body: { detail: "Sign in first." },
    },
    "POST /api/auth/sign-in": {
      status: 401,
      body: { detail: "The user name, password or code is not right." },
    },
  });
  const handler = vi.fn();
  onSignedOut(handler);

  await api("POST", "/api/auth/sign-in", {}).catch(() => undefined);
  expect(handler).not.toHaveBeenCalled();

  await api("GET", "/api/settings/pipeline").catch(() => undefined);
  expect(handler).toHaveBeenCalledOnce();
});

test("a delete sends the token and an empty answer is undefined", async () => {
  const fetched = stubApi({
    "GET /api/auth/state": { body: { csrf: "token-three" } },
    "DELETE /api/ignore-rules/4": { status: 204 },
  });
  await api("GET", "/api/auth/state");
  expect(await api("DELETE", "/api/ignore-rules/4")).toBeUndefined();
  const remove = fetched.to("DELETE /api/ignore-rules/4")[0];
  expect(remove?.headers.get("X-CSRF-Token")).toBe("token-three");
  expect(remove?.body).toBeUndefined();
});
