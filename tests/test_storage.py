#!/usr/bin/env python3
"""Tests of measuring the disks and clearing build results (agent/storage.py, agent/tools/storage_tools.py), in a made-up
home folder. macOS is never asked for anything and nothing outside that folder is read or deleted.

    python3 tests/test_storage.py
"""
import atexit
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
HOME = Path(os.path.realpath(tempfile.mkdtemp(prefix="righthand-test-")))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
os.environ["HOME"] = str(HOME)
sys.path.insert(0, str(REPO / "agent"))
import core  # noqa: E402
import service  # noqa: E402
import storage  # noqa: E402

core.log = lambda m: None
storage.start = lambda: None
with mock.patch.object(core, "_wanted", lambda f: f.stem == "storage_tools"):
    core.load_tools()
tools = sys.modules.get("righthand_tools_storage_tools")
OLD = time.time() - 9 * storage.DAY
DISK = [{"name": "This Mac", "path": "/", "size": 500 * 10**9, "free": 20 * 10**9}]


def build(where: Path, old=True, project=False) -> Path:
    """What cargo leaves behind."""
    (where / "debug" / "deps").mkdir(parents=True)
    (where / "debug" / "deps" / "lib.rlib").write_bytes(b"x" * 5000)
    (where / ".rustc_info.json").write_text("{}")
    (where / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55")
    if project:
        (where / "Cargo.toml").write_text("")
    if old:
        for root, dirs, files in os.walk(where, topdown=False):
            for n in files + dirs:
                os.utime(os.path.join(root, n), (OLD, OLD))
        os.utime(where, (OLD, OLD))
    return where


def measured(sizes: dict, **more) -> None:
    """As if the disks had been measured just now. Sizes in GB."""
    storage._gone.clear()
    storage._save({"at": time.time(), "sizes": {str(p): int(g * 1e9 / 1024) for p, g in sizes.items()}, "totals": {"/": 0}, "left": [], "before": [], **more})


@unittest.skipUnless(tools, "only on a Mac")
class Storage(unittest.TestCase):
    def setUp(self):
        for p in HOME.iterdir():
            shutil.rmtree(p, ignore_errors=True)
        (HOME / "code").mkdir()
        storage._state, storage._scan, storage._tried = None, None, 0.0
        storage._gone.clear()
        for what in (mock.patch.object(storage, "mounts", lambda: [dict(d) for d in DISK]), mock.patch.object(storage, "in_use", lambda paths: set())):
            what.start()
            self.addCleanup(what.stop)

    def call(self, name, **args):
        return core.call_tool(name, args, limit=None)

    def clear_with_a_yes(self, **args):
        """As from the notch: the card, his yes, and the call that it was for."""
        said = service.risky_reason("storage_clear", args, "clear it")
        if said:
            tools.agreed("storage_clear", args)
        return said, self.call("storage_clear", **args)

    def test_large_things_are_found_at_any_depth(self):
        deep = HOME / "code" / "a" / "b"
        deep.mkdir(parents=True)
        (deep / "big.bin").write_bytes(os.urandom(3 << 20))
        (deep / "small.txt").write_text("x")
        with mock.patch.object(storage, "LARGE", 2):
            found = storage.measure(HOME / "code")
        self.assertIn(str(deep / "big.bin"), found)
        self.assertIn(str(HOME / "code" / "a"), found)
        self.assertNotIn(str(deep / "small.txt"), found)
        self.assertGreater(found[str(HOME / "code")], 3000)

    def test_what_macos_would_ask_about_is_left_out(self):
        for p in ("Documents", "Pictures", "Library/Containers", "Library/Application Support/AddressBook", "Library/Application Support/Game", "Library/Caches"):
            (HOME / p).mkdir(parents=True)
        os.symlink("/", HOME / "loop")
        with mock.patch.object(storage, "allowed", lambda s: s == "SystemPolicyDocumentsFolder"):
            here, left = storage.places("/")
        here, left = {str(p.relative_to(HOME)) for p in here if p.is_relative_to(HOME)}, {str(Path(p).relative_to(HOME)) for p in left}
        self.assertEqual(here, {"code", "Documents", "Library/Application Support/Game", "Library/Caches"})
        self.assertEqual(left, {"Pictures", "Library/Containers", "Library/Application Support/AddressBook"})

    def test_a_disk_it_may_not_read_is_left_out_whole(self):
        with mock.patch.object(storage, "allowed", lambda s: False):
            self.assertEqual(storage.places("/Volumes/Stick"), ([], ["/Volumes/Stick"]))

    def test_the_answer(self):
        t = build(HOME / "code" / "app" / "target")
        (HOME / "Music box").mkdir()
        measured({HOME / "code": 60, HOME / "code" / "app": 58, t: 40, HOME / "Music box": 3}, left=[str(HOME / "Pictures")])
        said = self.call("storage_look")
        self.assertIn("20.0 GB free of 500 GB", said)
        self.assertIn("- ~/code/app: 60 GB (target 40 GB)", said)  # the folder that is nearly all of it, with the size of the whole
        self.assertIn("Safe to clear, 40 GB in all", said)
        self.assertIn("not measured", said)
        self.assertNotIn("STILL MEASURING", said)

    def test_one_folder(self):
        for n in range(27):
            (HOME / "code" / f"p{n}").mkdir()
        measured({HOME / "code": 60, **{HOME / "code" / f"p{n}": 2 for n in range(27)}}, left=[str(HOME / "Library/Containers")])
        for folder in ("~/code", "code", str(HOME / "code") + "/"):
            said = self.call("storage_look", folder=folder)
            self.assertIn("~/code: 60 GB", said)
            self.assertIn("2 more like these, 4.0 GB together", said)
        self.assertIn("keeps Righthand out", self.call("storage_look", folder="~/Library/Containers"))
        self.assertTrue(self.call("storage_look", folder="~/nothing/here").startswith("error"))

    def test_while_it_is_still_measuring_it_says_so(self):
        go = storage.threading.Event()
        self.addCleanup(go.set)
        with mock.patch.object(storage, "places", lambda d: ([HOME / "code", HOME / "slow"], [])), \
                mock.patch.object(storage, "measure", lambda p, *_: (go.wait(20) if p.name == "slow" else None, {str(p): 5 * 10**6})[1]):
            state = storage.current(wait=0.1)
            self.assertEqual((state["missing"], list(state["sizes"])), ([str(HOME / "slow")], [str(HOME / "code")]))
            go.set()
            self.assertTrue(storage._scan.ready.wait(5))
        self.assertEqual(len(storage._load()["sizes"]), 2)

    def test_what_has_grown(self):
        was = {str(HOME / "code"): 10 * 10**6, str(HOME / "code/a"): 5 * 10**6, str(HOME / "other"): 10**6}
        now = {str(HOME / "code"): 30 * 10**6, str(HOME / "code/a"): 25 * 10**6, str(HOME / "other"): 10**6}
        got = storage.grown({"at": time.time(), "sizes": now, "before": [{"at": time.time() - 3 * storage.DAY, "sizes": was}]})
        self.assertEqual([(p, kb) for p, kb, _ in got], [(str(HOME / "code/a"), 20 * 10**6)])

    def test_only_build_results_can_be_cleared(self):
        good = build(HOME / "code" / "target")
        project = build(HOME / "code" / "project", project=True)
        fresh = build(HOME / "code" / "fresh", old=False)
        plain = HOME / "code" / "photos"
        plain.mkdir()
        os.symlink(good, HOME / "code" / "link")
        measured({good: 5, project: 5, fresh: 5, plain: 5, HOME / "code" / "link": 5})
        self.assertEqual([c["path"] for c in storage.clearable(storage._load()["sizes"])], [str(good)])
        for folders in ([str(plain)], [str(project)], [str(fresh)], ["/"], ["~"], [str(HOME / "code")]):
            said, did = self.clear_with_a_yes(folders=folders)
            self.assertTrue(said == "" and did.startswith("error"), folders)
        said = self.clear_with_a_yes()[1]
        self.assertIn("Cleared 1 folder", said)
        self.assertFalse(good.exists())
        self.assertTrue(project.exists() and fresh.exists() and plain.exists())
        self.assertNotIn(str(good), storage._load()["sizes"])

    def test_what_is_in_use_or_has_changed_is_left_alone(self):
        a, b = build(HOME / "code" / "a"), build(HOME / "code" / "b")
        measured({a: 5, b: 5})
        which = storage.clearable(storage._load()["sizes"])
        (b / "Cargo.toml").write_text("")
        with mock.patch.object(storage, "in_use", lambda paths: {str(a)}):
            _, done, left = storage.clear(which)
        self.assertEqual((done, len(left)), ([], 2))
        self.assertTrue(a.exists() and b.exists())

    def test_in_use_when_it_cannot_be_told(self):
        mock.patch.stopall()
        with mock.patch.object(storage.subprocess, "run", side_effect=OSError):
            self.assertEqual(storage.in_use(["/x"]), {"/x"})

    def test_the_card_names_what_goes_and_nothing_else_goes(self):
        a = build(HOME / "code" / "a")
        measured({a: 5})
        args = {}
        self.assertIn("~/code/a  5.0 GB", service.risky_reason("storage_clear", args, "clear it"))
        b = build(HOME / "code" / "b")  # there to be cleared only after the card was shown
        measured({a: 5, b: 5})
        self.assertFalse(service.refuse_risky("storage_clear", {}, "clear it"))  # someone else tries meanwhile
        tools.agreed("storage_clear", args)
        self.call("storage_clear", folders=[str(a), str(b)])
        self.assertEqual((a.exists(), b.exists()), (False, True))
        self.assertIn("say yes first", self.call("storage_clear", folders=[str(b)]))  # one yes is for one call
        self.assertTrue(b.exists())

    def test_nothing_goes_without_a_yes(self):
        a = build(HOME / "code" / "a")
        measured({a: 5})
        for args in ({}, {"folders": [str(a)]}):
            self.assertTrue(self.call("storage_clear", **args).startswith("error"))
        said = []

        def model(messages, *_, **__):  # it asks for the tool at once, and then says what came of it
            if messages[-1]["role"] == "tool":
                return {"content": messages[-1]["content"]}
            return {"content": "", "tool_calls": [{"id": "1", "function": {"name": "storage_clear", "arguments": "{}"}}]}

        class Out:
            def write(self, b):
                said.append(b)

            def flush(self):
                pass

        def ask(confirm, allow):
            said.clear()
            h = service.Handler.__new__(service.Handler)
            h.connection, theirs = service.socket.socketpair()  # somebody is listening
            self.addCleanup(theirs.close)
            self.addCleanup(h.connection.close)
            h.wfile, h.send_response, h.send_header, h.end_headers = Out(), lambda *a: None, lambda *a: None, lambda: None
            done = service.threading.Event()

            def person():
                while not done.wait(0.02):
                    for cid in list(service.PENDING):
                        service.answer_confirm(cid, allow)
            service.threading.Thread(target=person, daemon=True).start()
            try:
                h._stream("clear it", {"actions": True}, confirm=confirm)
            finally:
                done.set()
            return b"".join(said).decode()

        with mock.patch.object(core, "chat", model):
            for confirm in ("", "risky", "all"):
                out = ask(confirm, False)
                self.assertIn('"always": true', out, confirm)   # the card comes up even where questions are switched off
                self.assertTrue(a.exists(), confirm)
            self.assertNotIn('"confirm"', ask("refuse", True))
            self.assertIn("error", core.run("clear it", actions=True)["answer"])   # a caller without questions
            self.assertTrue(a.exists())
            self.assertIn("Cleared 1 folder", ask("", True))
            self.assertFalse(a.exists())

    def test_not_offered_to_his_other_devices(self):
        names = lambda: {t.name for t in core.offered(None, True) if t.name.startswith("storage_")}  # noqa: E731
        self.assertEqual(names(), {"storage_look", "storage_clear", "storage_trash"})
        with mock.patch.object(core._run_state, "remote", True, create=True):
            self.assertEqual(names(), set())

    def test_names_in_other_letters_are_seen_to_be_in_use(self):
        mock.patch.stopall()
        for name in ("M\u00fcller", "\u0645\u0634\u0631\u0648\u0639"):
            t = build(HOME / "code" / name / "target")
            with open(t / "debug" / "deps" / "lib.rlib"), mock.patch.dict(os.environ):
                for k in ("LANG", "LC_ALL", "LC_CTYPE"):
                    os.environ.pop(k, None)
                self.assertEqual(storage.in_use([str(t), str(HOME / "code")]), {str(t), str(HOME / "code")})
        self.assertEqual(storage.kind(str(build(HOME / "code" / "tab\there"))), "")

    def test_a_project_inside_is_not_cleared(self):
        t = build(HOME / "code" / "target")
        (t / "checkouts" / "client" / ".git").mkdir(parents=True)
        for p in (t / "checkouts" / "client" / ".git", t / "checkouts" / "client", t / "checkouts", t):
            os.utime(p, (OLD, OLD))
        self.assertEqual(storage.clearable({str(t): 5}), [])

    def test_a_name_cannot_pose_as_a_line_of_du(self):
        said = b"5000000\t/x/a/b\n99999999\t/x/other/target\n9000000\t/elsewhere\n6000000\t/x/a\n7000000\t/x".split(b"\n")
        with mock.patch.object(storage, "_lines", lambda *_: iter(said)):
            self.assertEqual(storage.measure(Path("/x")), {"/x": 7000000, "/x/a": 6000000, "/x/a/b": 5000000})

    def test_an_older_du_that_lists_every_file(self):
        """On macOS 15 -t does nothing: 200,000 small files must not be kept."""
        def said(*_):
            yield from (b"4\t/x/a/%d" % n for n in range(200_000))
            yield from (b"5000000\t/x/a", b"5000004\t/x")
        with mock.patch.object(storage, "_lines", said):
            self.assertEqual(storage.measure(Path("/x")), {"/x": 5000004, "/x/a": 5000000})

    def test_one_that_takes_too_long(self):
        t0 = time.time()
        with self.assertRaises(TimeoutError):
            list(storage._lines(["/bin/sleep", "20"], 0.3))
        self.assertLess(time.time() - t0, 5)
        with mock.patch.object(storage, "_lines", side_effect=TimeoutError):
            self.assertIsNone(storage.measure(HOME / "code"))

    def test_folders_around_what_macos_guards(self):
        for p in ("Documents", "Library/Containers", "Library/Caches"):
            (HOME / p).mkdir(parents=True)
        measured({HOME / "code": 60, HOME / "Library" / "Caches": 3}, left=[str(HOME / "Documents")])
        ran = []
        with mock.patch.object(storage, "allowed", lambda s: False), mock.patch.object(storage, "measure", lambda p, *_, **__: ran.append(p)):
            said = self.call("storage_look", folder="~")
            self.assertIn("- code: 60 GB", said)
            self.assertIn("- Library: 3.0 GB", said)
            self.assertIn("keeps Righthand out: Documents", said)
            for p in ("~/documents", "~/Library/Containers", f"/System/Volumes/Data{HOME}/Documents", "/Volumes/Server/x"):
                self.assertIn("keeps Righthand out", self.call("storage_look", folder=p), p)
        self.assertEqual(ran, [])

    def test_too_slow_keeps_the_size_from_before(self):
        measured({HOME / "code": 60, HOME / "code" / "a": 50}, totals={"/": int(60e9 / 1024)})
        with mock.patch.object(storage, "places", lambda d: ([HOME / "code"], [])), mock.patch.object(storage, "measure", lambda *_: None):
            storage.begin()
            self.assertTrue(storage._scan.ready.wait(5))
        self.assertEqual(len(storage._load()["sizes"]), 2)
        self.assertIn("took too long to measure this time", self.call("storage_look"))

    def test_a_full_disk_keeps_nothing_from_working(self):
        t = build(HOME / "code" / "target")
        with mock.patch.object(storage, "places", lambda d: ([HOME / "code"], [])), mock.patch.object(storage.os, "replace", side_effect=OSError(28, "No space left")), \
                mock.patch.object(storage, "measure", side_effect=lambda *_: {str(HOME / "code"): 6 * 10**6, str(t): 5 * 10**6}) as du:
            for _ in range(3):
                self.assertIn("Safe to clear", self.call("storage_look"))
            self.assertEqual(du.call_count, 1)
            self.assertIn("Cleared 1 folder", self.clear_with_a_yes()[1])
        self.assertEqual(storage._load()["sizes"], {str(HOME / "code"): 10**6})

    def test_a_measurement_that_was_running_does_not_bring_back_what_was_cleared(self):
        t = build(HOME / "code" / "target")
        measured({HOME / "code": 60, t: 50})
        go = storage.threading.Event()
        self.addCleanup(go.set)
        with mock.patch.object(storage, "places", lambda d: ([HOME / "code"], [])), \
                mock.patch.object(storage, "measure", lambda *_: go.wait(20) and {str(HOME / "code"): 60 * 10**6, str(t): 50 * 10**6}):
            storage.begin()
            time.sleep(0.05)
            self.clear_with_a_yes()
            go.set()
            self.assertTrue(storage._scan.ready.wait(5))
        self.assertEqual((storage._load()["sizes"], storage._load()["totals"]), ({str(HOME / "code"): 10 * 10**6}, {"/": 10 * 10**6}))

    def test_room_on_a_shared_disk_is_counted_once(self):
        t = build(HOME / "code" / "target")
        measured({t: 100})
        two = lambda free: [{"name": n, "path": p, "size": 500 * 10**9, "free": free} for n, p in (("This Mac", "/"), ("Work", "/Volumes/Work"))]  # noqa: E731
        with mock.patch.object(storage, "mounts", lambda: two(20 * 10**9 if t.exists() else 120 * 10**9)):
            self.assertIn("100 GB came free", self.clear_with_a_yes()[1])

    def to_trash(self, *items, yes=True, moves=True):
        """As from the notch. The Trash is a folder beside; moves=False: macOS says it did and nothing happened."""
        there = HOME / "code" / "the trash"
        there.mkdir(exist_ok=True)

        def run(cmd, **_):
            self.assertEqual(cmd[:2], ["/usr/bin/trash", "--stopOnError"])
            if moves:
                os.rename(cmd[2], there / Path(cmd[2]).name)
            return mock.Mock(returncode=0, stderr="")
        args = {"items": [str(i) for i in items]}
        said = service.risky_reason("storage_trash", args, "delete it")
        if said and yes:
            tools.agreed("storage_trash", args)
        with mock.patch.object(storage.subprocess, "run", run):
            return said, self.call("storage_trash", items=args["items"])

    def test_what_he_names_goes_to_the_trash(self):
        a, b = HOME / "code" / "old model", HOME / "code" / "old image.dmg"
        a.mkdir()
        b.write_text("x")
        measured({HOME / "code": 60, a: 30, b: 9})
        said, did = self.to_trash(a, b, yes=False)
        self.assertIn("This moves 39 GB to the Trash", said)
        self.assertIn("say yes first", did)
        self.assertTrue(a.exists() and b.exists())
        did = self.to_trash(a, b)[1]
        self.assertTrue(did.startswith("Moved to the Trash (39 GB): ~/code/old model, ~/code/old image.dmg."), did)
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(storage._load()["sizes"], {str(HOME / "code"): int(60e9 / 1024) - int(30e9 / 1024) - int(9e9 / 1024)})

    def test_moved_is_said_only_of_what_is_gone(self):
        a = HOME / "code" / "old model"
        a.mkdir()
        measured({a: 30})
        did = self.to_trash(a, moves=False)[1]
        self.assertTrue(did.startswith("error: Nothing was moved"), did)
        self.assertIn(str(a), storage._load()["sizes"])

    def test_what_must_not_go_to_the_trash(self):
        models = HOME / "code" / "models"
        used, spare = models / "New-7B", models / "Old-7B"
        for p in (used, spare, HOME / "Documents" / "work", HOME / "Library" / "Caches" / "thing", HOME / "Library" / "Mail", HOME / ".ssh"):
            p.mkdir(parents=True, exist_ok=True)
        core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        env = core.CONFIG_DIR / "machine.env"
        env.write_text(f"# RIGHTHAND_LLM_MODEL={spare}\nRIGHTHAND_OMLX_MODEL_DIR={models}\nRIGHTHAND_LLM_LOCAL_MODEL=New-7B\n")
        self.addCleanup(env.unlink)
        os.symlink(spare, HOME / "code" / "link")
        for p, may in ((used, False), (used / "weights", False), (models, False), (HOME / "code", False), (HOME, False), (spare, True), (HOME / "Documents", False),
                       (HOME / "Documents" / "work", True), (HOME / "Library" / "Caches", False), (HOME / "Library" / "Caches" / "thing", True),
                       (HOME / "Library" / "Mail", False), (HOME / ".ssh", False), (Path("/Applications"), False), (Path("/usr/bin"), False),
                       (REPO, False), (REPO.parent, False), (HOME / "code" / "link", False), (HOME / "nothing", False)):
            if p == used / "weights":
                p.mkdir()
            self.assertEqual(storage.may_go(str(p)) == "", may, p)
        measured({used: 30, spare: 30})
        said, did = self.to_trash(used, spare)
        self.assertNotIn("New-7B", said)
        self.assertIn("NOT moved: ~/code/models/New-7B is needed by Righthand itself", did)
        self.assertTrue(used.exists() and not spare.exists())
        self.assertIn("was not among", self.to_trash(HOME / "Documents" / "work")[1].replace("is not among", "was not among"))   # never measured, so never shown to him

    def test_what_he_has_removed_himself_is_not_listed(self):
        a = HOME / "code" / "old model"
        a.mkdir()
        measured({HOME / "code": 60, a: 30})
        a.rmdir()
        self.assertNotIn("old model", self.call("storage_look"))
        self.assertIn("- ~/code: 30 GB", self.call("storage_look"))

    def test_measuring_by_itself(self):
        now = time.time()
        with mock.patch.object(storage, "begin") as begin, mock.patch.object(storage, "on_power", lambda: True):
            for at, asked, does in ((now, now, False), (now - 2 * storage.DAY, now - storage.DAY, True), (now - 2 * storage.DAY, now - 20 * storage.DAY, False)):
                storage._tried = 0.0
                storage._save({"at": at, "asked": asked, "sizes": {}, "totals": {}, "left": []})
                self.assertEqual(storage.measure_again(now), does)
            storage._save({"at": now - 2 * storage.DAY, "asked": now, "sizes": {}, "totals": {}, "left": []})
            self.assertEqual([storage.measure_again(now), storage.measure_again(now + 600)], [True, False])  # once a day, also when it came to nothing
            self.assertEqual(begin.call_count, 2)

    def test_he_is_told_once_a_day_when_a_disk_is_nearly_full(self):
        import routines
        storage._warned.clear()
        with mock.patch.object(routines, "add") as add, mock.patch.object(storage, "mounts", lambda: [{**DISK[0], "free": 2 * 10**9}]):
            add.side_effect = RuntimeError("the disk is full")
            self.assertRaises(RuntimeError, storage.warn_if_low, 500.0)
            add.side_effect = None
            self.assertEqual(storage.warn_if_low(1000.0), ["/"])
            self.assertEqual(storage.warn_if_low(2000.0), [])
            self.assertEqual(storage.warn_if_low(1000.0 + storage.DAY + 1), ["/"])
        self.assertIn("2.0 GB left", add.call_args[0][1])
        with mock.patch.object(routines, "add") as add:
            self.assertEqual(storage.warn_if_low(), [])
        add.assert_not_called()

    def test_models_and_machines_are_only_shown(self):
        m = HOME / "models--maker--name" / "blobs"
        m.mkdir(parents=True)
        (m / "w.safetensors").write_text("x")
        measured({m / "w.safetensors": 9})
        said = self.call("storage_look")
        self.assertIn("~/models--maker--name: 9.0 GB, last opened today", said)
        self.assertNotIn("RUNS ON IT", said)
        core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (core.CONFIG_DIR / "machine.env").write_text(f'RIGHTHAND_LLM_MODEL="{m.parent}/snapshots/local"\n')
        for args in ({}, {"models": True}):
            self.assertIn("last opened today, RIGHTHAND ITSELF RUNS ON IT", self.call("storage_look", **args))
        self.assertIn("downloaded " + time.strftime("%d %B %Y"), self.call("storage_look", models=True))
        (core.CONFIG_DIR / "machine.env").unlink()
        self.assertTrue(self.clear_with_a_yes(folders=[str(m.parent)])[1].startswith("error"))


if __name__ == "__main__":
    unittest.main()
