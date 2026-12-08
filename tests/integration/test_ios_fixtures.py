"""The answers the iOS app's tests decode are the ones the hub gives, so that a change to a result
model reaches the app's tests rather than passing them by."""

import ios_fixtures


async def test_the_ios_apps_fixtures_are_the_hubs_answers() -> None:
    found = await ios_fixtures.answers()
    assert set(found) == set(ios_fixtures.ASKED)
    assert ios_fixtures.stale(found) == [], (
        "Run uv run python scripts/ios_fixtures.py and the app's tests."
    )


def test_the_push_vector_is_the_hubs_seal() -> None:
    # The same from run to run, and as the app's tests hold it.
    assert ios_fixtures.push_vector() == ios_fixtures.push_vector()
    assert ios_fixtures.stale({"push_vector": ios_fixtures.push_vector()}) == [], (
        "Run uv run python scripts/ios_fixtures.py and the app's tests."
    )
