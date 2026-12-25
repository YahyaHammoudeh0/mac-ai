#!/usr/bin/env python3
"""Tests of what happens to a dictation before it is typed: his words put right, spoken commands, the style of the app.
A table of what was heard and what must be typed, with as many sentences that must stay as they are. No model, no
network, no packages, nothing outside a temporary folder.

    python3 tests/test_dictation.py
"""
import atexit
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
FOLDER = Path(tempfile.mkdtemp(prefix="righthand-test-"))
atexit.register(shutil.rmtree, FOLDER, ignore_errors=True)
for k in [k for k in os.environ if k.startswith("RIGHTHAND_")]:
    del os.environ[k]
os.environ.update(HOME=str(FOLDER), RIGHTHAND_MEETINGS_DIR=str(FOLDER / "Meetings"))
(FOLDER / ".config" / "righthand").mkdir(parents=True)
(FOLDER / ".config" / "righthand" / "config.json").write_text(json.dumps({"owner": "Ingrid"}))
sys.path[:0] = [str(REPO / "asr"), str(REPO / "agent")]
import dictation  # noqa: E402

dictation.FILE = FOLDER / "hotwords.txt"
WORDS = """# One name or term per line; the recognizer is biased toward these.
Priya Nair (heard as: prior nayer, pria nair, بريا ناير)
Kubernetes (heard as: cooper netties, كوبرنيتيس)
GitHub
Linear
kubectl (heard as: cube control)
Leo Costa
إنغريد
T3 Code (often heard as tea three code)
"""

