import asyncio
import fcntl
import json
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.b52_recovery import (
    B52_A2_SUPERVISOR_GRACE_SECONDS,
    B52_A2_SUPERVISOR_TIMEOUT_SECONDS,
    B52AbortedA2Recovery,
    B52InterruptedA2Recovery,
    supervise_process,
)


RUN_ID = "dc36296d-7c3d-45ad-82cd-2960d1353cff"
CHECKPOINT_HASH = "2d0ba67bbc633999f89c1fed52e6a0c88c18151b5cf94582040bb387d61ea480"
EXPECTED = {
    "mongo_container_id": "mongo-id",
    "writer_container_ids": {
        "writer": "writer-id",
        "restart_probe": "restart-probe-id",
    },
    "network_ids": {
        "writers": "writers-network",
        "control": "control-network",
        "offline": "offline-network",
        "external": "external-network",
    },
    "mongo_data_volume": "mongo-data",
    "mongo_configdb_volume": "configdb-volume",
    "writer_restart_policies": {
        "writer": "unless-stopped",
        "restart_probe": "unless-stopped",
    },
    "evidence_sha256": "a" * 64,
}


def _before_evidence():
    return {
        "verified": True,
        "simulated": False,
        "mongo_container_id": "mongo-id",
        "mongo_state": "running",
        "mongo_health": "healthy",
        "mongo_restart_policy": "no",
        "mongo_networks": ["offline"],
        "network_ids": EXPECTED["network_ids"],
        "mongo_mounts": {
            "/data/db": "mongo-data",
            "/data/configdb": "configdb-volume",
        },
        "writer_container_ids": EXPECTED["writer_container_ids"],
        "writer_states": {"writer": "exited", "restart_probe": "exited"},
        "writer_restart_policies": {"writer": "no", "restart_probe": "no"},
    }


def _after_evidence():
    return {
        "verified": True,
        "simulated": False,
        "initial_topology_verified": True,
        "same_resources": True,
        "same_volume": True,
        "mongo_container_id": "mongo-id",
        "mongo_state": "running",
        "mongo_health": "healthy",
        "mongo_restart_policy": "no",
        "mongo_networks": ["control", "writers"],
        "writer_container_ids": EXPECTED["writer_container_ids"],
        "writer_states": {"writer": "running", "restart_probe": "running"},
        "writer_restart_policies": {
            "writer": "unless-stopped",
            "restart_probe": "unless-stopped",
        },
        "pings": {
            "controller": "connected",
            "writer": "connected",
            "restart_probe": "connected",
        },
        "network_ids": EXPECTED["network_ids"],
        "mongo_mounts": {
            "/data/db": "mongo-data",
            "/data/configdb": "configdb-volume",
        },
    }


def _journal_fixture():
    return [
        {
            "sequence": 0,
            "run_id": RUN_ID,
            "event": "run_started",
            "phase": "preflight",
            "hash": "1" * 64,
        },
        {
            "sequence": 36,
            "run_id": RUN_ID,
            "event": "operation_started",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "hash": CHECKPOINT_HASH,
        },
    ]


FAILED_RUN_ID = "29dd02e9-9ab8-454c-beca-c666646ebaf8"
FAILED_START_HASH = "d3c6275f1e7c21e3a941359723d8a654f95b79e68cec399d61e2e546ce96dd3e"
FAILED_AMBIGUOUS_HASH = "ba3adbe3410ad1ac6f2d6bf76cae0c3971016c02f2eb0d18805de328955ad559"
FAILED_ABORT_HASH = "7f009f4ed7b8cb56db18a00cb457e036916716d6c71ffd973f447efae94181d3"
FAILED_CHECKPOINT = {
    "run_id": FAILED_RUN_ID,
    "sequence": 63,
    "hash": FAILED_START_HASH,
    "owner_pid": 861358,
    "terminal_sequence": 64,
    "terminal_hash": FAILED_AMBIGUOUS_HASH,
    "abort_sequence": 65,
    "abort_hash": FAILED_ABORT_HASH,
}


def _failed_run_journal():
    return [
        {
            "sequence": 42,
            "run_id": FAILED_RUN_ID,
            "event": "run_started",
            "phase": "preflight",
            "hash": "2" * 64,
        },
        {
            "sequence": 63,
            "run_id": FAILED_RUN_ID,
            "event": "operation_started",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "hash": FAILED_START_HASH,
        },
        {
            "sequence": 64,
            "run_id": FAILED_RUN_ID,
            "event": "operation_outcome_ambiguous",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "error_type": "IsolationError",
            "hash": FAILED_AMBIGUOUS_HASH,
        },
        {
            "sequence": 65,
            "run_id": FAILED_RUN_ID,
            "event": "run_aborted",
            "phase": "aborted",
            "hash": FAILED_ABORT_HASH,
        },
    ]


