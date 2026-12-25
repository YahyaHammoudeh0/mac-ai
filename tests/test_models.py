#!/usr/bin/env python3
"""Which paid models there are, which one is used, and that another choice counts from the next question on. Anthropic's
pages, Claude Code and the sign-in are stood in for: no model, no network, nothing outside a temporary folder.

    python3 tests/test_models.py
"""
import atexit
import http.client
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
CONF = HOME / ".config" / "righthand"
CONF.mkdir(parents=True)
ENV = CONF / "machine.env"
CLAUDE = HOME / "claude"      # stands in for Claude Code: answers with the model it was started with
TOLD = HOME / "started.jsonl"
REFUSES = HOME / "refuses"
CLAUDE.write_text(f'''#!{sys.executable}
import json, os, sys, time
a = sys.argv[1:]
if a[:1] == ["auth"]:
    print(json.dumps({{"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}})); sys.exit()
say = lambda o: print(json.dumps(o), flush=True)
model = a[a.index("--model") + 1] if "--model" in a else ""
if model:
    open({str(TOLD)!r}, "a").write(json.dumps({{"model": model, "effort": a[a.index("--effort") + 1]}}) + "\\n")
for line in sys.stdin:
    d = json.loads(line)
    if d["type"] == "control_request":
        say({{"type": "control_response", "response": {{"response": {{"models": [{{"value": "opus", "resolvedModel": "claude-opus-5-5"}}, {{"value": "claude-haiku-4-5-20251001"}}]}}}}}}); continue
    if model in open({str(REFUSES)!r}).read().split():
        say({{"type": "result", "is_error": True, "result": f"There's an issue with the selected model ({{model}}). It may not exist or you may not have access to it."}}); continue
    text = f"{{model}} heard: " + " / ".join(b["text"] for b in d["message"]["content"] if b["type"] == "text")
    say({{"type": "stream_event", "event": {{"type": "message_start", "message": {{"usage": {{}}}}}}}})
    say({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": text}}}}}})
    say({{"type": "result", "is_error": False, "result": text}})
''')
CLAUDE.chmod(0o755)
os.environ.update(HOME=str(HOME), RIGHTHAND_ASSISTANT_VIA="claude-code", RIGHTHAND_CLAUDE_CODE_BIN=str(CLAUDE))
sys.path[:0] = [str(REPO / "llm"), str(REPO / "agent")]
import catalog  # noqa: E402
import core  # noqa: E402
import plan_bridge as bridge  # noqa: E402
import service  # noqa: E402