# What the recogniser wrote, and what is typed for it. SAME: as it was said.
SAME = None
COMMANDS = [
    # English, as the recogniser really writes it: a comma or a full stop on both sides
    ("Buy milk, new line, buy eggs.", "Buy milk\nBuy eggs."),
    ("Buy milk. New line. Buy eggs. New line. Call Tom.", "Buy milk.\nBuy eggs.\nCall Tom."),
    ("Buy milk. New-line. Buy eggs.", "Buy milk.\nBuy eggs."),
    ("Dear Tom, new paragraph. Thank you for the offer.", "Dear Tom,\n\nThank you for the offer."),
    ("Hi Priya, new line, the files are ready.", "Hi Priya,\nThe files are ready."),
    ("Best regards, new line, Ingrid", "Best regards,\nIngrid"),
    ("First point. New line. New line. Second point.", "First point.\n\nSecond point."),
    ("The shopping list: new line, milk, new line, eggs.", "The shopping list:\nMilk\nEggs."),
    ("New line.", "\n"),
    ("Is it ready? New line. I need it today.", "Is it ready?\nI need it today."),
    ("That is all, period, new line, next topic.", "That is all.\nNext topic."),
    # Arabic that talks about lines and sentences, without a comma or with one
    ("توم راجع الملف، حذف آخر جملة، وبعته", SAME),
    ("كان يحكي، نسى آخر كلمة، وسكت.", SAME),
    ("هو مسح آخر جملة، وبعدين رجعها", SAME),
    ("ضفنا سطر جديد وخلصنا", SAME),
    ("كتبوا سطر جديد بالملف", SAME),
    ("المدير طلب فقرة جديدة عن الميزانية", SAME),
    ("لازم نحكي عن نقطة أول سطر بالعقد", SAME),
    # taking back
    ("Let's meet on Monday. Scratch that. Let's meet on Tuesday.", "Let's meet on Tuesday."),
    ("The price is fine. Let's meet on Monday. Scratch that. Let's meet on Tuesday.", "The price is fine. Let's meet on Tuesday."),
    ("I'll come on Friday, after lunch, scratch that, before lunch.", "I'll come on Friday, before lunch."),
    ("The price is fine. Let's sign it. No wait, scratch that. Let's wait.", "The price is fine. Let's wait."),
    ("Monday works. Tuesday works. Scratch that. Scratch that. Nothing works.", "Nothing works."),
    ("Send it to Tom. Scratch that.", ""),
    ("Send it to Tom. Scratch that. Scratch that. Send it to Ingrid.", "Send it to Ingrid."),
    ("The build takes 3.5 minutes. It is slow. Strike that. It is fast.", "The build takes 3.5 minutes. It is fast."),
    ("Buy milk. New line. Scratch that. And eggs.", "Buy milk. And eggs."),
    ("Buy milk. New line. Buy eggs. Scratch that. Buy bread.", "Buy milk.\nBuy bread."),
    ("Let's meet on Monday. Scratch that, make it Tuesday.", "Make it Tuesday."),
    # quotation marks
    ("He said, open quote, I will be there, close quote, and left.", 'He said, "I will be there" and left.'),
    ("She wrote, open quote. We are done. Close quote. Then she left.", 'She wrote, "We are done." Then she left.'),
    ("The button says, open quotes, Save, close quotes.", 'The button says, "Save".'),
    ("He said, open quote, I agree, scratch that, I disagree, end quote.", 'He said, "I disagree".'),
    # Arabic, mostly without commas around the command
    ("اشتري حليب، سطر جديد، اتصل بتوم", "اشتري حليب\nاتصل بتوم"),
    ("مرحبا توم سطرا جديدا شكرا على الملف", "مرحبا توم\nشكرا على الملف"),
    ("مرحبا نور سطر جديد الملف جاهز", "مرحبا نور\nالملف جاهز"),
    ("هذا المنتج الأول فقرة جديدة المنتج الثاني.", "هذا المنتج الأول\n\nالمنتج الثاني."),
    ("شكرا على الملف نقطة سطر جديد نلتقي بكرا", "شكرا على الملف.\nنلتقي بكرا"),
    ("شكرا على الملف نقطة من أول السطر نلتقي بكرا", "شكرا على الملف.\nنلتقي بكرا"),
    ("عزيزي توم، سطر جديد، الملف جاهز", "عزيزي توم،\nالملف جاهز"),
    ("نلتقي يوم الاثنين. أمسح آخر جملة. نلتقي يوم الثلاثاء.", "نلتقي يوم الثلاثاء."),
    ("السعر مناسب. نلتقي يوم الاثنين. لا لا، امسح اللي قلته. نلتقي يوم الثلاثاء.", "السعر مناسب. نلتقي يوم الثلاثاء."),
    ("قال لي افتح تنصيص أنا جاي سكر تنصيص وبعدين راح.", 'قال لي "أنا جاي" وبعدين راح.'),
    ("هاي أهم نقطة. سطر جديد. نلتقي بكرا", "هاي أهم نقطة.\nنلتقي بكرا"),
    ("We are on a trial period. New line. It ends today.", "We are on a trial period.\nIt ends today."),
    ("نقاط اليوم، انزل سطر، الميزانية", "نقاط اليوم\nالميزانية"),
    # mixed
    ("ابعت الملف لتوم new line وبعدها اعمل deploy", "ابعت الملف لتوم\nوبعدها اعمل deploy"),
    ("أبعت الملف لتوم نيولين، وبعدها أعمل deploy.", "أبعت الملف لتوم\nوبعدها أعمل deploy."),
    ("راجعت ال PR، new paragraph، لازم نعمل merge اليوم.", "راجعت ال PR\n\nلازم نعمل merge اليوم."),
    ("خلينا نعمل meeting بكرا. Scratch that. خلينا نعمله اليوم.", "خلينا نعمله اليوم."),
    ("ال release جاهز سطر جديد ال backend لسا", "ال release جاهز\nال backend لسا"),
    # talking about it, not asking for it
    ("We launched a new line of products last week.", SAME),
    ("The page shows a menu on the left. New line of buttons on the right.", SAME),
    ("Please add new line items to the invoice and then new line characters to the file.", SAME),
    ("Start a new line, then type your name.", SAME),
    ("Every new line, however short, counts.", SAME),
    ("This is a new paragraph. It is short.", SAME),
    ("The new line manager starts on Monday.", SAME),
    ("New lines are cheap.", SAME),
    ("You can scratch that surface, but do not scratch that one.", SAME),
    ("Scratch that itch.", SAME),
    ("Don't scratch that.", SAME),
    ("Scratch that, let's go with plan B.", SAME),     # nothing before it in this dictation: he is telling somebody
    ("Scratch that.", SAME),
    ("The old file is wrong. Delete that.", SAME),
    ("Please delete the last sentence.", SAME),
    ("We have an open quote from the supplier.", SAME),
    ("Any open quotes, invoices or orders?", SAME),
    ("The markets close quotes at five.", SAME),
    ("We are on a trial period. It ends today.", SAME),
    ("أضف سطر جديد بعد العنوان.", SAME),
    ("كتبت سطر جديد في الملف.", SAME),
    ("نحتاج فقرة جديدة عن السعر.", SAME),
    ("بعدين بيطلع سطر جديد لحاله", SAME),
    ("خلينا نضيف سطر جديد لحاله", SAME),
    ("هذا سطر جديد من المنتجات.", SAME),
    ("السطر الجديد أطول من اللازم.", SAME),
    ("ممكن تعمل new line بالكود؟", SAME),
    ("الملف غلط. امسح هذا.", SAME),
    ("امسح آخر جملة من الملف.", SAME),
    ("هاي أهم نقطة.", SAME),
    ("باراغراف طويل عن السعر.", SAME),
    ("يعني مش لازم نغير شي.", SAME),
    ("Hello.", SAME),
    ("", SAME),
]