def _aborted_coordinator(lock_path, journal_path, records, *, process_exists=None):
    def read_journal(_path):
        return records

    def journal_factory(path):
        return _Journal(path, records)

    class FakeOperatorLock:
        def __init__(self, path):
            self.path = Path(path)
            self.owned = False

        def acquire(self):
            state = _read_lock_state(self.path.read_bytes())
            if state is None or state.get("state") != "released":
                raise RuntimeError("not released before recovery")
            self.owned = True
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {
                            "state": "active",
                            "owner_token": "recovery-owner",
                            "pid": os.getpid(),
                            "timestamp": "2026-12-03T15:00:00+00:00",
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

        def assert_owned(self):
            assert self.owned
            assert _read_lock_state(self.path.read_bytes())["state"] == "active"

        def bind_recovery_context(self, _journal_path, run_id):
            assert run_id == FAILED_RUN_ID

        def release(self):
            self.owned = False
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {
                            "state": "released",
                            "owner_token": None,
                            "pid": os.getpid(),
                            "timestamp": "2026-12-03T15:00:01+00:00",
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

        def retain_for_recovery(self):
            self.owned = False
            tail = records[-1]
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {
                            "state": "recovery_required",
                            "owner_token": None,
                            "pid": os.getpid(),
                            "timestamp": "2026-12-03T15:00:02+00:00",
                            "recovery_journal_path": str(Path(journal_path).resolve()),
                            "recovery_run_id": FAILED_RUN_ID,
                            "recovery_journal_sequence": tail["sequence"],
                            "recovery_journal_hash": tail["hash"],
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

    def recover_explicitly(path, journal, *, operator_confirmation):
        state = _read_lock_state(Path(path).read_bytes())
        assert state["state"] == "recovery_required"
        assert operator_confirmation == "LOCK_RECOVERY_CONFIRMATION"
        assert state["recovery_journal_sequence"] == records[-1]["sequence"]
        _Journal(Path(journal), records).append(
            FAILED_RUN_ID,
            "reconcile",
            "operator_lock_recovery_approved",
            lock_state="recovery_required",
            reviewed_through_sequence=records[-1]["sequence"],
        )
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "state": "released",
                        "owner_token": None,
                        "pid": os.getpid(),
                        "timestamp": "2026-12-03T15:00:03+00:00",
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )

    coordinator = B52AbortedA2Recovery(
        lock_path,
        journal_path,
        read_journal=read_journal,
        read_lock_state=_read_lock_state,
        journal_factory=journal_factory,
        recover_explicitly=recover_explicitly,
        operator_lock_factory=FakeOperatorLock,
        process_exists=process_exists or (lambda _pid: False),
        find_a2_processes=lambda: [],
        phase_reconcile="reconcile",
        lock_recovery_confirmation="LOCK_RECOVERY_CONFIRMATION",
    )
    return coordinator


def _write_released_lock(path, pid=861358):
    path.write_text(
        json.dumps(
            {
                "state": "released",
                "owner_token": None,
                "pid": pid,
                "timestamp": "2026-12-03T14:26:15+00:00",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )


def _write_active_lock(path, pid):
    path.write_text(
        json.dumps(
            {
                "state": "active",
                "owner_token": "stale-owner",
                "pid": pid,
                "timestamp": "2026-12-03T13:02:50+00:00",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )


def _read_lock_state(data):
    try:
        return json.loads(data.decode("utf-8").splitlines()[-1])
    except (ValueError, IndexError, UnicodeDecodeError):
        return None


class _Journal:
    def __init__(self, path, records):
        self.path = path
        self.records = records

    def append(self, run_id, phase, event, **fields):
        previous = self.records[-1]["hash"]
        sequence = max(record["sequence"] for record in self.records) + 1
        record = {
            "sequence": sequence,
            "run_id": run_id,
            "phase": getattr(phase, "value", phase),
            "event": event,
            "previous_hash": previous,
            "hash": f"{sequence:064x}",
            **fields,
        }
        self.records.append(record)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")


def _coordinator(
    lock_path, journal_path, records, *, process_exists=None, find_a2_processes=None
):
    def read_journal(_path):
        return records

    def journal_factory(path):
        return _Journal(path, records)

    recovered = []

    def recover_explicitly(path, journal, *, operator_confirmation):
        state = _read_lock_state(Path(path).read_bytes())
        assert state["state"] == "recovery_required"
        assert state["recovery_run_id"] == RUN_ID
        assert state["recovery_journal_sequence"] == records[-1]["sequence"]
        assert state["recovery_journal_hash"] == records[-1]["hash"]
        _Journal(Path(journal), records).append(
            RUN_ID,
            "reconcile",
            "operator_lock_recovery_approved",
            lock_state="recovery_required",
            reviewed_through_sequence=records[-1]["sequence"],
        )
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "state": "released",
                        "owner_token": None,
                        "pid": os.getpid(),
                        "timestamp": "2026-12-03T14:00:00+00:00",
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )
        recovered.append((path, journal, operator_confirmation))

    coordinator = B52InterruptedA2Recovery(
        lock_path,
        journal_path,
        read_journal=read_journal,
        read_lock_state=_read_lock_state,
        journal_factory=journal_factory,
        recover_explicitly=recover_explicitly,
        process_exists=process_exists or (lambda _pid: False),
        find_a2_processes=find_a2_processes or (lambda: []),
        lock_recovery_confirmation="LOCK_RECOVERY_CONFIRMATION",
    )
    return coordinator, recovered


def test_interrupted_recovery_binds_decision_to_checkpoint_and_keeps_lock_until_verified(
    tmp_path,
):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_active_lock(lock_path, 693233)
    records = _journal_fixture()
    coordinator, recovered = _coordinator(lock_path, journal_path, records)
    seen = {}

    async def inspect():
        return _before_evidence()

    async def restore(before):
        fd = os.open(lock_path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        seen["before"] = before
        return _after_evidence()

    result = asyncio.run(coordinator.execute(
        checkpoint={
            "run_id": RUN_ID,
            "sequence": 36,
            "hash": CHECKPOINT_HASH,
            "owner_pid": 693233,
        },
        expected=EXPECTED,
        operator_confirmation=B52InterruptedA2Recovery.RECOVERY_CONFIRMATION,
        inspect=inspect,
        restore=restore,
    ))

    assert result["topology_verified"] is True
    assert recovered
    assert any(
        record["event"] == "operation_outcome_ambiguous"
        and record.get("operation") == "recover_mongo"
        for record in records
    )
    assert not any(
        record["event"] == "operation_completed"
        and record.get("operation") == "recover_mongo"
        for record in records
    )
    assert records[-2]["event"] == "operator_infrastructure_recovery_completed"
    assert records[-1]["event"] == "operator_lock_recovery_approved"
    assert _read_lock_state(lock_path.read_bytes())["state"] == "released"


def test_interrupted_recovery_refuses_live_owner_or_checkpoint_mismatch_before_inspection(
    tmp_path,
):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_active_lock(lock_path, 693233)
    records = _journal_fixture()
    coordinator, recovered = _coordinator(
        lock_path, journal_path, records, process_exists=lambda _pid: True
    )
    inspected = []

    async def inspect():
        inspected.append(True)
        return _before_evidence()

    async def restore(_before):
        raise AssertionError("must not restore when the owner may still be live")

    with pytest.raises(RuntimeError, match="owner process is still present"):
        asyncio.run(coordinator.execute(
            checkpoint={
                "run_id": RUN_ID,
                "sequence": 36,
                "hash": CHECKPOINT_HASH,
                "owner_pid": 693233,
            },
            expected=EXPECTED,
            operator_confirmation=B52InterruptedA2Recovery.RECOVERY_CONFIRMATION,
            inspect=inspect,
            restore=restore,
        ))
    assert inspected == []
    assert recovered == []
    assert len(records) == 2


def test_interrupted_recovery_refuses_any_previous_a2_process(tmp_path):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_active_lock(lock_path, 693233)
    records = _journal_fixture()
    coordinator, recovered = _coordinator(
        lock_path,
        journal_path,
        records,
        find_a2_processes=lambda: [12345],
    )

    async def inspect():
        raise AssertionError("must not inspect Docker while a prior A2 is present")

    async def restore(_before):
        raise AssertionError("must not restore while a prior A2 is present")

    with pytest.raises(RuntimeError, match="a prior A2 process is still present"):
        asyncio.run(
            coordinator.execute(
                checkpoint={
                    "run_id": RUN_ID,
                    "sequence": 36,
                    "hash": CHECKPOINT_HASH,
                    "owner_pid": 693233,
                },
                expected=EXPECTED,
                operator_confirmation=B52InterruptedA2Recovery.RECOVERY_CONFIRMATION,
                inspect=inspect,
                restore=restore,
            )
        )
    assert recovered == []
    assert len(records) == 2
    assert _read_lock_state(lock_path.read_bytes())["state"] == "active"


def test_interrupted_recovery_failure_never_resolves_the_lock(tmp_path):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_active_lock(lock_path, 693233)
    records = _journal_fixture()
    coordinator, recovered = _coordinator(lock_path, journal_path, records)

    async def inspect():
        return _before_evidence()

    async def restore(_before):
        raise TimeoutError("simulated recovery interruption")

    with pytest.raises(TimeoutError, match="simulated recovery interruption"):
        asyncio.run(coordinator.execute(
            checkpoint={
                "run_id": RUN_ID,
                "sequence": 36,
                "hash": CHECKPOINT_HASH,
                "owner_pid": 693233,
            },
            expected=EXPECTED,
            operator_confirmation=B52InterruptedA2Recovery.RECOVERY_CONFIRMATION,
            inspect=inspect,
            restore=restore,
        ))
    assert recovered == []
    assert _read_lock_state(lock_path.read_bytes())["state"] == "active"
    assert any(
        record["event"] == "operator_infrastructure_recovery_failed"
        for record in records
    )


def test_aborted_a2_recovery_binds_terminal_ambiguity_and_holds_reacquired_lock(
    tmp_path,
):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_released_lock(lock_path)
    records = _failed_run_journal()
    coordinator = _aborted_coordinator(lock_path, journal_path, records)
    expected = {**EXPECTED, "evidence_sha256": "b" * 64}

    async def inspect():
        assert _read_lock_state(lock_path.read_bytes())["state"] == "active"
        return _before_evidence()

    async def restore(_before):
        assert _read_lock_state(lock_path.read_bytes())["state"] == "active"
        return _after_evidence()

    result = asyncio.run(
        coordinator.execute_after_abort(
            checkpoint=FAILED_CHECKPOINT,
            expected=expected,
            operator_confirmation=B52AbortedA2Recovery.RECOVERY_CONFIRMATION,
            inspect=inspect,
            restore=restore,
        )
    )

    assert result["topology_verified"] is True
    assert result["recover_mongo_outcome"] == "ambiguous_not_successful"
    assert _read_lock_state(lock_path.read_bytes())["state"] == "released"
    assert sum(
        record["event"] == "operation_outcome_ambiguous"
        and record.get("operation") == "recover_mongo"
        for record in records
    ) == 1
    assert not any(
        record["event"] == "operation_completed"
        and record.get("operation") == "recover_mongo"
        for record in records
    )
    assert any(
        record["event"] == "operator_infrastructure_recovery_completed"
        and record.get("interrupted_sequence") == 63
        and record.get("interrupted_hash") == FAILED_START_HASH
        for record in records
    )
    assert records[-1]["event"] == "operator_lock_recovery_approved"


def test_aborted_a2_recovery_failure_retains_recovery_required_lock(tmp_path):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_released_lock(lock_path)
    records = _failed_run_journal()
    coordinator = _aborted_coordinator(lock_path, journal_path, records)
    expected = {**EXPECTED, "evidence_sha256": "b" * 64}

    async def inspect():
        return _before_evidence()

    async def restore(_before):
        raise TimeoutError("simulated topology restoration failure")

    with pytest.raises(TimeoutError, match="simulated topology restoration failure"):
        asyncio.run(
            coordinator.execute_after_abort(
                checkpoint=FAILED_CHECKPOINT,
                expected=expected,
                operator_confirmation=B52AbortedA2Recovery.RECOVERY_CONFIRMATION,
                inspect=inspect,
                restore=restore,
            )
        )

    assert _read_lock_state(lock_path.read_bytes())["state"] == "recovery_required"
    assert any(
        record["event"] == "operator_infrastructure_recovery_failed"
        for record in records
    )
    assert not any(
        record["event"] == "operator_lock_recovery_approved"
        for record in records
    )


def test_aborted_a2_recovery_rejects_live_owner_or_changed_journal_before_lock(
    tmp_path,
):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_released_lock(lock_path)
    records = _failed_run_journal()
    coordinator = _aborted_coordinator(
        lock_path,
        journal_path,
        records,
        process_exists=lambda pid: pid == FAILED_CHECKPOINT["owner_pid"],
    )
    expected = {**EXPECTED, "evidence_sha256": "b" * 64}
    inspected = []

    async def inspect():
        inspected.append(True)
        return _before_evidence()

    async def restore(_before):
        raise AssertionError("must not restore with the previous owner still present")

    with pytest.raises(RuntimeError, match="previous A2 process is still present"):
        asyncio.run(
            coordinator.execute_after_abort(
                checkpoint=FAILED_CHECKPOINT,
                expected=expected,
                operator_confirmation=B52AbortedA2Recovery.RECOVERY_CONFIRMATION,
                inspect=inspect,
                restore=restore,
            )
        )
    assert inspected == []
    assert _read_lock_state(lock_path.read_bytes())["state"] == "released"

    _write_released_lock(lock_path)
    changed = _failed_run_journal()
    changed[-1]["hash"] = "f" * 64
    coordinator = _aborted_coordinator(
        lock_path, journal_path, changed, process_exists=lambda _pid: False
    )
    with pytest.raises(RuntimeError, match="terminal abort checkpoint"):
        asyncio.run(
            coordinator.execute_after_abort(
                checkpoint=FAILED_CHECKPOINT,
                expected=expected,
                operator_confirmation=B52AbortedA2Recovery.RECOVERY_CONFIRMATION,
                inspect=inspect,
                restore=restore,
            )
        )
    assert inspected == []
    assert _read_lock_state(lock_path.read_bytes())["state"] == "recovery_required"


def test_recovery_requires_all_three_read_only_pings_and_exact_resource_identity(
    tmp_path,
):
    lock_path = tmp_path / "operator.lock"
    journal_path = tmp_path / "journal.jsonl"
    _write_active_lock(lock_path, 693233)
    records = _journal_fixture()
    coordinator, recovered = _coordinator(lock_path, journal_path, records)

    async def inspect():
        return _before_evidence()

    async def restore(_before):
        evidence = _after_evidence()
        evidence["pings"]["restart_probe"] = "timeout"
        return evidence

    with pytest.raises(RuntimeError, match="recovery topology evidence"):
        asyncio.run(coordinator.execute(
            checkpoint={
                "run_id": RUN_ID,
                "sequence": 36,
                "hash": CHECKPOINT_HASH,
                "owner_pid": 693233,
            },
            expected=EXPECTED,
            operator_confirmation=B52InterruptedA2Recovery.RECOVERY_CONFIRMATION,
            inspect=inspect,
            restore=restore,
        ))
    assert recovered == []
    assert _read_lock_state(lock_path.read_bytes())["state"] == "active"


def test_supervisor_allows_cleanup_after_sigint_before_sigkill(monkeypatch):
    calls = []

    class Process:
        pid = 456

        def __init__(self):
            self.waits = 0

        def poll(self):
            return None

        def wait(self, timeout):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("a2", timeout)
            return 130

    process = Process()
    monkeypatch.setattr(
        "scripts.b52_recovery.subprocess.Popen", lambda *_a, **_k: process
    )
    monkeypatch.setattr(
        "scripts.b52_recovery.os.killpg", lambda pid, sig: calls.append((pid, sig))
    )

    result = supervise_process(["python", "a2.py"], timeout_seconds=3, grace_seconds=2)

    assert result.timed_out is True
    assert calls == [(456, signal.SIGINT)]
    assert process.waits == 2


def test_supervisor_hard_kills_only_after_sigint_grace_expires(monkeypatch):
    calls = []

    class Process:
        pid = 789

        def __init__(self):
            self.waits = 0

        def poll(self):
            return None

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits <= 2:
                raise subprocess.TimeoutExpired("a2", timeout)
            return -signal.SIGKILL

    process = Process()
    monkeypatch.setattr(
        "scripts.b52_recovery.subprocess.Popen", lambda *_a, **_k: process
    )
    monkeypatch.setattr(
        "scripts.b52_recovery.os.killpg", lambda pid, sig: calls.append((pid, sig))
    )

    result = supervise_process(["python", "a2.py"], timeout_seconds=3, grace_seconds=2)

    assert result.timed_out is True
    assert calls == [(789, signal.SIGINT), (789, signal.SIGKILL)]


def test_external_supervisor_budget_exceeds_controller_and_window_budgets():
    assert B52_A2_SUPERVISOR_TIMEOUT_SECONDS == 2400.0
    assert B52_A2_SUPERVISOR_TIMEOUT_SECONDS > 2 * 900
    assert B52_A2_SUPERVISOR_GRACE_SECONDS == 60.0
