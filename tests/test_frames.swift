// Tries app/SpeakerFrame.swift on made-up call windows: which tile has the frame of a speaker, and whose name is in it.
//
//     swiftc -O -parse-as-library app/SpeakerFrame.swift tests/test_frames.swift -o /tmp/frames && /tmp/frames
import CoreGraphics
import Foundation

struct Rng: RandomNumberGenerator {
    var s: UInt64
    mutating func next() -> UInt64 { s ^= s << 13; s ^= s >> 7; s ^= s << 17; return s }
}

func rgb(_ hex: Int, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat(hex >> 16 & 255) / 255, green: CGFloat(hex >> 8 & 255) / 255, blue: CGFloat(hex & 255) / 255, alpha: a)
}

/// A call window of `n` tiles; `lit` have the frame. Video tiles are full of colour, shirts in the frame's own colour included.
func window(_ n: Int, lit: Set<Int>, ring: Int, width: CGFloat, alpha: CGFloat = 1, radius: CGFloat = 8, light: Bool = false, offset: CGFloat = 0,
            rng: inout Rng) -> (CGImage, [CGRect]) {
    let W = 1280, H = 800
    let c = CGContext(data: nil, width: W * 2, height: H * 2, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    c.scaleBy(x: 2, y: 2); c.translateBy(x: 0, y: CGFloat(H)); c.scaleBy(x: 1, y: -1)
    c.setFillColor(rgb(light ? 0xf5f5f5 : 0x1f1f1f)); c.fill(CGRect(x: 0, y: 0, width: W, height: H))
    c.setFillColor(rgb(0xc4314b)); c.fill(CGRect(x: 1180, y: 8, width: 80, height: 30))   // Leave
    c.setFillColor(rgb(0x5b5fc7)); c.fill(CGRect(x: 1080, y: 8, width: 90, height: 30))   // a button in the app's colour
    let cols = Int(Double(n).squareRoot().rounded(.up)), rows = (n + cols - 1) / cols
    let tw = (CGFloat(W) - 20) / CGFloat(cols) - 12, th = (CGFloat(H) - 60) / CGFloat(rows) - 12
    var rects: [CGRect] = []
    for i in 0..<n {
        let r = CGRect(x: 14 + offset + CGFloat(i % cols) * (tw + 12), y: 54 + offset + CGFloat(i / cols) * (th + 12), width: tw, height: th)
        rects.append(r)
        c.saveGState()
        c.addPath(CGPath(roundedRect: r, cornerWidth: radius, cornerHeight: radius, transform: nil)); c.clip()
        if i % 2 == 0 {  // camera on: a room, a face, a shirt in the frame's colour that touches the lower edge
            for _ in 0..<260 {
                c.setFillColor(rgb(Int.random(in: 0...0xffffff, using: &rng), 0.7))
                c.fill(CGRect(x: r.minX + .random(in: 0...r.width, using: &rng), y: r.minY + .random(in: 0...r.height, using: &rng), width: .random(in: 4...60, using: &rng), height: .random(in: 4...60, using: &rng)))
            }
            c.setFillColor(rgb(ring, 0.8)); c.fillEllipse(in: CGRect(x: r.midX - 60, y: r.maxY - 70, width: 120, height: 140))
        } else {         // camera off: initials on a coloured disc
            c.setFillColor(rgb(light ? 0xe0e0e0 : 0x292929)); c.fill(r)
            c.setFillColor(rgb(Int.random(in: 0x404040...0xffffff, using: &rng))); c.fillEllipse(in: CGRect(x: r.midX - 40, y: r.midY - 40, width: 80, height: 80))
        }
        c.restoreGState()
        if lit.contains(i) {
            c.setStrokeColor(rgb(ring, alpha)); c.setLineWidth(width)
            c.addPath(CGPath(roundedRect: r.insetBy(dx: width / 2, dy: width / 2), cornerWidth: radius, cornerHeight: radius, transform: nil)); c.strokePath()
        }
    }
    let full = c.makeImage()!
    let small = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    small.interpolationQuality = .high
    small.draw(full, in: CGRect(x: 0, y: 0, width: W, height: H))
    return (small.makeImage()!, rects)
}

@main struct Frames {
    static var failed = 0
    static func check(_ ok: Bool, _ what: String) { if !ok { failed += 1; print("FAILED: \(what)") } }

    static func main() {
        // something square in the camera's picture, in another colour than the frame around the tile
        var wall = Rng(s: 5)
        let (plain, _) = window(1, lit: [0], ring: 0x7f85f5, width: 3, rng: &wall)
        let c = CGContext(data: nil, width: plain.width, height: plain.height, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        c.draw(plain, in: CGRect(x: 0, y: 0, width: plain.width, height: plain.height))
        c.setStrokeColor(rgb(0xd02020)); c.setLineWidth(4); c.stroke(CGRect(x: 300, y: 250, width: 400, height: 260))
        check(SpeakerFrame.find(Pixels(c.makeImage()!)!).first.map { $0.width > 1200 } == true, "a red box on the wall does not hide the speaker's frame")
        check(Pixels(plain)!.checksum == Pixels(plain)!.checksum && Pixels(plain)!.checksum != Pixels(c.makeImage()!)!.checksum, "the checksum tells pictures apart")
        var rng = Rng(s: 42)
        var right = 0, missed = 0, wrong = 0, ms = 0.0, tried = 0
        let apps: [(String, Int, CGFloat)] = [("Teams", 0x7f85f5, 2), ("Teams light", 0x5b5fc7, 2), ("Teams thick", 0x7f85f5, 4), ("Meet", 0x669df6, 4), ("Meet dark blue", 0x1a73e8, 3),
                                              ("Zoom", 0x23d959, 3), ("Zoom yellow", 0xf5d90a, 3), ("Discord", 0x23a55a, 2)]
        for (app, colour, width) in apps {
            for n in [1, 2, 3, 4, 6, 9, 12, 16] {
                for round in 0..<6 {
                    let lit: Set<Int> = round == 0 ? [] : round == 5 && n > 1 ? [0, n - 1] : [Int.random(in: 0..<n, using: &rng)]
                    let (image, rects) = window(n, lit: lit, ring: colour, width: width, light: round == 3, offset: round == 4 ? 0.5 : 0, rng: &rng)
                    let p = Pixels(image)!
                    let t = Date()
                    let found = SpeakerFrame.find(p)
                    ms += Date().timeIntervalSince(t) * 1000; tried += 1
                    var hit = Set<Int>()
                    for f in found {
                        if let i = rects.firstIndex(where: { abs($0.midX - f.midX) < 8 && abs($0.midY - f.midY) < 8 && abs($0.width - f.width) < 12 }) { hit.insert(i) } else { wrong += 1; print("  \(app) n=\(n) round \(round): a frame where there is none, \(f)") }
                    }
                    right += hit.intersection(lit).count; missed += lit.subtracting(hit).count; wrong += hit.subtracting(lit).count
                    if hit != lit { print("  \(app) n=\(n) round \(round): lit \(lit.sorted()), found \(hit.sorted())") }
                }
            }
        }
        print("frames: \(right) found, \(missed) missed, \(wrong) wrong, \(String(format: "%.1f", ms / Double(tried))) ms a picture")
        check(wrong == 0, "no frame may be seen where there is none"); check(missed <= (right + missed) / 50, "at most one in fifty missed")

        // names
        for (label, name) in ["Priya Nair, muted, Context menu is available": "Priya Nair", "Nair, Priya": "Nair, Priya", "Tom Berg": "Tom Berg", "Tom Berg, video is on": "Tom Berg", "Priya Nair, On hold": "Priya Nair", "Nair, Priya, muted": "Nair, Priya", "Tom, On hold": "Tom", "Tom, Muted": "Tom",
                              "Priya Nair, Stummgeschaltet": "Priya Nair", "Ludwig van Beek": "Ludwig van Beek", "ليلى حداد": "ليلى حداد"] {
            check(TileName.name(label) == name, "\(label) is \(name), not \(TileName.name(label) ?? "nothing")")
        }
        for label in ["Mute", "More options for Tom Berg", "10:42", "Can you hear me?", "https://a.b", "", "x", "You", "Leave", "yes let us ship it", "On hold", "Muted", "This is a long sentence that nobody is called by", "the export is done"] {
            check(TileName.name(label) == nil, "\(label) is not a name")
        }
        let tile = CGRect(x: 100, y: 100, width: 320, height: 180)
        func text(_ s: String, _ x: CGFloat, _ y: CGFloat) -> Labelled { Labelled(text: s, rect: CGRect(x: x, y: y, width: 80, height: 16), isText: true) }
        check(TileName.pick([text("PN", 240, 180), text("Priya Nair", 110, 256), text("Tom Berg", 450, 256)], in: tile)?.name == "Priya Nair", "the text at the bottom of the tile")
        check(TileName.pick([Labelled(text: "Tom Berg, unmuted, Context menu is available", rect: tile, isText: false), text("Slide 4", 110, 256)], in: tile)?.name == "Tom Berg", "the tile's own label first")
        check(TileName.pick([text("Tom Berg", 450, 256)], in: tile) == nil, "nobody else's name")
        print(failed == 0 ? "OK" : "\(failed) failed")
        exit(failed == 0 ? 0 : 1)
    }
}