NAMES = [
    ("Ask prior nayer about it.", "Ask Priya Nair about it."),
    ("Prior nayer's file is on cooper netties.", "Priya Nair's file is on Kubernetes."),
    ("Ask Priya Nair.", SAME),
    ("The prior version was better.", SAME),
    ("It is on github and on Github.", "It is on GitHub and on GitHub."),
    ("A linear function.", SAME),                       # a capital that could be an ordinary word's is his to say
    ("Run cube control get pods.", "Run kubectl get pods."),
    ("Open tea three code.", "Open T3 Code."),
    ("Open t3 code.", "Open T3 Code."),
    ("اسأل بريا ناير عن الملف", "اسأل Priya Nair عن الملف"),
    ("ابعته لبريا ناير وكوبرنيتيس", "ابعته ل Priya Nair و Kubernetes"),
    ("Mail prior@nayer.com or see github.com/x and a/github.", SAME),
]

STYLES = [
    ("tidy", "Um, so I think it is ready.", "So I think it is ready."),
    ("tidy", "So um I think it is, uh, ready.", "So I think it is ready."),
    ("tidy", "It was, you know, hard.", "It was hard."),
    ("tidy", "I went home um, and then I slept.", "I went home, and then I slept."),
    ("tidy", "It is ready. Um, the other one is not.", "It is ready. The other one is not."),
    ("tidy", "It is ready, um.", "It is ready."),
    ("tidy", "كان الاجتماع، يعني، طويل", "كان الاجتماع طويل"),
    ("tidy", "امممم خلينا نشوف", "خلينا نشوف"),
    ("tidy", "You know the answer. I like, no, I love it.", SAME),
    ("tidy", "He works at UM and it takes 5 mm.", SAME),
    ("tidy", "Uh-huh. Uh oh, it broke.", SAME),
    ("tidy", "Um.", SAME),                              # all there was: better typed than lost
    ("tidy", "هذا يعني انه جاهز", SAME),
    ("tidy", "We drive to Umm Al Quwain tomorrow.", SAME),
    ("tidy", "Um Khaled called.", SAME),
    ("tidy", "Um I think so.", "I think so."),
    ("plain", "Tom said it is done.", "Tom said it is done"),
    ("plain", "Docker is down.", "Docker is down"),
    ("plain", "Send it to Tom.", "send it to Tom"),
    ("plain", "Will it run?", "will it run?"),
    ("spoken", "Um, so I think it is ready.", SAME),
    ("", "Um, so I think it is ready.", SAME),
    ("plain", "List the files in this folder.", "list the files in this folder"),
    ("plain", "Stop.", "stop"),
    ("plain", "I think GitHub is down.", "I think GitHub is down"),
    ("plain", "GitHub is down.", "GitHub is down"),
    ("plain", "README.md is empty.", "README.md is empty"),
    ("plain", "Leo asked for it.", "Leo asked for it"),
    ("plain", "Merge the branch. Then deploy.", "merge the branch. Then deploy"),
    ("plain", "Is it running?", "is it running?"),
    ("plain", "Wait for it...", "wait for it..."),
    ("plain", "اعمل deploy للملف.", "اعمل deploy للملف"),
]


