"""Live, task-based evaluation: reaction classifier, store tables, labeling flow,
explicit feedback, summary, API and Hermes /routewise good|bad. Invented text only."""
import copy
import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import patch

from routewise import ledger, management, proxy, router
from routewise.evolution import classifier, live, store


def user(text):
    return {"role": "user", "content": text}


def assistant(text="ok"):
    return {"role": "assistant", "content": text}


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"HERMES_HOME": self.temp.name})
        env.start()
        self.addCleanup(env.stop)

    def turn(self, sid, messages, model="m-a", provider="p1", latency=100, now=None):
        ctx = live.observe_request(sid, messages, now=now)
        live.turn_delivered(sid, ctx, provider=provider, model=model, workload="coding",
                            latency_ms=latency, now=now)
        return ctx

    def outcome(self, turn_id):
        with store.connect() as db:
            return store.get_turn_outcome(db, turn_id)

    def task(self, task_id):
        with store.connect() as db:
            cur = db.execute("SELECT * FROM task_outcomes WHERE task_id=?", (task_id,))
            row = cur.fetchone()
            return dict(zip([c[0] for c in cur.description], row)) if row else None


class ReactionClassifierTests(unittest.TestCase):
    def test_labels_and_credit(self):
        cases = {
            "thanks, that works": ("accepted", 1.0, True),
            "teşekkürler, çalıştı": ("accepted", 1.0, True),
            "bu yanlış, düzelt": ("rejected", 0.0, False),
            "mantıklı ama yanlış": ("rejected", 0.0, False),
            "devam": ("continued", None, False),
            "now write a haiku about rain": ("weak_accept", 0.5, True),
            "hangisi?": ("abstain", None, False),
        }
        for text, (label, credit, new_task) in cases.items():
            r = classifier.classify_reaction(text)
            self.assertEqual((r.label, r.credit, r.new_task), (label, credit, new_task), text)
        self.assertTrue(classifier.classify_reaction("mantıklı ama yanlış").positive_reasoning)

    def test_inadmissible_messages_return_none(self):
        for text in ("", "   ", "> quoted history", "[tool_result] {}", None):
            self.assertIsNone(classifier.classify_reaction(text))


class StoreTests(Sandbox):
    def test_normalize_model(self):
        self.assertEqual(store.normalize_model("Claude-Sonnet-5.5"), "claude-sonnet-5-5")
        self.assertEqual(store.normalize_model("opencode-go/kimi-k3.1-pro"), "opencode-go-kimi-k3-1-pro")
        self.assertEqual(store.normalize_model(""), "unknown")

    def test_tables_are_additive_and_session_row_persists(self):
        with store.connect() as db:
            store.record_session_turn(db, "s", task_id="s:1", turn_id="s:1", model="m", status="delivered", ts=5)
        with store.connect() as db:  # fresh connection == proxy restart
            row = store.get_session_turn(db, "s")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual((row["turn_id"], row["status"], row["model"]), ("s:1", "delivered", "m"))
        self.assertTrue({"events", "outcomes", "turn_outcomes", "task_outcomes", "session_last_turn"} <= tables)