LOG = []
POPEN = bridge.subprocess.Popen
bridge.log = LOG.append
core.log = LOG.append
spec = importlib.util.spec_from_file_location("model_script", REPO / "scripts" / "model.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

PAGE = """| [Claude Fable 5.2](https://platform.claude.com/docs/en/models/fable-5-2/overview) | 1M tokens | $8 / MTok |
| [Claude Opus 6.1](https://platform.claude.com/docs/en/models/opus-6-1/overview) | 1M tokens | $4 / MTok |
| [Claude Opus 5.10](https://platform.claude.com/docs/en/models/opus-5-10/overview) | 1M tokens | $4 / MTok |
| [Claude Opus 5.9](https://platform.claude.com/docs/en/models/opus-5-9/overview) | 1M tokens | $4 / MTok |
| [Claude Mythos 6](https://platform.claude.com/docs/en/models/mythos-6/overview) ([limited availability](https://support.claude.com/x)) | 1M |
| Claude Opus 4 ([retired, except elsewhere](https://platform.claude.com/x)) | 200K tokens |
| [Claude Evil 1](https://platform.claude.com/docs/en/models/opus-5;rm -rf/overview) | x |
| [Claude Evil 2](https://evil.example/docs/en/models/opus-9-9/overview) | x |"""
PRICES = """| Claude Opus 6.1 | $3 / MTok | $3.75 / MTok | $6 / MTok | $0.15 / MTok<sup>2</sup> | $15 / MTok |
| Claude Haiku 5.5 (for prompts up to 100,000 tokens) | $0.10 / MTok | $0.125 / MTok | $0.20 / MTok | $0.01 / MTok | $0.50 / MTok |
| Claude Haiku 5.5 (for prompts over 100,000 tokens) | $0.50 / MTok | $0.625 / MTok | $1 / MTok | $0.05 / MTok | $2.50 / MTok |
| Claude Opus 6.1 | $1.50 / MTok | $7.50 / MTok |"""


def choose(model="", via="claude-code", **more):
    lines = [f'RIGHTHAND_ASSISTANT_VIA="{via}"', *([f'RIGHTHAND_ASSISTANT_MODEL="{model}"'] if model else []), *(f'{k}="{v}"' for k, v in more.items())]
    new = ENV.with_name("new")
    new.write_text("# his\n" + "\n".join(lines) + "\n")
    os.replace(new, ENV)


class Models(unittest.TestCase):
    def setUp(self):
        for f in (catalog.CACHE, catalog.KEY_FILE):
            if f.exists():
                f.unlink()

    def look(self, page=PAGE, prices=PRICES, key=None, claude="", **more):
        def get(url, headers=None, timeout=8):
            if "api.anthropic" in url:
                self.assertEqual(headers["x-api-key"], "sk-ant-test")
                return json.dumps({"data": [{"id": i} for i in key]}).encode()
            got = page if "overview" in url else prices
            if got is None:
                raise OSError("no network")
            return got.encode()
        if key is not None:
            catalog.KEY_FILE.write_text("sk-ant-test\n")
        with mock.patch.object(catalog, "_get", get):
            return catalog.look(claude, **more)

    def test_only_names_of_models_get_through(self):
        for bad in ("claude-opus-5;rm -rf ~", "--dangerously-skip-permissions", "claude-opus-5-6 --x", "opus", "", None, "claude-Opus-5", "gpt-6", "claude-opus-5-6\n"):
            self.assertIsNone(catalog.model(bad), bad)
        self.assertEqual(catalog.model("claude-haiku-4-5-20251001"), {"id": "claude-haiku-4-5-20251001", "name": "Claude Haiku 4.5", "kind": "haiku", "version": [4, 5]})
        for bad in ("-x", "a b", "", None, "$(x)", "x" * 80):
            self.assertFalse(catalog.codex_id(bad), bad)

    def test_what_the_pages_say(self):
        got = self.look()
        self.assertEqual([m["id"] for m in got["claude"]], ["claude-opus-6-1", "claude-opus-5-10", "claude-opus-5-9", "claude-fable-5-2"], "5.10 comes after 5.9")
        self.assertEqual(got["claude"][0]["price"], [3.0, 6.0, 0.15, 15.0])
        self.assertEqual(catalog.known(), got)
        self.assertEqual(catalog.price("claude-opus-6-1"), [3.0, 6.0, 0.15, 15.0])
        self.assertEqual(catalog.price("claude-opus-7"), [3.0, 6.0, 0.15, 15.0], "of one it does not know: what the newest of its kind costs")

    def test_everybody_together(self):
        got = self.look(key=["claude-mythos-6", "claude-haiku-4-5-20251001", "claude-opus-6-1"], claude=str(CLAUDE))
        self.assertEqual([m["id"] for m in got["claude"]], ["claude-opus-6-1", "claude-opus-5-10", "claude-opus-5-9", "claude-opus-5-5", "claude-haiku-4-5-20251001",
                                                            "claude-fable-5-2", "claude-mythos-6"])
        self.assertTrue(got["claude"][0]["key"])

    def test_without_a_network(self):
        first = catalog.known()
        self.assertEqual(catalog.newest("opus", first["claude"]), "claude-opus-5-6", "built in")
        self.assertEqual(self.look(page=None, prices=None), first)
        self.assertFalse(catalog.CACHE.exists())
        self.look()
        self.assertEqual(self.look(page=None, prices=None)["claude"][0]["id"], "claude-opus-6-1", "the last list counts")
        self.look(page="<html>another format</html>", prices="")
        self.assertEqual(catalog.known()["claude"][0]["id"], "claude-opus-6-1")

    def test_claude_code_alone_takes_nothing_away(self):
        """Without a network it still answers, and names what was the newest when it was made."""
        self.look()
        at = catalog.known()["at"]
        got = self.look(page=None, prices=None, claude=str(CLAUDE))
        self.assertEqual(got["claude"][0]["id"], "claude-opus-6-1")
        self.assertIn("claude-opus-5-5", [m["id"] for m in got["claude"]])
        self.assertEqual(got["at"], at, "looked again soon")
        self.assertEqual(self.look()["claude"][0]["price"], [3.0, 6.0, 0.15, 15.0])

    def test_not_asked_all_the_time(self):
        self.look()
        self.assertEqual(self.look(page="", older_than=600)["claude"][0]["id"], "claude-opus-6-1")
        with mock.patch.object(catalog, "from_codex", return_value=[{"id": "gpt-6-luna", "name": "GPT-6-Luna", "usual": True}]) as asked:
            for _ in range(3):  # the list is new, but nobody has asked Codex yet
                self.assertEqual(self.look(older_than=600, codex="/bin/codex")["codex"][0]["id"], "gpt-6-luna")
        asked.assert_called_once()
        self.assertEqual(self.look()["codex"][0]["id"], "gpt-6-luna", "kept when only the others are asked")

    def test_a_broken_list(self):
        catalog.CACHE.parent.mkdir(parents=True, exist_ok=True)
        for bad in ("{", "[]", '{"claude": []}', '{"claude": [{"id": "rm -rf"}, 3], "at": 1}'):
            catalog.CACHE.write_text(bad)
            self.assertEqual(catalog.known(), catalog.built_in(), bad)

    # ---- which one is used

    def test_the_newest_of_its_kind(self):
        choose("opus")
        c = catalog.Chosen("claude-code")
        self.assertEqual(c.now(), ("claude-opus-5-6", "low"))
        self.look()
        self.assertEqual(c.now()[0], "claude-opus-6-1", "a new one is out")
        choose("claude-opus-5-9", RIGHTHAND_ASSISTANT_EFFORT="high")
        self.assertEqual(c.now(), ("claude-opus-5-9", "high"), "exactly this one")
        choose("fable", RIGHTHAND_ASSISTANT_EFFORT="$(x)")
        self.assertEqual(c.now(), ("claude-fable-5-2", "low"))
        choose("; rm -rf ~")
        self.assertEqual(c.now()[0], "claude-opus-6-1")
        choose()
        self.assertEqual(c.now()[0], "claude-opus-6-1", "none chosen")
        choose("sonnet")
        self.assertEqual(c.now()[0], "claude-sonnet-5-6", "a kind that the list leaves out")

    def test_one_that_is_refused(self):
        self.look()
        choose("opus")
        c = catalog.Chosen("claude-code")
        self.assertTrue(c.refused("claude-opus-6-1"))
        self.assertEqual(c.now()[0], "claude-opus-5-10")
        choose("claude-opus-6-1")
        self.assertFalse(c.refused("claude-opus-6-1"), "he chose exactly this one, and is told")
        choose("fable")
        self.assertFalse(c.refused("claude-fable-5-2"), "there is no other of its kind")
        self.assertEqual(c.now()[0], "claude-fable-5-2", "never another kind: it may cost forty times as much")

    def test_another_way_is_not_for_this_adapter(self):
        choose("claude-opus-5-9")
        c = catalog.Chosen("claude-code")
        c.now()
        choose("gpt-6-luna", via="codex")
        self.assertEqual(c.now()[0], "claude-opus-5-9")
        self.assertEqual(catalog.Chosen("codex").now()[0], "gpt-6-luna")
        choose(via="codex")
        self.assertEqual(catalog.Chosen("codex").now()[0], "", "the one the plan offers")


class Asking(unittest.TestCase):
    """The adapter for a subscription, with the stand-in for Claude Code."""
    @classmethod
    def setUpClass(cls):
        cls.srv = bridge.Server(("127.0.0.1", 0), bridge.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.clean()
        self.addCleanup(self.clean)

    def clean(self):
        for s in [*bridge.SESSIONS.values()]:
            s.close()
        bridge.SPARE.update(session=None, key="", at=0.0)
        bridge.CHOSEN.not_there.clear()
        TOLD.write_text("")
        REFUSES.write_text("")
        if catalog.CACHE.exists():
            catalog.CACHE.unlink()

    def post(self, path, body):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=15)
        c.request("POST", path, json.dumps(body))
        r = c.getresponse()
        got = r.status, r.read().decode()
        c.close()
        return got

    TOOLS = [{"type": "function", "function": {"name": "look", "parameters": {"type": "object", "properties": {}}}}]

    def ask(self, *said, stream=False, tools=True):
        roles = ["user", "assistant"] * 9
        body = {"messages": [{"role": "system", "content": "Be brief."}, *({"role": r, "content": s} for r, s in zip(roles, said))], "stream": stream}
        if tools:
            body["tools"] = self.TOOLS
        status, got = self.post("/v1/chat/completions", body)
        if status != 200:
            return status, json.loads(got)["error"]["message"]
        if not stream:
            return json.loads(got)["choices"][0]["message"]["content"]
        parts = [json.loads(x[5:]) for x in got.split("\n\n") if x.startswith("data: {")]
        return "".join(((p.get("choices") or [{}])[0].get("delta") or {}).get("content") or "" for p in parts)

    def started(self):
        return [json.loads(x)["model"] for x in TOLD.read_text().splitlines()]

    def until(self, what):
        end = time.time() + 8
        while not what() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(what())

    def test_another_choice_counts_from_the_next_question(self):
        choose("claude-opus-5-5")
        self.assertEqual(self.ask("one"), "claude-opus-5-5 heard: one")
        choose("claude-sonnet-5-6")
        self.assertEqual(self.ask("two"), "claude-sonnet-5-6 heard: two")
        # in the middle of a conversation: the new model is told what was said
        got = self.ask("one", "claude-opus-5-5 heard: one", "and now?")
        self.assertTrue(got.startswith("claude-sonnet-5-6 heard: ") and "The owner: one" in got and got.endswith("and now?"), got)

    def test_a_conversation_goes_on_with_the_same_model(self):
        choose("opus")
        self.ask("one", tools=False)
        self.assertEqual(self.ask("one", "x", "two", tools=False), "claude-opus-5-6 heard: two")
        self.assertEqual(self.started(), ["claude-opus-5-6"])

    def test_the_newest_is_refused_here(self):
        choose("opus")
        REFUSES.write_text("claude-opus-5-6")
        for stream in (False, True):
            self.assertEqual(self.ask("one", stream=stream), "claude-opus-5-5 heard: one")
        self.assertEqual(set(self.started()), {"claude-opus-5-6", "claude-opus-5-5"})
        self.assertTrue(any("cannot be used here" in x for x in LOG))

    def test_how_claude_code_says_no(self):
        for said in ("There's an issue with the selected model (claude-opus-9). It may not exist or you may not have access to it.",
                     "Claude Code 2.1.332 does not support this model; version 2.2.0 or newer is required", "Claude Opus is not available with the Claude Pro plan."):
            self.assertTrue(bridge.NO_SUCH_MODEL.search(said), said)
        for said in ("You've hit your limit. It resets at 3pm.", "API Error: 529 Overloaded", "Not logged in"):
            self.assertFalse(bridge.NO_SUCH_MODEL.search(said), said)

    def test_a_codex_that_does_not_start_well_does_not_stay(self):
        codex = HOME / "codex"
        codex.write_text(f"#!{sys.executable}\nimport json, sys\nfor line in sys.stdin:\n    d = json.loads(line)\n"
                         "    if 'id' in d: print(json.dumps({'id': d['id'], 'error': {'message': 'no'}}), flush=True)\n")
        codex.chmod(0o755)
        procs = []
        with mock.patch.object(bridge, "BIN", str(codex)), mock.patch.object(bridge.subprocess, "Popen", lambda *a, **k: procs.append(POPEN(*a, **k)) or procs[-1]):
            with self.assertRaises(bridge.BridgeError):
                bridge.CodexServer()
        self.assertIsNotNone(procs[0].wait(5))

    def test_exactly_one_is_refused(self):
        choose("claude-opus-5-6")
        REFUSES.write_text("claude-opus-5-6")
        for stream in (False, True):
            status, why = self.ask("one", stream=stream)
            self.assertEqual(status, 502)
            self.assertIn("issue with the selected model", why)

    def test_ready_before_he_asks(self):
        choose("opus")
        self.assertEqual(self.post("/warm", {"messages": [{"role": "system", "content": "Be brief."}], "tools": self.TOOLS})[0], 200)
        self.until(lambda: bridge.SPARE["session"] is not None)
        ready = bridge.SPARE["session"]
        self.post("/warm", {"messages": [{"role": "system", "content": "Be brief."}], "tools": self.TOOLS})
        time.sleep(0.1)
        self.assertIs(bridge.SPARE["session"], ready, "started twice for one question")
        self.assertEqual(self.ask("one"), "claude-opus-5-6 heard: one")
        self.assertIn(ready, bridge.SESSIONS.values())
        self.assertEqual(ready.turns, 1, "another process answered")

    def test_ready_with_the_model_he_has_just_picked(self):
        choose("claude-opus-5-5")
        self.ask("one")
        self.until(lambda: bridge.SPARE["session"] is not None)
        with mock.patch.object(bridge.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.02))):
            threading.Thread(target=bridge.watch_choice, daemon=True).start()
            time.sleep(0.1)
            choose("haiku")
            self.until(lambda: bridge.SPARE["session"] is not None and bridge.SPARE["session"].model == "claude-haiku-5-5")

    def test_the_sign_in_is_asked_behind_the_question(self):
        bridge._login.update(at=time.time() - 300, info={"loggedIn": True, "plan": "Claude Max"})
        gate = threading.Event()

        def slow(*a, **k):
            gate.wait(5)
            raise OSError
        with mock.patch.object(bridge.subprocess, "run", slow):
            t0 = time.time()
            self.assertTrue(bridge.login()["loggedIn"])
            self.assertLess(time.time() - t0, 0.5)
            gate.set()
            self.until(lambda: not bridge._login["info"].get("loggedIn"))
        bridge._login.update(at=0.0, info={})

    def test_what_it_says_of_itself(self):
        choose("opus")
        bridge.FIRST[:] = [("claude-opus-5-5", 3000)] * 5 + [("claude-opus-5-6", 5000)] * 20 + [("claude-opus-5-6", ms) for ms in (700, 900, 800) * 4]
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
        c.request("GET", "/health")
        h = json.loads(c.getresponse().read())
        c.close()
        self.assertEqual((h["model"], h["effort"], h["first_ms"]), ("claude-opus-5-6", "low", 800))


