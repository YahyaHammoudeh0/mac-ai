// Draws Righthand's mark (an open right hand) and everything made from it.
//   make-icon <out.iconset>              the app icon, as an .iconset folder for iconutil
//   make-icon <out.iconset> <brand-dir>  also the logo files in docs/brand (SVG and PNG)
// The hand is a handful of rounded bars, given once below in a 100 x 100 square, so the icon, the SVG logo and the
// menu bar glyph are the same drawing. No system symbol is used: Apple's may not appear in an app icon or logo.
import AppKit

struct Bar { let cx, cy, w, h, r, rot: CGFloat }   // centre, size, corner radius, degrees (negative leans left)
let HAND: [Bar] = [
    Bar(cx: 37.0, cy: 39.5, w: 13.0, h: 45, r: 6.5, rot: 0),    // index
    Bar(cx: 52.0, cy: 35.5, w: 13.0, h: 51, r: 6.5, rot: 0),    // middle
    Bar(cx: 67.0, cy: 38.5, w: 13.0, h: 47, r: 6.5, rot: 0),    // ring
    Bar(cx: 81.5, cy: 46.5, w: 12.0, h: 37, r: 6.0, rot: 0),    // little
    Bar(cx: 59.0, cy: 70.0, w: 57.0, h: 40, r: 17,  rot: 0),    // palm
    Bar(cx: 22.5, cy: 62.0, w: 14.5, h: 38, r: 7.25, rot: -38), // thumb, on the left: a right hand, palm towards you
]
let INK = NSColor(srgbRed: 0.055, green: 0.065, blue: 0.08, alpha: 1)       // #0E1114
let INK2 = NSColor(srgbRed: 0.11, green: 0.125, blue: 0.15, alpha: 1)       // #1C2026
let YELLOW = NSColor(srgbRed: 1.0, green: 0.82, blue: 0.10, alpha: 1)       // #FFD11A
let PAPER = NSColor(srgbRed: 0.96, green: 0.945, blue: 0.915, alpha: 1)     // #F5F1E9

/// The hand inside `box` (a square), in a context whose y grows upwards.
func handPath(in box: NSRect) -> NSBezierPath {
    let k = box.width / 100, all = NSBezierPath()
    for b in HAND {
        let p = NSBezierPath(roundedRect: NSRect(x: -b.w / 2 * k, y: -b.h / 2 * k, width: b.w * k, height: b.h * k), xRadius: b.r * k, yRadius: b.r * k)
        var t = AffineTransform(translationByX: box.minX + b.cx * k, byY: box.maxY - b.cy * k)
        t.rotate(byDegrees: -b.rot)
        p.transform(using: t)
        all.append(p)
    }
    all.windingRule = .nonZero
    return all
}

func bitmap(_ w: Int, _ h: Int, _ draw: (NSRect) -> Void) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = NSSize(width: w, height: h)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    draw(NSRect(x: 0, y: 0, width: w, height: h))
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

/// The app icon: a dark rounded square, the notch at its top edge, the yellow hand below it.
func icon(_ px: Int) -> Data {
    bitmap(px, px) { _ in
        let s = CGFloat(px), side = s * 824 / 1024, inset = (s - side) / 2
        let rect = NSRect(x: inset, y: inset + s * 0.01, width: side, height: side)
        let tile = NSBezierPath(roundedRect: rect, xRadius: side * 0.225, yRadius: side * 0.225)
        NSGraphicsContext.saveGraphicsState()
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(0.3)
        shadow.shadowBlurRadius = s * 0.025
        shadow.shadowOffset = NSSize(width: 0, height: -s * 0.01)
        shadow.set()
        INK.setFill(); tile.fill()
        NSGraphicsContext.restoreGraphicsState()
        NSGradient(starting: INK2, ending: INK)!.draw(in: tile, angle: -90)
        NSGraphicsContext.saveGraphicsState()
        tile.addClip()
        let nw = side * 0.30, nh = side * 0.085  // the notch
        NSColor.black.setFill()
        NSBezierPath(roundedRect: NSRect(x: rect.midX - nw / 2, y: rect.maxY - nh, width: nw, height: nh * 2), xRadius: nh * 0.55, yRadius: nh * 0.55).fill()
        NSGraphicsContext.restoreGraphicsState()
        let hs = side * 0.66
        YELLOW.setFill()
        handPath(in: NSRect(x: rect.midX - hs / 2, y: rect.minY + side * 0.105, width: hs, height: hs)).fill()
    }
}