class LiveFlowTests(Sandbox):
    def test_accept_labels_previous_turn_and_closes_one_shot_task(self):
        self.turn("s", [user("write a sort function")], now=1000)
        ctx = live.observe_request("s", [user("write a sort function"), assistant(), user("thanks, works great")],
                                   now=1100)
        self.assertEqual(ctx["label"], "accepted")
        out = self.outcome("s:1")
        self.assertEqual((out["label"], out["credit"], out["source"], out["model"]), ("accepted", 1.0, "implicit", "m-a"))
        task = self.task("s:1")
        self.assertEqual((task["turns"], task["resolved"], task["one_shot"], task["closed_ts"]), (1, 1, 1, 1100))
        self.assertEqual(ctx["task_id"], "s:2")

    def test_topic_change_is_weak_accept_and_starts_new_task(self):
        self.turn("s", [user("first task")])
        ctx = live.observe_request("s", [user("first task"), assistant(), user("now explain quicksort")])
        self.assertEqual((self.outcome("s:1")["label"], self.outcome("s:1")["credit"]), ("weak_accept", 0.5))
        self.assertEqual(ctx["task_id"], "s:2")
        self.assertTrue(self.task("s:1")["one_shot"])

    def test_rejection_keeps_task_and_later_accept_resolves_without_one_shot(self):
        msgs = [user("build it")]
        self.turn("s", msgs, model="m-a")
        msgs += [assistant(), user("bu yanlış, düzelt")]
        ctx = self.turn("s", msgs, model="m-b")
        self.assertEqual(ctx["task_id"], "s:1")
        msgs += [assistant(), user("perfect, thanks")]
        live.observe_request("s", msgs)
        self.assertEqual(self.outcome("s:1")["label"], "rejected")
        self.assertEqual(self.outcome("s:2")["label"], "accepted")
        task = self.task("s:1")
        self.assertEqual((task["turns"], task["rejections"], task["resolved"], task["one_shot"], task["first_model"]),
                         (2, 1, 1, 0, "m-a"))

    def test_regenerate_rejects_and_tool_continuation_does_not_label(self):
        msgs = [user("do x")]
        self.turn("s", msgs)
        # tool loop continuation: no new user message
        ctx = live.observe_request("s", msgs + [assistant(), {"role": "tool", "content": "{}"}])
        self.assertIsNone(ctx["label"])
        self.assertIsNone(self.outcome("s:1"))
        live.turn_delivered("s", ctx, provider="p1", model="m-a", workload="coding", latency_ms=50)
        # same user message resent (regenerate)
        ctx = live.observe_request("s", msgs)
        self.assertEqual(ctx["label"], "rejected")
        out = self.outcome("s:1")
        self.assertEqual((out["reason_code"], out["latency_ms"]), ("regenerate", 150))

    def test_failure_signal_overrides_neutral_reaction(self):
        self.turn("s", [user("do x")])
        live.observe_request("s", [user("do x"), assistant(), user("still not working")], failure_signal=True)
        self.assertEqual(self.outcome("s:1")["reason_code"], "failure_signal")

    def test_undelivered_turn_is_not_labeled(self):
        live.observe_request("s", [user("do x")])  # upstream failed, nothing delivered
        live.observe_request("s", [user("do x"), user("thanks")])
        self.assertIsNone(self.outcome("s:1"))


class FeedbackTests(Sandbox):
    def test_explicit_feedback_overrides_and_blocks_implicit_label(self):
        self.turn("s", [user("do x")])
        result = live.record_feedback("bad")  # latest delivered turn
        self.assertEqual((result["turn_id"], result["label"]), ("s:1", "rejected"))
        live.observe_request("s", [user("do x"), assistant(), user("thanks!")])
        out = self.outcome("s:1")
        self.assertEqual((out["label"], out["source"]), ("rejected", "explicit"))

    def test_feedback_by_turn_id_and_errors(self):
        self.assertIsNone(live.record_feedback("good"))
        self.turn("s", [user("do x")])
        self.assertEqual(live.record_feedback("good", turn_id="s:1")["label"], "accepted")
        with self.assertRaises(ValueError):
            live.record_feedback("meh")


