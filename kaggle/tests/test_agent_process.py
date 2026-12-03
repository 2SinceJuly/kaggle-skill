import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_process", ROOT / "scripts/agent_process.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


class AgentProcessTest(unittest.TestCase):
    def test_subprocess_uses_cli_default_or_explicit_model_and_respects_role(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "fake-agent"
            executable.write_text("""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

args = sys.argv[1:]
sys.stdin.read()
print('PRIVATE-LOG-NOT-RETURNED')
Path(__file__).with_name('argv.json').write_text(json.dumps(args))
result = {'kind': 'wait', 'reason': 'test', 'seconds': 1}
if 'workspace-write' in args:
    result = {'protocol': 'kaggle-competition-bridge/v1', 'action': 'inspect', 'ok': True}
Path(args[args.index('-o') + 1]).write_text(json.dumps(result))
""")
            executable.chmod(0o700)
            cases = [
                ("worker", {"task_kind": "plan"}, "read-only", {"model": "test-model"}),
                ("platform", {"protocol": agent.PLATFORM_PROTOCOL, "action": "inspect",
                              "competition": "test"}, "workspace-write", {}),
            ]
            for role, request, sandbox, options in cases:
                with self.subTest(role=role):
                    result = agent.run_agent(role, request, cli=executable, workspace=root,
                                             skill=ROOT / "SKILL.md", timeout=5, **options)
                    self.assertNotIn("PRIVATE", json.dumps(result))
                    self.assertEqual(result.get("kind", result.get("action")), "wait" if role == "worker" else "inspect")
                    args = json.loads((root / "argv.json").read_text())
                    model = ["-m", "test-model"] if options else []
                    self.assertEqual(args[:-2], ["exec", *model, "--ephemeral", "--skip-git-repo-check",
                                                "-s", sandbox, "-C", str(root.resolve()), "-o"])
                    self.assertEqual(args[-1], "-")

    def test_mutation_requires_operation_identity_before_invoking_agent(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                agent.run_agent("platform", {"protocol": agent.PLATFORM_PROTOCOL, "action": "submit", "competition": "test"},
                                cli="must-not-run", workspace=directory, skill=ROOT / "SKILL.md")

    def test_strict_response(self):
        for text in ('{"kind":"wait","kind":"stop"}', '{"cost":NaN}', '[]'):
            with self.assertRaises(ValueError):
                agent.strict_json(text)

    def test_invalid_model_override(self):
        with tempfile.TemporaryDirectory() as directory:
            for model in ("  ", 42, "--debug"):
                with self.subTest(model=model), self.assertRaisesRegex(ValueError, "model name"):
                    agent.run_agent("worker", {}, cli="must-not-run", model=model, workspace=directory, skill=ROOT / "SKILL.md")


if __name__ == "__main__":
    unittest.main()
