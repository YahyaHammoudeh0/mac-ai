# Security

Righthand can see your screen and work your mouse and keyboard, so mistakes here matter. If you find a way to make
it do something its owner did not ask for, please report it privately before writing about it in public.

## Reporting

On GitHub, open the repository's **Security** tab and choose **Report a vulnerability**. That reaches the
maintainer privately. Please do not open a public issue for a security problem.

Say what you did, what happened, and which version (`git rev-parse --short HEAD`) and model you used. This is one
person's project: expect an answer within a week or so, not within hours.

## How it is meant to be safe

- On the Mac, every service listens on `127.0.0.1` only. Each refuses a request that names another site as its
  `Origin`, or that arrives under a host name that is not this Mac's, so a page in your browser cannot reach them
  (also not by pointing its own name at `127.0.0.1`).
- Nothing is reachable from another machine unless you publish it yourself with `tailscale serve`. Then the
  request must come under this Mac's tailnet name with your own Tailscale login, and the model's address also
  needs a key.
- The service that moves the mouse and types (inside Righthand.app, port 8756) needs a secret kept in
  `~/.config/righthand/hands-token`, readable only by your account.
- Another agent (Claude Code, Cursor, any MCP client: `righthand mcp`) sees and works the Mac only after your yes, on a card
  that Righthand's own mouse cannot press. Esc ends it, and what sends, pays or deletes is asked each time. The rules, and
  what they do not protect from, are in [docs/COMPUTER-USE.md](docs/COMPUTER-USE.md). The screen's tools have the same door
  when they are called directly, and are not open to other devices.
- A picture that the model is to look at is read only from the folder where Righthand puts its own screenshots, whatever a
  page, a mail or a note may say.
- The assistant's own service (port 8753) trusts programs on this Mac and has no secret. Any program already
  running as you can therefore ask Righthand to act. That is the same trust such a program already has over your
  files.
- Before a step that looks like sending, posting, paying or deleting, the island asks for your yes; callers that
  cannot ask (the command line, the phone page) have such steps refused. The check is a set of rules about
  button words, keys and the app in front. It is a backstop, not a guarantee.
- Righthand is built not to answer macOS permission or password dialogs.
- Keys (Anthropic, another cloud service), settings and logs are kept in folders only your account can read,
  never in the repository.
- On a subscription, Righthand runs the tool you signed in to (Claude Code or Codex) with that tool's own
  abilities (shell, files, web) switched off. The one exception is a separate run for looking things up on the web,
  which has Claude Code's web search and nothing else: it cannot open an address. Righthand never reads or stores the sign-in. Claude Code loads
  none of your own settings; Codex still reads your `~/.codex/AGENTS.md`, which then goes to OpenAI as it does
  whenever you use Codex.
- While a call is recorded, Righthand looks at that call's window for who is talking (Settings > Meetings turns it off): of a
  browser only at a window whose title is that of a call. Pictures are looked at in memory and dropped; names and times are
  kept beside the sound. The names are typed by strangers, so they are cleaned before they go into a note or to a model.
- While you have subtitles on, Righthand hears everything your Mac plays. The sound and the words stay in memory on this
  Mac, are never logged, and are dropped as soon as they have been shown. Translation goes only to a model that runs on this
  Mac, never to a cloud model, and the assistant can turn subtitles on and off but is not told what they say. Any program
  running as you can read the current lines from the speech service, as it can a call's captions.
- After a dictation, Righthand reads the place in the field where it typed, for up to a minute, to notice a name you
  correct (at most 16 characters past it, and only once that text has changed). It never reads password fields. The
  dictated text goes only to the speech service on this Mac and is not logged. Settings > Dictation turns it off. The words
  themselves are in `~/.config/righthand/hotwords.txt`. They can only be changed from this Mac, and if the model wants to add
  one you did not ask for, you see it first.
