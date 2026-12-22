// The text a dictation has typed, seen in the field it was typed into. Before anything is deleted again, the characters
// before the caret are compared with what was typed: an app may have changed them (a smart quote, a corrected word),
// and counting backspaces would then reach into text that was there before. Only as much is read as was dictated.

import AppKit
import ApplicationServices

enum TypedText {
    enum Seen: Equatable {
        case ours(Int)   // it stands there; so many backspaces take it away
        case changed     // it was there, and the app or its owner has changed it since
        case other       // there is text, and none of it is ours: the caret is elsewhere, or the app speaks of something else
        case unknown     // the app does not say (terminals, some web pages)
    }

    /// `typed` is all that was typed so far, `gone` the end of it that is to be deleted. Is that what stands before the
    /// caret? `before` is a little more than its length.
    static func look(for gone: String, of typed: String, before: String?) -> Seen {
        guard let before else { return .unknown }
        // Also the few letters before the part to go: many a text ends in " is" or in a full stop.
        let want = plain(gone), all = Array(before), lead = plain(String(typed.dropLast(gone.count).suffix(6)))
        for n in max(0, gone.count - 12)...(gone.count + 12) where n <= all.count {
            if plain(String(all.suffix(n))) == want, plain(String(all.dropLast(n).suffix(lead.count + 6))).hasSuffix(lead) { return .ours(n) }
        }
        let there = plain(before), words = plain(String(typed.suffix(60))).split { !$0.isLetter }.filter { $0.count > 2 }.suffix(6)
        return words.count > 1 && words.filter { there.contains($0) }.count * 2 >= words.count ? .changed : .other
    }

    /// The same text whatever an app makes of quotes, dots, spaces and line ends as they are typed.
    static func plain(_ s: String) -> String {
        var out = ""
        for c in s {
            switch c {
            case "\u{2018}", "\u{2019}": out += "'"
            case "\u{201C}", "\u{201D}", "\u{AB}", "\u{BB}": out += "\""
            case "\u{2026}": out += "..."
            case "\u{A0}", "\u{202F}": out += " "
            case "\r\n", "\r", "\u{2028}", "\u{2029}": out += "\n"
            case "\u{200B}", "\u{FFFC}": break
            default: out.append(c)
            }
        }
        return out
    }

    /// How much two texts have in common at the start, in characters.
    static func shared(_ a: [Character], _ b: [Character]) -> Int {
        var n = 0
        while n < min(a.count, b.count), a[n] == b[n] { n += 1 }
        return n
    }

    /// What to delete and what to write to turn `old` into `new` without touching a finished line: for an app that does
    /// not show its text, where a line end may not be one character. Nil when a finished line itself would have to go.
    static func lastLine(_ old: String, _ new: String) -> (gone: Int, add: String)? {
        let lines = old.split(separator: "\n", omittingEmptySubsequences: false)
        let to = new.split(separator: "\n", maxSplits: lines.count - 1, omittingEmptySubsequences: false)
        guard to.count == lines.count, let a = lines.last.map(Array.init), let b = to.last.map(Array.init) else { return nil }
        let same = shared(a, b)
        return (a.count - same, String(b[same...]))
    }

    // MARK: the field

    struct Field {
        let el: AXUIElement

        /// The text field in use in that app. Never one for passwords.
        static func focused(in pid: pid_t) -> Field? {
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, 0.1)
            var v: AnyObject?
            guard AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &v) == .success, let v, CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
            let el = v as! AXUIElement
            AXUIElementSetMessagingTimeout(el, 0.1)
            let f = Field(el: el)
            return f.attr(kAXSubroleAttribute) as? String == kAXSecureTextFieldSubrole ? nil : f
        }

        private func attr(_ name: String) -> AnyObject? {
            var v: AnyObject?
            return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
        }

        /// Where the caret is, in UTF-16 units; nil while text is selected.
        var caret: Int? {
            guard let v = attr(kAXSelectedTextRangeAttribute), CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
            var r = CFRange()
            return AXValueGetValue(v as! AXValue, .cfRange, &r) && r.length == 0 ? r.location : nil
        }

        var length: Int? { attr(kAXNumberOfCharactersAttribute) as? Int }

        func text(from: Int, count: Int) -> String? {
            var r = CFRange(location: from, length: count)
            guard from >= 0, count > 0, let range = AXValueCreate(.cfRange, &r) else { return nil }
            var v: AnyObject?
            return AXUIElementCopyParameterizedAttributeValue(el, kAXStringForRangeParameterizedAttribute as CFString, range, &v) == .success ? v as? String : nil
        }

        /// The text before the caret, a little more than `count` characters of it.
        func before(_ count: Int) -> String? {
            guard let c = caret else { return nil }
            let from = max(0, c - count - 16)
            return text(from: from, count: c - from)
        }
    }

    /// The same, asked of the app. What it says may lag behind the keys, so "changed" is only believed the fourth time.
    /// sure: it has shown this dictation's words before, so other text there means something, once it is there to stay.
    static func look(for gone: String, of typed: String, in pid: pid_t?, sure: Bool = false) -> Seen {
        guard let pid, let f = Field.focused(in: pid) else { return .unknown }
        var seen = Seen.unknown
        for turn in 0..<4 {
            if turn > 0 { usleep(50_000) }
            seen = look(for: gone, of: typed, before: f.before(max(gone.utf16.count + 12, 60)))
            if seen != .changed, !(sure && seen == .other) { break }
        }
        return seen
    }

    /// For taking something back, where guessing will not do. Apps built with Electron say nothing of their text until
    /// they are asked to describe themselves (as Hands.swift does while it works in one): asked here for that moment.
    static func lookHard(for gone: String, of typed: String, in pid: pid_t?) -> Seen {
        var seen = look(for: gone, of: typed, in: pid)
        guard seen == .unknown || seen == .other, let pid else { return seen }
        let app = AXUIElementCreateApplication(pid), name = "AXManualAccessibility" as CFString
        AXUIElementSetMessagingTimeout(app, 0.1)
        var was: AnyObject?
        AXUIElementCopyAttributeValue(app, name, &was)
        if was as? Bool != true { AXUIElementSetAttributeValue(app, name, kCFBooleanTrue) }
        for _ in 0..<8 where seen == .unknown || seen == .other { usleep(80_000); seen = look(for: gone, of: typed, in: pid) }
        if was as? Bool != true { AXUIElementSetAttributeValue(app, name, kCFBooleanFalse) }
        return seen
    }
}
