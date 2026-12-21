# Righthand: name and look

## The name

**Righthand**, one word, capital R only. Your right hand: the one who gets things done for you. You summon it with
the **Right Option** key, and it is the part of your Mac that has hands.

In running text: "Righthand", "Ask Righthand" for the island. In code and paths: `righthand`.

One line: *An assistant in your Mac's notch that sees, listens and does.*

## The mark

The symbol of the Option key, with the bar on its right lit in yellow: the right-hand Option key is how you call
it. It is two round-ended lines and nothing else, so it holds at 16 pixels. On the app icon it sits on a dark tile.

| File | Use |
|---|---|
| `docs/brand/mark.svg` | The mark on its dark tile, for a page of any colour |
| `docs/brand/logo-dark.svg`, `logo-light.svg` | Mark and name, for dark and light pages |
| `docs/brand/icon.png` | The app icon, 1024 px |
| `docs/brand/social.png` | The picture shown when the project is shared, 1280 x 640 |
| `app/AppIcon.icns` | The app icon as the app carries it |

All of them are drawn by `app/make-icon.swift` from two short lists of points. To change the mark, change `LONG`
and `SHORT` there and run:

```sh
swiftc -O app/make-icon.swift -o /tmp/make-icon && /tmp/make-icon /tmp/AppIcon.iconset docs/brand \
  && iconutil -c icns /tmp/AppIcon.iconset -o app/AppIcon.icns
```

The mark is drawn, not set in a font. In the menu bar the app shows the system's own Option symbol.

## Colours

| Name | Value | Use |
|---|---|---|
| Ink | `#0E1114` | Backgrounds, the icon tile, the mark and text on light pages |
| Paper | `#F5F1E9` | The mark and text on ink, light backgrounds |
| Signal yellow | `#FFD11A` | The lit bar; one accent at a time, never for long text |
| Deep yellow | `#E5AC00` | The lit bar on light pages, where signal yellow is too pale |

Paper on ink with one yellow bar is the whole look. No gradients beyond the faint one on the icon tile, no second
accent colour.

## How it speaks

Plain and short. It says what it did in one sentence, and says so when a step failed. No exclamation marks, no
mascot voice, no "I'd be happy to".
