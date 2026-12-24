"""Which paid models there are today, and which one is chosen. For the two adapters (claude_bridge.py, plan_bridge.py) and
for Settings (scripts/model.py). Until 2026-12-24 the names were written into the code, and "Opus" stayed Opus 5.5 after
5.6 had come out.

Where the names come from, all at once, and what is found is put together:
  - Anthropic's public page of models, and its page of prices (no key needed, nothing about him is sent);
  - Anthropic's list for his API key, where he has stored one: what that key may use;
  - Claude Code and Codex, where they are installed: what they offer themselves.
What was found is kept in ~/Library/Caches/righthand/models.json. Without a network the last list counts, and without one
the names below. Looked at when Settings > Model opens and, by the adapter that is in use, twice a day.

A choice is a model ("claude-opus-5-6"), or a kind of model ("opus"): then always the newest of that kind. Standard library
only; works with Python 3.9.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

CACHE = Path.home() / "Library" / "Caches" / "righthand" / "models.json"
ENV_FILE = Path.home() / ".config" / "righthand" / "machine.env"
KEY_FILE = Path.home() / ".config" / "righthand" / "anthropic-api-key"
DOCS = "https://platform.claude.com/docs/en/about-claude/"
API = "https://api.anthropic.com/v1/models?limit=100"
# A name goes into a command and into requests, and it may come from a web page: nothing else gets through.
ID = re.compile(r"claude-([a-z]{3,12})-(\d{1,2})(?:-(\d{1,2}))?(?:-(\d{8}))?")
KINDS = ("opus", "sonnet", "haiku", "fable")   # in this order in Settings; one that is new comes after them
VERIFIED_ONLY = ("mythos",)                    # shown only where Anthropic's own list for the key has it
# as of 2026-12-24: dollars per million tokens for input, a cache write for an hour, a cache read, output
KNOWN = [("claude-opus-5-6", (4.0, 8.0, 0.20, 20.0)), ("claude-sonnet-5-6", (2.0, 4.0, 0.10, 10.0)), ("claude-haiku-5-5", (0.10, 0.20, 0.01, 0.50)),
         ("claude-fable-5-2", (8.0, 16.0, 0.20, 40.0)), ("claude-opus-5-5", (4.0, 8.0, 0.20, 20.0)), ("claude-sonnet-5-5", (2.0, 4.0, 0.10, 10.0))]


def model(mid: str) -> dict | None:
    """{"id", "name", "kind", "version"} of a Claude model's id; None for anything that is not one."""
    m = ID.fullmatch(mid or "")
    if not m:
        return None
    number = m[2] + (f".{m[3]}" if m[3] else "")
    return {"id": mid, "name": f"Claude {m[1].capitalize()} {number}", "kind": m[1], "version": [int(m[2]), int(m[3] or 0)]}


def _together(found: list[dict]) -> list[dict]:
    """One entry for each model, the newest first. A dated id and one without a date are the same model: the short one stays."""
    best: dict = {}
    for f in found:
        m = model(f["id"])
        if not m:
            continue
        key = (m["kind"], tuple(m["version"]))
        old = best.get(key)
        ids = sorted({f["id"], *([old["id"]] if old else [])}, key=len)
        best[key] = {**m, **(old or {}), **{k: v for k, v in f.items() if v}, "id": ids[0]}
    return sorted(best.values(), key=lambda m: (KINDS.index(m["kind"]) if m["kind"] in KINDS else len(KINDS), m["kind"], [-n for n in m["version"]]))


def built_in() -> dict:
    return {"at": 0, "claude": _together([{"id": i, "price": list(p)} for i, p in KNOWN]), "codex": []}


def known() -> dict:
    """What was found last. {"at", "claude": [{"id", "name", "kind", "version", "price"?, "key"?}], "codex": [{"id", "name", "usual"}]}"""
    try:
        got = json.loads(CACHE.read_text())
        claude = _together([m for m in got["claude"] if isinstance(m, dict) and isinstance(m.get("id"), str)])
        codex = [m for m in got.get("codex") or [] if isinstance(m, dict) and codex_id(m.get("id"))]
        if claude:
            return {"at": float(got.get("at") or 0), "claude": claude, "codex": codex}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return built_in()


def codex_id(mid) -> bool:
    return isinstance(mid, str) and re.fullmatch(r"[a-z0-9][a-z0-9.\-]{1,60}", mid) is not None


# ------------------------------------------------------------------------------------------ looking

def _get(url: str, headers: dict | None = None, timeout: float = 8) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Righthand", **(headers or {})}), timeout=timeout) as r:
        return r.read(3_000_000)


def from_page(text: str) -> list[dict]:
    """The page of models: every model that is still served has a page of its own, whose address holds its name."""
    out = []
    for line in text.splitlines():
        m = re.match(r"\|\s*\[Claude [^\]]+\]\(https://platform\.claude\.com/docs/en/models/([a-z0-9-]+)/overview\)(.*)", line)
        if m and model("claude-" + m[1]) and "limited availability" not in m[2] and "retired" not in m[2]:
            out.append({"id": "claude-" + m[1]})
    return out


