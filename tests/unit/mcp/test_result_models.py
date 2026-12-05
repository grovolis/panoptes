"""Every result model holds outside text only inside `untrusted`.

The walk reads each model's declared types, so a model added to `panoptes.mcp.models` later is
held by it with no change here. Outside an `Untrusted` group only the types it knows pass: numbers,
booleans, enums, fixed choices, Panoptes's own text (`Opaque` or `Sentence`), models it walks in
turn, and lists, tuples, mappings and unions of those. Anything else fails, so a type it has not
been taught (a set, `Any`, bytes, a dataclass, a URL) cannot carry text past it. Inside a group
there is only text, and a group is always the field named `untrusted`. A model may not add to its
JSON beyond its fields (computed fields, serialisers, extra fields), and every result writes its
own summary."""

import enum
import inspect
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Annotated, Any, ClassVar, Literal, NewType, Union, get_args, get_origin

import pytest
from pydantic import (
    AfterValidator,
    AnyUrl,
    BaseModel,
    ConfigDict,
    PlainSerializer,
    SerializeAsAny,
    computed_field,
    field_serializer,
    model_serializer,
)

from panoptes.mcp import models
from panoptes.mcp.models import (
    HiddenName,
    HostName,
    Item,
    Opaque,
    OpaqueText,
    OwnSentence,
    Result,
    Sentence,
    Untrusted,
    check_opaque,
)

_MARKS = (OpaqueText, OwnSentence)
_ORIGIN = Untrusted.model_fields["origin"].annotation
_NUMBERS = (bool, int, float, type(None))
_CONTAINERS = (list, tuple, dict)
_UNIONS = (Union, types.UnionType)


def _own(annotation: Any) -> bool:
    return get_origin(annotation) is Annotated and any(
        isinstance(mark, _MARKS) for mark in annotation.__metadata__
    )


def _known(mark: object) -> bool:
    """Metadata the walk knows: the two marks and the check that holds an opaque value. Anything
    else (a serialiser above all) could change what reaches the JSON."""
    if isinstance(mark, (*_MARKS, HiddenName)):
        return True
    return isinstance(mark, AfterValidator) and mark.func is check_opaque


def _unknown_metadata(annotation: Any, where: str) -> list[str]:
    found: list[str] = []
    if get_origin(annotation) is Annotated and not all(map(_known, annotation.__metadata__)):
        found.append(f"{where} carries metadata the walk does not know")
    for arg in get_args(annotation):
        if arg is not Ellipsis and not isinstance(arg, str | int | float | bool):
            found.extend(_unknown_metadata(arg, where))
    return found


def _text_only(annotation: Any) -> bool:
    """Whether a field of a group holds only text: str, a name marked to be hidden, or lists and
    mappings of them."""
    if annotation is str or annotation is type(None):
        return True
    origin = get_origin(annotation)
    if origin is Annotated:
        marks = annotation.__metadata__
        return get_args(annotation)[0] is str and all(isinstance(m, HiddenName) for m in marks)
    if origin is dict:
        key, value = get_args(annotation)
        return key is str and _text_only(value)
    if origin in (*_UNIONS, list, tuple):
        return all(_text_only(arg) for arg in get_args(annotation) if arg is not Ellipsis)
    return False


def _shape(model: type[BaseModel]) -> list[str]:
    found: list[str] = []
    if model.model_config.get("extra") != "forbid":
        found.append(f"{model.__name__} takes fields it does not declare")
    if model.model_computed_fields:
        found.append(f"{model.__name__} computes fields")
    decorators = model.__pydantic_decorators__
    if decorators.field_serializers or decorators.model_serializers:
        found.append(f"{model.__name__} writes its own JSON")
    if issubclass(model, Result) and model is not Result and model.summary is Result.summary:
        found.append(f"{model.__name__} writes no summary")
    return found


def violations(model: type[BaseModel], seen: set[type[BaseModel]] | None = None) -> list[str]:
    seen = set() if seen is None else seen
    if model in seen:
        return []
    seen.add(model)
    found = _shape(model)
    for name, field in model.model_fields.items():
        where = f"{model.__name__}.{name}"
        annotation: Any = field.annotation
        if not all(map(_known, field.metadata)):
            found.append(f"{where} carries metadata the walk does not know")
        found.extend(_unknown_metadata(annotation, where))
        if any(isinstance(mark, (*_MARKS, HiddenName)) for mark in field.metadata):
            annotation = Annotated[annotation, *field.metadata]
        if issubclass(model, Untrusted):
            if name == "origin":
                # Neither cleaned nor cut, so it must stay the fixed choice the contract names.
                if annotation != _ORIGIN:
                    found.append(f"{where} is not the contract's origin")
            elif not _text_only(annotation):
                found.append(f"{where} is in a group, which holds text only")
            continue
        found.extend(_check(annotation, where, name, seen))
    return found


