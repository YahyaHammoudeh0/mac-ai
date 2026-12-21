// Draws Righthand's mark (the Option key's symbol, its right-hand bar lit) and everything made from it.
//   make-icon <out.iconset>              the app icon, as an .iconset folder for iconutil
//   make-icon <out.iconset> <brand-dir>  also the logo files in docs/brand (SVG and PNG)
// The mark is two round-ended lines, given once below in a 100 x 100 square, so the icon and the SVG logos are the
// same drawing. It is drawn here, not taken from a font or a system symbol.
import AppKit

let LONG: [(CGFloat, CGFloat)] = [(17, 33), (38, 33), (60, 69), (83, 69)]  // the stroke that steps down to the right
let SHORT: [(CGFloat, CGFloat)] = [(61, 33), (83, 33)]                     // the right-hand bar, the lit one
let WEIGHT: CGFloat = 10.5
let INK = NSColor(srgbRed: 0.055, green: 0.065, blue: 0.08, alpha: 1)       // #0E1114
let INK2 = NSColor(srgbRed: 0.11, green: 0.125, blue: 0.15, alpha: 1)       // #1C2026
let YELLOW = NSColor(srgbRed: 1.0, green: 0.82, blue: 0.10, alpha: 1)       // #FFD11A
let PAPER = NSColor(srgbRed: 0.96, green: 0.945, blue: 0.915, alpha: 1)     // #F5F1E9

/// The mark inside `box` (a square), in a context whose y grows upwards.
func drawMark(in box: NSRect, long: NSColor, short: NSColor) {
    let k = box.width / 100
    for (points, colour) in [(LONG, long), (SHORT, short)] {
        let p = NSBezierPath()
        for (i, pt) in points.enumerated() {
            let at = NSPoint(x: box.minX + pt.0 * k, y: box.maxY - pt.1 * k)
            if i == 0 { p.move(to: at) } else { p.line(to: at) }
        }
        p.lineWidth = WEIGHT * k
        p.lineCapStyle = .round
        p.lineJoinStyle = .round
        colour.setStroke()
        p.stroke()
    }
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

/// The app icon: a dark rounded square with the mark on it.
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
        drawMark(in: rect, long: PAPER, short: YELLOW)
    }
}

func svgMark(long: String, short: String, x: CGFloat = 0, y: CGFloat = 0, scale: CGFloat = 1) -> String {
    func d(_ pts: [(CGFloat, CGFloat)]) -> String {
        pts.enumerated().map { "\($0.offset == 0 ? "M" : "L")\($0.element.0) \($0.element.1)" }.joined(separator: " ")
    }
    return """
      <g fill="none" stroke-width="\(WEIGHT)" stroke-linecap="round" stroke-linejoin="round" transform="translate(\(x) \(y)) scale(\(scale))">
        <path d="\(d(LONG))" stroke="\(long)"/>
        <path d="\(d(SHORT))" stroke="\(short)"/>
      </g>
    """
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
    // the mark on its tile, so it can sit on a page of any colour
    write("mark.svg", "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 100 100\" role=\"img\" aria-label=\"Righthand\">\n  <rect width=\"100\" height=\"100\" rx=\"22.5\" fill=\"#0E1114\"/>\n\(svgMark(long: "#F5F1E9", short: "#FFD11A"))\n</svg>\n")
    for (name, word, accent) in [("logo-dark.svg", "#F5F1E9", "#FFD11A"), ("logo-light.svg", "#0E1114", "#E5AC00")] {  // dark: for dark pages
        write(name, "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 430 100\" role=\"img\" aria-label=\"Righthand\">\n\(svgMark(long: word, short: accent, x: -8, y: 3, scale: 0.94))\n  <text x=\"90\" y=\"70\" font-size=\"64\" \(font) fill=\"\(word)\">Righthand</text>\n</svg>\n")
    }
    try! icon(1024).write(to: URL(fileURLWithPath: "\(dir)/icon.png"))
    // the picture shown when the project is shared: 1280 x 640
    let social = bitmap(1280, 640) { r in
        NSGradient(starting: INK2, ending: INK)!.draw(in: r, angle: -90)
        drawMark(in: NSRect(x: 96, y: 160, width: 320, height: 320), long: PAPER, short: YELLOW)
        let title = NSAttributedString(string: "Righthand", attributes: [
            .font: NSFont.systemFont(ofSize: 124, weight: .bold), .foregroundColor: PAPER, .kern: -4.0])
        title.draw(at: NSPoint(x: 452, y: 300))
        let line = NSAttributedString(string: "An assistant in your Mac's notch that sees, listens and does.", attributes: [
            .font: NSFont.systemFont(ofSize: 30, weight: .regular), .foregroundColor: PAPER.withAlphaComponent(0.72)])
        line.draw(at: NSPoint(x: 458, y: 236))
        let hint = NSAttributedString(string: "Summon it with Right Option", attributes: [
            .font: NSFont.systemFont(ofSize: 26, weight: .medium), .foregroundColor: YELLOW])
        hint.draw(at: NSPoint(x: 458, y: 180))
    }
    try! social.write(to: URL(fileURLWithPath: "\(dir)/social.png"))
}
