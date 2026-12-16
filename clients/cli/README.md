# pan

`pan` is the command-line client of a [Panoptes](https://github.com/grovolis/panoptes) hub. It asks the hub's MCP server what is wrong, from a terminal or a script, and `pan mcp` lets a local assistant reach the hub through it.

It is released with the hub under the same version, as a wheel attached to each [release](https://github.com/grovolis/panoptes/releases), and talks only to a hub of the same minor version. Install it with uv:

```sh
uv tool install https://github.com/grovolis/panoptes/releases/download/v<version>/panoptes_cli-<version>-py3-none-any.whl
pan login https://hub.example.test
pan status
```

[docs/mcp.md](https://github.com/grovolis/panoptes/blob/main/docs/mcp.md#pan-from-a-terminal) covers installing it, signing in, profiles, every command and its exit codes.

`pan` is licensed under the GNU Affero General Public License, version 3 only (`AGPL-3.0-only`).
