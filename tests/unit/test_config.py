from pathlib import Path

import pytest

from panoptes.config import Settings, load_settings
from panoptes.errors import StartupError


def test_defaults() -> None:
    s = load_settings({})
    assert (s.data_dir, s.host, s.port, s.log_level, s.web_dir) == (
        Path("/data"),
        "0.0.0.0",  # noqa: S104  (the deliberate default, see Settings.host)
        7266,
        "info",
        None,
    )
    assert s.database_path == Path("/data/panoptes.db")
    assert s.image == "ghcr.io/grovolis/panoptes:edge"


@pytest.mark.parametrize(
    "value",
    [
        "ghcr.io/grovolis/panoptes:0.2.0",
        "panoptes:dev",
        "registry.example.org:5000/team/panoptes@sha256:" + "a" * 64,
    ],
)
def test_the_image_reference_is_read_from_the_environment(value: str) -> None:
    assert load_settings({"PANOPTES_IMAGE": value}).image == value


@pytest.mark.parametrize(
    "value",
    [
        "panoptes:dev\n    privileged: true",
        "panoptes:dev # comment",
        'panoptes:"dev"',
        "panoptes:'dev'",
        "panoptes:dev\tx",
        "-panoptes",
        "panoptes\x00",
        "a" * 256,
    ],
)
def test_an_image_reference_that_could_change_the_snippet_is_refused(value: str) -> None:
    # Within one line, since the setting is only stripped at its ends.
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_IMAGE": value})
    assert str(e.value).startswith("PANOPTES_IMAGE must be an image reference")


def test_reads_prefixed_environment() -> None:
    # Only parsed, never opened, so the shared temporary directory is not a risk here.
    s = load_settings({"PANOPTES_PORT": "9000", "PANOPTES_DATA_DIR": "/tmp/p"})  # noqa: S108
    assert s.port == 9000 and s.data_dir == Path("/tmp/p")  # noqa: S108


@pytest.mark.parametrize("value", ["abc", "0", "70000", "+80", "9_000", "\u0663", "", " "])
def test_invalid_port_is_one_plain_sentence(value: str) -> None:
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_PORT": value})
    assert "PANOPTES_PORT" in str(e.value) and repr(value) in str(e.value)
    assert "\n" not in str(e.value) and "Traceback" not in str(e.value)


@pytest.mark.parametrize("name", [f"PANOPTES_{field.upper()}" for field in Settings.model_fields])
def test_empty_value_is_one_plain_sentence(name: str) -> None:
    # An empty path would resolve to the working directory, which in the image is the root.
    with pytest.raises(StartupError) as e:
        load_settings({name: ""})
    assert str(e.value) == f"{name} must be left unset or given a value (got '')."


@pytest.mark.parametrize("name", [field.upper() for field in Settings.model_fields])
@pytest.mark.parametrize("blank", [" ", "\t", "  \n"])
def test_whitespace_only_value_is_refused(name: str, blank: str) -> None:
    with pytest.raises(StartupError) as e:
        load_settings({f"PANOPTES_{name}": blank})
    assert str(e.value) == (f"PANOPTES_{name} must be left unset or given a value (got {blank!r}).")
    assert "\n" not in str(e.value)


def test_surrounding_whitespace_is_stripped_from_values() -> None:
    s = load_settings(
        {
            "PANOPTES_DATA_DIR": " /srv/panoptes\n",
            "PANOPTES_HOST": "\t127.0.0.1 ",
            "PANOPTES_PORT": " 9000 ",
            "PANOPTES_LOG_LEVEL": "debug\n",
            "PANOPTES_WEB_DIR": " /srv/web ",
        }
    )
    assert (s.data_dir, s.host, s.port, s.log_level, s.web_dir) == (
        Path("/srv/panoptes"),
        "127.0.0.1",
        9000,
        "debug",
        Path("/srv/web"),
    )


def test_invalid_log_level_names_the_choices() -> None:
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_LOG_LEVEL": "loud"})
    assert str(e.value) == (
        "PANOPTES_LOG_LEVEL must be one of debug, info, warning or error (got 'loud')."
    )


def test_none_reads_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANOPTES_PORT", "9001")
    assert load_settings().port == 9001


def test_mapping_ignores_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANOPTES_PORT", "9001")
    assert load_settings({}).port == 7266


def test_docker_host_defaults_to_the_local_socket() -> None:
    s = load_settings({})
    assert s.docker_host == "unix:///var/run/docker.sock"
    assert s.docker_socket == Path("/var/run/docker.sock")