class WithAKey(unittest.TestCase):
    """The adapter for an Anthropic API key. Which model takes which setting cannot be looked up."""
    def setUp(self):
        try:
            import claude_bridge
        except ImportError:
            self.skipTest("this Python has no anthropic")
        self.b = claude_bridge
        if catalog.CACHE.exists():
            catalog.CACHE.unlink()
        self.b.log = LOG.append

    def asks(self, says_no):
        """Opens a request at a made-up Anthropic -> what was sent, one try after the other."""
        import anthropic
        sent = []

        class Stream:
            def __init__(self, kw):
                self.kw = kw

            def __enter__(self):
                sent.append(self.kw)
                why = says_no(self.kw)
                if why:
                    raise anthropic.BadRequestError(why, response=mock.Mock(status_code=400, headers={}), body=None)
                return self
        plain = mock.Mock(messages=mock.Mock(stream=lambda **kw: Stream(kw)))
        plain.beta.messages.stream = lambda **kw: Stream(kw)
        with mock.patch.object(self.b, "client", lambda: plain):
            self.b.Call({"messages": [{"role": "user", "content": "hello"}]})
        return sent

    def test_the_model_chosen_now(self):
        ENV.write_text('RIGHTHAND_ASSISTANT_VIA="anthropic-key"\nRIGHTHAND_ASSISTANT_MODEL="sonnet"\n')
        with mock.patch.object(self.b, "CLOUD_MODEL", "claude-opus-5-5"):
            self.assertEqual(self.b.to_claude({"messages": []})["model"], "claude-sonnet-5-6")
            self.assertEqual(self.b.to_claude({"messages": [], "model": "claude-opus-5-5"})["model"], "claude-sonnet-5-6", "only what the front door calls it")
            self.assertEqual(self.b.to_claude({"messages": [], "model": "claude-haiku-5-5"})["model"], "claude-haiku-5-5", "asked for by name")
        self.assertAlmostEqual(self.b._cost("claude-opus-5-6", mock.Mock(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_input_tokens=0, cache_creation_input_tokens=0)), 24.0)

    def test_an_answer_to_its_end(self):
        """Through its own address, with what it costs: this was broken once without a test saying so."""
        text = mock.Mock(type="text", text="four")
        usage = mock.Mock(input_tokens=1_000_000, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        msg = mock.Mock(content=[text], model="claude-opus-5-6", stop_reason="end_turn", usage=usage)
        text.text = "four"

        class Stream:
            text_stream = ["fo", "ur"]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def get_final_message(self):
                return msg
        ENV.write_text('RIGHTHAND_ASSISTANT_VIA="anthropic-key"\nRIGHTHAND_ASSISTANT_MODEL="opus"\n')
        catalog.KEY_FILE.write_text("sk-ant-test\n")
        srv = self.b.Server(("127.0.0.1", 0), self.b.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        fake = mock.Mock()
        fake.beta.messages.stream = lambda **kw: Stream()

        def ask(method, path, body=None):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request(method, path, json.dumps(body) if body else None)
            r = c.getresponse()
            return r.status, r.read().decode()
        said = {"messages": [{"role": "user", "content": "2+2"}]}
        with mock.patch.object(self.b, "client", lambda: fake):
            self.assertEqual(json.loads(ask("POST", "/v1/chat/completions", said)[1])["choices"][0]["message"]["content"], "four")
            stream = ask("POST", "/v1/chat/completions", {**said, "stream": True})[1]
        self.assertTrue(stream.rstrip().endswith("data: [DONE]"), stream[-200:])
        h = json.loads(ask("GET", "/health")[1])
        self.assertEqual((h["model"], h["requests"], h["spent_usd"]), ("claude-opus-5-6", 2, 8.0))

    def test_another_key(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            keys = []
            for key in ("sk-ant-one", "sk-ant-one", "sk-ant-two"):
                catalog.KEY_FILE.write_text(key + "\n")
                keys.append(self.b.client().api_key)
        self.assertEqual(keys, ["sk-ant-one", "sk-ant-one", "sk-ant-two"])

    def test_what_a_model_does_not_take(self):
        ENV.write_text('RIGHTHAND_ASSISTANT_VIA="anthropic-key"\nRIGHTHAND_ASSISTANT_MODEL="claude-opus-5"\n')
        self.b.NO_FALLBACK.clear()
        sent = self.asks(lambda kw: "fallbacks: not supported for this model" if "fallbacks" in kw else "effort: not supported" if "output_config" in kw else "")
        self.assertEqual([("fallbacks" in kw, "output_config" in kw) for kw in sent], [(True, True), (False, True), (False, False)])
        self.assertEqual(len(self.asks(lambda kw: "")), 1)
        with self.assertRaises(Exception):
            self.asks(lambda kw: "messages: too long")


class Choosing(unittest.TestCase):
    """scripts/model.py, and what the assistant service keeps of it."""
    PAID = {"RIGHTHAND_LLM_LOCAL_MODEL": "Qwen4-35B-A3B-oQ3h-mtp", "RIGHTHAND_ASSISTANT_VIA": "claude-code", "RIGHTHAND_ASSISTANT_MODEL": "claude-opus-5-5",
            "RIGHTHAND_ASSISTANT_URL": "http://127.0.0.1:8757/v1/chat/completions", "RIGHTHAND_CLAUDE_CODE_BIN": str(CLAUDE)}

    def test_only_what_takes_part_starts_again(self):
        change = lambda *a: script.labels(script.changes(dict(self.PAID), *a))  # noqa: E731
        with mock.patch.object(script, "find_tool", return_value="/bin/tool"), mock.patch.object(script, "downloaded", return_value=True):
            self.assertEqual(change("keep", "claude-code", "opus"), [], "another model of the same company: nothing")
            self.assertEqual(sorted(change("keep", "codex", "")), ["app.righthand.agent", "app.righthand.assistant"])
            self.assertEqual(sorted(change("keep", "local", "")), ["app.righthand.agent", "app.righthand.assistant"])
            self.assertIsNone(change("qwen3.5-9b", "keep", ""), "another model on this Mac: all of it")
            self.assertIsNone(change("none", "keep", ""))

    def test_a_wish_is_checked(self):
        with mock.patch.object(script, "find_tool", return_value="/bin/tool"):
            for bad in ("gpt-6", "--x", "opus 5"):
                with self.assertRaises(script.Refused):
                    script.changes(dict(self.PAID), "keep", "claude-code", bad)
            with self.assertRaises(script.Refused):
                script.changes(dict(self.PAID), "keep", "codex", "", "a b")
            self.assertEqual(script.changes(dict(self.PAID), "keep", "codex", "", "gpt-6-luna")["RIGHTHAND_ASSISTANT_MODEL"], "gpt-6-luna")
            self.assertIsNone(script.changes(dict(self.PAID), "keep", "codex", "", "usual")["RIGHTHAND_ASSISTANT_MODEL"])

    def test_applied_at_once(self):
        choose("claude-opus-5-5", RIGHTHAND_ASSISTANT_URL=self.PAID["RIGHTHAND_ASSISTANT_URL"], RIGHTHAND_CLAUDE_CODE_BIN=str(CLAUDE))
        said = []
        with mock.patch.object(script, "emit", lambda **k: said.append(k)), mock.patch.object(script, "recording", return_value=True), \
                mock.patch.object(script, "install", side_effect=AssertionError), mock.patch.object(script, "start_again", side_effect=AssertionError):
            self.assertEqual(script.apply("keep", "keep", "sonnet"), 0)
        self.assertEqual(said, [{"done": True, "changed": True}], "also during a call")
        self.assertIn('RIGHTHAND_ASSISTANT_MODEL="sonnet"', ENV.read_text())
        self.assertTrue(ENV.read_text().startswith("# his\n"))

    def test_a_restart_that_fails_goes_back(self):
        choose("claude-opus-5-5", RIGHTHAND_ASSISTANT_URL=self.PAID["RIGHTHAND_ASSISTANT_URL"], RIGHTHAND_CLAUDE_CODE_BIN=str(CLAUDE), RIGHTHAND_CODEX_BIN=str(CLAUDE))
        before, said = ENV.read_text(), []
        with mock.patch.object(script, "emit", lambda **k: said.append(k)), mock.patch.object(script, "recording", return_value=False), \
                mock.patch.object(script, "start_again", side_effect=OSError("full")):
            self.assertEqual(script.apply("keep", "codex", ""), 1)
        self.assertEqual(ENV.read_text(), before)
        self.assertIn("The settings are as they were before", said[-1]["error"])

    def test_settings_has_it_at_once(self):
        asked = []
        with mock.patch.object(service, "script", lambda *a, **k: (asked.append(a) or 200, {"claude": "opus", "n": len(asked)})), \
                mock.patch.object(service, "SPEECH_URL", "http://127.0.0.1:9"):
            service.MODEL_VIEW.clear()
            choose("opus")
            self.assertEqual([service.model_view()[1]["n"] for _ in range(3)], [1, 1, 1])
            self.assertEqual(service.model_view(look=True)[1]["n"], 2)
            choose("sonnet")
            self.assertEqual(service.model_view()[1]["n"], 3, "chosen anew since")
        self.assertEqual(asked, [("model.py", "status"), ("model.py", "status", "--look"), ("model.py", "status")])

    def test_the_island_says_it_has_opened(self):
        """What the adapter gets ready with must be what the question then comes with, or it is ready for nothing."""
        seen = {}

        class R:
            def close(self):
                pass

        def post(req, timeout=0):
            seen["url"], seen["body"] = req.full_url, json.loads(req.data)
            return R()

        def chat(messages, tools, *a, **k):
            seen.update(system=messages[0]["content"], tools=tools)
            return {"content": "done"}
        with mock.patch.object(core, "ASSISTANT_LLM_URL", "http://127.0.0.1:8757/v1/chat/completions"), mock.patch.object(core.urllib.request, "urlopen", post), \
                mock.patch.object(core, "chat", chat):
            core.prewarm("", actions=True, screen=True)
            core.run("What is this?", actions=True, screen=True, on_event=lambda e: None)
        self.assertEqual(seen["url"], "http://127.0.0.1:8757/warm")
        self.assertEqual(seen["body"], {"messages": [{"role": "system", "content": seen["system"]}], "tools": seen["tools"]})
        seen.clear()
        for url, told in (("http://127.0.0.1:8757/v1", "http://127.0.0.1:8757/warm"), ("https://ollama.example/v1", None)):  # no model on this Mac
            with mock.patch.dict(os.environ, {"RIGHTHAND_LLM_CLOUD_URL": url}), mock.patch.object(core, "LLM_CLOUD_URL", url), mock.patch.object(core, "ASSISTANT_LLM_URL", ""), \
                    mock.patch.object(core.urllib.request, "urlopen", post):
                core.prewarm("", actions=True, screen=True)
            self.assertEqual(seen.pop("url", None), told)


if __name__ == "__main__":
    unittest.main()
