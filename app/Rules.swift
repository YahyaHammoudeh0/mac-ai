// Small decisions, each on its own so that it can be tested (tests/test_sound.swift).

import AppKit

/// Of a key event's flags: is the right one of the two Option keys down? The general flag stays on while the left one is
/// held, and then the right one coming up went unnoticed and the microphone stayed on. (A key sent by a program may carry
/// the general flag only.)
func isRightOptionDown(_ flags: UInt) -> Bool {
    let left: UInt = 0x20, right: UInt = 0x40  // NX_DEVICELALTKEYMASK, NX_DEVICERALTKEYMASK
    return flags & right != 0 || (flags & left == 0 && flags & NSEvent.ModifierFlags.option.rawValue != 0)
}

/// Which service a browser's window is a call of, by its title; nil when it says nothing of the kind.
func serviceNamed(in title: String) -> String? {
    for (pattern, name) in [(#"^Meet( [-–—]|:|$)|\bGoogle Meet\b"#, "Google Meet"), (#"\bMicrosoft Teams\b"#, "Teams"), (#"\bZoom (Meeting|Workplace|Webinar)\b|^Zoom\b"#, "Zoom"),
                            (#"\bWhereby\b"#, "Whereby"), (#"\bJitsi\b"#, "Jitsi")] where title.range(of: pattern, options: .regularExpression) != nil { return name }
    return nil
}

/// Of the displays, the one that shows most of a window; nil when none shows any of it.
func displayHolding(_ window: CGRect, among displays: [(id: CGDirectDisplayID, bounds: CGRect)]) -> CGDirectDisplayID? {
    var best: (id: CGDirectDisplayID, area: CGFloat)?
    for d in displays {
        let part = d.bounds.intersection(window)
        if part.isNull || part.width <= 0 || part.height <= 0 { continue }
        let area = part.width * part.height
        if best == nil || area > best!.area { best = (d.id, area) }
    }
    return best?.id
}