@pytest.mark.parametrize("value", ["none", "None", " NONE "])
def test_docker_host_none_turns_the_source_off(value: str) -> None:
    s = load_settings({"PANOPTES_DOCKER_HOST": value})
    assert s.docker_host is None and s.docker_socket is None


@pytest.mark.parametrize(
    ("value", "socket"),
    [("tcp://socket-proxy:2375", None), ("unix:///run/docker.sock", Path("/run/docker.sock"))],
)
def test_docker_host_takes_a_socket_or_a_proxy(value: str, socket: Path | None) -> None:
    s = load_settings({"PANOPTES_DOCKER_HOST": value})
    assert s.docker_host == value and s.docker_socket == socket


@pytest.mark.parametrize(
    "value", ["https://user:hunter2@proxy:2375", "unix://", "tcp://", "/var/run/docker.sock"]
)
def test_invalid_docker_host_is_one_plain_sentence_that_does_not_repeat_it(value: str) -> None:
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_DOCKER_HOST": value})
    assert str(e.value) == (
        "PANOPTES_DOCKER_HOST must be unix:// followed by the path of a socket, tcp:// followed "
        "by a host and port, or none."
    )


def test_trusted_proxies_default_to_none() -> None:
    assert load_settings({}).trusted_proxies == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.0.2.10", "192.0.2.10"),
        (" 192.0.2.10 , 198.51.100.0/24 ", "192.0.2.10,198.51.100.0/24"),
        ("2001:db8::1,10.0.0.0/8", "2001:db8::1,10.0.0.0/8"),
    ],
)
def test_trusted_proxies_take_addresses_and_networks(value: str, expected: str) -> None:
    assert load_settings({"PANOPTES_TRUSTED_PROXIES": value}).trusted_proxies == expected


@pytest.mark.parametrize(
    "value", ["proxy.example", "*", "192.0.2.10,", "192.0.2.300", "10.0.0.1/8"]
)
def test_invalid_trusted_proxies_are_one_plain_sentence(value: str) -> None:
    # Uvicorn would take any of these as a name no client ever has, and trust nothing in silence.
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_TRUSTED_PROXIES": value})
    assert str(e.value) == (
        "PANOPTES_TRUSTED_PROXIES must be IP addresses or networks separated by commas, such as "
        f"172.18.0.2 or 172.18.0.0/16, but not networks that individually or together cover every "
        f"address (got {value!r})."
    )


@pytest.mark.parametrize("value", ["0.0.0.0/0", "::/0", "192.0.2.1,0.0.0.0/0", "::ffff:0.0.0.0/96"])
def test_trusting_every_address_is_refused(value: str) -> None:
    # Every client could then name its own address and step around the lockout.
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_TRUSTED_PROXIES": value})
    assert "PANOPTES_TRUSTED_PROXIES must be IP addresses or networks" in str(e.value)


@pytest.mark.parametrize(
    "value",
    [
        "0.0.0.0/1,128.0.0.0/1",
        "::/1,8000::/1",
        "::ffff:0.0.0.0/97,::ffff:128.0.0.0/97",
        "10.0.0.0/8,0.0.0.0/2,64.0.0.0/2,128.0.0.0/1",
    ],
)
def test_networks_that_together_cover_every_address_are_refused(value: str) -> None:
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_TRUSTED_PROXIES": value})
    assert "or together cover every address" in str(e.value)
    assert value not in str(e.value).split("(got")[0]


def test_ordinary_lists_are_still_accepted() -> None:
    value = "172.16.0.0/12,10.0.0.0/8"
    assert load_settings({"PANOPTES_TRUSTED_PROXIES": value}).trusted_proxies == value
    halves = "0.0.0.0/1,::/1"
    assert load_settings({"PANOPTES_TRUSTED_PROXIES": halves}).trusted_proxies == halves


def test_secret_key_is_unset_by_default() -> None:
    assert load_settings({}).secret_key is None


def test_env_key_shorter_than_32_characters_is_refused_without_echo() -> None:
    value = "s" * 31
    with pytest.raises(StartupError) as error:
        load_settings({"PANOPTES_SECRET_KEY": value})
    assert "PANOPTES_SECRET_KEY" in str(error.value) and value not in str(error.value)
    assert error.value.__cause__ is None


def test_env_key_is_kept_out_of_the_settings_repr() -> None:
    value = "k" * 40
    settings = load_settings({"PANOPTES_SECRET_KEY": value})
    assert value not in repr(settings) and value not in str(settings)