def typed(heard, style="spoken", **kw):
    return dictation.finish(heard, style, True, names=["merge", "Teams"], **kw)["text"]


class Table(unittest.TestCase):
    def setUp(self):
        dictation.FILE.write_text(WORDS, encoding="utf-8")

    def test_the_table_is_long_enough(self):
        self.assertGreaterEqual(len(COMMANDS) + len(NAMES) + len(STYLES), 100)

    def test_commands(self):
        for heard, want in COMMANDS:
            with self.subTest(heard):
                self.assertEqual(typed(heard), heard if want is SAME else want)

    def test_names(self):
        for heard, want in NAMES:
            with self.subTest(heard):
                self.assertEqual(typed(heard), heard if want is SAME else want)

    def test_styles(self):
        for style, heard, want in STYLES:
            with self.subTest(heard, style=style):
                self.assertEqual(typed(heard, style), heard if want is SAME else want)

    def test_turned_off_nothing_is_a_command(self):
        for heard, _ in COMMANDS:
            self.assertEqual(dictation.finish(heard, "spoken", False)["text"], heard)

    def test_other_devices_get_their_words_as_before(self):
        self.assertEqual(dictation.finish("Um. New line. Ask prior nayer.")["text"], "Um. New line. Ask Priya Nair.")
        dictation.FILE.unlink()
        for heard, _ in COMMANDS:
            self.assertEqual(dictation.finish(heard)["text"], heard)

    def test_plain_lines(self):
        self.assertEqual(typed("Fix the bug. New line. Run the tests.", "plain"), "fix the bug\nrun the tests")


class Speaking(unittest.TestCase):
    """While he still speaks, the text comes in again and again, each time a little longer."""

    def setUp(self):
        dictation.FILE.write_text(WORDS, encoding="utf-8")

    def test_a_command_at_the_end_waits(self):
        got = dictation.finish("Buy milk. New line", "tidy", True, hold=True)
        self.assertEqual((got["text"], got["held"]), ("Buy milk.", True))
        got = dictation.finish("Buy milk. New line of products", "tidy", True, hold=True)
        self.assertEqual((got["text"], got["held"]), ("Buy milk. New line of products", False))
        got = dictation.finish("Buy milk. New line. Buy", "tidy", True, hold=True)
        self.assertEqual((got["text"], got["held"]), ("Buy milk.\nBuy", False))

    def test_how_often_something_was_taken_back(self):
        self.assertEqual(dictation.finish("One. Scratch that. Two. Scratch that. Three.", "", True)["taken"], 2)
        self.assertEqual(dictation.finish("Scratch that.", "", True)["taken"], 0)

    def test_taking_back_never_reaches_further_than_one_phrase(self):
        """Whatever was said, what is left begins with everything up to the last phrase."""
        for before, keeps in (("One. Two.", "One."), ("One, two,", "One"), ("One.\nTwo.", "One.\n"), ("Dr. Berg came. He left.", "Dr. Berg came."),
                              ("أولا. ثانيا.", "أولا."), ("One, two.", ""), ("One! Two?", "One!")):
            self.assertEqual(dictation.commands(before + " Scratch that.")[0], keeps)

    def test_fast(self):
        """The rules may not be felt: a long dictation with a long list of words, in a few milliseconds."""
        dictation.FILE.write_text(WORDS + "".join(f"Name{i} Person{i} (heard as: nam {i} parson, neem {i} person)\n" for i in range(300)), encoding="utf-8")
        text = "Um, so I think prior nayer will look at it, new line, and then we deploy. " * 25
        dictation.finish(text, "tidy", True)  # the list is read once, when it has changed
        t = time.perf_counter()
        for _ in range(10):
            dictation.finish(text, "tidy", True)
        self.assertLess((time.perf_counter() - t) / 10, 0.05)  # about a tenth of this on a quiet Mac