def from_prices(text: str) -> dict:
    """The table of prices -> {(kind, version): [input, cache write for an hour, cache read, output]}. Where a model has
    several rows (by the length of the prompt), the first counts."""
    out: dict = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        m = re.match(r"Claude ([A-Z][a-z]+) (\d+)(?:\.(\d+))?(?=\s|$|\()", cells[0]) if len(cells) == 6 else None
        dollars = [re.match(r"\$([\d.]+) / MTok", c) for c in cells[1:]]
        if m and all(dollars):
            p = [float(d[1]) for d in dollars]
            out.setdefault((m[1].lower(), (int(m[2]), int(m[3] or 0))), [p[0], p[2], p[3], p[4]])
    return out


def _key() -> str:
    try:
        text = KEY_FILE.read_text().strip()
    except OSError:
        return ""
    return text if text.startswith("sk-ant-") and "\n" not in text else ""


def _talk(cmd: list[str], say: list[dict], done, env: dict, timeout: float = 12) -> dict:
    """Starts a program that speaks JSON lines, says these, and gives back the first line for which done() is true."""
    out: dict = {}
    with tempfile.TemporaryDirectory(prefix="righthand-") as empty:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env, cwd=empty)
        end = threading.Timer(timeout, p.kill)
        end.start()
        try:
            for one in say:
                p.stdin.write(json.dumps(one) + "\n")  # type: ignore[union-attr]
            p.stdin.flush()  # type: ignore[union-attr]
            for line in p.stdout:  # type: ignore[union-attr]
                try:
                    got = json.loads(line)
                except ValueError:
                    continue
                if isinstance(got, dict) and done(got):
                    out = got
                    break
        except OSError:
            pass
        finally:
            end.cancel()
            p.kill()
            p.wait()
            for f in (p.stdin, p.stdout):
                try:
                    f.close()  # type: ignore[union-attr]
                except OSError:
                    pass
    return out


