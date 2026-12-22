"""Tests for job mode, run inside the test process.

The job store, and the request handler where a test must change what the store
does, are tested here. The rest of job mode is tested through the API in
test/test_services.py.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, update

from database.enums import JobStatus
from database.models import Job
from services.ryhti_client.ryhti_client.jobs import (
    JOB_FAILED_ERROR,
    JobNotStartedError,
    JobState,
    JobStore,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from sqlalchemy.orm import Session

    from services.tenants_helper import SignedIn

# The job time limit, the same as Terraform sets in AWS.
TIME_LIMIT = timedelta(seconds=900)

REQUEST = {"action": "get_plan", "plan_uuid": "0b3c1e58-5d3e-4f4a-9b0e-6f7d2a1c9e11"}

# What the action runner returns for REQUEST.
RESPONSE = {
    "statusCode": 404,
    "body": {"title": "Plan not found.", "details": None, "ryhti_response": None},
}


@pytest.fixture
def store(dba_connection_string: str) -> JobStore:
    return JobStore(dba_connection_string, TIME_LIMIT)


def leave_queued(job_id: str) -> None:
    """A starter that does not start the job, so that the test can run it."""


def respond(request: dict[str, Any]) -> dict[str, Any]:
    """An action runner that responds like the action would."""
    return RESPONSE


def crash(request: dict[str, Any]) -> dict[str, Any]:
    """An action runner that crashes."""
    raise RuntimeError("Lost the database connection.")


def make_older(session: Session, job_id: str, age: timedelta) -> None:
    """Move the creation of the job age into the past."""
    session.execute(
        update(Job).where(Job.id == job_id).values(created_at=func.now() - age)
    )
    session.commit()


def test_job_that_is_not_queued_is_not_run(store: JobStore) -> None:
    """A second delivery of the same worker event leaves the job as it is."""
    job_id = store.submit(REQUEST, leave_queued)
    store.run(job_id, respond)
    second_run: list[dict[str, Any]] = []

    def record(request: dict[str, Any]) -> dict[str, Any]:
        second_run.append(request)
        return {"statusCode": 200, "body": {}}

    store.run(job_id, record)

    assert second_run == []
    assert store.get(job_id) == JobState(
        job_id=job_id, status=JobStatus.DONE, result=RESPONSE, error=None
    )


def test_job_past_the_time_limit_is_not_run(store: JobStore, session: Session) -> None:
    """A late worker event cannot run a job that get_job already shows as failed."""
    job_id = store.submit(REQUEST, leave_queued)
    make_older(session, job_id, TIME_LIMIT + timedelta(minutes=1))
    late_run: list[dict[str, Any]] = []

    def record(request: dict[str, Any]) -> dict[str, Any]:
        late_run.append(request)
        return RESPONSE

    store.run(job_id, record)

    assert late_run == []
    assert store.get(job_id) == JobState(
        job_id=job_id, status=JobStatus.FAILED, result=None, error=JOB_FAILED_ERROR
    )


def test_job_whose_action_raises_fails(store: JobStore) -> None:
    """A crash is stored as failed with the generic error, not the exception."""
    job_id = store.submit(REQUEST, leave_queued)

    store.run(job_id, crash)

    assert store.get(job_id) == JobState(
        job_id=job_id, status=JobStatus.FAILED, result=None, error=JOB_FAILED_ERROR
    )


# The line starts with "arho_timing job_id=", so the Logs Insights queries that
# filter on "arho_timing action=" or "arho_timing step=" do not match it.
JOB_TIMING_LINE = re.compile(
    r"arho_timing job_id=(?P<job_id>\S+) action=(?P<action>\S+) "
    r"wait_ms=(?P<wait_ms>\d+) duration_ms=(?P<duration_ms>\d+)"
)


@pytest.mark.parametrize("run_action", [respond, crash])
def test_job_run_logs_its_wait_and_run_time(
    store: JobStore,
    session: Session,
    caplog: pytest.LogCaptureFixture,
    run_action: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    """Every job run, done or failed, logs one timing line with its job_id."""
    job_id = store.submit(REQUEST, leave_queued)
    # The job has waited three seconds for its worker.
    make_older(session, job_id, timedelta(seconds=3))

    with caplog.at_level(logging.INFO):
        store.run(job_id, run_action)

    timing_lines = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("arho_timing")
    ]
    assert len(timing_lines) == 1
    line = JOB_TIMING_LINE.fullmatch(timing_lines[0])
    assert line is not None, timing_lines[0]
    assert line["job_id"] == job_id
    assert line["action"] == "get_plan"
    assert 3000 <= int(line["wait_ms"]) < 60000


def handle(
    app: ModuleType, request: dict[str, Any], signed_in: SignedIn
) -> dict[str, Any]:
    """Run a request through the handler of the endpoint."""
    return app.handle_request(json.dumps(request).encode(), signed_in)


class RefusingStore:
    """A job store that stores the job but cannot start it."""

    def submit(self, request: dict[str, Any], start: Callable[[str], None]) -> str:
        raise JobNotStartedError("0b3c1e58-5d3e-4f4a-9b0e-6f7d2a1c9e11")


def test_submit_answers_502_when_the_job_cannot_be_started(
    app: ModuleType, dba_signed_in: SignedIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caller is told at once, instead of polling a job that never runs."""
    monkeypatch.setattr(app, "job_store", lambda _signed_in: RefusingStore())

    response = handle(app, {**REQUEST, "run_as_job": True}, dba_signed_in)

    assert response == {
        "statusCode": 502,
        "body": {
            "title": "Job could not be started.",
            "details": {
                "error": "The job could not be started. Please try again later."
            },
            "ryhti_response": None,
        },
    }


# The per-request line that the per-action duration query reads.
INVOCATION_TIMING_LINE = re.compile(
    r"arho_timing action=(?P<action>\S+) duration_ms=(?P<duration_ms>\d+)"
)


def logged_actions(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the action names of the per-request timing lines, in order."""
    return [
        line["action"]
        for record in caplog.records
        if (line := INVOCATION_TIMING_LINE.fullmatch(record.getMessage()))
    ]


def test_submit_and_call_without_the_flag_log_separate_actions(
    app: ModuleType, dba_signed_in: SignedIn, caplog: pytest.LogCaptureFixture
) -> None:
    """The per-action duration query shows submits and calls without the job flag
    as separate rows. The job's own run has its job timing line (see above).
    """
    with caplog.at_level(logging.INFO):
        handle(app, {**REQUEST, "run_as_job": True}, dba_signed_in)
        handle(app, REQUEST, dba_signed_in)

    assert logged_actions(caplog) == ["submit:get_plan", "get_plan"]


def test_get_job_ignores_the_job_flag_in_its_timing_line(
    app: ModuleType, dba_signed_in: SignedIn, caplog: pytest.LogCaptureFixture
) -> None:
    """A poll is no submit, even when the client sends the flag on every request."""
    poll = {
        "action": "get_job",
        "job_id": "8d0bd5a4-6a4f-4f0e-9a5e-0d1c7b0c5b9e",
        "run_as_job": True,
    }

    with caplog.at_level(logging.INFO):
        handle(app, poll, dba_signed_in)

    assert logged_actions(caplog) == ["get_job"]
