import { expect, test } from "vitest";

import { byNetwork } from "./networks";

type Host = { name: string; network: string | null; down?: boolean };

const troubled = (host: Host) => host.down === true;

function names(groups: { network: string | null; hosts: Host[] }[]) {
  return groups.map((g) => [g.network, g.hosts.map((h) => h.name)]);
}

test("one host with no network is one group with no network", () => {
  expect(names(byNetwork([{ name: "db-1", network: null }], troubled))).toEqual(
    [[null, ["db-1"]]],
  );
});

test("when no host has a network, every host is in the one group", () => {
  const hosts = [
    { name: "web-2", network: null },
    { name: "db-1", network: null },
    { name: "backup-1", network: null, down: true },
  ];
  expect(names(byNetwork(hosts, troubled))).toEqual([
    [null, ["backup-1", "db-1", "web-2"]],
  ]);
});

test("a network with a troubled host comes first, then networks by name", () => {
  const hosts = [
    { name: "web-1", network: "Office" },
    { name: "db-1", network: "Archive" },
    { name: "backup-1", network: "Warehouse", down: true },
  ];
  expect(names(byNetwork(hosts, troubled)).map(([n]) => n)).toEqual([
    "Warehouse",
    "Archive",
    "Office",
  ]);
});

test("hosts with no network come last, even when one is troubled", () => {
  const hosts = [
    { name: "ha-frontdesk", network: null, down: true },
    { name: "web-1", network: "Office" },
  ];
  expect(names(byNetwork(hosts, troubled))).toEqual([
    ["Office", ["web-1"]],
    [null, ["ha-frontdesk"]],
  ]);
});

test("within a group troubled hosts come first, then by name", () => {
  const hosts = [
    { name: "web-2", network: "Office" },
    { name: "web-1", network: "Office" },
    { name: "db-1", network: "Office", down: true },
    { name: "backup-1", network: "Office" },
  ];
  expect(names(byNetwork(hosts, troubled))).toEqual([
    ["Office", ["db-1", "backup-1", "web-1", "web-2"]],
  ]);
});
