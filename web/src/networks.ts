type Named = { name: string; network: string | null };

export type NetworkGroup<T> = { network: string | null; hosts: T[] };

function byName(a: string, b: string): number {
  return a.localeCompare(b, "en-GB", { numeric: true });
}

// Hosts without a network are listed last; when none has one there is a
// single group with no heading.
export function byNetwork<T extends Named>(
  hosts: T[],
  troubled: (host: T) => boolean,
): NetworkGroup<T>[] {
  const groups = new Map<string | null, T[]>();
  for (const host of hosts) {
    const key = host.network === "" ? null : host.network;
    const group = groups.get(key);
    if (group === undefined) groups.set(key, [host]);
    else group.push(host);
  }
  const sorted = [...groups].map(([network, members]) => ({
    network,
    hosts: [...members].sort(
      (a, b) =>
        Number(troubled(b)) - Number(troubled(a)) || byName(a.name, b.name),
    ),
  }));
  return sorted.sort((a, b) => {
    if (a.network === null) return 1;
    if (b.network === null) return -1;
    const trouble = (g: NetworkGroup<T>) => g.hosts.some(troubled);
    return (
      Number(trouble(b)) - Number(trouble(a)) || byName(a.network, b.network)
    );
  });
}