def _check(annotation: Any, where: str, name: str, seen: set[type[BaseModel]]) -> list[str]:
    if _own(annotation):
        return [] if get_args(annotation)[0] is str else [f"{where} marks something not text"]
    if annotation in _NUMBERS:
        return []
    if inspect.isclass(annotation) and issubclass(annotation, enum.Enum):
        return []
    if inspect.isclass(annotation) and issubclass(annotation, Untrusted):
        problems = [] if name == "untrusted" else [f"{where} holds a group not named untrusted"]
        return problems + violations(annotation, seen)
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        return violations(annotation, seen)
    origin = get_origin(annotation)
    if origin is Literal:
        return []
    if origin is Annotated:
        return _check(get_args(annotation)[0], where, name, seen)
    if origin in (*_UNIONS, *_CONTAINERS):
        found: list[str] = []
        for arg in get_args(annotation):
            if arg is not Ellipsis:
                # A group inside a list or a mapping is no longer the field named untrusted.
                found.extend(_check(arg, where, name if origin in _UNIONS else "", seen))
        return found
    if annotation is str:
        return [f"{where} is text outside untrusted"]
    return [f"{where} is of a type the walk does not know: {annotation!r}"]


def cut_violations(model: type[BaseModel]) -> list[str]:
    """A result that a budget cuts names a list of items and can say how many it left out."""
    if not issubclass(model, Result) or model.cut_at is None:
        return []
    fields = model.model_fields
    found = [] if "omitted" in fields else [f"{model.__name__} cannot say how many were cut"]
    field = fields.get(model.cut_at)
    annotation = None if field is None else field.annotation
    item = get_args(annotation)[0] if get_origin(annotation) is list else None
    if not (inspect.isclass(item) and issubclass(item, Item)):
        found.append(f"{model.__name__}.{model.cut_at} is not a list of items")
    return found


def _defined_models() -> list[type[BaseModel]]:
    return [
        value
        for value in vars(models).values()
        if inspect.isclass(value)
        and issubclass(value, BaseModel)
        and value.__module__ == models.__name__
    ]


def test_the_contract_has_models_to_walk() -> None:
    assert {Untrusted, Item, Result} <= set(_defined_models())


@pytest.mark.parametrize("model", _defined_models(), ids=lambda model: model.__name__)
def test_no_result_model_carries_outside_text_outside_untrusted(model: type[BaseModel]) -> None:
    assert violations(model) == []
    assert cut_violations(model) == []


# Models made here to show the walk catches each way text could slip out.


class _Text(Untrusted):
    title: str
    lines: list[str]
    detail: dict[str, str] | None = None


class _Level(enum.StrEnum):
    ALERT = "alert"


class _Good(Result):
    id: int
    status: Literal["open", "resolved"]
    level: _Level
    seen: Opaque
    note: Sentence | None = None
    ratio: float
    counts: dict[Literal["alert"], int]
    untrusted: _Text

    def summary(self) -> str:
        return ""


class _Row(Item):
    untrusted: _Text


class _GoodList(Result):
    cut_at: ClassVar[str | None] = "rows"
    rows: list[_Row]
    omitted: int = 0

    def summary(self) -> str:
        return ""


class _Uncounted(Result):
    cut_at: ClassVar[str | None] = "rows"
    rows: list[_Row]


class _NotItems(Result):
    cut_at: ClassVar[str | None] = "ids"
    ids: list[int]
    omitted: int = 0


class _PlainText(Result):
    title: str


class _NameOutside(Result):
    host: HostName


class _NamedGroup(Untrusted):
    host: HostName
    hosts: list[HostName]
    stream: HostName | None = None


class _GoodNames(Result):
    untrusted: _NamedGroup

    def summary(self) -> str:
        return ""


class _OptionalText(Result):
    note: str | None = None


class _TextList(Result):
    lines: list[str]


class _TextKeys(Result):
    counts: dict[str, int]


