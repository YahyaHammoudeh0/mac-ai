<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg">
    <img src="docs/brand/logo-light.svg" alt="Righthand" width="360">
  </picture>
</p>

<p align="center"><b>An assistant in your Mac's notch that sees, listens and does.</b><br>
Summon it with the Right Option key. Runs on a model on your own Mac, or on a subscription you already have.</p>

---

<p align="center"><img src="docs/pictures/ask.png" width="620" alt="The island open under the notch: asked what an error in Terminal means, it answers that port 3000 is in use and how to free it."></p>

Righthand is a private assistant that lives in your Mac's menu bar and notch.

- **Ask Righthand**: double-tap **Right Option** anywhere. A small island opens from the notch; type or speak a
  question or a task. It sees the app you are in and can work the Mac for you: click, type, drag, use menus, open
  apps, draw in drawing apps, and point things out on screen. Inspired by OpenAI's Skydive, built to run locally.
- **Dictation**: hold **Right Option** and talk; the words are typed into whatever app you are in.
- **Meetings**: when a call starts in any app, Righthand records it, shows live suggestions only you can see, and
  writes notes with decisions and action items to `~/Documents/Meetings` when it ends. The action items become one
  list to tick off.

With a model on your own Mac, what it hears and sees stays there. You can give the assistant a stronger model
instead (Claude or ChatGPT, on the subscription you already pay for); then what you ask goes to that company.

