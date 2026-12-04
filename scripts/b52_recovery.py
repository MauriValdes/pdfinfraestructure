"""Explicit, append-only recovery helpers for interrupted B5.2 A2 runs."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


B52_A2_SUPERVISOR_TIMEOUT_SECONDS = 2400.0
B52_A2_SUPERVISOR_GRACE_SECONDS = 60.0


@dataclass(frozen=True)
class SupervisorResult:
    returncode: int
    timed_out: bool


def supervise_process(
    command: list[str],
    *,
    timeout_seconds: float = B52_A2_SUPERVISOR_TIMEOUT_SECONDS,
    grace_seconds: float = B52_A2_SUPERVISOR_GRACE_SECONDS,
    popen: Callable | None = None,
    kill_process_group: Callable | None = None,
) -> SupervisorResult:
    """Bound a process and give SIGINT a grace period before SIGKILL."""
    if (
        not command
        or any(not isinstance(part, str) or not part for part in command)
        or timeout_seconds <= 0
        or grace_seconds <= 0
    ):
        raise ValueError("supervisor command and finite positive deadlines are required")

    process = (popen or subprocess.Popen)(command, start_new_session=True)
    signal_group = kill_process_group or os.killpg

    def interrupt_then_kill() -> int:
        if process.poll() is not None:
            return process.returncode
        signal_group(process.pid, signal.SIGINT)
        try:
            return process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            signal_group(process.pid, signal.SIGKILL)
            return process.wait()

    previous_handlers = {}

    def forward_parent_signal(signum, _frame):
        interrupt_then_kill()
        raise SystemExit(128 + signum)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(
                signum, forward_parent_signal
            )
        try:
            return SupervisorResult(
                returncode=process.wait(timeout=timeout_seconds),
                timed_out=False,
            )
        except subprocess.TimeoutExpired:
            return SupervisorResult(
                returncode=interrupt_then_kill(),
                timed_out=True,
            )
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


class B52InterruptedA2Recovery:
    """Reconcile one stale A2 lock only after verified topology restoration.

    The journal's unfinished ``recover_mongo`` is durably resolved as
    ambiguous. The original record is never rewritten or upgraded to success.
    The OS advisory lock remains held across the read-only gate and Docker
    recovery; the lock-history marker changes to recovery_required before the
    existing explicit lock-recovery API is allowed to release it.
    """

    RECOVERY_CONFIRMATION = "I_APPROVE_B52_A2_INTERRUPTED_RUN_RECOVERY"
    _LOCK_HISTORY_LIMIT = 1024 * 1024

    def __init__(
        self,
        lock_path: str | Path,
        journal_path: str | Path,
        *,
        read_journal,
        read_lock_state,
        journal_factory,
        recover_explicitly,
        process_exists: Callable[[int], bool] | None = None,
        find_a2_processes: Callable[[], list[int]] | None = None,
        phase_mongo_recovered="mongo_recovered",
        phase_aborted="aborted",
        phase_reconcile="reconcile",
        lock_recovery_confirmation: str,
    ):
        self.lock_path = Path(lock_path).resolve()
        self.journal_path = Path(journal_path).resolve()
        self.read_journal = read_journal
        self.read_lock_state = read_lock_state
        self.journal_factory = journal_factory
        self.recover_explicitly = recover_explicitly
        self.process_exists = process_exists or self._process_exists
        self.find_a2_processes = find_a2_processes or self._find_a2_processes
        self.phase_mongo_recovered = phase_mongo_recovered
        self.phase_aborted = phase_aborted
        self.phase_reconcile = phase_reconcile
        self.lock_recovery_confirmation = lock_recovery_confirmation

    @staticmethod
    def _process_exists(pid: int) -> bool:
        return Path(f"/proc/{pid}").exists()

    @staticmethod
    def _find_a2_processes() -> list[int]:
        needles = (
            b"run-a2-approval-gated.py",
            b"run-a2.py",
            b"run_offline_reconciliation_administration",
            b"offline_runtime",
            b"offline_admin.py",
            b"stage6_b5_lab.py",
        )
        found = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            try:
                command = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            if any(needle in command for needle in needles):
                found.append(int(entry.name))
        return sorted(found)

    async def execute(
        self,
        *,
        checkpoint: dict,
        expected: dict,
        operator_confirmation: str,
        inspect: Callable,
        restore: Callable,
    ) -> dict:
        if operator_confirmation != self.RECOVERY_CONFIRMATION:
            raise PermissionError("explicit B5.2 interrupted-run recovery approval required")
        self._validate_checkpoint_shape(checkpoint, expected)
        if not callable(inspect) or not callable(restore):
            raise TypeError("read-only inspection and explicit restore callbacks are required")

        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.lock_path, flags)
        identity = self._file_identity(os.fstat(fd))
        recovery_checkpoint = None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = self.read_lock_state(
                os.pread(fd, self._LOCK_HISTORY_LIMIT + 1, 0)
            )
            if (
                not isinstance(state, dict)
                or state.get("state") != "active"
                or state.get("pid") != checkpoint["owner_pid"]
            ):
                raise RuntimeError("stale active lock does not match the reviewed run")
            if self.process_exists(checkpoint["owner_pid"]):
                raise RuntimeError("lock owner process is still present")
            active_runs = self.find_a2_processes()
            if active_runs:
                raise RuntimeError("a prior A2 process is still present")

            records = self.read_journal(self.journal_path)
            self._validate_interrupted_record(records, checkpoint)
            before = self._require_before_evidence(await inspect(), expected)
            journal = self.journal_factory(self.journal_path)
            journal.append(
                checkpoint["run_id"],
                self.phase_reconcile,
                "operator_infrastructure_recovery_started",
                interrupted_sequence=checkpoint["sequence"],
                interrupted_hash=checkpoint["hash"],
                evidence_sha256=expected.get("evidence_sha256"),
                decision="restore_initial_topology",
                pre_recovery_evidence=before,
            )
            try:
                after = self._require_after_evidence(await restore(before), expected)
            except BaseException as error:
                journal.append(
                    checkpoint["run_id"],
                    self.phase_reconcile,
                    "operator_infrastructure_recovery_failed",
                    interrupted_sequence=checkpoint["sequence"],
                    interrupted_hash=checkpoint["hash"],
                    evidence_sha256=expected.get("evidence_sha256"),
                    error_type=type(error).__name__,
                )
                raise

            journal.append(
                checkpoint["run_id"],
                self.phase_mongo_recovered,
                "operation_outcome_ambiguous",
                operation="recover_mongo",
                error_type="InterruptedProcess",
                interrupted_sequence=checkpoint["sequence"],
                interrupted_hash=checkpoint["hash"],
                operator_recovery="initial_topology_restored",
            )
            journal.append(
                checkpoint["run_id"],
                self.phase_aborted,
                "run_aborted",
                reason="interrupted recover_mongo was reconciled as ambiguous",
                safe_to_mutate=False,
            )
            journal.append(
                checkpoint["run_id"],
                self.phase_reconcile,
                "operator_infrastructure_recovery_completed",
                interrupted_sequence=checkpoint["sequence"],
                interrupted_hash=checkpoint["hash"],
                evidence_sha256=expected.get("evidence_sha256"),
                pre_recovery_evidence=before,
                post_recovery_evidence=after,
            )
            final_records = self.read_journal(self.journal_path)
            tail = final_records[-1]
            if tail.get("run_id") != checkpoint["run_id"]:
                raise RuntimeError("recovery journal tail changed to another run")
            recovery_checkpoint = {
                "recovery_journal_path": str(self.journal_path),
                "recovery_run_id": checkpoint["run_id"],
                "recovery_journal_sequence": tail["sequence"],
                "recovery_journal_hash": tail["hash"],
            }
            self._append_recovery_required(fd, identity, recovery_checkpoint)
            state = self.read_lock_state(
                os.pread(fd, self._LOCK_HISTORY_LIMIT + 1, 0)
            )
            if any(state.get(key) != value for key, value in recovery_checkpoint.items()):
                raise RuntimeError("recovery lock checkpoint did not persist exactly")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # recovery_required blocks new acquisitions after the advisory lock is
        # dropped. The existing API re-locks, rechecks quiescence/checkpoint,
        # appends its approval decision, then marks the lock released.
        self.recover_explicitly(
            self.lock_path,
            self.journal_path,
            operator_confirmation=self.lock_recovery_confirmation,
        )
        released = self.read_lock_state(self.lock_path.read_bytes())
        if not isinstance(released, dict) or released.get("state") != "released":
            raise RuntimeError("explicit lock recovery did not produce released state")
        return {
            "topology_verified": True,
            "journal_checkpoint": recovery_checkpoint,
            "lock_state": "released",
            "recover_mongo_outcome": "ambiguous_not_successful",
        }

    @staticmethod
    def _file_identity(stat_result):
        return stat_result.st_dev, stat_result.st_ino

    @staticmethod
    def _validate_checkpoint_shape(checkpoint, expected):
        if (
            not isinstance(checkpoint, dict)
            or not isinstance(checkpoint.get("run_id"), str)
            or type(checkpoint.get("sequence")) is not int
            or checkpoint["sequence"] < 0
            or not isinstance(checkpoint.get("hash"), str)
            or len(checkpoint["hash"]) != 64
            or type(checkpoint.get("owner_pid")) is not int
            or checkpoint["owner_pid"] <= 0
            or not isinstance(expected, dict)
            or not isinstance(expected.get("evidence_sha256"), str)
            or len(expected["evidence_sha256"]) != 64
        ):
            raise ValueError(
                "run checkpoint and evidence-bound resource fingerprints are incomplete"
            )

    @staticmethod
    def _validate_interrupted_record(records, checkpoint):
        record = next(
            (
                item for item in records
                if item.get("sequence") == checkpoint["sequence"]
            ),
            None,
        )
        if (
            record is None
            or record.get("run_id") != checkpoint["run_id"]
            or record.get("hash") != checkpoint["hash"]
            or record.get("event") != "operation_started"
            or record.get("operation") != "recover_mongo"
            or record.get("phase") != "mongo_recovered"
        ):
            raise RuntimeError("journal checkpoint is not the reviewed recover_mongo start")
        terminal = any(
            item.get("run_id") == checkpoint["run_id"]
            and item.get("phase") == record["phase"]
            and item.get("operation") == "recover_mongo"
            and item.get("event") in {"operation_completed", "operation_outcome_ambiguous"}
            and item.get("sequence", -1) > checkpoint["sequence"]
            for item in records
        )
        if terminal:
            raise RuntimeError("recover_mongo checkpoint already has a terminal event")
        run_records = [
            item for item in records if item.get("run_id") == checkpoint["run_id"]
        ]
        if any(
            item.get("event") in {
                "offline_inventory_completed",
                "candidate_approval_granted",
                "candidate_action_result",
                "candidate_operation_result",
            }
            for item in run_records
        ):
            raise RuntimeError("interrupted A2 run contains inventory or candidate activity")

    @staticmethod
    def _require_before_evidence(evidence, expected):
        if not isinstance(evidence, dict) or evidence.get("verified") is not True:
            raise RuntimeError("recovery topology evidence is not verified")
        required = {
            "simulated": False,
            "mongo_container_id": expected.get("mongo_container_id"),
            "mongo_state": "running",
            "mongo_health": "healthy",
            "mongo_restart_policy": "no",
            "mongo_networks": ["offline"],
            "network_ids": expected.get("network_ids"),
            "mongo_mounts": {
                "/data/db": expected.get("mongo_data_volume"),
                "/data/configdb": expected.get("mongo_configdb_volume"),
            },
            "writer_container_ids": expected.get("writer_container_ids"),
            "writer_states": {"writer": "exited", "restart_probe": "exited"},
            "writer_restart_policies": {"writer": "no", "restart_probe": "no"},
        }
        if any(evidence.get(key) != value for key, value in required.items()):
            raise RuntimeError("recovery topology evidence does not match the reviewed baseline")
        return evidence

    @staticmethod
    def _require_after_evidence(evidence, expected):
        if not isinstance(evidence, dict) or evidence.get("verified") is not True:
            raise RuntimeError("recovery topology evidence is not verified")
        required = {
            "simulated": False,
            "initial_topology_verified": True,
            "same_resources": True,
            "same_volume": True,
            "mongo_container_id": expected.get("mongo_container_id"),
            "mongo_state": "running",
            "mongo_health": "healthy",
            "mongo_restart_policy": "no",
            "mongo_networks": ["control", "writers"],
            "writer_container_ids": expected.get("writer_container_ids"),
            "writer_states": {"writer": "running", "restart_probe": "running"},
            "writer_restart_policies": expected.get("writer_restart_policies"),
            "pings": {
                "controller": "connected",
                "writer": "connected",
                "restart_probe": "connected",
            },
            "network_ids": expected.get("network_ids"),
            "mongo_mounts": {
                "/data/db": expected.get("mongo_data_volume"),
                "/data/configdb": expected.get("mongo_configdb_volume"),
            },
        }
        if any(evidence.get(key) != value for key, value in required.items()):
            raise RuntimeError("recovery topology evidence is incomplete or mismatched")
        return evidence

    def _append_recovery_required(self, fd, identity, checkpoint):
        if self._file_identity(os.fstat(fd)) != identity:
            raise RuntimeError("operator lock file identity changed during recovery")
        record = {
            "state": "recovery_required",
            "owner_token": None,
            "pid": os.getpid(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **checkpoint,
        }
        encoded = (
            json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_END)
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write while checkpointing operator lock")
            view = view[written:]
        os.fsync(fd)


class B52AbortedA2Recovery(B52InterruptedA2Recovery):
    """Recover infrastructure after a fresh A2 run ended ambiguously.

    Unlike an interrupted stale-active lock, this case starts from the
    released lock history written by OfflineMaintenance. It reacquires the
    standard operator lock before inspection/restoration, accepts only a
    reviewed terminal ambiguity in ``recover_mongo`` or
    ``inspect_connections`` plus ``run_aborted``, and never retries it.
    """

    RECOVERY_CONFIRMATION = "I_APPROVE_B52_ABORTED_A2_TOPOLOGY_RECOVERY"

    def __init__(self, *args, operator_lock_factory, **kwargs):
        super().__init__(*args, **kwargs)
        self.operator_lock_factory = operator_lock_factory

    async def execute_after_abort(
        self,
        *,
        checkpoint: dict,
        expected: dict,
        operator_confirmation: str,
        inspect: Callable,
        restore: Callable,
    ) -> dict:
        if operator_confirmation != self.RECOVERY_CONFIRMATION:
            raise PermissionError("explicit aborted-A2 recovery approval required")
        self._validate_checkpoint_shape(checkpoint, expected)
        if not callable(inspect) or not callable(restore):
            raise TypeError("read-only inspection and explicit restore callbacks are required")

        prior_lock = self.read_lock_state(self.lock_path.read_bytes())
        if (
            not isinstance(prior_lock, dict)
            or prior_lock.get("state") != "released"
            or prior_lock.get("pid") != checkpoint["owner_pid"]
        ):
            raise RuntimeError("released lock does not match the reviewed aborted A2")
        if self.process_exists(checkpoint["owner_pid"]):
            raise RuntimeError("previous A2 process is still present")
        active_runs = self.find_a2_processes()
        if active_runs:
            raise RuntimeError("a prior A2 process is still present")

        lock = self.operator_lock_factory(self.lock_path)
        owned = False
        retained = False
        recovery_checkpoint = None
        try:
            lock.acquire()
            owned = True
            lock.assert_owned()
            lock.bind_recovery_context(self.journal_path, checkpoint["run_id"])

            records = self.read_journal(self.journal_path)
            self._validate_aborted_checkpoint(records, checkpoint)
            before = self._require_before_evidence(await inspect(), expected)
            journal = self.journal_factory(self.journal_path)
            journal.append(
                checkpoint["run_id"],
                self.phase_reconcile,
                "operator_infrastructure_recovery_started",
                interrupted_sequence=checkpoint["sequence"],
                interrupted_hash=checkpoint["hash"],
                terminal_sequence=checkpoint["terminal_sequence"],
                terminal_hash=checkpoint["terminal_hash"],
                evidence_sha256=expected["evidence_sha256"],
                decision="restore_initial_topology_without_retry",
                pre_recovery_evidence=before,
            )
            try:
                after = self._require_after_evidence(await restore(before), expected)
            except BaseException as error:
                journal.append(
                    checkpoint["run_id"],
                    self.phase_reconcile,
                    "operator_infrastructure_recovery_failed",
                    interrupted_sequence=checkpoint["sequence"],
                    interrupted_hash=checkpoint["hash"],
                    terminal_sequence=checkpoint["terminal_sequence"],
                    terminal_hash=checkpoint["terminal_hash"],
                    evidence_sha256=expected["evidence_sha256"],
                    error_type=type(error).__name__,
                )
                lock.retain_for_recovery()
                retained = True
                owned = False
                raise

            journal.append(
                checkpoint["run_id"],
                self.phase_reconcile,
                "operator_infrastructure_recovery_completed",
                interrupted_sequence=checkpoint["sequence"],
                interrupted_hash=checkpoint["hash"],
                terminal_sequence=checkpoint["terminal_sequence"],
                terminal_hash=checkpoint["terminal_hash"],
                evidence_sha256=expected["evidence_sha256"],
                pre_recovery_evidence=before,
                post_recovery_evidence=after,
            )
            final_records = self.read_journal(self.journal_path)
            tail = final_records[-1]
            if tail.get("run_id") != checkpoint["run_id"]:
                raise RuntimeError("recovery journal tail changed to another run")
            recovery_checkpoint = {
                "recovery_journal_path": str(self.journal_path),
                "recovery_run_id": checkpoint["run_id"],
                "recovery_journal_sequence": tail["sequence"],
                "recovery_journal_hash": tail["hash"],
            }
            lock.retain_for_recovery()
            retained = True
            owned = False
        except BaseException:
            if owned and not retained:
                lock.retain_for_recovery()
                retained = True
            raise

        self.recover_explicitly(
            self.lock_path,
            self.journal_path,
            operator_confirmation=self.lock_recovery_confirmation,
        )
        released = self.read_lock_state(self.lock_path.read_bytes())
        if not isinstance(released, dict) or released.get("state") != "released":
            raise RuntimeError("explicit lock recovery did not produce released state")
        return {
            "topology_verified": True,
            "journal_checkpoint": recovery_checkpoint,
            "lock_state": "released",
            "interrupted_operation": checkpoint.get("operation", "recover_mongo"),
            "recover_mongo_outcome": (
                "ambiguous_not_successful"
                if checkpoint.get("operation", "recover_mongo") == "recover_mongo"
                else "completed"
            ),
        }

    @staticmethod
    def _validate_aborted_checkpoint(records, checkpoint):
        started = next(
            (
                item for item in records
                if item.get("sequence") == checkpoint["sequence"]
            ),
            None,
        )
        terminal = next(
            (
                item for item in records
                if item.get("sequence") == checkpoint["terminal_sequence"]
            ),
            None,
        )
        aborted = next(
            (
                item for item in records
                if item.get("sequence") == checkpoint["abort_sequence"]
            ),
            None,
        )
        if (
            started is None
            or started.get("run_id") != checkpoint["run_id"]
            or started.get("hash") != checkpoint["hash"]
            or started.get("event") != "operation_started"
            or started.get("phase") != "mongo_recovered"
            or checkpoint.get("operation", "recover_mongo")
            not in {"recover_mongo", "inspect_connections"}
            or started.get("operation")
            != checkpoint.get("operation", "recover_mongo")
            or terminal is None
            or terminal.get("run_id") != checkpoint["run_id"]
            or terminal.get("hash") != checkpoint["terminal_hash"]
            or terminal.get("event") != "operation_outcome_ambiguous"
            or terminal.get("phase") != started["phase"]
            or terminal.get("operation") != started["operation"]
            or (
                started.get("operation") == "inspect_connections"
                and not any(
                    item.get("run_id") == checkpoint["run_id"]
                    and item.get("event") == "operation_completed"
                    and item.get("phase") == "mongo_recovered"
                    and item.get("operation") == "recover_mongo"
                    and item.get("sequence", -1) < started.get("sequence", -1)
                    for item in records
                )
            )
            or aborted is None
            or aborted.get("run_id") != checkpoint["run_id"]
            or aborted.get("hash") != checkpoint["abort_hash"]
            or aborted.get("event") != "run_aborted"
            or not records
            or records[-1].get("sequence") != checkpoint["abort_sequence"]
        ):
            raise RuntimeError("terminal abort checkpoint does not match this recover_mongo run")
        run_records = [
            record for record in records
            if record.get("run_id") == checkpoint["run_id"]
        ]
        if any(
            record.get("event") in {
                "offline_inventory_completed",
                "candidate_approval_granted",
                "candidate_action_result",
                "candidate_operation_result",
            }
            for record in run_records
        ):
            raise RuntimeError("aborted A2 run contains candidate activity")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout-seconds", type=float, default=B52_A2_SUPERVISOR_TIMEOUT_SECONDS)
    parser.add_argument("--grace-seconds", type=float, default=B52_A2_SUPERVISOR_GRACE_SECONDS)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    result = supervise_process(
        command,
        timeout_seconds=args.timeout_seconds,
        grace_seconds=args.grace_seconds,
    )
    return 124 if result.timed_out else result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
