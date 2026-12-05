"""Every result model holds outside text only inside `untrusted`.

The walk reads each model's declared types, so a model added to `panoptes.mcp.models` later is
held by it with no change here: a plain `str` anywhere outside an `Untrusted` group, as a field,
an item of a list or a key or value of a mapping, fails unless it is marked as Panoptes's own
words. Inside a group there is only text, and a group is always the field named `untrusted`."""

import inspect
import types
from typing import Annotated, Any, ClassVar, Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from panoptes.mcp import models
from panoptes.mcp.models import Item, Own, OwnWords, Result, Untrusted


def _own(annotation: Any) -> bool:
    return get_origin(annotation) is Annotated and any(
        isinstance(mark, OwnWords) for mark in annotation.__metadata__
    )


def _text_only(annotation: Any) -> bool:
    """Whether a field of a group holds only text: str, or lists and mappings of it."""
    if annotation is str or annotation is type(None):
        return True
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType, list, tuple, dict):
        return all(_text_only(arg) for arg in get_args(annotation) if arg is not Ellipsis)
    return False


def violations(model: type[BaseModel], seen: set[type[BaseModel]] | None = None) -> list[str]:
    seen = set() if seen is None else seen
    if model in seen:
        return []
    seen.add(model)
    found: list[str] = []
    for name, field in model.model_fields.items():
        where = f"{model.__name__}.{name}"
        annotation: Any = field.annotation
        if field.metadata and any(isinstance(mark, OwnWords) for mark in field.metadata):
            annotation = Annotated[annotation, OwnWords()]
        if issubclass(model, Untrusted):
            if name != "origin" and not _text_only(annotation):
                found.append(f"{where} is in a group, which holds text only")
            continue
        found.extend(_check(annotation, where, name, seen))
    return found


def _check(annotation: Any, where: str, name: str, seen: set[type[BaseModel]]) -> list[str]:
    if _own(annotation):
        return []
    if annotation is str:
        return [f"{where} is text outside untrusted"]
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
    if origin in (Union, types.UnionType, list, tuple, dict):
        found: list[str] = []
        for arg in get_args(annotation):
            if arg is not Ellipsis:
                # A group inside a list or a mapping is no longer the field named untrusted.
                found.extend(
                    _check(arg, where, name if origin in (Union, types.UnionType) else "", seen)
                )
        return found
    return []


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


class _Good(Result):
    id: int
    status: Literal["open", "resolved"]
    seen: Own
    untrusted: _Text


class _Row(Item):
    untrusted: _Text


class _GoodList(Result):
    cut_at: ClassVar[str | None] = "rows"
    rows: list[_Row]
    omitted: int = 0


class _Uncounted(Result):
    cut_at: ClassVar[str | None] = "rows"
    rows: list[_Row]


class _NotItems(Result):
    cut_at: ClassVar[str | None] = "ids"
    ids: list[int]
    omitted: int = 0


class _PlainText(Result):
    title: str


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


def test_the_walk_passes_text_held_inside_untrusted_and_marked_own_words() -> None:
    assert violations(_Good) == []
    assert violations(_GoodList) == []


@pytest.mark.parametrize(
    "model", [_PlainText, _OptionalText, _TextList, _TextKeys, _Nested, _Misnamed, _GroupInList]
)
def test_the_walk_finds_text_outside_untrusted(model: type[BaseModel]) -> None:
    assert violations(model) != []


def test_the_walk_refuses_a_group_that_holds_more_than_text() -> None:
    assert violations(_DeepGroup) == ["_DeepGroup.inner is in a group, which holds text only"]


def test_a_cut_result_names_a_list_of_items_and_counts_what_it_left_out() -> None:
    assert cut_violations(_GoodList) == []
    assert cut_violations(_Uncounted) == ["_Uncounted cannot say how many were cut"]
    assert cut_violations(_NotItems) == ["_NotItems.ids is not a list of items"]
