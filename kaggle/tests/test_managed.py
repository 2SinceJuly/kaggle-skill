import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import managed


class Store:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.receipts = []

    def inspect(self):
        return {"status": "active", "expired": False, "remaining": {"gpu_seconds": 0},
                "mandate": {"scope": {"competition": "local", "url": "https://www.kaggle.com/competitions/local"},
                            "rules_acceptance": {"allowed": self.allowed, "mode": "pinned", "document_sha256": "a" * 64}},
                "receipts": self.receipts}

    def reserve(self, operation, competition, identity, costs, metadata=None):
        receipt = {"id": str(len(self.receipts)), "operation": operation, "identity": identity,
                   "status": "pending", "reserved_costs": costs}
        self.receipts.append(receipt)
        return receipt

    def complete(self, identifier, result):
        self.receipts[int(identifier)].update(status="complete", result=result)

    def fail(self, identifier, reason, unknown=True):
        self.receipts[int(identifier)].update(status="unknown" if unknown else "failed", reason=reason)


class Adapter:
    def __init__(self):
        self.joins = 0

    def inspect(self):
        return {"rules": {"sha256": "a" * 64, "current": True, "final_selection_count": 1},
                "joined": True, "joined_rules_hash": "a" * 64}

    def join(self, sha):
        self.joins += 1
        return {"status": "succeeded"}

    def refresh_intel(self, cursor):
        return {"events": [], "cursor": "1"}


class ManagedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = {"root": str(self.root), "competition": "local", "mandate_file": "unused",
                       "worker_command": [sys.executable, "-c", "print('{}')"], "worker_timeout_seconds": 1,
                       "training_max_seconds": 1, "validator_timeout_seconds": 1, "interval_seconds": 1}
        self.store, self.adapter = Store(), Adapter()
        self.runner = managed.ManagedRunner(self.config, self.adapter, self.store)

    def tearDown(self):
        self.temp.cleanup()

    def test_strict_worker_json_rejects_duplicate_nonfinite_and_prose(self):
        for value in ('{"x":1,"x":2}', '{"x":NaN}', '```json\n{}\n```', '[]'):
            with self.assertRaises((ValueError, json.JSONDecodeError)):
                managed.strict_json(value)

    def test_local_process_reserves_before_execution_and_preserves_unknown_budget(self):
        output = self.root / "started"
        code = "from pathlib import Path; import time; Path('started').write_text('yes'); time.sleep(10)"
        with self.assertRaises(subprocess.TimeoutExpired):
            self.runner._budgeted("train", "test", {}, [sys.executable, "-c", code], {}, 1)
        self.assertTrue(output.exists())
        self.assertEqual(self.store.receipts[0]["status"], "unknown")
        self.assertEqual(self.store.receipts[0]["reserved_costs"]["wall_seconds"], 1)
        self.assertEqual(self.store.receipts[0]["reserved_costs"]["train_runs"], 1)

    def test_timeout_kills_entire_child_process_group(self):
        child_pid = self.root / "child.pid"
        code = "import subprocess,sys,time; from pathlib import Path; p=subprocess.Popen([sys.executable,'-c',\"import time; from pathlib import Path; time.sleep(.4); Path('survived').write_text('yes')\"]); Path('child.pid').write_text(str(p.pid)); time.sleep(60)"
        with self.assertRaises(subprocess.TimeoutExpired):
            managed.command([sys.executable, "-c", code], self.root, {}, .2)
        self.assertGreater(int(child_pid.read_text()), 0)
        time.sleep(.4)
        self.assertFalse((self.root / "survived").exists())

    def test_rules_not_approved_blocks_before_any_worker(self):
        self.store.allowed = False
        result = self.runner.tick()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(self.store.receipts, [])
        self.assertEqual(self.adapter.joins, 0)

    def test_persisted_due_time_survives_new_runner(self):
        now = datetime.now(timezone.utc)
        self.runner.state["next_due_at"] = (now + timedelta(hours=1)).isoformat()
        self.runner._save()
        runner = managed.ManagedRunner(self.config, self.adapter, self.store)
        self.assertEqual(runner.tick(now)["attempt"], 0)
        self.assertEqual(self.store.receipts, [])

    def test_worker_cannot_overwrite_manual_file_or_escape_root(self):
        (self.root / "manual.py").write_text("manual")
        for filename in ("manual.py", "../escape.py", "ledger.json"):
            if filename == "ledger.json":
                (self.root / filename).write_text("facts")
            with self.assertRaises(managed.ManagedError):
                self.runner._files([{"path": filename, "content": "changed"}])
        self.assertEqual((self.root / "manual.py").read_text(), "manual")

    def test_worker_unknown_fields_are_not_silently_ignored(self):
        with self.assertRaises(managed.ManagedError):
            self.runner._schema({"kind": "experiment", "reason": "x", "gate": "PASS"})

    def test_builtin_worker_and_bridge_follow_cli_model_unless_overridden(self):
        config = {**self.config, "worker_max_costs": {"money": 0}}
        config.pop("worker_command")
        for override in ({}, {"model": "test-model"}):
            with self.subTest(override=override):
                runner = managed.ManagedRunner({**config, **override}, store=self.store)
                for args in (runner.config["worker_command"], runner.adapter.config["adapter_command"]):
                    if override:
                        self.assertEqual(args[args.index("--model") + 1], override["model"])
                    else:
                        self.assertNotIn("--model", args)

    def test_default_agent_request_preserves_user_goal_and_authorized_url(self):
        config = {**self.config, "goal": "研究优先，争取铜牌", "worker_max_costs": {"money": 0}}
        config.pop("worker_command")
        self.runner.state["setup"] = {"goal": "worker 替换的目标"}
        self.runner._save()
        runner = managed.ManagedRunner(config, self.adapter, self.store)
        with patch.object(runner, "_budgeted", return_value={"kind": "stop", "reason": "test"}) as budgeted:
            runner._worker("bootstrap", managed.instant())
        request = budgeted.call_args.args[4]
        self.assertEqual(request["goal"], config["goal"])
        self.assertEqual(request["objective"], config["goal"])
        self.assertEqual(request["competition_url"], self.store.inspect()["mandate"]["scope"]["url"])
        self.assertEqual(request["platform"]["url"], request["competition_url"])
        self.assertIn("agent_process.py", " ".join(budgeted.call_args.args[3]))

    def test_route_uses_full_cycle_cost_before_freeze(self):
        now = managed.instant()
        self.runner.config.update(deadline=(now + timedelta(hours=48)).isoformat(), freeze_hours=12)
        budget = {"wall_seconds": 200000, "gpu_seconds": 3600, "money": 1, "train_runs": 1}
        with patch.object(self.store, "inspect", return_value={"remaining": budget}):
            self.assertEqual(self.runner._route(now), "measure_cycle_and_compare_routes")
            self.runner.config["training_cycle"] = {"wall_seconds": 7200, "gpu_seconds": 3600, "money": 1}
            self.assertEqual(self.runner._route(now), "structural_experiments")
            self.assertEqual(self.runner._route(now + timedelta(hours=35)), "minimal_valid_baseline_then_low_compute")
            self.assertEqual(self.runner._route(now + timedelta(hours=36)), "freeze_and_finalize")
            for dimension in budget:
                with patch.dict(budget, {dimension: 0}):
                    self.assertEqual(self.runner._route(now), "minimal_valid_baseline_then_low_compute")
            self.runner.config["training_cycle"]["wall_seconds"] = -1
            with self.assertRaises(managed.ManagedError):
                self.runner._route(now)

    def test_expired_platform_deadline_stops_before_join_or_training(self):
        now = managed.instant()
        platform = {**self.adapter.inspect(), "joined": False, "deadline": now.isoformat()}
        with patch.object(self.adapter, "inspect", return_value=platform):
            self.assertEqual(self.runner.tick(now)["status"], "blocked")
        self.assertEqual(self.adapter.joins, 0)
        self.assertEqual(self.store.receipts, [])

    def test_public_methods_are_available_immediately_and_refreshed_in_final_week(self):
        now = datetime.now(timezone.utc)
        self.runner.config.update(public_solution_first=True, solution_search_terms=["retrieval"],
                                  deadline=(now + timedelta(days=20)).isoformat(), worker_max_costs={"money": 0})
        with patch.object(self.runner, "_budgeted", return_value={"kind": "stop", "reason": "check"}) as worker:
            self.runner._worker("bootstrap", now)
        sources = worker.call_args.args[4]["public_solution_research"]
        self.assertTrue(sources["source_cards"])
        self.assertIsNone(sources["final_week_rescan"])

        refresh_at = now + timedelta(days=13)
        self.runner.state.update(phase="explore", intel_due_at=(refresh_at + timedelta(hours=12)).isoformat(),
                                 stop_requested="await new sources")
        self.runner._save()
        with patch.object(self.adapter, "refresh_intel", wraps=self.adapter.refresh_intel) as refresh, patch.object(
            self.runner, "_worker", return_value={"kind": "wait", "reason": "scheduled", "seconds": 60}
        ) as planner:
            first = self.runner.tick(refresh_at)
            self.assertEqual(first["final_week_rescan_at"], refresh_at.isoformat())
            self.assertEqual(planner.call_args.args[0], "reevaluate")
            self.runner.tick(refresh_at + timedelta(minutes=2))
            refresh.assert_called_once()

    def test_unavailable_forum_does_not_delay_final_selection(self):
        now = datetime.now(timezone.utc)
        self.runner.config.update(public_solution_first=True, deadline=(now + timedelta(hours=2)).isoformat())
        self.runner.state.update(phase="iterate", intel_cursor="retained")
        self.runner._save()
        with patch.object(self.adapter, "refresh_intel", return_value={"status": "blocked"}) as refresh, patch.object(
            self.runner, "_finalize"
        ) as finalize:
            self.runner.tick(now)
            result = self.runner.tick(now + timedelta(seconds=2))
            refresh.assert_called_once()
            self.assertEqual(finalize.call_count, 2)
            self.assertEqual(result["intel_cursor"], "retained")
            self.assertNotIn("final_week_rescan_at", result)
            self.assertGreater(managed.instant(result["intel_retry_at"]), now)

    def test_final_window_isolates_queue_errors_and_reserves_time_for_selection(self):
        now = datetime.now(timezone.utc)
        deadline = now + timedelta(hours=3)
        self.runner.config["deadline"] = deadline.isoformat()
        self.runner.state.update(phase="iterate", queue=[
            {"id": "ready", "stage": "complete"},
            {"id": "failed", "stage": "score"},
            {"id": "pending", "stage": "score", "operation_id": "existing"},
        ])
        self.runner._save()
        visited = []

        def advance(item):
            visited.append(item["id"])
            if item["id"] == "failed":
                raise managed.ManagedError("candidate failed remote scoring")

        with patch.object(self.runner, "_advance_queue", side_effect=advance), patch.object(self.runner, "_finalize") as finalize:
            early = self.runner.tick(now)
            self.assertEqual(visited, ["failed", "pending"])
            self.assertEqual(early["queue"][1]["final_queue_error"], "candidate failed remote scoring")
            finalize.assert_not_called()
            late = self.runner.tick(deadline - timedelta(minutes=10))
            finalize.assert_called_once()
        self.assertEqual(visited, ["failed", "pending"])
        self.assertEqual(late["queue"][2]["operation_id"], "existing")

    def test_near_deadline_without_completed_candidate_only_checks_existing_writes(self):
        now = datetime.now(timezone.utc)
        self.runner.config["deadline"] = (now + timedelta(minutes=5)).isoformat()
        self.runner.state.update(phase="iterate", queue=[
            {"id": "fresh", "stage": "submit"},
            {"id": "reconcilable", "stage": "submit", "operation_id": "existing"},
            {"id": "scored", "stage": "score"},
        ])
        self.runner._save()
        visited = []

        def advance(item):
            visited.append(item["id"])
            if item["id"] == "scored":
                item["stage"] = "complete"

        with patch.object(self.runner, "_advance_queue", side_effect=advance), patch.object(self.runner, "_finalize") as finalize:
            self.runner.tick(now)
            finalize.assert_called_once()
        self.assertEqual(visited, ["reconcilable", "scored"])

    def test_frozen_candidates_require_exact_complete_submissions(self):
        artifact = self.root / "artifact.ipynb"
        artifact.write_text("immutable bytes")
        sha = managed.state_store.digest(artifact)
        ledger = {"candidates": []}
        for identifier, stage, status, receipt_sha in (
            ("ready", "complete", "complete", sha),
            ("not-scored", "score", "complete", sha),
            ("unknown", "complete", "unknown", sha),
            ("wrong-bytes", "complete", "complete", "0" * 64),
        ):
            ref = str(len(ledger["candidates"]) + 1)
            self.runner.state["queue"].append({"id": identifier, "stage": stage, "submission_ref": ref,
                                               "path": str(artifact), "sha256": sha})
            ledger["candidates"].append({"id": identifier, "status": "promoted", "artifact_sha256": sha, "public": .1})
            self.store.receipts.append({"operation": "submit", "status": status, "result": {
                "candidate_id": identifier, "artifact_sha256": receipt_sha, "submission_ref": ref,
            }})
        with patch.object(managed.state_store, "evidence_errors", return_value=[]):
            frozen = self.runner._freeze_candidates({}, ledger)
        self.assertEqual(frozen, {"ready": sha})
        self.assertEqual({item["id"] for item in self.runner.state["final_queue_exclusions"]},
                         {"not-scored", "unknown", "wrong-bytes"})

    def test_deterministic_local_retry_requires_exact_timed_out_request_and_exited_group(self):
        identity = {"task": "sealed-holdout-replay", "candidate": "a"}
        argv = ["python", "candidate/evaluate.py", "holdout"]
        payload = {"task_kind": "holdout"}
        process = self.root / "job.process.json"
        result = self.root / "job.result.json"
        process.write_text(json.dumps({"pid": 1234, "operation_id": "job"}))
        (self.root / "job.request.json").write_text(json.dumps({
            "operation_id": "job", "argv": argv, "root": str(self.runner.root), "payload": payload, "timeout": 1,
        }))
        self.store.receipts.append({"id": "job", "operation": "validate", "status": "unknown", "reason": "TimeoutExpired"})
        self.runner.state["jobs"].append({"id": "job", "identity": identity, "process_path": str(process),
                                         "result_path": str(result)})
        with patch.object(managed.os, "killpg") as probe:
            self.assertEqual(self.runner._local_validation_retry(identity, argv, payload, 1), identity)
            probe.assert_called_once_with(1234, 0)
        with patch.object(managed.os, "killpg", side_effect=ProcessLookupError):
            self.assertEqual(self.runner._local_validation_retry(identity, argv, payload, 1),
                             {**identity, "local_timeout_retry": 1})
            self.assertEqual(self.runner._local_validation_retry(identity, [*argv, "different"], payload, 1), identity)
            result.write_text(json.dumps({"operation_id": "job", "status": "complete"}))
            self.assertEqual(self.runner._local_validation_retry(identity, argv, payload, 1), identity)

    def test_prediction_truth_identity_is_verified(self):
        truth = self.root / "truth.csv"
        truth.write_text("row_id,unit,fold,y_true\na,u,f,1\n")
        rows = self.root / "rows.csv"
        rows.write_text("row_id,unit,fold,y_true,y_pred\na,u,f,2,2\n")
        with self.assertRaisesRegex(managed.ManagedError, "truth"):
            self.runner._rows(rows, truth)

    def test_runner_lock_blocks_second_instance(self):
        with self.runner._lock():
            other = managed.ManagedRunner(self.config, self.adapter, self.store)
            with self.assertRaisesRegex(managed.ManagedError, "another managed runner"):
                other.tick()

    def test_unresolved_training_never_reexecutes(self):
        self.runner.state.update(phase="iterate", active_plan={"registration": {"id": "a"}})
        self.runner._save()
        result = self.runner.tick()
        self.assertIn("interrupted training", result["reason"])
        self.assertEqual(self.store.receipts, [])

    def test_completed_training_resumes_evaluation_without_another_process(self):
        plan = {"registration": {"id": "a"}}
        self.store.receipts.append({"id": "0", "status": "complete", "result": {}})
        self.runner.state.update(phase="iterate", active_plan=plan,
                                 jobs=[{"id": "0", "identity": {"task": "experiment", "attempt": 0}}])
        self.runner._save()
        with patch.object(self.runner, "_evaluate") as evaluate:
            self.runner.tick()
        self.assertEqual(evaluate.call_args.args[0], plan)
        self.assertEqual(len(self.store.receipts), 1)

    def test_atomic_supervisor_receipt_recovers_interrupted_parent(self):
        reservation = self.store.reserve("train", "local", "job", {"train_runs": 1, "wall_seconds": 2})
        folder = self.root / ".kaggle" / "jobs"
        folder.mkdir(parents=True)
        result = folder / "0.result.json"
        process = folder / "0.process.json"
        request = folder / "0.request.json"
        request.write_text(json.dumps({"operation_id": "0", "argv": [sys.executable, "-c", "print('{\"trained\":true}')"],
                                       "root": str(self.root), "payload": {}, "timeout": 2,
                                       "result_path": str(result), "process_path": str(process)}))
        self.runner.state["jobs"] = [{"id": "0", "identity": "job", "status": "running", "result_path": str(result)}]
        self.runner._save()
        managed.command([sys.executable, str(Path(managed.__file__).resolve()), "_job", str(request)], self.root, {}, 2)
        self.assertEqual(self.store.receipts[0]["status"], "pending")
        restored = managed.ManagedRunner(self.config, self.adapter, self.store)
        restored._recover_jobs()
        self.assertEqual(self.store.receipts[0]["status"], "complete")
        self.assertEqual(self.store.receipts[0]["result"], {"trained": True})

    def test_budget_denial_prevents_process_start(self):
        def deny(*args, **kwargs):
            raise ValueError("budget exhausted")
        self.store.reserve = deny
        with self.assertRaisesRegex(ValueError, "budget exhausted"):
            self.runner._budgeted("train", "test", {}, [sys.executable, "-c", "open('bad','w').write('x')"], {}, 1)
        self.assertFalse((self.root / "bad").exists())

    def test_short_bounded_serve_returns_without_cross_session_chat(self):
        self.runner.state["next_due_at"] = (managed.instant() + timedelta(seconds=10)).isoformat()
        self.runner._save()
        start = time.monotonic()
        self.runner.serve(max_seconds=.05)
        self.assertLess(time.monotonic() - start, 1)

    def test_temporary_pid_service_starts_prevents_duplicate_and_uninstalls(self):
        mandate_path = self.root / "mandate.json"
        mandate_path.write_text(json.dumps({
            "schema_version": 1, "user_confirmed": True,
            "scope": {"competition": "local", "url": "https://www.kaggle.com/competitions/local"},
            "expires_at": (managed.instant() + timedelta(days=1)).isoformat(),
            "allowed_operations": ["read"],
            "budgets": {"money": 0, "gpu_seconds": 0, "wall_seconds": 0, "submissions": 0, "uploads": 0, "train_runs": 0},
            "max_daily_submissions": 0,
            "rules_acceptance": {"mode": "pinned", "allowed": False, "document_sha256": None},
            "privacy": {"private_only": True, "no_publication": True, "no_personal_disclosure": True}}))
        config = {**self.config, "mandate_file": str(mandate_path), "worker_max_costs": {"money": 0},
                  "adapter": {"backend": "fake", "state_path": str(self.root / "platform.json"),
                              "rules": {"text": "offline test", "final_selection_count": 1}}}
        config_path = self.root / "managed.json"
        config_path.write_text(json.dumps(config))
        processes = []
        real_popen = subprocess.Popen
        def spawn(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            processes.append(process)
            return process
        with patch.object(managed.subprocess, "Popen", side_effect=spawn):
            service = managed.install(config_path)
        try:
            with self.assertRaisesRegex(managed.ManagedError, "already running"):
                managed.install(config_path)
            self.assertEqual(processes[0].wait(timeout=3), 0)
            self.assertTrue(managed.uninstall(self.root)["already_stopped"])
            self.assertFalse((self.root / "managed-service.json").exists())
        finally:
            try:
                os.kill(service["pid"], 9)
            except ProcessLookupError:
                pass


if __name__ == "__main__":
    unittest.main()