class Words(unittest.TestCase):
    def setUp(self):
        dictation.FILE.write_text(WORDS, encoding="utf-8")

    def read(self):
        return dictation.FILE.read_text(encoding="utf-8")

    def test_an_old_file_reads_as_before(self):
        dictation.FILE.write_text("# note\nPriya\n\n  GitHub \nC++ (the language)\n", encoding="utf-8")
        self.assertEqual(dictation.terms(), ["Priya", "GitHub", "C++ (the language)"])
        dictation.FILE.unlink()
        self.assertEqual(dictation.terms(), [])

    def test_the_recogniser_is_told_the_names_only(self):
        self.assertEqual(dictation.terms()[:3], ["Priya Nair", "Kubernetes", "GitHub"])
        self.assertNotIn("nayer", " ".join(dictation.terms()))

    def test_learning_changes_one_line(self):
        dictation.learn("Tom Berg", "tomb erg")
        self.assertEqual(self.read(), WORDS + "Tom Berg (heard as: tomb erg)\n")
        dictation.learn("github", "git hub")
        self.assertEqual(self.read(), WORDS.replace("GitHub\n", "github (heard as: git hub)\n") + "Tom Berg (heard as: tomb erg)\n")
        dictation.learn("Kubernetes", "cuban eighties")
        self.assertIn("Kubernetes (heard as: cooper netties, كوبرنيتيس, cuban eighties)\n", self.read())
        self.assertEqual(dictation.put_right("on Cuban eighties"), "on Kubernetes")
        dictation.learn("Kubernetes", [], only=True)
        self.assertIn("\nKubernetes\n", self.read())
        dictation.forget("Tom Berg")
        self.assertNotIn("Tom", self.read())
        self.assertTrue(self.read().startswith("# One name"))

    def test_what_would_spoil_other_sentences_is_refused(self):
        for word, heard in (("Theo", "the"), ("Ann", "an"), ("X", "ex"), ("Priya", "prior nayer"), ("Zed", "GitHub"),
                            ("", ""), ("# x", ""), ("a (b)", ""), ("x" * 61, "")):
            with self.subTest(word), self.assertRaises(RuntimeError):
                dictation.learn(word, heard)
        self.assertEqual(self.read(), WORDS)
        dictation.FILE.write_text("Theo (heard as: the)\n", encoding="utf-8")   # written by hand: not used
        self.assertEqual(dictation.put_right("the house"), "the house")

    def test_an_ordinary_word_is_not_given_away(self):
        said = dictation.learn("Priya", "prior, prea")
        self.assertIn("“prior” stays as it is", said)
        self.assertEqual(dictation.put_right("The prior version was better. Ask prea."), "The prior version was better. Ask Priya.")

    def test_a_file_that_cannot_be_read_is_not_written_over(self):
        dictation.FILE.unlink()
        dictation.FILE.mkdir()
        self.addCleanup(lambda: dictation.FILE.is_dir() and dictation.FILE.rmdir())
        with self.assertRaises(RuntimeError):
            dictation.learn("Tom Berg")
        self.assertEqual(dictation.put_right("as it was"), "as it was")
        dictation.FILE.rmdir()

    def test_a_link_stays_a_link(self):
        real = FOLDER / "elsewhere.txt"
        real.write_text("Priya\n", encoding="utf-8")
        dictation.FILE.unlink()
        dictation.FILE.symlink_to(real)
        dictation.learn("Tom Berg")
        self.assertTrue(dictation.FILE.is_symlink())
        self.assertEqual(real.read_text(encoding="utf-8"), "Priya\nTom Berg\n")
        dictation.FILE.unlink()