def from_claude_code(path: str, env: dict) -> list[dict]:
    """Asked without a question to a model: nothing of the plan is used."""
    got = _talk([path, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                 "--strict-mcp-config", "--setting-sources", ""],
                [{"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}}],
                lambda d: d.get("type") == "control_response", env)
    models = ((got.get("response") or {}).get("response") or {}).get("models") or []
    return [{"id": str(m.get("resolvedModel") or m.get("value") or "")} for m in models if isinstance(m, dict)]


def from_codex(path: str, env: dict) -> list[dict]:
    got = _talk([path, "app-server"], [{"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "righthand", "version": "1"}}},
                                       {"method": "initialized"}, {"id": 2, "method": "model/list", "params": {}}], lambda d: d.get("id") == 2, env)
    data = (got.get("result") or {}).get("data") or []
    return [{"id": m.get("id") or m.get("model"), "name": str(m.get("displayName") or m.get("id"))[:60], "usual": bool(m.get("isDefault"))}
            for m in data if isinstance(m, dict) and not m.get("hidden") and codex_id(m.get("id") or m.get("model"))]


_looking = threading.Lock()


def look(claude: str = "", codex: str = "", env: dict | None = None, older_than: float = 0) -> dict:
    """Asks everybody at once and keeps what they say. claude, codex: the paths of the two tools, where they are there; env:
    the environment they are to run in. A source that does not answer changes nothing."""
    with _looking:
        before = known()
        if time.time() - before["at"] < older_than and (before["codex"] or not codex):  # the adapter for Claude does not ask Codex
            return before
        got: dict = {}

        def one(name: str, ask) -> None:
            try:
                got[name] = ask()
            except Exception:  # noqa: BLE001  no network, another format, a key that was taken back
                pass
        env = env if env is not None else dict(os.environ)
        jobs = {"page": lambda: from_page(_get(DOCS + "models/overview.md").decode("utf-8", "replace")),
                "prices": lambda: from_prices(_get(DOCS + "pricing.md").decode("utf-8", "replace"))}
        key = _key()
        if key:
            jobs["key"] = lambda: [{"id": str(m.get("id")), "key": True} for m in
                                   json.loads(_get(API, {"x-api-key": key, "anthropic-version": "2023-06-01"}))["data"]]
        if claude:
            jobs["claude"] = lambda: from_claude_code(claude, env)
        if codex:
            jobs["codex"] = lambda: from_codex(codex, env)
        threads = [threading.Thread(target=one, args=j, daemon=True) for j in jobs.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        said = [m for name in ("page", "key", "claude") for m in got.get(name) or []]
        allowed = {m["id"] for m in got.get("key") or []}
        said = [m for m in said if (model(m["id"]) or {}).get("kind") not in VERIFIED_ONLY or m["id"] in allowed]
        if not _together(said) and not got.get("codex"):
            return before  # nobody answered
        # Claude Code answers without a network too, and its own list lags behind: alone it takes nothing away, and it is
        # looked again soon.
        whole = bool(got.get("page") or got.get("key"))
        out = {"at": time.time() if whole else before["at"], "claude": _together(said if whole else [*before["claude"], *said]), "codex": got.get("codex") or before["codex"]}
        prices = {**{(m["kind"], tuple(m["version"])): m["price"] for m in [*built_in()["claude"], *before["claude"]] if m.get("price")}, **(got.get("prices") or {})}
        for m in out["claude"]:
            if prices.get((m["kind"], tuple(m["version"]))):
                m["price"] = prices[(m["kind"], tuple(m["version"]))]
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            new = CACHE.with_name(f"{CACHE.name}.{os.getpid()}")
            new.write_text(json.dumps(out))
            os.replace(new, CACHE)
        except OSError:
            pass
        return out


# ------------------------------------------------------------------------------------------ choosing

def newest(kind: str, among: list[dict], without: set | frozenset = frozenset()) -> str:
    return next((m["id"] for m in among if m["kind"] == kind and m["id"] not in without), "")


def price(mid: str) -> list:
    """Dollars per million tokens: input, a cache write for an hour, a cache read, output. Of one that is not known, what
    the newest of its kind costs."""
    m, all_of_them = model(mid) or {}, known()["claude"]
    for fits in (lambda x: x["kind"] == m.get("kind") and x["version"] == m.get("version"), lambda x: x["kind"] == m.get("kind"), lambda x: x["kind"] == "opus"):
        for x in all_of_them:
            if x.get("price") and fits(x):
                return x["price"]
    return list(KNOWN[0][1])


def settings() -> dict:
    """The lines about the assistant in machine.env."""
    out = {}
    try:
        for line in ENV_FILE.read_text().splitlines():
            m = re.match(r"""\s*(RIGHTHAND_ASSISTANT_(?:VIA|MODEL|EFFORT))\s*=\s*(["']?)(.*?)\2\s*$""", line)
            if m:
                out[m[1]] = m[3].strip()
    except OSError:
        pass
    return out


class Chosen:
    """The model chosen in Settings, as it is now: another choice counts from the next question on, and nothing has to be
    started again for it. machine.env is looked at for each question, and read when it has changed."""

    def __init__(self, via: str, usual: str = "opus") -> None:
        self.via, self.usual = via, usual
        self.stamp: object = None
        self.model = os.environ.get("RIGHTHAND_ASSISTANT_MODEL", "").strip()
        self.effort = os.environ.get("RIGHTHAND_ASSISTANT_EFFORT", "").strip()
        self.not_there: dict[str, float] = {}   # listed, but refused here: too new for this Claude Code, or not in the plan

    def _read(self) -> None:
        try:
            s = ENV_FILE.stat()
            stamp = (s.st_mtime_ns, s.st_size, s.st_ino)
        except OSError:
            return
        if stamp == self.stamp:
            return
        self.stamp = stamp
        now = settings()
        if now.get("RIGHTHAND_ASSISTANT_VIA", "").lower() == self.via:  # else this adapter is about to be replaced
            self.model, self.effort = now.get("RIGHTHAND_ASSISTANT_MODEL", ""), now.get("RIGHTHAND_ASSISTANT_EFFORT", "")

    def now(self) -> tuple[str, str]:
        """(the model's id, the effort). For Codex the id may be "": the model the plan itself offers."""
        self._read()
        effort = self.effort if self.effort in ("low", "medium", "high", "xhigh", "max") else "low"  # it acts step by step: speed matters most
        if self.via == "codex":
            return (self.model if codex_id(self.model) and not self.model.startswith("claude") else ""), effort
        if model(self.model):
            return self.model, effort
        gone = {m for m, at in self.not_there.items() if time.time() - at < 6 * 3600}
        kind = self.model or self.usual
        for wish in (kind, self.usual):  # a kind that a list leaves out is looked for in the other before another kind is taken
            for among in (known()["claude"], built_in()["claude"]):
                mid = newest(wish, among, gone)
                if mid:
                    return mid, effort
        return KNOWN[0][0], effort

    def refused(self, mid: str) -> bool:
        """This model cannot be used here. True: he follows the newest of its kind, and the one before it is taken for now.
        Another kind never is: it may cost forty times as much."""
        if model(self.model) or self.via == "codex":
            return False   # exactly this one was chosen: he is told
        self.not_there[mid] = time.time()
        now = self.now()[0]
        if now != mid and (model(now) or {}).get("kind") == (model(mid) or {}).get("kind"):
            return True
        self.not_there.clear()   # there is none left of this kind, so it is not the model: he is told, and it is tried again
        return False


def keep_up(claude: str = "", codex: str = "", env: dict | None = None, every: float = 12 * 3600, log=lambda m: None) -> None:
    """For the adapter in use: looks now and then, so that the newest model is known without Settings being opened."""
    while True:
        try:
            before = {k: newest(k, known()["claude"]) for k in KINDS}
            after = {k: newest(k, look(claude, codex, env, older_than=every)["claude"]) for k in KINDS}
            for k in KINDS:
                if after[k] != before[k]:
                    log(f"the newest {k} is {after[k] or 'none'} now (before: {before[k] or 'none'})")
        except Exception as e:  # noqa: BLE001
            log(f"looking for new models failed: {type(e).__name__}: {e}")
        time.sleep(3600)
