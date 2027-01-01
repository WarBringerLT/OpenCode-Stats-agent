"""Policy-restricted operation execution with a synthetic process owner."""
import json
import secrets
import time
import unittest
from unittest.mock import patch

from agent.runtime import OperationRunner, acquire_state_lock, write_private
import test_agent_policy as fixtures


class FakeSupervisor:
    def __init__(self):
        self.calls = []

    def reconcile(self, servers, manager):
        self.calls.append(("reconcile", servers, manager))

    def stop(self, server):
        self.calls.append(("stop", server["id"]))

    def forget(self, server_id):
        self.calls.append(("forget", server_id))

    def snapshots(self, servers, log_limit):
        return [{**item, "status": "stopped", "logs": []} for item in servers]


class RuntimeTests(unittest.TestCase):
    setUp = fixtures.PolicyTests.setUp
    definition = fixtures.PolicyTests.definition

    def runner(self):
        path = self.root / "policy.json"
        if not path.exists():
            path.write_text(json.dumps(self.policy_value))
        return OperationRunner(self.root, supervisor=FakeSupervisor())

    def operation(self, name, payload=None):
        return {"id": secrets.token_hex(16), "name": name, "payload": payload or {},
                "expires_at": time.time() + 60}

    def test_reconcile_start_stop_restart_and_remove_are_owned_only(self):
        runner = self.runner()
        result = runner.execute(self.operation("reconcile", {"servers": [self.definition()]}))
        self.assertEqual(result["status"], "succeeded")
        for action in ("start", "restart", "stop", "disable", "remove"):
            result = runner.execute(self.operation(action, {"server_id": "synthetic-model"}))
            self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(runner.servers, [])
        self.assertEqual(runner.supervisor.calls[-1], ("forget", "synthetic-model"))
        result = runner.execute(self.operation("stop", {"server_id": "unmanaged-pid"}))
        self.assertEqual(result["status"], "failed")

    def test_all_definitions_are_validated_before_any_effect(self):
        runner = self.runner()
        result = runner.execute(self.operation("reconcile", {"servers": [
            self.definition(), self.definition(id="bad", env={"LD_PRELOAD": "/bad"})]}))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(runner.supervisor.calls, [])
        self.assertEqual(runner.servers, [])
        self.assertFalse((self.root / "desired.enc").exists())

    def test_start_and_restart_revalidate_all_enabled_ports_before_effects(self):
        runner = self.runner()
        configured = runner.execute(self.operation("reconcile", {"servers": [
            self.definition(enabled=True, desired_running=True),
            self.definition(id="second-model"),
        ]}))
        self.assertEqual(configured["status"], "succeeded")
        before = (self.root / "desired.enc").read_bytes()
        calls = list(runner.supervisor.calls)
        definitions = list(runner.servers)
        for action in ("start", "restart"):
            with self.subTest(action=action):
                result = runner.execute(self.operation(action, {"server_id": "second-model"}))
                self.assertEqual(result["status"], "failed", result)
                self.assertIn("distinct inference port", result["error"])
                self.assertEqual(runner.servers, definitions)
                self.assertEqual(runner.supervisor.calls, calls)
                self.assertEqual((self.root / "desired.enc").read_bytes(), before)

    def test_start_rechecks_local_resources_but_stop_remains_available(self):
        runner = self.runner()
        runner.execute(self.operation("reconcile", {"servers": [self.definition()]}))
        self.model.unlink()
        before = (self.root / "desired.enc").read_bytes()
        calls = list(runner.supervisor.calls)
        result = runner.execute(self.operation("start", {"server_id": "synthetic-model"}))
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(runner.supervisor.calls, calls)
        self.assertEqual((self.root / "desired.enc").read_bytes(), before)
        # Missing files must not prevent stopping/removing an already-owned model.
        for action in ("stop", "disable", "remove"):
            result = runner.execute(self.operation(action, {"server_id": "synthetic-model"}))
            self.assertEqual(result["status"], "succeeded", result)

    def test_failed_persistence_never_changes_memory_or_supervisor_desired_state(self):
        runner = self.runner()
        runner.execute(self.operation("reconcile", {"servers": [self.definition()]}))
        before = (self.root / "desired.enc").read_bytes()
        definitions = list(runner.servers)
        manager = dict(runner.manager)
        calls = list(runner.supervisor.calls)
        original_write = write_private

        def fail_desired(path, data):
            if path.name == "desired.enc":
                raise OSError("Synthetic state write failure")
            return original_write(path, data)

        for operation in (
            self.operation("reconcile", {"servers": [self.definition(name="Replacement")],
                                        "manager": {"max_active": 2}}),
            self.operation("start", {"server_id": "synthetic-model"}),
            self.operation("remove", {"server_id": "synthetic-model"}),
        ):
            with self.subTest(name=operation["name"]), \
                    patch("agent.runtime.write_private", side_effect=fail_desired):
                result = runner.execute(operation)
            self.assertEqual(result["status"], "failed", result)
            self.assertEqual(runner.servers, definitions)
            self.assertEqual(runner.manager, manager)
            self.assertEqual(runner.supervisor.calls, calls)
            self.assertEqual((self.root / "desired.enc").read_bytes(), before)

    def test_uncertain_supervisor_result_keeps_committed_desired_state_without_replay(self):
        runner = self.runner()
        runner.execute(self.operation("reconcile", {"servers": [self.definition()]}))
        operation = self.operation("start", {"server_id": "synthetic-model"})
        with patch.object(runner.supervisor, "reconcile", side_effect=RuntimeError("Lost reply")) as reconcile:
            result = runner.execute(operation)
            self.assertEqual(result["status"], "unknown", result)
            self.assertEqual(runner.execute(operation), result)
            self.assertEqual(reconcile.call_count, 1)
        self.assertTrue(runner.servers[0]["desired_running"])
        restarted = self.runner()
        self.assertTrue(restarted.servers[0]["desired_running"])
        self.assertEqual(restarted.execute(operation)["status"], "unknown")
        self.assertEqual(restarted.supervisor.calls, [])

    def test_duplicate_delivery_executes_once_and_cannot_change_payload(self):
        runner = self.runner()
        operation = self.operation("reconcile", {"servers": [self.definition()]})
        first = runner.execute(operation)
        count = len(runner.supervisor.calls)
        self.assertEqual(runner.execute(operation), first)
        self.assertEqual(len(runner.supervisor.calls), count)
        changed = {**operation, "payload": {"servers": []}}
        self.assertEqual(runner.execute(changed)["status"], "failed")
        self.assertEqual(runner.execute(operation), first)

    def test_restart_does_not_replay_a_recorded_side_effect(self):
        runner = self.runner()
        operation = self.operation("reconcile", {"servers": [self.definition()]})
        self.assertEqual(runner.execute(operation)["status"], "succeeded")
        restarted = self.runner()
        self.assertEqual(restarted.execute(operation)["status"], "unknown")
        self.assertEqual(restarted.supervisor.calls, [])
        restarted.restore()
        self.assertEqual(len(restarted.supervisor.calls), 1)

    def test_expired_or_arbitrary_commands_never_execute(self):
        runner = self.runner()
        for operation in (self.operation("shell", {"command": "anything"}),
                          {**self.operation("reconcile"), "expires_at": time.time() - 1},
                          {**self.operation("reconcile"), "expires_at": True}):
            self.assertEqual(runner.execute(operation)["status"], "failed")
        self.assertEqual(runner.supervisor.calls, [])

    def test_saved_desired_state_is_encrypted_and_corruption_fails_closed(self):
        runner = self.runner()
        runner.execute(self.operation("reconcile", {"servers": [self.definition()]}))
        raw = (self.root / "desired.enc").read_bytes()
        self.assertNotIn(b"test-model.gguf", raw)
        (self.root / "desired.enc").write_bytes(b"broken")
        with self.assertRaises(ValueError):
            self.runner()

    def test_library_parent_is_clamped_and_only_approved_paths_are_browsable(self):
        runner = self.runner()
        result = runner.execute(self.operation("list_folders", {"path": str(self.models)}))
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["result"]["parent"], "")
        result = runner.execute(self.operation("list_folders", {"path": str(self.root)}))
        self.assertEqual(result["status"], "failed")
        result = runner.execute(self.operation("list_models", {"directory": str(self.models)}))
        self.assertEqual(result["status"], "succeeded")

    def test_only_one_client_can_own_a_state_directory(self):
        handle = acquire_state_lock(self.root)
        try:
            with self.assertRaises(ValueError):
                acquire_state_lock(self.root)
        finally:
            handle.close()
        acquire_state_lock(self.root).close()

    def test_preexisting_state_staging_file_is_not_deleted(self):
        path = self.root / "test-state"
        staged = self.root / "test-state.new"
        staged.write_bytes(b"preserve")
        with self.assertRaises(FileExistsError):
            write_private(path, b"replacement")
        self.assertEqual(staged.read_bytes(), b"preserve")


if __name__ == "__main__":
    unittest.main()
