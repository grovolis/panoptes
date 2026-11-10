import os
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, ValidationError
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from panoptes.errors import blank_setting, invalid_setting
from panoptes.ports import DEFAULT_PORT, RULE, parse_port

_PREFIX = "PANOPTES_"

# Plain-language rules for the message shown when a value is rejected. Pydantic's own wording
# names types and parsing internals, which means nothing to someone editing a compose file.
_RULES = {
    "port": RULE,
    "log_level": "one of debug, info, warning or error",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=_PREFIX)

    data_dir: Path = Path("/data")
    # A container has to listen on every interface for its published port to reach it.
    host: str = "0.0.0.0"  # noqa: S104
    port: Annotated[int, BeforeValidator(parse_port)] = DEFAULT_PORT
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
    values: dict[str, Any] = {}
    for name in Settings.model_fields:
        variable = _PREFIX + name.upper()
        if variable not in source:
            continue
        value = source[variable].strip()
        if not value:
            raise blank_setting(variable, source[variable])
        values[name] = value
    try:
        return _MappingSettings(**values)
    except ValidationError as error:
        problem = error.errors()[0]
        name = str(problem["loc"][0])
        rule = _RULES.get(name, problem["msg"].removeprefix("Input should be "))
        raise invalid_setting(_PREFIX + name.upper(), rule, problem["input"]) from None