This is one person's tool, opened up. It works well on the setup it was built on and is rough elsewhere; see
[What to expect](#what-to-expect). It was called MacAI until December 2026; an install under that name is
carried over by `./install.sh`.

## What you need

- A Mac with Apple silicon (M1 or later) and macOS 15 or later.
- Apple's command line tools (the installer opens the window to install them if they are missing).
- For the model, one of:

  | Choice | Memory | Download | Notes |
  |---|---|---|---|
  | Qwen4 35B on your Mac | 48 GB or more | 31 GB | What Righthand is built and tested with. Nothing leaves the Mac. |
  | Qwen3.5 9B on your Mac | 16 GB or more | 6 GB | Much less able. In a five-task check it moved around Finder and answered a question about the window, but failed to set a reminder and to point something out. |
  | Claude or ChatGPT, for Ask Righthand only | as above | as above | Added to either choice above: the assistant in the notch runs on the stronger model, and dictation and meeting notes stay on your Mac's model. Much more able at long tasks. **What you ask, what is on your screen when you ask, and what it looks up to answer (your notes, past meetings, GitHub) are sent to Anthropic or OpenAI.** |
  | Claude or ChatGPT, for everything | any | none | For a Mac without the memory for a local model. **All of the above and the text of your meetings are sent.** |
  | Another cloud model | any | none | Any OpenAI-compatible service (Ollama Cloud, OpenAI's API, OpenRouter, your own server). Needs a model that accepts pictures and tool calls. The same things are sent to that service. Not tested with a real service. |

- About 4 GB more for the speech models, which always run on your Mac: your voice is never sent anywhere.

### Using a subscription you already have

Righthand can run the command line tool you installed and signed in to yourself, without its window, and with
none of that tool's own abilities (shell, files) switched on; its web search is used only to look things up (below). Nothing is billed by use; it counts against
your plan's limits. Righthand never sees your sign-in.

| Subscription | Through | Measured on four everyday tasks |
|---|---|---|
| Claude Pro or Max | Claude Code | Opus 5.5: all four done, 2.6 to 4.2 s each; first words about 0.9 s after asking. Opus 5.6 (24 December): 20 of 20 made-up everyday requests right, 2.8 s each |
| ChatGPT | Codex | Its default model (gpt-6-luna): all four done, 3.6 to 7.2 s each; first words 2.5 to 4.5 s after asking |
| Gemini | Antigravity | Not built yet |

The four tasks: a question about the screen, a sum done by clicking Calculator, moving around Finder, a question
answered from a README.

Settings > Model lists the models there are today, and "Newest Opus" (or Sonnet, Haiku, Fable) goes along with new ones
by itself. Another model of the same company counts from your next question on; nothing restarts. For the list Righthand
reads Anthropic's public page of models, and asks Claude Code, Codex and, with a key, Anthropic's API: when you open that
page of Settings, and twice a day while the assistant runs on Claude or ChatGPT.

Each company's terms decide whether your plan may be used this way. Anthropic's allow "ordinary, individual
usage" of Claude Code on a plan. Whether your use is that is for you to judge, and none of this is something to
build a service for other people on.

Claude also works with **an Anthropic API key**, billed by use: on the same four tasks Claude Haiku 5.5 got all
four right for under half a cent in total, and Claude Sonnet 5.5 for about five cents. Settings shows what has
been spent since Righthand started.

## Install

```sh
curl -fsSL https://righthand.up.railway.app/get.sh | zsh
```

That fetches the newest version, checks its signature, puts it in `~/Righthand` and starts the installer. Or by hand:

```sh
git clone https://github.com/YahyaHammoudeh0/righthand.git
cd righthand
./install.sh
```

The installer asks which model to use (it suggests one for your Mac's memory), downloads Python, the packages and
the models, builds the app, and starts it. To update: Settings > General > Check for Updates. It can look once a day by
itself if you switch that on there; nothing is installed until you press Update.
To change the model later, open Settings > Model: it offers the same choices, shows whether Claude Code and Codex
are signed in, says what would leave your Mac before you apply it, and downloads a local model if it is not there
yet. (`./install.sh --reconfigure` asks the questions again in Terminal.) The app is built on your Mac and signed there, with your
own developer certificate if you have one and otherwise with one the installer makes, so there is nothing to
download and unblock.

For a subscription you need its tool installed and signed in first: Claude Code (run `claude`, then `/login`) or
Codex (run `codex login`). For Claude on a key, the installer asks for the key and keeps it in
`~/.config/righthand/anthropic-api-key`, readable only by you.

Then a window opens for the permissions macOS asks for. It follows along as you allow them, and starts Righthand
again where macOS needs that. Righthand cannot work without them:

| Permission | Used for |
|---|---|
| Microphone | Dictation and meeting notes |
| Accessibility | The dictation key; clicking and typing for you |
| Screen Recording | Seeing your screen when you ask; seeing who talks in a call's window |
| System Audio Recording | Hearing the other side of calls; hearing what your Mac plays while subtitles are on. (System Settings lists it below Screen Recording, on the same page) |
| Calendars | Asked once, when you first say "brief me" or switch on the card before calls. Only read |
| "Righthand wants to control ..." | Asked once per app, the first time it works in that app |

**If something does not work**, run `righthand doctor` in Terminal (`~/.local/bin/righthand doctor` if it is not found).
It checks the permissions, the services and the model, says what is wrong and what to do, and prints nothing private.
An orange dot on the menu bar icon means the same: open its menu to see what needs you.

Remove it with `./uninstall.sh` (`--all` also deletes settings and downloaded models).

## Using it

| Do this | To |
|---|---|
| Hold **Right Option**, talk, let go | Dictate into the app in front |
| Double-tap **Right Option** | Open Ask Righthand and type |
| Tap, then hold **Right Option** and talk | Ask by voice |
| **Esc** | Stop whatever it is doing; when it is doing nothing, close the island |
| Type, speak or summon again while it works | Change what it is doing |
| Move the mouse or type yourself | Its hands wait until you pause |
| **↑** in the empty box | Bring back your last question |
| **↓**, then **Return**, while a list shows | Open what was found |

**With text selected**, the island offers to fix the writing, shorten, translate or explain it, and ⌘↩ puts the
result in its place:

<img src="docs/pictures/selection.png" width="620" alt="The island with text selected in Mail: buttons for Fix Writing, Shorten, Translate and Explain.">

### Ask, find, remember

**What fills your disks.** Ask "what's taking up my storage?" and it measures every disk itself: the largest folders, what
has grown, AI models and virtual machines you have not opened for a while. Say "clear what's safe" and it deletes old
build results (Rust and Xcode make them again), after a card that names each folder. Name something else, "delete the two old Qwen models", and it goes to the Trash, after
the same card; what Righthand itself runs on stays. With less than 5 GB left it tells you.

**Find anything.** Type a word or two in the ask field and what Righthand already has appears under it at once: what
was said in meetings, to-dos, your notes, earlier conversations, what it remembers, your projects' documentation. **↓**
picks one and **Return** opens it at the place; with nothing picked, Return asks Righthand as always. It finds words by
their beginning, forgives a wrong letter, and reads Arabic with or without its marks. No model is asked and nothing
leaves your Mac. Or ask: "where did we talk about the export?"

**Conversations last.** Close the island whenever you like: the last ones are offered when you open it again.
(Settings > Ask Righthand turns that off or clears them.)

**It remembers what you tell it to**: "remember that Tom runs the design team". The list is in Settings > You, to
read, add to and delete from.

**It looks things up and knows your day.** With Ask Righthand on a Claude subscription, ask "what's the latest version
of Blender?" and it answers in about ten seconds with its sources, without touching your browser. Only the question is
sent. (Settings > Connections turns that off.) Say "brief me" and it reads your calendar, reminders, to-dos from recent
meetings and what waits on GitHub in one go, and says what it could not read.

**Reminders and routines.** "Remind me in 20 minutes to call the bank" brings up a card in the notch at its time; it
stays until you press Done or Later. "Every weekday at 9 brief me" or "every Thursday at 4 write what I got done this
week" is a routine: Righthand looks it up by itself, and a small card opens the answer. A routine can only look things
up and write. It cannot click, open or send, and it asks the web only if its own words want something from there. It runs on the model on your Mac, which is free, unless you choose the paid
one, which uses some of your plan or key each time; there is a daily limit. It waits while a call is recorded, and what
was missed while the Mac slept comes up once. See them all under Reminders and Routines… in the menu. (Apple's Reminders
app is separate: name it if you want something there.)

It can also draw on your screen without touching anything: ask "show me where the share button is" or "which of
these are under 20?" and it rings, boxes or points arrows at things, with a few words beside them. The marks go
when you click the thing, switch apps, or ask it to clear them.

### Meetings and people

**The notes say who said what.** While a call is recorded, Righthand looks at the call's window for the frame that Teams,
Meet and others draw around whoever is speaking, and reads the name inside it. Names and times are kept, never a picture.
Where the window does not show it, voices are told apart as Speaker 1, Speaker 2; click "Who is this?" beside one and the
name goes everywhere in the note. On a Linux laptop, Teams for Linux can tell it (see
[Other devices](docs/NOTES.md)). Settings > Meetings turns it off.

**Before a call**, a small card comes out of the notch: who it is with, when you last spoke and what was decided then,
what you promised them and what they promised you. It comes five minutes before a meeting in your calendar and again when
a call starts; click it for the notes of the last one, or press Esc. It begins once you have said "brief me", or switch
it on in Settings > Meetings. Where Righthand is not sure which meeting is meant, nothing comes. Or ask: "prepare me for
the call with Tom".

**Past meetings** (Meetings… in the menu, or `righthand meetings`) lists every call by day. Search finds words in the
summaries and in what was said, and jumps to the first place. Click a line of the transcript to hear the call from
there, at normal speed, 1.5x or 2x.

<img src="docs/pictures/meetings.png" width="620" alt="The Meetings window: calls by day on the left; on the right a summary, action items, and a transcript playing from the line that was clicked.">

**People** (the other tab of the Meetings window) lists everybody your notes name. For one person it shows your calls
together, what you owe them, what they owe you and what was decided, each with a link to its meeting. Or ask: "what did I
promise Tom?", "when did I last talk to Priya?". "Tom" and "Tom Berg" are taken for one person as long as there is no
other Tom; Who Is Who joins two names or takes one apart, and your notes stay as they are. A to-do counts as a promise
only where that is clear: from a call of just the two of you, or when it says who gets it.

**To-dos from meetings** (in the menu, or on your phone's page) gathers the action items of your meeting notes. Tick
one and it is ticked in its note. Ask "what did I promise this week?", or say "I've sent Tom the price list, tick
that off".

<img src="docs/pictures/todos.png" width="460" alt="The to-dos window: action items grouped by meeting, one ticked off.">

**After the call**, Draft a Follow-up writes a short message to the people who were on it, in the language you spoke: what
was decided and who does what. Or it makes the text of a GitHub issue from one action item. You change it and copy it;
nothing is sent.

**Write an old meeting up again.** Righthand gets better at notes, and the sound of old meetings is still there: Write Up
Again in the Meetings window does one, or all older ones, with what it can do today. Half an hour of sound takes about a
minute and a half on an M3 Max, in the background, and it waits while a call is recorded. What you ticked, the names you
gave, sections of your own and your lines under Action items are carried over. Changes inside the summary stay in the
earlier version, which one click brings back.

### Dictation and subtitles

**Dictation learns your words.** List names and terms in Settings > Dictation, with what they are often heard as, or tell
Righthand "learn the word Kubernetes". Put a misheard name right by hand and it offers, once, to remember it. Say "new
line", "new paragraph", "open quote … close quote", or "scratch that" to take back the last phrase; in Arabic سطر جديد،
فقرة جديدة، افتح تنصيص، سكر تنصيص، امسح آخر جملة. "A new line of products" stays as it is. In code editors and terminals it
writes without a capital at the start or a full stop at the end; choose the style for any app in Settings.

**Dictated into the wrong place?** If you click elsewhere while speaking, the rest is not typed there but offered to
copy, and your last ten dictations are in the menu until Righthand quits.

**Subtitles for anything your Mac plays**: a video, a stream, a voice message, a call. Choose Subtitles in the menu, or
say "subtitles in English". They show what is said, or that in English or Arabic, about a second after each phrase. Point
at the strip to change the language or the size of the text, pull its ends to make it wider, drag it where you like.
Everything happens on your Mac, whichever model Ask Righthand uses, and nothing heard is kept. Translating needs a model
on your Mac; without one you get the words as they were said. The strip stays out of screenshots and shared screens
unless you allow it in the same menu.

### Other agents on your Mac

Claude Code, Cursor and any other program that speaks MCP can see and work your Mac through Righthand:

```sh
claude mcp add --scope user righthand -- ~/.local/bin/righthand-mcp
```

A card asks you before one sees or does anything. A label shows who is at work, **Esc** stops them, they wait while you use
the mouse or keyboard, and what sends, pays or deletes is shown to you each time. The tools and the rules are written
down in [docs/COMPUTER-USE.md](docs/COMPUTER-USE.md), for anyone who wants to build the same for another system.

### Things to try

"go to my Downloads folder", "what does this error mean?", "reply to this politely" (with an email
open), "remind me tomorrow at 9 to call the bank", "draw a flowchart of start, process, end" (in Excalidraw),
"show me where the share button is".

Settings are under the menu bar icon. Under You, say who you are, so answers and meeting suggestions fit you, and
list names it should spell right.

## Safety and privacy

- With a model on your Mac, nothing you ask or show leaves it. Righthand itself has no telemetry, and looks for
  updates only when you press the button or have switched on looking once a day; it goes online only for that, for what
  you connect (GitHub) or choose (a cloud model), and to look things up on the web where that is on. Settings > Connections says what is sent and where.
- Righthand asks macOS to keep its island, its marks and its meeting suggestions out of screenshots and screen
  sharing. The system screenshot tool leaves them out (checked on macOS 27). Whether every meeting app's screen
  sharing does has not been checked, so try it in yours before you rely on it.
- It acts without asking first. Before a step that looks like sending, posting, paying or deleting, it stops and
  asks for your yes. That check goes by the words on the button, the key, and the app in front, so it can miss
  one (a Send button with only an icon, for instance). "Ask before acting" in Settings makes it ask before every
  step. From the command line or the phone page it cannot ask, so there such steps are refused.
- A step is also judged by what it lands on: the button that Return would press, and the dialog that "Continue" would answer
  ("You will be charged $49").
- Password apps (1Password, Bitwarden, Apple's Passwords and others) and their vaults in a browser are never read or
  photographed. The small window of a password extension in a browser is not recognised.
- What it types is not written to its log, only how long it was.
- It is built not to answer macOS permission or password dialogs: it reads them to you and waits.
- Its services listen only on your Mac and refuse requests that come from a web page. The one that moves the
  mouse and types also needs a secret only your account can read.
- What you ask and what is on screen are written to `~/Library/Logs/righthand/`, readable only by you. A log that passes
  4 MB is cut back to its newest megabyte. The last 30
  conversations are kept in `~/Library/Application Support/Righthand/`, also only for you.
- What it remembers is a text file, `~/.config/righthand/memory.md`. It goes along with every question, so with a
  cloud model it is sent there too. It refuses passwords, codes and keys. If the model wants to remember or forget
  something when you did not speak of remembering (a web page may try to talk it into that), you see the line first.
- The sound of meetings takes about 230 MB an hour and is kept until you say otherwise: Settings > Meetings can delete
  it 7, 30 or 90 days after the notes are written. The notes and transcripts stay.
- Meetings are recorded when an app uses the microphone for a few seconds. The people you talk to are not told.
  Check what the law and plain courtesy ask of you, and turn auto-record off in Settings if in doubt.

## What to expect

- **Three ways to be faster** (Settings > Ask Righthand > Speed, each with its own switch). Plain commands ("scroll down",
  "next tab", "open Safari") are done without asking a model. Where Ask Righthand runs on Claude or another service, short
  orders ("click Reply") go to the model on your Mac first, and the other one takes over where it gets stuck. And a spoken
  question is begun in the pause before you let go of the key; nothing is done until the key is up. Spoken, measured on an
  M3 Max from letting go of the key: "scroll down" 1.1 s before and 0.05 to 0.3 s now, "open Calculator" 1.4 and 0.1 to
  0.35 s, opening a folder 1.4 to 1.6 and 0.25 to 0.45 s. Questions that need thought take as long as the model does.
- **Speed**: with the 35B model on an M3 Max, a simple request ("go to Documents") finishes in about half a
  second, and a step that has to look at the result of the previous one takes about half a second more. That is
  roughly half the speed reported for Skydive.
- **Accuracy**: the local model is good at naming and clicking things, filling fields, and short tasks. It is
  unreliable at editing an existing drawing and at long tasks with many dependent steps. It says when a step
  failed instead of claiming success; if it claims something it did not do, that is a bug worth reporting.
- **What has been tested**: Qwen4 35B on a 64 GB Mac is the setup Righthand was built on. Claude has run Ask Righthand
  on that Mac, and everything on a 24 GB one, for a few days. The smaller local model has had a five-task check
  (above). Other cloud services are wired in and the plumbing is tested against a stand-in, but none has been
  tried with screen control. Righthand has been installed on two Macs so far; expect rough edges on a third.
- **Claude is better at long tasks** than the local model. Asked to find a conversation inside another app, the
  local model went in circles; Claude Opus 5.5 handled requests of that kind, at about a cent a step. The
  cheaper Claude models have only had the four-task check above.
- **Who said what** is new. Names from the call's window have been tested on imitations of Teams and Meet, not yet in a
  real call: 80 to 95% of the speaking time got the right name, about 1% a wrong one, and the rest none. By voice alone,
  with computer voices, all 66 pairs were told apart in five-minute calls. Three or more people on an ordinary phone line
  are often mixed up. What is not clear stays "Others".
- **Languages**: dictation and meetings are built for English and Arabic, mixed in one sentence. Other
  languages in Latin letters mostly work; text in Cyrillic, Chinese, Japanese, Korean, Thai or Devanagari is
  thrown away as noise (`FOREIGN_RE` in `asr/service.py`), so those languages do not work yet.

## Optional extras

Set up in Settings > Connections (no terminal or config file needed, except installing `gh` once):

- **GitHub**: off until you press Connect (and type the one-time code on the GitHub page, if this Mac is not
  signed in yet). Righthand then reads your open pull requests and issues, your organisations' included, and knows
  what your projects are: each repository's README, documentation and files, private ones too, kept ready so it
  can answer "what does X do" or "where is that documented" in a meeting. It never writes. With a cloud model,
  what it looks up there is sent to that model. Needs GitHub's command line tool: `brew install gh`.
- **Notes**: add any folder of Markdown notes; Obsidian vaults on the Mac are found by themselves.
- **In meetings, read**: choose which of these the meeting copilot may look things up in.

Further, by hand:

- **Skills**: small JSON files in `~/.config/righthand/skills/` become things it can do (see `agent/skills/` for the
  built-in ones: Notes, Reminders, Calendar, browser tabs, Finder, Mail drafts, music).
- **Your own tools**: a Python file in `~/.config/righthand/tools/`.
- **Other devices**: a Linux laptop or an Android phone can offer its own tools to Righthand over Tailscale.
- **Ask Righthand on a Linux laptop**: on GNOME, setting the laptop up as a device of yours also gives it a small window
  behind **Super+R** (or the next free shortcut; the installer says which). Type a question and your Mac answers; go on
  asking, and press Esc to put it away. While a call is recorded it shows the suggestions, and it has your open to-dos to
  tick. If the Mac does not answer, your question is kept and asked when it does. It asks for your yes before a step that
  sends, posts, pays or deletes. Unlike the island, it is an ordinary window: sharing your whole screen shows it. To take it
  away: `python3 ~/.local/share/righthand-node/ask_linux.py --remove`.

How it all works, what was measured and what was tried and dropped: [docs/NOTES.md](docs/NOTES.md).

## Contributing

Bug reports are welcome, most of all "it said it did X and it did not", with the line from
`~/Library/Logs/righthand/agent.log` and what `righthand doctor` prints. Before sharing a log, read it: it contains what you asked and the names of
things on your screen. Changes are welcome too; keep them small, say what you measured, and run
the tests (`for t in tests/test_*.py; do python3 $t; done`), `python3 mcpfs/test_mcpfs.py` and `./install.sh` before sending them. After changing
what the model is told, run `.venv/bin/python tests/eval_island.py`: it puts everyday requests to the real model over
made-up screens, with every tool replaced by a stand-in. For anything that touches safety, see
[SECURITY.md](SECURITY.md).

## Licence

[MIT](LICENSE).

## Thanks

Righthand stands on [oMLX](https://github.com/jundot/omlx) (the model server), [MLX](https://github.com/ml-explore/mlx)
and [mlx-audio](https://github.com/Blaizzy/mlx-audio), and the Qwen models. Each has its own licence; the models
are downloaded from Hugging Face by the installer, not shipped here.
