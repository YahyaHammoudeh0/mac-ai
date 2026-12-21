# MacAI

A private assistant that lives in your Mac's menu bar and notch. It runs on a model on your own Mac, so what it
hears and sees stays there. You can choose Claude or another cloud model instead; then what you ask goes to that
service.

- **Ask MacAI**: double-tap **Right Option** anywhere. A small island opens from the notch; type or speak a question
  or a task. It sees the app you are in and can work the Mac for you: click, type, drag, use menus, open apps,
  draw in drawing apps, and point things out on screen. Inspired by OpenAI's Skydive, built to run locally.
- **Dictation**: hold **Right Option** and talk; the words are typed into whatever app you are in.
- **Meetings**: when a call starts in any app, MacAI records it, shows live suggestions only you can see, and
  writes notes with decisions and action items to `~/Documents/Meetings` when it ends.

This is one person's tool, opened up. It works well on the setup it was built on and is rough elsewhere; see
[What to expect](#what-to-expect).

## What you need

- A Mac with Apple silicon (M1 or later) and macOS 15 or later.
- Apple's command line tools (the installer opens the window to install them if they are missing).
- For the model, one of:

  | Choice | Memory | Download | Notes |
  |---|---|---|---|
  | Qwen4 35B on your Mac | 48 GB or more | 31 GB | What MacAI is built and tested with. |
  | Qwen3.5 9B on your Mac | 16 GB or more | 6 GB | Much less able. In a five-task check it moved around Finder and answered a question about the window, but failed to set a reminder and to point something out. |
  | Claude, for Ask MacAI only | as above | as above | Added to either choice above: the assistant in the notch runs on Claude, and dictation and meeting notes stay on your Mac's model. Much more able at long tasks. **What you ask, what is on your screen when you ask, and what it looks up to answer (your notes, past meetings, GitHub) are sent to Anthropic.** Runs on your Claude subscription through Claude Code, or on an Anthropic API key paid by use. |
  | Claude, for everything | any | none | For a Mac without the memory for a local model. **All of the above and the text of your meetings are sent to Anthropic.** |
  | Another cloud model | any | none | Any OpenAI-compatible service (Ollama Cloud, OpenAI, OpenRouter, your own server). Needs a model that accepts pictures and tool calls. The same things are sent to that service. Not tested with a real service. |

- About 4 GB more for the speech models, which always run on your Mac: your voice is never sent anywhere.

Claude can be paid for in two ways:

- **Your Claude subscription (Pro or Max).** MacAI runs Claude Code, the command line tool you installed and
  signed in to yourself, without its window, and with none of its own tools switched on. Nothing is billed by
  use; it counts against your plan's limits. MacAI never sees your sign-in. Anthropic's terms allow "ordinary,
  individual usage" of Claude Code on a plan; whether your use is that is for you to judge, and it is not
  something to build a service for other people on.
- **An Anthropic API key**, billed by use. In a check of four everyday tasks (a question about the screen, a sum
  done by clicking Calculator, moving around Finder, a question answered from a README), Claude Haiku 5.5 got
  all four right for under half a cent in total, and Claude Sonnet 5.5 for about five cents. Settings shows
  what has been spent since MacAI started.

The same four tasks on Claude Opus 5.5 through a Max subscription: all four done, 2.6 to 4.2 seconds each.

## Install

```sh
git clone https://github.com/YahyaHammoudeh0/mac-ai.git
cd mac-ai
./install.sh
```

The installer asks which model to use (it suggests one for your Mac's memory), downloads Python, the packages and
the models, builds the app, and starts it. To update: `git pull`, then `./install.sh` again.
`./install.sh --reconfigure` chooses a different model. The app is built on your Mac and signed there, with your
own developer certificate if you have one and otherwise with one the installer makes, so there is nothing to
download and unblock.

For Claude on a subscription you need Claude Code installed and signed in (run `claude`, then `/login`). For
Claude on a key, the installer asks for the key and keeps it in `~/.config/mac-ai/anthropic-api-key`, readable
only by you.

Then macOS asks for permissions. MacAI cannot work without them:

| Permission | Used for |
|---|---|
| Microphone | Dictation and meeting notes |
| Accessibility | The dictation key; clicking and typing for you |
| Screen & System Audio Recording | Seeing your screen when you ask; hearing the other side of calls |
| "MacAI wants to control ..." | Asked once per app, the first time it works in that app |

Remove it with `./uninstall.sh` (`--all` also deletes settings and downloaded models).

## Using it

| Do this | To |
|---|---|
| Hold **Right Option**, talk, let go | Dictate into the app in front |
| Double-tap **Right Option** | Open Ask MacAI and type |
| Tap, then hold **Right Option** and talk | Ask by voice |
| **Esc** | Stop whatever it is doing; when it is doing nothing, close the island |
| Type, speak or summon again while it works | Change what it is doing |
| Move the mouse or type yourself | Its hands wait until you pause |

It can also draw on your screen without touching anything: ask "show me where the share button is" or "which of
these are under 20?" and it rings, boxes or points arrows at things, with a few words beside them. The marks go
when you click the thing, switch apps, or ask it to clear them.

Things to try: "go to my Downloads folder", "what does this error mean?", "reply to this politely" (with an email
open), "remind me tomorrow at 9 to call the bank", "draw a flowchart of start, process, end" (in Excalidraw),
"show me where the share button is".

Settings are under the menu bar icon. Tell it who you are in `~/.config/mac-ai/copilot-context.md` so answers and
meeting suggestions fit you, and put names it should spell right in `~/.config/mac-ai/hotwords.txt`.

## Safety and privacy

- With a model on your Mac, nothing you ask or show leaves it. MacAI itself has no telemetry and no update
  check; it goes online only for what you connect (GitHub) or choose (a cloud model), and Settings > Connections
  says what is sent and where.
- MacAI asks macOS to keep its island, its marks and its meeting suggestions out of screenshots and screen
  sharing. The system screenshot tool leaves them out (checked on macOS 27). Whether every meeting app's screen
  sharing does has not been checked, so try it in yours before you rely on it.
- It acts without asking first. Before a step that looks like sending, posting, paying or deleting, it stops and
  asks for your yes. That check goes by the words on the button, the key, and the app in front, so it can miss
  one (a Send button with only an icon, for instance). "Ask before acting" in Settings makes it ask before every
  step. From the command line or the phone page it cannot ask, so there such steps are refused.
- It is built not to answer macOS permission or password dialogs: it reads them to you and waits.
- Its services listen only on your Mac and refuse requests that come from a web page. The one that moves the
  mouse and types also needs a secret only your account can read.
- What you ask and what is on screen are written to `~/Library/Logs/mac-ai/`, readable only by you.
- Meetings are recorded when an app uses the microphone for a few seconds. The people you talk to are not told.
  Check what the law and plain courtesy ask of you, and turn auto-record off in Settings if in doubt.

## What to expect

- **Speed**: with the 35B model on an M3 Max, a simple request ("go to Documents") finishes in about half a
  second, and a step that has to look at the result of the previous one takes about half a second more. That is
  roughly half the speed reported for Skydive.
- **Accuracy**: the local model is good at naming and clicking things, filling fields, and short tasks. It is
  unreliable at editing an existing drawing and at long tasks with many dependent steps. It says when a step
  failed instead of claiming success; if it claims something it did not do, that is a bug worth reporting.
- **What has been tested**: Qwen4 35B on a 64 GB Mac is the setup MacAI was built on. Claude has run Ask MacAI
  on that Mac, and everything on a 24 GB one, for a few days. The smaller local model has had a five-task check
  (above). Other cloud services are wired in and the plumbing is tested against a stand-in, but none has been
  tried with screen control. MacAI has been installed on two Macs so far; expect rough edges on a third.
- **Claude is better at long tasks** than the local model. Asked to find a conversation inside another app, the
  local model went in circles; Claude Opus 5.5 handled requests of that kind, at about a cent a step. The
  cheaper Claude models have only had the four-task check above.
- **Languages**: dictation and meetings are built for English and Arabic, mixed in one sentence. Other
  languages in Latin letters mostly work; text in Cyrillic, Chinese, Japanese, Korean, Thai or Devanagari is
  thrown away as noise (`FOREIGN_RE` in `asr/service.py`), so those languages do not work yet.
- The prompts speak of the owner as "he". Change them in `agent/core.py` and `asr/service.py` if that is wrong
  for you.

## Optional extras

Set up in Settings > Connections (no terminal or config file needed, except installing `gh` once):

- **GitHub**: off until you press Connect (and type the one-time code on the GitHub page, if this Mac is not
  signed in yet). MacAI then reads your open pull requests and issues, your organisations' included, and knows
  what your projects are: each repository's README, documentation and files, private ones too, kept ready so it
  can answer "what does X do" or "where is that documented" in a meeting. It never writes. With a cloud model,
  what it looks up there is sent to that model. Needs GitHub's command line tool: `brew install gh`.
- **Notes**: add any folder of Markdown notes; Obsidian vaults on the Mac are found by themselves.
- **In meetings, read**: choose which of these the meeting copilot may look things up in.

Further, by hand:

- **Skills**: small JSON files in `~/.config/mac-ai/skills/` become things it can do (see `agent/skills/` for the
  built-in ones: Notes, Reminders, Calendar, browser tabs, Finder, Mail drafts, music).
- **Your own tools**: a Python file in `~/.config/mac-ai/tools/`.
- **Other devices**: a Linux laptop or an Android phone can offer its own tools to MacAI over Tailscale.

How it all works, what was measured and what was tried and dropped: [docs/NOTES.md](docs/NOTES.md).

## Contributing

Bug reports are welcome, most of all "it said it did X and it did not", with the line from
`~/Library/Logs/mac-ai/agent.log`. Before sharing a log, read it: it contains what you asked and the names of
things on your screen. Changes are welcome too; keep them small, say what you measured, and run
`python3 mcpfs/test_mcpfs.py` and `./install.sh` before sending them. For anything that touches safety, see
[SECURITY.md](SECURITY.md).

## Licence

[MIT](LICENSE).

## Thanks

MacAI stands on [oMLX](https://github.com/jundot/omlx) (the model server), [MLX](https://github.com/ml-explore/mlx)
and [mlx-audio](https://github.com/Blaizzy/mlx-audio), and the Qwen models. Each has its own licence; the models
are downloaded from Hugging Face by the installer, not shipped here.