class SummaryTests(Sandbox):
    def test_quality_reliability_and_cost_are_separate(self):
        self.turn("a", [user("task a")], model="cheap", latency=100)
        live.observe_request("a", [user("task a"), assistant(), user("thanks")])
        self.turn("b", [user("task b")], model="pricey", latency=300)
        live.observe_request("b", [user("task b"), assistant(), user("thanks")])
        ledger.record("a", "inference", "p", "cheap", "coding", "complete", {"cost": 0.001}, "reported")
        ledger.record("b", "inference", "p", "pricey", "coding", "complete", {"cost": 0.01}, "reported")
        ledger.record("b", "inference", "p", "pricey", "coding", "error", None, "subscription",
                      error_class="quota", latency_ms=20)
        rows = {r["model"]: r for r in live.summary(24)["rows"]}
        self.assertEqual(rows["cheap"]["acceptance"], 1.0)
        self.assertEqual(rows["pricey"]["acceptance"], 1.0)
        self.assertGreater(rows["cheap"]["value_score"], rows["pricey"]["value_score"])
        self.assertEqual(rows["pricey"]["error_classes"], {"quota": 1})
        self.assertEqual(rows["pricey"]["error_rate"], 0.5)
        self.assertEqual(rows["cheap"]["one_shot_rate"], 1.0)
        self.assertEqual(rows["cheap"]["latency_p50_ms"], 100)


class LedgerColumnsTests(Sandbox):
    def test_error_class_and_latency_are_recorded_and_migrated(self):
        path = Path(self.temp.name) / "legacy.sqlite"
        with patch.object(ledger.paths, "ledger_file", return_value=path):
            raw = sqlite3.connect(path)
            raw.executescript(ledger.SCHEMA)
            raw.close()
            ledger.record("s", "inference", "p", "m", "coding", "error", None, "subscription",
                          error_class="timeout", latency_ms=1234)
            ledger.record("s", "inference", "p", "m", "coding", "complete", None, "subscription")
            rows = ledger.snapshot()["recent"]
        self.assertEqual([(r["error_class"], r["latency_ms"]) for r in rows], [("", None), ("timeout", 1234)])


class ValidateTests(unittest.TestCase):
    def test_evolution_block(self):
        management.validate_evolution({"live_labeling": False, "routing_mode": "shadow"})
        for bad in ([], {"routing_mode": "auto"}, {"live_labeling": "yes"}, {"extra": 1}):
            with self.assertRaises(ValueError):
                management.validate_evolution(bad)
        self.assertFalse(live.enabled({"evolution": {"live_labeling": False}}))
        self.assertTrue(live.enabled({}))