- With your permission Righthand reads your calendar (titles, times, names of those invited) and changes nothing in it. The
  card before a call is made on this Mac and kept out of screen sharing. When you ask about your day or your next call,
  those entries go to the model you chose, like everything else it looks up.
- The installer fetches its tools by version, and checks the model server's file against a known checksum.
  Models come from Hugging Face by name, without a pinned revision.

## What is worth reporting

- A web page, document, email or message on screen that makes Righthand act on its instructions instead of yours
  (prompt injection), especially past the "asks for your yes" check.
- A way for another user of the Mac, a web page in your browser, or another machine to reach one of the services.
- Anything that leaks what Righthand sees or hears to somewhere you did not choose.
- A key or token written somewhere it should not be (a log, a world-readable file).

## Known limits

- Text on screen is given to the model as part of what it sees. A model can be talked into things.
- The "asks for your yes" check misses what its rules do not describe: a Send button that is only an icon, or
  the Return key in a chat on a web page.
- What Righthand remembers goes into every later conversation. The model may add to it unasked only when your request
  speaks of remembering or forgetting; while it does, a page on screen could still influence what is written. The
  island shows each line as it is added, and Settings > You lists them all.
- A lookup sends its question to a search engine. The model is told to name only public things, and long texts, e-mail
  addresses, long numbers and keys are refused, but a private name in a short question is not caught.
- The list of paid models comes from Anthropic's public pages, read twice a day while the assistant runs on Claude or
  ChatGPT and when Settings > Model is opened; nothing about you is sent. A name from there is used only if it has the
  form of a model's name, since it goes into a command.
- Check for Updates takes a new version from the address in `scripts/updates.json` only if it is signed with Righthand's
  release key (`scripts/release-signers`), and only forward. The server and the way there are not trusted; whoever holds that
  key is. A server can keep a newer version from a copy that has not heard of it; one that goes back to an older version is
  noticed, and Settings shows the date of the newest. The first install
  (`get.sh`) trusts the address it came from. Where no address is set, updates come from the repository this copy was cloned
  from, which is trusted as `git pull` does.
- What takes up your disks is measured by reading sizes and names, never contents. With a cloud model, the names of your large
  folders go to that service when you ask. Righthand deletes for good only what Rust and Xcode have built and build again; other
  large things you name go to the Trash. Both wait for your yes on a card that names each one, and nothing but the notch can do it.
- A direct call to one tool (`POST /tool`), a skill, or a Shortcut is run as asked, without that check; except the tools for
  the screen, which ask you first.
- The search index (`~/Library/Caches/righthand/find.sqlite`) holds a copy of the text of your notes, meetings and kept
  conversations. Only your account can read it, it answers programs on this Mac only, not your other devices, and what you
  delete is taken out of it the next time the island opens, or within ten minutes. With a cloud model, the places it finds to
  answer a question, earlier conversations included, go to that service.
- A routine runs with nobody watching, so it is only given tools that look things up; a note or page it reads cannot give it
  others. With a paid model, what it reads is sent to that company at every run. It can still be talked into a wrong answer,
  or into a web lookup with a short private phrase in it. Setting one up when your own words did not speak of a time or a
  reminder needs your yes.
- `people_about` gives the model names, to-dos, decisions and summaries from the meeting notes; with a cloud model they are
  sent there, as other lookups in the notes are. Who is who is changed from this Mac only, and kept in
  `~/.config/righthand/people.json`, readable only by your account.
- Writing a meeting up again sends its transcript to the model that writes the notes, and a follow-up draft sends that model
  the note and some lines of the transcript. With a cloud model for everything, that is the cloud service. Drafts are only
  shown and copied, never sent. Earlier versions of a note stay in the meeting's folder until you delete it.
- With Claude or another cloud model, what you ask, what is on your screen when you ask, and what Righthand looks up
  to answer go to that service.
- An Android phone set up as a device of yours (optional, by hand) listens on all of the phone's addresses,
  guarded by a token sent over the tailnet.
- The app is built and signed on your own Mac. It is not notarized by Apple.
