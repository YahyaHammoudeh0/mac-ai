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
| Claude Pro or Max | Claude Code | Opus 5.5: all four done, 2.6 to 4.2 s each; first words about 0.9 s after asking |
| ChatGPT | Codex | Its default model (gpt-6-luna): all four done, 3.6 to 7.2 s each; first words 2.5 to 4.5 s after asking |
| Gemini | Antigravity | Not built yet |

The four tasks: a question about the screen, a sum done by clicking Calculator, moving around Finder, a question
answered from a README.

Each company's terms decide whether your plan may be used this way. Anthropic's allow "ordinary, individual
usage" of Claude Code on a plan. Whether your use is that is for you to judge, and none of this is something to
build a service for other people on.

Claude also works with **an Anthropic API key**, billed by use: on the same four tasks Claude Haiku 5.5 got all
four right for under half a cent in total, and Claude Sonnet 5.5 for about five cents. Settings shows what has
been spent since Righthand started.

## Install

```sh
git clone https://github.com/YahyaHammoudeh0/righthand.git
cd righthand
./install.sh
```

The installer asks which model to use (it suggests one for your Mac's memory), downloads Python, the packages and
the models, builds the app, and starts it. To update: Settings > General > Check for Updates, or `git pull`, then `./install.sh` again.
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
| Screen & System Audio Recording | Seeing your screen when you ask; hearing the other side of calls |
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

**With text selected**, the island offers to fix the writing, shorten, translate or explain it, and ⌘↩ puts the
result in its place:

<img src="docs/pictures/selection.png" width="620" alt="The island with text selected in Mail: buttons for Fix Writing, Shorten, Translate and Explain.">

**Conversations last.** Close the island whenever you like: the last ones are offered when you open it again.
(Settings > Ask Righthand turns that off or clears them.)

**It remembers what you tell it to**: "remember that Tom runs the design team". The list is in Settings > You, to
read, add to and delete from.

**To-dos from meetings** (in the menu, or on your phone's page) gathers the action items of your meeting notes. Tick
one and it is ticked in its note. Ask "what did I promise this week?", or say "I've sent Tom the price list, tick
that off".

<img src="docs/pictures/todos.png" width="460" alt="The to-dos window: action items grouped by meeting, one ticked off.">

**Past meetings** (Meetings… in the menu, or `righthand meetings`) lists every call by day. Search finds words in the
summaries and in what was said, and jumps to the first place. Click a line of the transcript to hear the call from
there, at normal speed, 1.5x or 2x. The other people on a call are told apart as Speaker 1, Speaker 2; click "Who is
this?" beside one and the name goes everywhere in the note.

<img src="docs/pictures/meetings.png" width="620" alt="The Meetings window: calls by day on the left; on the right a summary, action items, and a transcript playing from the line that was clicked.">

**It looks things up and knows your day.** With Ask Righthand on a Claude subscription, ask "what's the latest version
of Blender?" and it answers in about ten seconds with its sources, without touching your browser. Only the question is
sent. (Settings > Connections turns that off.) Say "brief me" and it reads your calendar, reminders, to-dos from recent
meetings and what waits on GitHub in one go, and says what it could not read.

**Dictated into the wrong place?** If you click elsewhere while speaking, the rest is not typed there but offered to
copy, and your last ten dictations are in the menu until Righthand quits.

It can also draw on your screen without touching anything: ask "show me where the share button is" or "which of
these are under 20?" and it rings, boxes or points arrows at things, with a few words beside them. The marks go
when you click the thing, switch apps, or ask it to clear them.

Things to try: "go to my Downloads folder", "what does this error mean?", "reply to this politely" (with an email
open), "remind me tomorrow at 9 to call the bank", "draw a flowchart of start, process, end" (in Excalidraw),
"show me where the share button is".

Settings are under the menu bar icon. Under You, say who you are, so answers and meeting suggestions fit you, and
list names it should spell right.

## Safety and privacy

- With a model on your Mac, nothing you ask or show leaves it. Righthand itself has no telemetry and no update
  check of its own; it goes online only for what you connect (GitHub), choose (a cloud model) or press (Check for
  Updates), and to look things up on the web where that is on. Settings > Connections says what is sent and where.
- Righthand asks macOS to keep its island, its marks and its meeting suggestions out of screenshots and screen
  sharing. The system screenshot tool leaves them out (checked on macOS 27). Whether every meeting app's screen
  sharing does has not been checked, so try it in yours before you rely on it.
- It acts without asking first. Before a step that looks like sending, posting, paying or deleting, it stops and
  asks for your yes. That check goes by the words on the button, the key, and the app in front, so it can miss
  one (a Send button with only an icon, for instance). "Ask before acting" in Settings makes it ask before every
  step. From the command line or the phone page it cannot ask, so there such steps are refused.
- It is built not to answer macOS permission or password dialogs: it reads them to you and waits.
- Its services listen only on your Mac and refuse requests that come from a web page. The one that moves the
  mouse and types also needs a secret only your account can read.
- What you ask and what is on screen are written to `~/Library/Logs/righthand/`, readable only by you. The last 30
  conversations are kept in `~/Library/Application Support/Righthand/`, also only for you.
- What it remembers is a text file, `~/.config/righthand/memory.md`. It goes along with every question, so with a
  cloud model it is sent there too. It refuses passwords, codes and keys. If the model wants to remember or forget
  something when you did not speak of remembering (a web page may try to talk it into that), you see the line first.
- The sound of meetings takes about 230 MB an hour and is kept until you say otherwise: Settings > Meetings can delete
  it 7, 30 or 90 days after the notes are written. The notes and transcripts stay.
- Meetings are recorded when an app uses the microphone for a few seconds. The people you talk to are not told.
  Check what the law and plain courtesy ask of you, and turn auto-record off in Settings if in doubt.

## What to expect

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
- **Who said what**: in the notes, the other people on a call are told apart by their voices, and named only when the
  conversation makes it clear. On made-up calls, 0.4% of words went to the wrong person with two voices and 5% with
  three; with four, a quarter was left as "Others". Real calls have not been measured. Two similar voices can be taken
  for one.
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
