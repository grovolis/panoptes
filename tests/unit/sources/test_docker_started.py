from fakes.docker import FakeContainer, FakeDocker
from panoptes.sources.docker import DockerSource

CONTAINER = "a" * 64


async def test_started_at_is_read(docker: tuple[FakeDocker, DockerSource]) -> None:
    fake, source = docker
    fake.add(FakeContainer(id=CONTAINER, name="web", started_at="2026-11-30T09:08:30Z"))
    [info] = await source.list_streams()
    assert info.state.started_ms == 1_796_029_710_000


async def test_a_container_never_started_reads_none(
    docker: tuple[FakeDocker, DockerSource],
) -> None:
    fake, source = docker
    fake.add(FakeContainer(id=CONTAINER, name="web", started_at="0001-01-01T00:00:00Z"))
    [info] = await source.list_streams()
    assert info.state.started_ms is None


async def test_an_unreadable_started_at_reads_none(
    docker: tuple[FakeDocker, DockerSource],
) -> None:
    fake, source = docker
    fake.add(FakeContainer(id=CONTAINER, name="web", started_at="not a time"))
    [info] = await source.list_streams()
    assert info.state.started_ms is None


async def test_the_fake_answers_info_with_its_versions(
    docker: tuple[FakeDocker, DockerSource],
) -> None:
    fake, source = docker
    fake.server_version = "29.0.0"
    fake.kernel_version = "6.1.0-test"
    body = (await source.client.get("/info")).json()
    assert (body["ServerVersion"], body["KernelVersion"]) == ("29.0.0", "6.1.0-test")
    fake.server_version = None
    fake.kernel_version = None
    body = (await source.client.get("/info")).json()
    assert "ServerVersion" not in body and "KernelVersion" not in body
