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
- Check for Updates fetches and builds whatever is on the branch this copy was cloned from. It trusts that repository
  as `git pull` does.
- A direct call to one tool (`POST /tool`), a skill, or a Shortcut is run as asked, without that check.
- With Claude or another cloud model, what you ask, what is on your screen when you ask, and what Righthand looks up
  to answer go to that service.
- An Android phone set up as a device of yours (optional, by hand) listens on all of the phone's addresses,
  guarded by a token sent over the tailnet.
- The app is built and signed on your own Mac. It is not notarized by Apple.