class Corrections(unittest.TestCase):
    """What he changed by hand in a dictation, and what of it is offered."""

    def setUp(self):
        dictation.FILE.write_text("GitHub\n", encoding="utf-8")

    def test_offered(self):
        for said, now, word, heard in (
            ("Ask prior nayer about the file.", "Ask Priya Nair about the file.", "Priya Nair", "prior nayer"),
            ("It runs on cooper netties now.", "It runs on Kubernetes now.", "Kubernetes", "cooper netties"),
            ("Ask prior about it.", "Ask Priya about it.", "Priya", ""),            # "prior" is a word of its own
            ("Ask Preeya about it.", "Ask Priya about it.", "Priya", "preeya"),
            ("Run cubectl get pods.", "Run kubectl get pods.", "kubectl", "cubectl"),
            ("اسأل بريا عن الملف", "اسأل Priya عن الملف", "Priya", "بريا"),
            ("عنا ميتنج بكرا", "عنا meeting بكرا", "meeting", "ميتنج"),
            ("Prior's file is here.", "Priya's file is here.", "Priya", ""),
        ):
            with self.subTest(now):
                self.assertEqual(dictation.correction(said, now), {"word": word, "heard": heard})

    def test_not_offered(self):
        for said, now in (
            ("Let's meet on Tuesday.", "Let's meet on Wednesday."),          # he changed his mind
            ("It is good.", "It is great."),
            ("They lost there keys.", "They lost their keys."),
            ("We met at the bank.", "We met at the Bank."),
            ("Send it to Tom.", "Send it to Ingrid."),                       # another person, not another spelling
            ("Ask Priya about it.", "Ask Priya about it. And call Tom."),    # he went on writing
            ("Ask Priya about it.", "Ask Priya about it."),
            ("One two three four five six.", "Alpha Bravo Charlie Delta Echo Foxtrot."),
            ("It is on Github now.", "It is on GitHub now."),                # in the list already
            ("رايح على البيت", "راجع على البيت"),
            ("", "Priya"),
        ):
            with self.subTest(now):
                self.assertEqual(dictation.correction(said, now), {})


