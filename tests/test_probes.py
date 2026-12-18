import json
import os
import select
import signal
import threading
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from _model_harness import ModelTestCase
from agent_charter.ops.model import platform, vault, client, services


class ProbeTests(ModelTestCase):

    def test_key_ids_and_cancellation(self):
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(token="management")))
        for group in ("key", "service"):
            for args in ([], ["1", "--all"]):
                self.run_cli(group, "test", *args, code=2)
        def detail(auth, ident):
            return dict(id=ident, status=2 if ident == 2 else 1, expired_time=1 if ident == 3 else -1), ""
        def probes(row, items, key):
            return [({}, str(row["id"]))]
        with patch("agent_charter.ops.model.keys.detail", detail), patch("agent_charter.ops.model.keys.probes", probes), \
                patch("agent_charter.ops.model.keys.full_key", return_value="fake") as fetch, \
                patch.object(client, "check", return_value=dict(state="available")) as send:
            self.run_cli("key", "test", "1", "2", "3", "4", "4")
            self.assertEqual(sorted(call.args[1] for call in fetch.call_args_list), [1, 4])
            self.assertEqual(sorted(call.args[1] for call in send.call_args_list), ["1", "4"])

    def test_service_expires_while_waiting_for_worker(self):
        data = dict(name="sample", baseURL="https://demo.invalid", api="responses",
                    modelIDs=["demo"], key=self.secret)
        self.run_cli("service", "import", "--stdin", stdin=json.dumps([data]))
        row, = services.rows()
        row["expiresAt"] = 2
        services.persist([row])
        with patch.object(services, "time", side_effect=[1, 2]), patch.object(client, "check") as probe:
            self.run_cli("service", "test", row["id"])
            probe.assert_not_called()

    def test_services_four_parallel_and_sigterm(self):
        rows = [dict(name=str(i), baseURL="https://demo.invalid", api="responses",
                     modelIDs=[str(i)], key=self.secret) for i in range(12)]
        self.run_cli("service", "import", "--stdin", stdin=json.dumps(rows))
        ids = [s["id"] for s in services.rows()]
        barrier = threading.Barrier(4, timeout=2)
        def probe(row, model, key):
            barrier.wait()
            return dict(state="available")
        with patch.object(client, "check", side_effect=probe) as send:
            self.run_cli("service", "test", *ids[:4], ids[1].lower())
            self.assertEqual(send.call_count, 4)
        release = threading.Event()
        def cancel(row, model, key):
            if model == "4":
                return dict(state="available")
            if model == "8":
                os.kill(os.getpid(), signal.SIGTERM)
            release.wait(2)
            return dict(state="available")
        try:
            with patch.object(client, "check", side_effect=cancel) as send:
                result = self.run_cli("service", "test", *ids[4:], code=1)
                self.assertEqual(result, dict(ok=False, error="cancelled", detail="Probe cancelled", partial=True))
                self.assertLessEqual(send.call_count, 5)
                self.assertIn("4", services.rows()[4]["checks"])
                with vault.locked():
                    pass
        finally:
            release.set()

    def test_origin_and_hidden(self):
        os.environ.pop("CHARTER_PLATFORM_ORIGIN")
        self.assertEqual(self.run_cli("platform", "catalog", code=1)["error"], "platform_not_configured")
        vault.save("hidden.json", [4])
        self.assertEqual(platform.hidden_ids(), [4])
        self.assertFalse(vault.cache("hidden.json").exists())
        self.assertEqual(platform.hidden_ids(), [4])

    def test_suffix_prefilter_and_collision(self):
        item = dict(baseURL=os.environ["CHARTER_PLATFORM_ORIGIN"], keySuffix="1234",
                    keyFingerprint=vault.fingerprint("matching1234"), checks={})
        records = [(dict(id=i, name="demo"), "••••9999") for i in range(1, 21)]
        with patch("agent_charter.ops.model.keys.full_key", return_value="wrong1234") as fetch:
            list(platform.project(records, {}, [item], {}, 1, []))
            fetch.assert_not_called()
            records[0] = (records[0][0], "••••1234")
            self.assertFalse(list(platform.project(records, {}, [item], {}, 1, []))[0]["isCoding"])
            fetch.assert_called_once_with({}, 1)

    def test_reference_overrides_and_origin_config(self):
        os.environ.pop("CHARTER_PLATFORM_ORIGIN")
        vault.replace(platform.config("platform.json"), json.dumps(dict(origin="https://demo.invalid")))
        self.assertEqual(platform.origin(), "https://demo.invalid")
        path = platform.config("model-references.json")
        vault.replace(path, json.dumps([dict(id="gpt-6.3-astra", official="local"), dict(id="custom")]))
        refs = {r["id"]: r for r in platform.prices({"data": [dict(model_name=m) for m in ("custom", "gpt-6.3-astra")]}, {}, [])["pricing"]}
        self.assertEqual(refs["gpt-6.3-astra"]["official"], "local")
        self.assertIn("custom", refs)
        vault.replace(path, json.dumps(dict(focus=["custom"], references=[dict(id="custom", official="local")])))
        data = platform.prices({"data": [dict(model_name="custom")]}, {}, ["custom", "gpt-6.3-astra"])
        self.assertEqual([r["id"] for r in data["modelCatalog"] if r["authorized"]], ["custom", "gpt-6.3-astra"])
        self.assertEqual(data["pricing"][-1]["official"], "local")
        vault.replace(path, '{"focus":"invalid"}')
        with self.assertRaises(vault.Failure):
            platform.prices({"data": []}, {}, [])
        vault.replace(path, "[{}]")
        with self.assertRaises(vault.Failure):
            platform.prices({"data": []}, {}, [])

    def test_blocked_probes_persist_completed_results_before_force_kill(self):
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(token="management")))
        row = dict(name="sample", baseURL="https://demo.invalid", api="responses",
                   modelIDs=list(map(str, range(10))), key=self.secret)
        self.run_cli("service", "import", "--stdin", stdin=json.dumps([row]))
        ident = services.rows()[0]["id"]
        vault.save(platform.CHECKS, {"1": {"prior": dict(state="available")}})
        script = """
import sys,time
from agent_charter.ops.model import keys, client
from agent_charter.cli import main
keys.detail = lambda a,i: (dict(id=i,status=1), "")
keys.full_key = lambda a,i: "stub"
keys.probes = lambda *args: [({}, str(i)) for i in range(10)]
def probe(row, model, key):
    if model=="0":
        return dict(state="available",checkedAt=1)
    if model=="4":
        print("blocked", file=sys.stderr, flush=True)
    time.sleep(8)
client.check = probe
raise SystemExit(main())
"""
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        for group, target in (("key", "1"), ("service", ident)):
            cmd = [sys.executable, "-B", "-c", script, "model", group, "test", target, "--json"]
            with self.subTest(group=group), subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as process:
                try:
                    # The fifth job starts only after the first result has been consumed.
                    self.assertTrue(select.select([process.stderr], [], [], 5)[0])
                    self.assertEqual(process.stderr.readline(), b"blocked\n")
                    process.terminate()
                    output, _ = process.communicate(timeout=1.5)
                finally:
                    if process.poll() is None:
                        process.kill()
                self.assertEqual(process.returncode, 1)
                self.assertEqual(json.loads(output), dict(ok=False, error="cancelled", detail="Probe cancelled", partial=True))
                with vault.locked():
                    if group == "key":
                        self.assertEqual(set(vault.load(platform.CHECKS)["1"]), {"0", "prior"})
                    else:
                        self.assertEqual(list(services.rows()[0]["checks"]), ["0"])
                        self.assertEqual(list(vault.load("services-meta.json")[0]["checks"]), ["0"])
