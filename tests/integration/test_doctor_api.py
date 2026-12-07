"""The doctor's checks as Settings shows them, from the snapshot the hub keeps."""

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from accounts import SECRET_KEY, Clock, Owner, sign_in
from panoptes.doctor import PROBE_EVERY_MS, PROBE_FAILED, Check, DoctorSnapshot

DOCTOR = "/api/doctor"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


class Probe:
    def __init__(self, checks: list[Check]) -> None:
        self.checks = checks
        self.runs = 0

    async def __call__(self, _now_ms: int) -> list[Check]:
        self.runs += 1
        return self.checks


async def test_the_checks_are_answered_in_the_doctors_order_with_when_they_were_made(
    signed_in: AsyncClient, app: FastAPI, clock: Clock
) -> None:
    probe = Probe(
        [
            Check("database", "ok", "At schema revision 0031."),
            Check("backups", "warn", "The newest copy is 3 days old.", "Check the nightly step."),
            Check("source alpha", "fail", "It cannot be reached.", "Open it on the Hosts page."),
        ]
    )
    app.state.doctor = DoctorSnapshot(probe)
    made_ms = clock.now_ms
    r = await signed_in.get(DOCTOR)
    assert r.status_code == 200
    assert r.json() == {
        "checked_ms": made_ms,
        "ok": False,
        "checks": [
            {
                "name": "database",
                "status": "ok",
                "summary": "At schema revision 0031.",
                "fix": None,
            },
            {
                "name": "backups",
                "status": "warn",
                "summary": "The newest copy is 3 days old.",
                "fix": "Check the nightly step.",
            },
            {
                "name": "source alpha",
                "status": "fail",
                "summary": "It cannot be reached.",
                "fix": "Open it on the Hosts page.",
            },
        ],
    }
    # The same snapshot until it is old enough to be made again, however often the page asks.
    clock.now_ms += PROBE_EVERY_MS - 1
    assert (await signed_in.get(DOCTOR)).json()["checked_ms"] == made_ms
    assert probe.runs == 1
    clock.now_ms += 1
    assert (await signed_in.get(DOCTOR)).json()["checked_ms"] == clock.now_ms
    assert probe.runs == 2


async def test_warnings_alone_are_ok(signed_in: AsyncClient, app: FastAPI) -> None:
    app.state.doctor = DoctorSnapshot(Probe([Check("backups", "warn", "None yet.")]))
    assert (await signed_in.get(DOCTOR)).json()["ok"] is True


async def test_checks_that_could_not_be_made_are_a_failed_check(
    signed_in: AsyncClient, app: FastAPI
) -> None:
    async def broken(_now_ms: int) -> list[Check]:
        raise RuntimeError("no")

    app.state.doctor = DoctorSnapshot(broken)
    body = (await signed_in.get(DOCTOR)).json()
    assert body["ok"] is False
    assert [check["name"] for check in body["checks"]] == [PROBE_FAILED.name]


async def test_the_hubs_own_checks_hold_no_secret(signed_in: AsyncClient) -> None:
    r = await signed_in.get(DOCTOR)
    assert r.status_code == 200
    body = r.json()
    assert {"data directory", "database", "secret key"} <= {c["name"] for c in body["checks"]}
    assert all(check["status"] in ("ok", "warn", "fail") for check in body["checks"])
    assert SECRET_KEY not in r.text


async def test_the_doctor_needs_a_session(account: Owner, client: AsyncClient) -> None:
    assert (await client.get(DOCTOR)).status_code == 401
