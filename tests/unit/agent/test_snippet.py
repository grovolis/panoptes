from panoptes.agent.snippet import agent_snippet

TOKEN = "test-agent-token-not-real"  # noqa: S105  (made up for the tests)

EXPECTED = """\
# The Panoptes agent for the host "media-box".
services:
  panoptes-agent:
    image: ghcr.io/grovolis/panoptes:0.1.0
    command: agent
    restart: unless-stopped
    environment:
      PANOPTES_AGENT_TOKEN: "test-agent-token-not-real"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - panoptes-agent-data:/data
    ports:
      - "7300:7267"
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


def test_the_snippet_is_the_agents_service() -> None:
    assert agent_snippet("media-box", 7300, TOKEN, "ghcr.io/grovolis/panoptes:0.1.0") == EXPECTED


def test_a_name_cannot_change_the_document() -> None:
    name = 'a: b # "c" \\ dé'
    snippet = agent_snippet(name, 7300, TOKEN, "ghcr.io/grovolis/panoptes:0.1.0")
    first, rest = snippet.split("\n", 1)
    assert first == '# The Panoptes agent for the host "a: b # \\"c\\" \\\\ d\\u00e9".'
    assert rest == EXPECTED.split("\n", 1)[1]
