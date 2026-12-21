# Righthand: name and look

## The name

**Righthand**, one word, capital R only. Your right hand: the one who gets things done for you. You summon it with
the **Right Option** key, and it is the part of your Mac that has hands.

In running text: "Righthand", "Ask Righthand" for the island. In code and paths: `righthand`.

One line: *An assistant in your Mac's notch that sees, listens and does.*

## The mark

An open right hand, palm towards you, thumb on the left. It is six rounded bars and nothing else, so it stays a
hand at 16 pixels. On the app icon it sits on a dark tile with the notch cut into the top edge.

| File | Use |
|---|---|
| `docs/brand/mark.svg` | The hand alone |
| `docs/brand/logo-dark.svg`, `logo-light.svg` | Hand and name, for dark and light pages |
| `docs/brand/icon.png` | The app icon, 1024 px |
| `docs/brand/social.png` | The picture shown when the project is shared, 1280 x 640 |
| `app/AppIcon.icns` | The app icon as the app carries it |

All of them are drawn by `app/make-icon.swift` from one list of numbers. To change the hand, change `HAND` there
and run:

```sh
swiftc -O app/make-icon.swift -o /tmp/make-icon && /tmp/make-icon /tmp/AppIcon.iconset docs/brand \
  && iconutil -c icns /tmp/AppIcon.iconset -o app/AppIcon.icns
```

No system symbol is used in the mark: Apple's symbols may not appear in an app icon or a logo.

## Colours

| Name | Value | Use |
|---|---|---|
| Ink | `#0E1114` | Backgrounds, the icon tile, text on light pages |
| Signal yellow | `#FFD11A` | The hand; one accent at a time, never for long text |
| Deep yellow | `#E5AC00` | The hand on light pages, where signal yellow is too pale |
| Paper | `#F5F1E9` | Text on ink, light backgrounds |

Yellow on ink is the whole look. No gradients beyond the faint one on the icon tile, no second accent colour.

## How it speaks

Plain and short. It says what it did in one sentence, and says so when a step failed. No exclamation marks, no
mascot voice, no "I'd be happy to".
