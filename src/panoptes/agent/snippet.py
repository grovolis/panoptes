"""The Compose service the owner pastes on a new Docker host to run its agent."""

import json

from panoptes.agent.protocol import AGENT_PORT

DEFAULT_IMAGE = "ghcr.io/grovolis/panoptes:edge"


def _quoted(text: str) -> str:
    # A JSON string is a YAML double-quoted scalar, so whatever the name holds stays inside it.
    return json.dumps(text)


def agent_snippet(name: str, port: int, token: str, image: str) -> str:
    return f"""\
# The Panoptes agent for the host {_quoted(name)}.
services:
  panoptes-agent:
    image: {image}
    command: agent
    restart: unless-stopped
    environment:
      PANOPTES_AGENT_TOKEN: {_quoted(token)}
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - panoptes-agent-data:/data
    ports:
      - "{port}:{AGENT_PORT}"
    # Starts as root only to join the group that owns the socket, then switches to uid 10001.
    user: root
    read_only: true
    cap_drop:
      - ALL
    cap_add:
      - SETGID
      - SETUID
    security_opt:
      - no-new-privileges:true
    labels:
      panoptes.ignore: "true"
    healthcheck:
      test: ["CMD", "panoptes", "healthcheck", "agent"]

volumes:
  panoptes-agent-data:
"""
