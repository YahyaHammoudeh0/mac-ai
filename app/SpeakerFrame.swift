import ApplicationServices
import CoreGraphics
import Foundation

// Finds, in a picture of a call's window, the frame that call apps draw around whoever is talking, and picks the name
// that belongs to it. Used by CallWindow.swift; tests/test_frames.swift tries it on made-up windows.

// MARK: - the frame around a speaker

/// A picture as plain RGBA bytes, one pixel for each point of the window.
struct Pixels {
    let w: Int, h: Int
    var px: [UInt8]

    init(w: Int, h: Int, px: [UInt8]) { self.w = w; self.h = h; self.px = px }

    init?(_ image: CGImage) {
        w = image.width; h = image.height
        px = [UInt8](repeating: 0, count: w * h * 4)
        guard let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        let width = w, height = h
        let drawn = px.withUnsafeMutableBytes { b -> Bool in
            guard let c = CGContext(data: b.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4, space: space,
                                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            c.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        if !drawn { return nil }
    }

    /// The same number for the same picture, and hardly ever for another.
    var checksum: Int {
        px.withUnsafeBytes { raw in
            var h: UInt64 = 0xcbf2_9ce4_8422_2325
            for word in raw.bindMemory(to: UInt64.self) { h = (h ^ word) &* 0x100_0000_01b3 }
            return Int(truncatingIfNeeded: h ^ (h >> 32))
        }
    }
}

enum SpeakerFrame {
    static let minWidth = 90, minHeight = 64
    private static let like = 26      // how much each of red, green and blue may differ along one line
    private static let thickest = 9   // a line; what is thicker is a button, a bar or a wall

    /// A straight line in one strong colour: from..<to along it, first...last across it.
    private struct Line {
        var from: Int, to: Int, first: Int, last: Int, r: Int, g: Int, b: Int
        var strength: Int { max(r, g, b) - min(r, g, b) }
    }

    private static func alike(_ a: Line, _ b: Line, _ by: Int = 45) -> Bool { abs(a.r - b.r) <= by && abs(a.g - b.g) <= by && abs(a.b - b.b) <= by }

    /// The same colour, however bright: the edge of a line is blended with what is beside it.
    private static func sameHue(_ a: Line, _ b: Line) -> Bool {
        func hue(_ l: Line) -> Int {
            let hi = max(l.r, l.g, l.b), d = max(1, l.strength)
            return hi == l.r ? (60 * (l.g - l.b) / d + 360) % 360 : hi == l.g ? 60 * (l.b - l.r) / d + 120 : 60 * (l.r - l.g) / d + 240
        }
        let d = abs(hue(a) - hue(b))
        return min(d, 360 - d) <= 20
    }

    /// The rectangles in a picture that are drawn as a thin outline in one strong colour: tiles of people who talk.
    /// What is behind or beside the line does not matter: video hardly ever keeps one colour along a straight line, and
    /// never along four that meet.
    static func find(_ p: Pixels) -> [CGRect] {
        guard p.w >= minWidth, p.h >= minHeight, p.px.count >= p.w * p.h * 4 else { return [] }
        let across = lines(p, horizontal: true).filter { $0.to - $0.from >= minWidth / 2 }, down = lines(p, horizontal: false)
        var out: [(rect: CGRect, line: Line)] = []
        for (i, top) in across.enumerated() {
            for bottom in across[(i + 1)...] where bottom.first - top.last >= minHeight && alike(top, bottom) {
                let slack = 24, left = min(top.from, bottom.from), right = max(top.to, bottom.to), height = bottom.last - top.first + 1
                guard abs(top.from - bottom.from) <= slack, abs(top.to - bottom.to) <= slack else { continue }
                // The sides stand where the lines end, or a little outside if the corners are round. Then they begin as far
                // below the corner as the top begins beside it; the edge of the next tile does not.
                func side(_ end: Int, _ outward: Int) -> Line? {
                    func bend(_ v: Line) -> Int { outward < 0 ? end - v.first : v.last + 1 - end }
                    return down.filter { v in
                        let c = bend(v)
                        return c >= -3 && c <= slack && alike(v, top) && v.from <= top.first + slack + 4 && v.to >= bottom.last - slack - 4
                            && abs(v.from - top.first - c) <= 5 && abs(bottom.last + 1 - v.to - c) <= 5
                    }.min { bend($0) < bend($1) }
                }
                guard let l = side(left, -1), let r = side(right, 1), r.first - l.last >= minWidth - 10 else { continue }
                let f = CGRect(x: l.first, y: top.first, width: r.last - l.first + 1, height: height)
                if f.width / f.height < 6, f.height / f.width < 3 { out.append((f, top)) }
            }
        }
        // A double border is one frame. Of two tiles with one frame around both, the smaller ones say who it is; but only if
        // they are drawn in the same colour: something square in the picture of a camera does not count.
        func area(_ r: CGRect) -> CGFloat { r.width * r.height }
        var kept: [(rect: CGRect, line: Line)] = []
        for f in out.sorted(by: { area($0.rect) > area($1.rect) }) {
            if let big = kept.first(where: { $0.rect.insetBy(dx: -2, dy: -2).contains(f.rect) }), area(f.rect) > 0.8 * area(big.rect) || !sameHue(big.line, f.line) { continue }
            kept.append(f)
        }
        return kept.filter { big in !kept.contains { $0.rect != big.rect && big.rect.contains($0.rect) } }.map(\.rect)
    }

    private static func lines(_ p: Pixels, horizontal: Bool) -> [Line] {
        let length = horizontal ? p.w : p.h, count = horizontal ? p.h : p.w
        let step = (horizontal ? 1 : p.w) * 4, next = (horizontal ? p.w : 1) * 4, shortest = minHeight / 2
        var done: [Line] = [], open: [Line] = []
        p.px.withUnsafeBufferPointer { px in
            for n in 0..<count {
                var found: [Line] = [], i = 0, at = n * next
                while i < length {
                    let r = Int(px[at]), g = Int(px[at + 1]), b = Int(px[at + 2])
                    let hi = max(r, g, b)
                    if hi < 90 || hi - min(r, g, b) < 55 { i += 1; at += step; continue }  // grey, dark or pale
                    var j = i + 1, to = at + step
                    while j < length, abs(Int(px[to]) - r) <= like, abs(Int(px[to + 1]) - g) <= like, abs(Int(px[to + 2]) - b) <= like { j += 1; to += step }
                    if j - i >= shortest {
                        let m = at + (j - i) / 2 * step  // its colour is that of its middle: the ends are blurred
                        found.append(Line(from: i, to: j, first: n, last: n, r: Int(px[m]), g: Int(px[m + 1]), b: Int(px[m + 2])))
                        i = j; at = to
                    } else { i += 1; at += step }
                }
                // the same line one pixel further across it makes it thicker, not two
                var still: [Line] = []
                for f in found {
                    if let k = open.firstIndex(where: { alike($0, f) && min($0.to, f.to) - max($0.from, f.from) > max(f.to - f.from, $0.to - $0.from) * 7 / 10 }) {
                        var o = open.remove(at: k)
                        o.last = n; o.from = min(o.from, f.from); o.to = max(o.to, f.to)
                        if f.strength > o.strength { (o.r, o.g, o.b) = (f.r, f.g, f.b) }  // its edges are blurred too
                        still.append(o)
                    } else { still.append(f) }
                }
                done += open
                open = still
            }
        }
        let thin = (done + open).filter { $0.last - $0.first < thickest }
        // A badge or a name plate may lie over the line: the parts beside it count as one line too. As one line more, that
        // is, because it may also be the space between two tiles.
        var joined: [Line] = []
        for a in thin {
            var whole = a
            while let b = thin.first(where: { $0.from >= whole.to && $0.from - whole.to <= 40 && abs($0.first - a.first) <= 1 && abs($0.last - a.last) <= 1 && alike($0, a) }) { whole.to = b.to }
            if whole.to != a.to { joined.append(whole) }
        }
        return thin + joined
    }
}

// MARK: - the names in the window

/// Something the call's window says about itself to a screen reader: a text or a label, and where it is.
struct Labelled {
    let text: String, rect: CGRect, isText: Bool
    var element: AXUIElement? = nil

    /// Whether it is still there, in this place, and still says the same.
    func isStill(in frame: CGRect) -> Bool {
        guard let element else { return true }
        guard let now = Self.place(of: element), frame.insetBy(dx: -12, dy: -12).contains(now) else { return false }
        return Self.text(of: element) == text
    }

    static func place(of el: AXUIElement) -> CGRect? {
        var p: AnyObject?, s: AnyObject?
        guard AXUIElementCopyAttributeValue(el, kAXPositionAttribute as CFString, &p) == .success, AXUIElementCopyAttributeValue(el, kAXSizeAttribute as CFString, &s) == .success,
              let p, let s, CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
        var pos = CGPoint.zero, size = CGSize.zero
        AXValueGetValue(p as! AXValue, .cgPoint, &pos); AXValueGetValue(s as! AXValue, .cgSize, &size)
        return CGRect(origin: pos, size: size)
    }

    private static func text(of el: AXUIElement) -> String? {
        for a in [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute] {
            var v: AnyObject?
            if AXUIElementCopyAttributeValue(el, a as CFString, &v) == .success, let t = (v as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty { return t }
        }
        return nil
    }
}

enum TileName {
    /// The name that belongs to a lit frame: the label of the tile itself, or else the lowest short text inside it.
    static func pick(_ all: [Labelled], in frame: CGRect) -> (name: String, label: Labelled)? {
        let room = frame.insetBy(dx: -12, dy: -12)
        let inside = all.filter { room.contains($0.rect) && $0.rect.width > 2 && $0.rect.height > 2 }
        let tile = inside.filter { !$0.isText && $0.rect.width * $0.rect.height > 0.6 * frame.width * frame.height }
        for t in tile.sorted(by: { $0.rect.width * $0.rect.height > $1.rect.width * $1.rect.height }) {
            if let n = name(t.text) { return (n, t) }
        }
        let texts = inside.filter { $0.isText && $0.rect.height < 48 && $0.rect.midY > frame.minY + 0.35 * frame.height }
        return texts.sorted { $0.rect.midY > $1.rect.midY }.lazy.compactMap { t in name(t.text).map { ($0, t) } }.first
    }

    private static let small: Set<String> = ["de", "da", "do", "dos", "del", "di", "du", "van", "von", "der", "den", "ter", "la", "le", "el", "al", "bin", "bint", "ibn", "abu", "ben", "y", "e", "af", "zu"]
    private static let states: Set<String> = ["muted", "unmuted", "speaking", "presenting", "pinned", "spotlighted", "guest", "external", "unverified", "organizer", "organiser", "host", "co-host"]
    private static let controls: Set<String> = ["mute", "unmute", "more", "pin", "unpin", "leave", "share", "mic", "camera", "you", "microphone", "chat", "people", "reactions", "recording", "live", "captions"]

    /// Written as names are: every word with a capital, or in a script without capitals. "yes let us ship it", a caption
    /// or a message that lies over the tile, is not.
    private static func capital(_ words: [Substring]) -> Bool {
        words.allSatisfy { w in small.contains(w.lowercased()) || w.first(where: \.isLetter).map { !$0.isLowercase } ?? true } && words.contains { !small.contains($0.lowercased()) }
    }

    /// "Priya Nair, muted, Context menu is available" -> "Priya Nair", "Nair, Priya, muted" -> "Nair, Priya". nil if it does
    /// not look like a name at all.
    static func name(_ s: String) -> String? {
        let parts = s.components(separatedBy: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        var t = parts[0]
        if parts.count > 1, !t.contains(" ") {  // family name first, perhaps
            let second = parts[1].split(separator: " ")
            if (1...3).contains(second.count), capital(second), !states.contains(parts[1].lowercased()) { t += ", " + parts[1] }
        }
        let words = t.split(separator: " ")
        guard t.count >= 2, t.count <= 60, (1...6).contains(words.count), t.rangeOfCharacter(from: .letters) != nil,
              t.rangeOfCharacter(from: CharacterSet(charactersIn: "?!:;=/\\<>{}#@\n…")) == nil, capital(words) else { return nil }
        let lower = t.lowercased()
        if controls.contains(lower) || states.contains(lower) || ["more options", "pin ", "mute ", "turn o", "raise hand", "present now", "on hold"].contains(where: lower.hasPrefix) { return nil }
        return t
    }

    /// Reads the labels of a window; at most `budget` seconds, and never the text of fields he types in.
    static func read(_ window: AXUIElement, budget: Double = 0.5) -> [Labelled] {
        let wanted = [kAXRoleAttribute, kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute, kAXPositionAttribute,
                      kAXSizeAttribute, kAXChildrenAttribute] as CFArray
        let until = Date().addingTimeInterval(budget)
        var queue = [window], at = 0, out: [Labelled] = []
        while at < queue.count, at < 8000, out.count < 1500, Date() < until {
            let el = queue[at]; at += 1
            AXUIElementSetMessagingTimeout(el, 0.25)  // or a busy app could keep each question waiting for seconds
            var raw: CFArray?
            guard AXUIElementCopyMultipleAttributeValues(el, wanted, AXCopyMultipleAttributeOptions(rawValue: 0), &raw) == .success,
                  let got = raw as? [AnyObject], got.count == 7 else { continue }
            let role = got[0] as? String ?? ""
            if ["AXTextArea", "AXTextField", "AXComboBox", "AXMenuBar", "AXScrollBar"].contains(role) { continue }
            if let kids = got[6] as? [AXUIElement] { queue.append(contentsOf: kids.prefix(200)) }
            let isText = role == "AXStaticText"
            let label = [got[1], got[2], got[3]].lazy.compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }.first { !$0.isEmpty }
            guard let label, label.count <= 200, CFGetTypeID(got[4]) == AXValueGetTypeID(), CFGetTypeID(got[5]) == AXValueGetTypeID() else { continue }
            var pos = CGPoint.zero, size = CGSize.zero
            AXValueGetValue(got[4] as! AXValue, .cgPoint, &pos); AXValueGetValue(got[5] as! AXValue, .cgSize, &size)
            out.append(Labelled(text: label, rect: CGRect(origin: pos, size: size), isText: isText, element: el))
        }
        return out
    }
}