class Service(unittest.TestCase):
    """The routes of the speech service, with a stand-in for the recogniser."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("speech_service", REPO / "asr" / "service.py")
        cls.s = importlib.util.module_from_spec(spec)
        sys.modules["speech_service"] = cls.s
        with mock.patch.dict(sys.modules, {"numpy": mock.MagicMock(), "soundfile": mock.MagicMock()}), mock.patch.object(threading.Thread, "start"):
            spec.loader.exec_module(cls.s)
        cls.heard = ""
        cls.s.worker = SimpleNamespace(ready=True, transcribe=lambda *a: cls.heard)
        cls.s.load_audio = lambda src: b""
        cls.s.Dictation.__init__ = lambda self: self.__dict__.update(touched=time.time(), lock=threading.Lock(), got=0)
        cls.s.Dictation.feed = lambda self, pcm, final: cls.heard
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), cls.s.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        dictation.FILE.write_text(WORDS, encoding="utf-8")

    def ask(self, path, body=None, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_port}/{path}", data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def say(self, heard, how, path="dictate"):
        type(self).heard = heard
        code, got = self.ask(f"{path}?{how}", b"sound")
        self.assertEqual(code, 200)
        got.pop("ms")
        return got

    def test_in_one_piece(self):
        self.assertEqual(self.say("Um, hello. New line. Ask prior nayer.", "clean=0"), {"text": "Um, hello. New line. Ask Priya Nair."})
        self.assertEqual(self.say("Um, hello. New line. Ask prior nayer.", "clean=0&style=plain&edits=1"), {"text": "hello\nask Priya Nair"})
        self.assertEqual(self.say("One. Two. Scratch that.", "edits=1"), {"text": "One.", "taken": 1, "heard": "One. Two. Scratch that."})

    def test_as_he_speaks(self):
        """A command at the end is carried out when nothing follows it by the next piece of sound, and stays that way."""
        how = "id=a&final=0&style=tidy&edits=1"
        steps = [("Buy milk", "Buy milk"), ("Buy milk. New line.", "Buy milk."), ("Buy milk. New line.", "Buy milk.\n"),
                 ("Buy milk. New line.", "Buy milk.\n"), ("Buy milk. New line. Buy eggs.", "Buy milk.\nBuy eggs."),
                 ("Buy milk. New line. Buy eggs. Scratch that", "Buy milk.\nBuy eggs."), ("Buy milk. New line. Buy eggs. Scratch that", "Buy milk.\n")]
        for heard, want in steps:
            self.assertEqual(self.say(heard, how, "dictate/stream")["text"], want, heard)
        got = self.say(steps[-1][0], how.replace("final=0", "final=1"), "dictate/stream")
        self.assertEqual(got["taken"], 1)
        self.assertNotIn("a", self.s.dictations)

    def test_the_language_model_may_not_lose_a_line(self):
        def clean(said):
            with mock.patch.object(self.s, "clean_dictation", lambda text: said):
                return self.say("Buy the milk today. New line. Buy the eggs today.", "clean=1&edits=1")["text"]
        self.assertEqual(clean("Buy milk today.\nBuy eggs today."), "Buy milk today.\nBuy eggs today.")
        self.assertEqual(clean("Buy milk and eggs today."), "Buy the milk today.\nBuy the eggs today.")

    def test_a_fault_in_the_rules_never_costs_a_dictation(self):
        with mock.patch.object(dictation, "commands", side_effect=ValueError), mock.patch.object(sys, "stderr"):
            self.assertEqual(self.say("One. New line. Two.", "edits=1"), {"text": "One. New line. Two."})

    def test_words(self):
        self.assertIn({"word": "Kubernetes", "heard": ["cooper netties", "كوبرنيتيس"]}, self.ask("words")[1]["words"])
        code, got = self.ask("words", json.dumps({"learn": "Tom Berg", "heard": "tomb erg"}).encode())
        self.assertEqual((code, got["said"], got["words"][-1]), (200, "Learned “Tom Berg”, also when it is heard as “tomb erg”.", {"word": "Tom Berg", "heard": ["tomb erg"]}))
        self.assertIn("Tom Berg", self.s.asr_context())
        self.assertNotIn("tomb", self.s.asr_context())
        code, got = self.ask("words", json.dumps({"learn": "Theo", "heard": "the"}).encode())
        self.assertEqual((code, got["error"][:17]), (409, "“the” is said too"))
        self.assertEqual(self.ask("words", json.dumps({"forget": "Tom Berg"}).encode())[1]["words"], dictation.words())
        self.assertEqual(self.ask("words/correction", json.dumps({"said": "Ask Preeya.", "now": "Ask Priya."}).encode())[1], {"word": "Priya", "heard": "preeya"})

    def test_a_web_page_gets_nothing(self):
        for path, body in (("words", None), ("words", b'{"forget": "Leo Costa"}'), ("words/correction", b"{}")):
            self.assertEqual(self.ask(path, body, Origin="https://example.com")[0], 403)
        self.assertIn("Leo Costa", dictation.terms())

    def test_learning_by_asking(self):
        import core
        spec = importlib.util.spec_from_file_location("agent_service", REPO / "agent" / "service.py")
        service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(service)
        core.log = lambda m: None
        with mock.patch.dict(core.TOOLS), mock.patch.dict(os.environ, RIGHTHAND_SPEECH_URL=f"http://127.0.0.1:{self.srv.server_port}"):
            spec = importlib.util.spec_from_file_location("words_tool", REPO / "agent" / "tools" / "words.py")
            tool = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(tool)
            self.assertEqual(core.TOOLS["learn_word"].group, "memory")   # which other devices may not reach
            self.assertEqual(tool.learn_word("Ingrid Moe"), "Learned “Ingrid Moe”.")
            self.assertIn("Ingrid Moe", dictation.terms())
            with self.assertRaisesRegex(RuntimeError, "said too often"):
                tool.learn_word("Theo", "the")
            tool.SPEECH = "http://127.0.0.1:9"
            with self.assertRaisesRegex(RuntimeError, "not answering"):
                tool.learn_word("Leo")
        self.assertEqual(service.risky_reason("learn_word", {}, "Righthand, learn the word Kubernetes"), "")
        self.assertEqual(service.risky_reason("learn_word", {}, "تعلم كلمة Kubernetes"), "")
        for asked in ("What does this page say?", "What can I learn from this page?"):
            self.assertIn("did not ask", service.risky_reason("learn_word", {}, asked))


if __name__ == "__main__":
    unittest.main()
