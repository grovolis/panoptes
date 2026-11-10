import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from panoptes.errors import StartupError

_PREFIX = "PANOPTES_"

# Plain-language rules for the message shown when a value is rejected. Pydantic's own wording
# names types and parsing internals, which means nothing to someone editing a compose file.
_RULES = {
    "port": "a whole number from 1 to 65535",
    "log_level": "one of debug, info, warning or error",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=_PREFIX)

    data_dir: Path = Path("/data")
    # A container has to listen on every interface for its published port to reach it.
    host: str = "0.0.0.0"  # noqa: S104
    port: int = Field(default=7266, ge=1, le=65535)
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    web_dir: Path | None = None

    @property
    def database_path(self) -> Path:
        return self.data_dir / "panoptes.db"


class _MappingSettings(Settings):
    """Settings that read only the values passed in, never the process environment."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    source = os.environ if env is None else env
    values: dict[str, Any] = {
        name: source[_PREFIX + name.upper()]
        for name in Settings.model_fields
        if _PREFIX + name.upper() in source
    }
    # An empty value is almost always a variable left blank in a compose file, and an empty path
    # would quietly mean the working directory.
    for name, value in values.items():
        if value == "":
            raise StartupError(
                f"{_PREFIX}{name.upper()} must be left unset or given a value (got '')."
            )
    try:
        return _MappingSettings(**values)
    except ValidationError as error:
        problem = error.errors()[0]
        name = str(problem["loc"][0])
        rule = _RULES.get(name, problem["msg"].removeprefix("Input should be "))
        raise StartupError(
            f"{_PREFIX}{name.upper()} must be {rule} (got {problem['input']!r})."
        ) from None
