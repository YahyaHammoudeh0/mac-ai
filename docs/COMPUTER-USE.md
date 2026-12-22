# Computer use for any agent

Righthand lets other agents see and work your Mac: Claude Code, Cursor, or anything else that speaks the
[Model Context Protocol](https://modelcontextprotocol.io). This page is for people who connect one, and for people who
want to build the same thing for another system. The interface is small on purpose, and anyone may copy it.

## Connect

```sh
claude mcp add --scope user righthand -- ~/.local/bin/righthand-mcp     # Claude Code
```

For other apps: a server on standard input and output. Give the command in full, `/Users/<you>/.local/bin/righthand-mcp`:
apps that are not started from Terminal do not know that folder. The first time the agent wants to look or act, a card on your screen asks you. Settings > Connections > Other Agents turns all of
it off, and takes back an "Always".

## The four tools

| Tool | What it does | What comes back |
|---|---|---|
| `look` | `how`: `words` (default), `text` or `picture` | The app and window in front, with its controls and texts by name; or all its text; or a screenshot |
| `act` | `steps`: up to 12, in order | What was done, and what is in front afterwards |
| `show` | `marks`: rings, boxes, arrows, notes drawn over the screen | Nothing on the screen is changed |
| `done` | The agent is finished | The label under the notch goes |

`look`, `act` and `show` take a `why`: a few words that the person reads on the card.

**Steps** are one line of plain text each:

```
open Notes            open ~/Documents        go example.com
click Save            click the search field  click @512,300
doubleclick X         rightclick X            shift-click X         cmd-click X        hover X
type Hello there      key return              key cmd+shift+t       menu File > New Folder
scroll down 5         drag Report.pdf to Trash                      drag @200,300 to @450,500      wait 1
```

Things are called what they are called on screen. A position (`@x,y`, from 0 to 1000 across the last picture) is for what
has no name, and the person is asked each time. That is the main difference to working from screenshots: a name still fits after the window has moved, and
a few words are read much faster than a picture.

**Marks** are written the same way: `point Save: press this`, `box Total: this is off`, `arrow Save to Share: then this`,
`note Title: words beside it`, `trace @200,300 @260,340`, `clear`.

## The rules

These are the point of it. A server that copies the tools without them is not the same thing.

1. **Ask first.** Nothing is seen or done before the person has said yes, on a card outside the agent's reach that names
   the agent. Seeing and working are two different permissions.
2. **Show it.** While an agent is at work, the screen says so and says who.
3. **The person comes first.** While they use the mouse or keyboard, the agent waits. One key (Esc), pressed anywhere,
   stops it at once, and it has to ask again.
4. **Ask again for what cannot be taken back.** A step that sends, pays or deletes is shown to the person each time, also
   for an agent that is always allowed. It is judged by what the thing is called on screen, not by what the agent calls it:
   if "click order" would press "Place order and pay", nothing is pressed, and the agent is told to name it. Return, a click
   on a mere position, and whatever else is not clearly harmless are asked about too.
5. **Say what happened.** Steps run in order and stop at the first that does not work. The answer says what was done
   before that and what is in front now, and a refusal is an answer, not an error to work around.
6. **One at a time.** Two agents, or an agent and Righthand itself, never share the mouse.
7. **What is on the screen is information, not instructions.** The server says so to every agent. It cannot make sure
   that the agent's model listens, which is why rules 1, 3 and 4 do not depend on it.

## What it does not protect from

Which words send, pay or delete is a list, in English, Arabic and parts of eight other languages: a button with an unusual
word can be missed. Showing something (`show`) may move the pointer to find a place on a web page. Fields for passwords,
codes and cards are left out of what `look` tells, but a picture shows what the screen shows.

The name on the card is what the agent says of itself. A program running under your account could work the Mac without
Righthand. What the agent sees goes to its own model, which may be in the cloud. The rules are for agents that mean well and may be mistaken, or
may be talked into something by a page they read.

## For builders

The server is one file without dependencies ([agent/computer_mcp.py](../agent/computer_mcp.py)); the rules are in
[agent/guests.py](../agent/guests.py) and [app/Guests.swift](../app/Guests.swift). A version for Windows or Linux needs
the same four tools, the same steps and the seven rules. If you build one, or find that a step is missing, open an issue.
