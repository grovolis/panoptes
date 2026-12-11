"""The store of remembered answers on its own: its bounds, and one build for many readers."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from panoptes.api.answers import Answers, Kept, Versions


def _kept(body: bytes, status: int = 200) -> Kept:
    return Kept(status, body, "application/json")


async def _built(answers: Answers, key: str, body: bytes, status: int = 200) -> Kept:
    async def build() -> Kept:
        return _kept(body, status)

    return await answers.answer((key,), build)


async def test_a_second_read_is_found_not_built() -> None:
    answers = Answers(None)
    first = await _built(answers, "a", b"one")
    second = await _built(answers, "a", b"two")
    assert first == second == _kept(b"one")
    assert answers.built == 1


async def test_the_least_recently_read_goes_first_beyond_the_count() -> None:
    answers = Answers(None, entries=2)
    await _built(answers, "a", b"a")
    await _built(answers, "b", b"b")
    # Read again, so that b is now the oldest.
    await _built(answers, "a", b"a")
    await _built(answers, "c", b"c")
    assert len(answers) == 2
    await _built(answers, "a", b"a")
    assert answers.built == 3
    await _built(answers, "b", b"b")
    assert answers.built == 4


async def test_the_bytes_kept_stay_within_the_cap() -> None:
    answers = Answers(None, size=10)
    await _built(answers, "a", b"x" * 6)
    await _built(answers, "b", b"y" * 6)
    assert len(answers) == 1 and answers.bytes == 6
    # An answer larger than the whole cap is answered and not kept.
    await _built(answers, "c", b"z" * 11)
    assert len(answers) == 1 and answers.bytes == 6


async def test_an_answer_that_is_not_200_is_not_kept() -> None:
    answers = Answers(None)
    for status in (404, 422):
        await _built(answers, "a", b"no", status)
    assert len(answers) == 0 and answers.built == 2


async def test_readers_at_once_share_one_build() -> None:
    answers = Answers(None)
    release = asyncio.Event()

    async def build() -> Kept:
        await release.wait()
        return _kept(b"shared")

    readers = [asyncio.ensure_future(answers.answer(("a",), build)) for _ in range(8)]
    await asyncio.sleep(0)
    release.set()
    found = await asyncio.gather(*readers)
    assert found == [_kept(b"shared")] * 8
    assert answers.built == 1


async def test_a_reader_who_leaves_does_not_end_the_build_for_the_others() -> None:
    answers = Answers(None)
    release = asyncio.Event()

    async def build() -> Kept:
        await release.wait()
        return _kept(b"shared")

    first = asyncio.ensure_future(answers.answer(("a",), build))
    second = asyncio.ensure_future(answers.answer(("a",), build))
    await asyncio.sleep(0)
    first.cancel()
    release.set()
    assert await second == _kept(b"shared")
    assert answers.built == 1


async def test_a_failed_build_reaches_every_reader_and_is_not_kept() -> None:
    answers = Answers(None)

    async def build() -> Kept:
        raise ValueError("refused")

    with pytest.raises(ValueError, match="refused"):
        await answers.answer(("a",), build)
    assert len(answers) == 0
    assert await _built(answers, "a", b"later") == _kept(b"later")


async def test_closing_lets_every_answer_go() -> None:
    answers = Answers(None)
    await _built(answers, "a", b"a")
    answers.close()
    assert len(answers) == 0 and answers.bytes == 0


def test_no_file_means_no_number_and_nothing_remembered(tmp_path: Path) -> None:
    assert Versions(None).current() is None
    assert Versions(tmp_path / "missing" / "panoptes.db").current() is None


def test_another_connection_moves_the_number(tmp_path: Path) -> None:
    path = tmp_path / "panoptes.db"
    with closing(sqlite3.connect(path)) as writer, writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t (x INTEGER)")
    versions = Versions(path)
    before = versions.current()
    assert versions.current() == before
    with closing(sqlite3.connect(path)) as writer, writer:
        writer.execute("INSERT INTO t VALUES (1)")
    assert versions.current() != before
    versions.close()