func svgHand(_ fill: String, x: CGFloat = 0, y: CGFloat = 0, scale: CGFloat = 1) -> String {
    let bars = HAND.map { b -> String in
        let rot = b.rot == 0 ? "" : " transform=\"rotate(\(b.rot) \(b.cx) \(b.cy))\""
        return "    <rect x=\"\(b.cx - b.w / 2)\" y=\"\(b.cy - b.h / 2)\" width=\"\(b.w)\" height=\"\(b.h)\" rx=\"\(b.r)\"\(rot)/>"
    }.joined(separator: "\n")
    return "  <g fill=\"\(fill)\" transform=\"translate(\(x) \(y)) scale(\(scale))\">\n\(bars)\n  </g>"
}

let out = CommandLine.arguments[1]
try? FileManager.default.createDirectory(atPath: out, withIntermediateDirectories: true)
for (name, px) in [("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64), ("128x128", 128),
                   ("128x128@2x", 256), ("256x256", 256), ("256x256@2x", 512), ("512x512", 512), ("512x512@2x", 1024)] {
    try! icon(px).write(to: URL(fileURLWithPath: "\(out)/icon_\(name).png"))
}

if CommandLine.arguments.count > 2 {
    let dir = CommandLine.arguments[2]
    try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
    func write(_ name: String, _ text: String) { try! text.write(toFile: "\(dir)/\(name)", atomically: true, encoding: .utf8) }
    let font = "font-family=\"-apple-system, 'SF Pro Display', 'Helvetica Neue', Helvetica, Arial, sans-serif\" font-weight=\"700\" letter-spacing=\"-2.2\""
    write("mark.svg", "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 100 100\" role=\"img\" aria-label=\"Righthand\">\n\(svgHand("#FFD11A"))\n</svg>\n")
    for (name, word) in [("logo-dark.svg", "#F5F1E9"), ("logo-light.svg", "#0E1114")] {  // dark: for dark pages
        write(name, "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 430 100\" role=\"img\" aria-label=\"Righthand\">\n\(svgHand(name == "logo-dark.svg" ? "#FFD11A" : "#E5AC00", x: 0, y: 4, scale: 0.92))\n  <text x=\"100\" y=\"70\" font-size=\"64\" \(font) fill=\"\(word)\">Righthand</text>\n</svg>\n")
    }
    try! icon(1024).write(to: URL(fileURLWithPath: "\(dir)/icon.png"))
    // the picture shown when the project is shared: 1280 x 640
    let social = bitmap(1280, 640) { r in
        NSGradient(starting: INK2, ending: INK)!.draw(in: r, angle: -90)
        NSColor.black.setFill()
        NSBezierPath(roundedRect: NSRect(x: r.midX - 110, y: r.maxY - 34, width: 220, height: 68), xRadius: 20, yRadius: 20).fill()
        YELLOW.setFill()
        handPath(in: NSRect(x: 118, y: 170, width: 300, height: 300)).fill()
        let title = NSAttributedString(string: "Righthand", attributes: [
            .font: NSFont.systemFont(ofSize: 124, weight: .bold), .foregroundColor: PAPER, .kern: -4.0])
        title.draw(at: NSPoint(x: 452, y: 300))
        let line = NSAttributedString(string: "An assistant in your Mac's notch that sees, listens and does.", attributes: [
            .font: NSFont.systemFont(ofSize: 30, weight: .regular), .foregroundColor: PAPER.withAlphaComponent(0.72)])
        line.draw(at: NSPoint(x: 458, y: 236))
        let hint = NSAttributedString(string: "Summon it with Right Option  ⌥", attributes: [
            .font: NSFont.systemFont(ofSize: 26, weight: .medium), .foregroundColor: YELLOW])
        hint.draw(at: NSPoint(x: 458, y: 180))
    }
    try! social.write(to: URL(fileURLWithPath: "\(dir)/social.png"))
}
