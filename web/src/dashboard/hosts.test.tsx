import { expect, test } from "vitest";

import type { SourceView } from "./dashboard";
import { hostWords, type Lane } from "./hosts";

function source(overrides: Partial<SourceView> = {}): SourceView {
  return {
    id: 1,
    name: "db-1",
    network: null,
    kind: "docker_agent",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 120,
    last_read_ms: null,
    open_issues: 0,
    learning_until_ms: 0,
    streams: [],
    ...overrides,
  };
}

function lane(overrides: Partial<Lane> = {}): Lane {
  return {
    source_id: 1,
    events: [],
    marks: [],
    need: null,
    can_wait: 0,
    ...overrides,
  };
}

test("a need gives its word and its stream", () => {
  expect(
    hostWords(
      source({ state: "attention" }),
      lane({
        need: {
          reason: "worse",
          title: "Replication lags",
          stream: "postgres",
        },
      }),
    ),
  ).toEqual(["worse", "Worse, postgres"]);
});

test("a need of the whole host gives its word alone", () => {
  expect(
    hostWords(
      source({ state: "unreachable" }),
      lane({
        need: {
          reason: "unreachable",
          title: "backup-1 cannot be reached",
          stream: null,
        },
      }),
    ),
  ).toEqual(["down", "Unreachable"]);
});

test("a host turned off or not read yet says so", () => {
  expect(hostWords(source({ state: "off" }), lane())).toEqual(["quiet", "Off"]);
  expect(hostWords(source({ state: "not_read" }), lane())).toEqual([
    "quiet",
    "Not read yet",
  ]);
});

test("a quiet host is Quiet, with what can wait when there is any", () => {
  expect(hostWords(source(), lane())).toEqual(["quiet", "Quiet"]);
  expect(hostWords(source(), undefined)).toEqual(["quiet", "Quiet"]);
  expect(hostWords(source(), lane({ can_wait: 2 }))).toEqual([
    "quiet",
    "Quiet, 2 can wait",
  ]);
});

test("without its lane a host in trouble keeps its state's word", () => {
  expect(hostWords(source({ state: "unreachable" }), undefined)).toEqual([
    "down",
    "Unreachable",
  ]);
});