class _Nested(Result):
    row: _PlainText


class _Misnamed(Result):
    text: _Text


class _Inner(BaseModel):
    title: str


class _DeepGroup(Untrusted):
    inner: _Inner


class _GroupInList(Result):
    groups: list[_Text]


class _Sequence(Result):
    lines: Sequence[str]


class _Set(Result):
    tags: set[str]


class _Frozen(Result):
    tags: frozenset[str]


class _Mapping(Result):
    counts: Mapping[str, int]


class _Anything(Result):
    value: Any


class _Object(Result):
    value: object


class _Bytes(Result):
    raw: bytes


Name = NewType("Name", str)


class _NewType(Result):
    name: Name


type Alias = str


class _TypeAlias(Result):
    name: Alias


class _Url(Result):
    url: AnyUrl


class _Address(Result):
    address: IPv4Address


@dataclass
class _Plain:
    title: str


class _Dataclass(Result):
    plain: _Plain


class _MarkedNumber(Result):
    count: Annotated[int, OpaqueText()]


class _Computed(Result):
    @computed_field  # type: ignore[prop-decorator]
    @property
    def title(self) -> str:
        return ""

    def summary(self) -> str:
        return ""


class _Serialised(Result):
    id: int

    @field_serializer("id")
    def _id(self, value: int) -> str:
        return str(value)

    def summary(self) -> str:
        return ""


class _WholeSerialised(Result):
    id: int

    @model_serializer
    def _whole(self) -> dict[str, Any]:
        return {}

    def summary(self) -> str:
        return ""


class _Open(Result):
    model_config = ConfigDict(extra="allow")

    def summary(self) -> str:
        return ""


class _Silent(Result):
    id: int


class _Serialised2(Result):
    id: Annotated[int, PlainSerializer(lambda value: "x" * value)]

    def summary(self) -> str:
        return ""


class _SerialisedInList(Result):
    ids: list[Annotated[int, PlainSerializer(lambda value: str(value))]]

    def summary(self) -> str:
        return ""


class _AsAny(Result):
    row: SerializeAsAny[_Row]

    def summary(self) -> str:
        return ""


class _MarkedAndMore(Result):
    at: Annotated[str, OpaqueText(), PlainSerializer(lambda value: value)]

    def summary(self) -> str:
        return ""


class _OwnOrigin(Untrusted):
    origin: str | None = None  # type: ignore[assignment]
    title: str


def test_the_walk_passes_what_it_knows() -> None:
    assert violations(_Good) == []
    assert violations(_GoodList) == []
    assert violations(_GoodNames) == []


@pytest.mark.parametrize(
    "model",
    [
        _PlainText,
        _NameOutside,
        _OptionalText,
        _TextList,
        _TextKeys,
        _Nested,
        _Misnamed,
        _GroupInList,
        _Sequence,
        _Set,
        _Frozen,
        _Mapping,
        _Anything,
        _Object,
        _Bytes,
        _NewType,
        _TypeAlias,
        _Url,
        _Address,
        _Dataclass,
        _MarkedNumber,
        _Serialised2,
        _SerialisedInList,
        _AsAny,
        _MarkedAndMore,
        _OwnOrigin,
    ],
)
def test_the_walk_finds_what_could_carry_text_outside_untrusted(model: type[BaseModel]) -> None:
    assert violations(model) != []


@pytest.mark.parametrize(
    ("model", "problem"),
    [
        (_Computed, "_Computed computes fields"),
        (_Serialised, "_Serialised writes its own JSON"),
        (_WholeSerialised, "_WholeSerialised writes its own JSON"),
        (_Open, "_Open takes fields it does not declare"),
        (_Silent, "_Silent writes no summary"),
    ],
)
def test_the_walk_refuses_a_model_that_adds_to_its_json_or_writes_no_summary(
    model: type[BaseModel], problem: str
) -> None:
    assert problem in violations(model)


def test_the_walk_refuses_a_group_that_holds_more_than_text() -> None:
    assert violations(_DeepGroup) == ["_DeepGroup.inner is in a group, which holds text only"]


def test_a_cut_result_names_a_list_of_items_and_counts_what_it_left_out() -> None:
    assert cut_violations(_GoodList) == []
    assert cut_violations(_Uncounted) == ["_Uncounted cannot say how many were cut"]
    assert cut_violations(_NotItems) == ["_NotItems.ids is not a list of items"]