class ApiTests(Sandbox):
    def setUp(self):
        super().setUp()
        home = Path(self.temp.name)
        store_patch = patch.object(management, "STORE", home / "credentials.json")
        store_patch.start()
        self.addCleanup(store_patch.stop)

        class Handler(proxy.Handler):
            cfg = copy.deepcopy(router.read_config())
            key = ""
            local_token = "test-local-token-only"
            states = {}
            config_path = home / "routes.json"

            def log_message(self, *args):
                pass
        self.handler = Handler
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join()))

    def request(self, path, body=None, auth=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self.handler.local_token
        conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        resp = conn.getresponse()
        status, data = resp.status, resp.read()
        conn.close()
        return status, json.loads(data or b"{}")

    def test_feedback_endpoint(self):
        self.assertEqual(self.request("/api/feedback", {"verdict": "good"}, auth=False)[0], 401)
        self.assertEqual(self.request("/api/feedback", {"verdict": "meh"})[0], 400)
        self.assertEqual(self.request("/api/feedback", {"verdict": "good"})[0], 404)
        self.turn("s", [user("do x")])
        status, data = self.request("/api/feedback", {"verdict": "good", "note": "ignored text"})
        self.assertEqual((status, data["label"], data["model"]), (200, "accepted", "m-a"))
        self.assertNotIn("ignored text", json.dumps(self.outcome("s:1")))

    def test_live_summary_endpoint(self):
        self.assertEqual(self.request("/api/evolution/live", auth=False)[0], 401)
        self.turn("s", [user("do x")])
        live.record_feedback("good")
        status, data = self.request("/api/evolution/live?hours=24")
        self.assertEqual((status, data["hours"], data["rows"][0]["accepted"]), (200, 24, 1))


@unittest.skipUnless(hasattr(proxy, "error_class"), "proxy.py live-evaluation patch not applied yet")
class ProxyLiveTests(Sandbox):
    def test_error_class_buckets(self):
        class Limited(Exception):
            status_code = 429

        class Server(Exception):
            status_code = 503
        self.assertEqual(proxy.error_class(Limited()), "quota")
        self.assertEqual(proxy.error_class(Server()), "upstream_5xx")
        self.assertEqual(proxy.error_class(TimeoutError()), "timeout")
        self.assertEqual(proxy.error_class(urllib.error.URLError("down")), "connection")
        self.assertEqual(proxy.error_class(ValueError()), "internal")

    def test_run_subscription_records_error_class_latency_and_delivery(self):
        cfg = copy.deepcopy(router.read_config())
        cfg["routes"]["subscription"] = [
            {"provider": "openai-codex", "model": "gpt-x", "credential": "openai-codex"},
            {"provider": "opencode-console", "model": "kimi", "credential": "opencode-go"}]
        handler = proxy.Handler.__new__(proxy.Handler)
        handler.cfg = cfg
        body = {"messages": [user("hi")]}
        handler.eval_ctx = proxy.live_observe("sid1", body["messages"], cfg)

        class Quota(Exception):
            status_code = 429
        from types import SimpleNamespace as N
        ok = N(choices=[N(message=N(content="hello", tool_calls=None), finish_reason="stop")],
               usage=N(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        decision = {"route": "subscription", "provider": "openai-codex", "model": "gpt-x", "reason": "jev",
                    "workload": "coding"}
        with patch.object(proxy, "codex_completion", side_effect=Quota()), \
             patch.object(proxy, "subscription_completion", return_value=ok), \
             patch.object(proxy, "record_event") as rec, \
             patch.object(proxy.auth_health, "record_failure"):
            handler.run_subscription(body, decision, "sid1")
        err, done = rec.call_args_list
        self.assertEqual(err.kwargs["error_class"], "quota")
        self.assertIsInstance(done.kwargs["latency_ms"], int)
        with store.connect() as db:
            row = store.get_session_turn(db, "sid1")
        self.assertEqual((row["status"], row["model"]), ("delivered", "kimi"))

    def test_live_observe_never_raises(self):
        with patch.object(proxy.evolution_live, "observe_request", side_effect=sqlite3.OperationalError):
            self.assertIsNone(proxy.live_observe("s", [user("x")], {}))
        self.assertIsNone(proxy.live_observe("s", [user("x")], {"evolution": {"live_labeling": False}}))


SPEC = importlib.util.spec_from_file_location(
    "rw_report_live", Path(__file__).resolve().parents[1] / "integrations" / "hermes" / "routewise-status" / "report.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)


class HermesFeedbackCommandTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"ROUTEWISE_STATUS_URL": "https://rw.example.test/v1",
                                      "ROUTEWISE_REMOTE_API_KEY": "fixture-token",
                                      "HERMES_HOME": tempfile.mkdtemp()})
        env.start()
        self.addCleanup(env.stop)

    def test_good_and_bad_post_verdict(self):
        seen = []

        def opener(req, timeout):
            seen.append((req.full_url, req.get_method(), json.loads(req.data)))
            return io.BytesIO(json.dumps({"status": "recorded", "provider": "p", "model": "m",
                                          "label": "accepted"}).encode())
        self.assertIn("p/m yanıtı olumlu", report.build("good", opener=opener))
        self.assertIn("olumsuz", report.build("kötü", opener=opener))
        self.assertEqual(seen[0], ("https://rw.example.test/api/feedback", "POST", {"verdict": "good"}))
        self.assertEqual(seen[1][2], {"verdict": "bad"})

    def test_no_turn_and_unreachable(self):
        def missing(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)

        def down(req, timeout):
            raise OSError("down")
        self.assertIn("bulunamadı", report.build("bad", opener=missing))
        self.assertIn("ulaşılamadı", report.build("bad", opener=down))
        self.assertIn("good|bad", report.build("help"))


if __name__ == "__main__":
    unittest.main()
