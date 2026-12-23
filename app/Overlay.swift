// What Righthand draws on top of the screen: a ring where it clicks (so he can follow its hands), and things it points
// out when asked to show something (a ring around a control with a few words, a freehand line, a note).
// The window lets every click through, is never in Righthand's own screenshots, and empties itself.

import AppKit

private final class TopLeftView: NSView {
    override var isFlipped: Bool { true }
}

final class Overlay {
    private var panel: NSPanel?
    private var root: CALayer?
    private var notes: [CALayer] = []
    private var clearWork: DispatchWorkItem?
    private var spots: [(at: CGPoint, reach: CGFloat, layers: [CALayer])] = []  // where a click takes a mark away
    private var drawnFor: pid_t = 0   // the app that was in front when the marks were made
    private var taken: [CGRect] = []   // where labels and marked things are: the next label keeps clear of them
    private var placed: [(layer: CALayer, near: CGPoint, below: CGFloat, size: CGSize)] = []  // labels, to move if need be
    private var watch: Timer?
    private var clickMonitor: Any?

    private var home = CGRect.null    // the display it covers, in points from the top-left of the main one
    private var screens: NSObjectProtocol?

    init() {
        // Another arrangement of screens: the window is made anew where it is needed next.
        screens = NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in self?.drop() }
    }

    private func drop() {
        clearWork?.cancel(); removeNotes()
        panel?.orderOut(nil); panel = nil; root = nil; home = .null
    }

    /// The layer to draw on, on the display that has this point. Marks on another display go when it moves there.
    private func ensure(for p: CGPoint?) -> CALayer? {
        if let root, p == nil || home.contains(p!) { return root }
        func bounds(_ s: NSScreen) -> CGRect {
            (s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber).map { CGDisplayBounds($0.uint32Value) } ?? .null
        }
        guard let screen = NSScreen.screens.first(where: { s in p.map { bounds(s).contains($0) } ?? false })
                ?? NSScreen.screens.first(where: { $0.frame.origin == .zero }) ?? NSScreen.main else { return root }
        if root != nil, bounds(screen) == home { return root }  // a point beside every screen
        drop()
        home = bounds(screen)
        let p = NSPanel(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.ignoresMouseEvents = true
        p.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 3)
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        if ProcessInfo.processInfo.environment["RIGHTHAND_SHOW_IN_CAPTURE"] == nil { p.sharingType = .none }
        let v = TopLeftView(frame: NSRect(origin: .zero, size: screen.frame.size))  // top-left origin, like the agent's positions
        v.wantsLayer = true
        p.contentView = v
        p.orderFrontRegardless()
        panel = p
        root = v.layer
        return root
    }

    private var accent: CGColor { NSColor.systemOrange.cgColor }

    private func here(_ p: CGPoint) -> CGPoint { home.isNull ? p : CGPoint(x: p.x - home.minX, y: p.y - home.minY) }

    /// A ring that spreads and fades where Righthand clicked. `at` is in screen points from the top-left.
    func ripple(at global: CGPoint) {
        DispatchQueue.main.async {
            guard let root = self.ensure(for: global) else { return }
            let p = self.here(global)
            let ring = CAShapeLayer()
            ring.path = CGPath(ellipseIn: CGRect(x: -14, y: -14, width: 28, height: 28), transform: nil)
            ring.position = p
            ring.fillColor = NSColor.systemOrange.withAlphaComponent(0.18).cgColor
            ring.strokeColor = self.accent
            ring.lineWidth = 2.5
            root.addSublayer(ring)
            let grow = CABasicAnimation(keyPath: "transform.scale"); grow.fromValue = 0.35; grow.toValue = 1.25
            let fade = CABasicAnimation(keyPath: "opacity"); fade.fromValue = 1; fade.toValue = 0
            let group = CAAnimationGroup(); group.animations = [grow, fade]; group.duration = 0.45
            group.timingFunction = CAMediaTimingFunction(name: .easeOut)
            ring.opacity = 0
            ring.add(group, forKey: "ripple")
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { ring.removeFromSuperlayer() }
        }
    }

    /// The line a drag follows, shown briefly while it happens.
    func trail(_ points: [CGPoint]) {
        guard points.count > 1 else { return }
        DispatchQueue.main.async {
            guard let root = self.ensure(for: points[0]) else { return }
            let line = self.stroke(points.map(self.here), width: 2, alpha: 0.55)
            root.addSublayer(line)
            let fade = CABasicAnimation(keyPath: "opacity"); fade.fromValue = 1; fade.toValue = 0; fade.duration = 0.9
            line.opacity = 0
            line.add(fade, forKey: "fade")
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { line.removeFromSuperlayer() }
        }
    }

    private func stroke(_ points: [CGPoint], width: CGFloat, alpha: CGFloat = 1) -> CAShapeLayer {
        let path = CGMutablePath()
        path.addLines(between: points)
        let l = CAShapeLayer()
        l.path = path
        l.fillColor = nil
        l.strokeColor = NSColor.systemOrange.withAlphaComponent(alpha).cgColor
        l.lineWidth = width
        l.lineCap = .round
        l.lineJoin = .round
        l.shadowColor = NSColor.black.cgColor; l.shadowOpacity = 0.35; l.shadowRadius = 2; l.shadowOffset = .zero
        return l
    }

    /// Where a label of this size goes: under the thing if that is free, else above it, beside it, or further away.
    /// A label must not sit on another label or on anything that is marked (a box, a ring, an arrow's line).
    private func place(_ size: CGSize, near p: CGPoint, below: CGFloat, in bounds: CGRect,
                       rightOf: [CGPoint] = [], leftOf: [CGPoint] = [], beside: CGFloat? = nil) -> CGRect {
        let w = size.width, h = size.height
        let side = beside ?? below   // half the thing's width: how far out a label beside it has to start
        let cx = max(8, min(p.x - w / 2, bounds.width - w - 8))
        // an arrow's label goes beside one of its ends if there is room (beside its middle the line itself is in the way)
        var spots: [CGPoint] = rightOf.map { CGPoint(x: $0.x + 24, y: $0.y - h / 2) } + leftOf.map { CGPoint(x: $0.x - 24 - w, y: $0.y - h / 2) }
        spots += [CGPoint(x: cx, y: p.y + below + 8), CGPoint(x: cx, y: p.y - below - 8 - h),
                                CGPoint(x: p.x + side + 12, y: p.y - h / 2), CGPoint(x: p.x - side - 12 - w, y: p.y - h / 2)]
        for k in 1...8 { spots.append(CGPoint(x: cx, y: p.y + below + 8 + CGFloat(k) * (h + 6))) }
        for k in 1...4 { spots.append(CGPoint(x: cx, y: p.y - below - 8 - h - CGFloat(k) * (h + 6))) }
        let area = bounds.insetBy(dx: 6, dy: 6)
        let free = spots.map { CGRect(x: $0.x, y: $0.y, width: w, height: h) }
            .first { r in area.contains(r) && !self.taken.contains { $0.insetBy(dx: -4, dy: -4).intersects(r) } }
        return free ?? CGRect(x: cx, y: min(max(8, p.y + below + 8), bounds.height - h - 8), width: w, height: h)
    }

    /// A new mark has been drawn where a label already was: that label steps aside.
    private func makeRoom(for things: [CGRect], in bounds: CGRect) {
        for (i, l) in placed.enumerated() where things.contains(where: { $0.intersects(l.layer.frame) }) {
            let old = l.layer.frame
            taken.removeAll { $0 == old }
            let frame = place(l.size, near: l.near, below: l.below, in: bounds)
            taken.append(frame)
            CATransaction.begin(); CATransaction.setAnimationDuration(0.2)
            placed[i].layer.frame = frame
            CATransaction.commit()
        }
    }

    private func label(_ text: String, near p: CGPoint, below: CGFloat, in bounds: CGRect,
                       rightOf: [CGPoint] = [], leftOf: [CGPoint] = [], beside: CGFloat? = nil) -> CALayer {
        let font = NSFont.systemFont(ofSize: 14, weight: .semibold)
        let attr = NSAttributedString(string: text, attributes: [.font: font, .foregroundColor: NSColor.white])
        let size = attr.boundingRect(with: NSSize(width: 360, height: 200), options: [.usesLineFragmentOrigin]).size
        let w = ceil(size.width) + 20, h = ceil(size.height) + 12
        let frame = place(CGSize(width: w, height: h), near: p, below: below, in: bounds, rightOf: rightOf, leftOf: leftOf, beside: beside)
        taken.append(frame)
        let box = CALayer()
        box.frame = frame
        placed.append((layer: box, near: p, below: below, size: frame.size))
        box.backgroundColor = NSColor.black.withAlphaComponent(0.82).cgColor
        box.cornerRadius = 9
        box.borderColor = accent; box.borderWidth = 1.5
        let t = CATextLayer()
        t.string = attr
        t.isWrapped = true
        t.frame = CGRect(x: 10, y: 6, width: w - 20, height: h - 12)
        t.contentsScale = NSScreen.main?.backingScaleFactor ?? 2
        box.addSublayer(t)
        return box
    }

    /// Things pointed out for him. Positions are in screen points from the top-left. Kinds:
    ///   ring {x, y, r?, text?}   stroke {points: [[x, y], ...]}   note {x, y, text}
    ///   box {x, y, w, h, text?} or {x1, y1, x2, y2, text?}   arrow {x1, y1, x2, y2, text?}
    func show(_ given: [[String: Any]], seconds: Double, clearFirst: Bool) {
        DispatchQueue.main.async {
            func num(_ v: Any?) -> CGFloat? { (v as? NSNumber).map { CGFloat($0.doubleValue) } }
            guard let root = self.ensure(for: Self.first(given)) else { return }
            if clearFirst { self.removeNotes() }
            let items = given.map(self.moved)
            for item in items.prefix(24) {
                switch item["kind"] as? String ?? "" {
                case "ring":
                    guard let x = num(item["x"]), let y = num(item["y"]) else { continue }
                    let r = max(14, min(num(item["r"]) ?? 26, 400))
                    let ring = CAShapeLayer()
                    ring.path = CGPath(ellipseIn: CGRect(x: x - r, y: y - r, width: 2 * r, height: 2 * r), transform: nil)
                    ring.fillColor = nil
                    ring.strokeColor = self.accent
                    ring.lineWidth = 3.5
                    ring.shadowColor = NSColor.black.cgColor; ring.shadowOpacity = 0.4; ring.shadowRadius = 3; ring.shadowOffset = .zero
                    let draw = CABasicAnimation(keyPath: "strokeEnd"); draw.fromValue = 0; draw.toValue = 1; draw.duration = 0.35
                    ring.add(draw, forKey: "draw")
                    root.addSublayer(ring); self.notes.append(ring)
                    let around = CGRect(x: x - r, y: y - r, width: 2 * r, height: 2 * r)
                    self.taken.append(around); self.makeRoom(for: [around], in: root.bounds)
                    var made: [CALayer] = [ring]
                    if let text = item["text"] as? String, !text.isEmpty {
                        let l = self.label(String(text.prefix(160)), near: CGPoint(x: x, y: y), below: r, in: root.bounds)
                        root.addSublayer(l); self.notes.append(l); made.append(l)
                    }
                    self.spots.append((at: CGPoint(x: x, y: y), reach: r + 8, layers: made))
                case "stroke":
                    let pts = (item["points"] as? [[NSNumber]] ?? []).filter { $0.count == 2 }
                        .map { CGPoint(x: $0[0].doubleValue, y: $0[1].doubleValue) }
                    guard pts.count > 1 else { continue }
                    let l = self.stroke(pts, width: 4)
                    let draw = CABasicAnimation(keyPath: "strokeEnd"); draw.fromValue = 0; draw.toValue = 1
                    draw.duration = min(1.2, 0.15 + Double(pts.count) * 0.03)
                    l.add(draw, forKey: "draw")
                    root.addSublayer(l); self.notes.append(l)
                case "note":
                    guard let x = num(item["x"]), let y = num(item["y"]), let text = item["text"] as? String, !text.isEmpty else { continue }
                    // words beside a thing, never on it: the thing's place is kept clear (a guess at its size if not given)
                    let w = max(20, num(item["w"]) ?? 40), h = max(16, num(item["h"]) ?? 24)
                    let thing = CGRect(x: x - w / 2, y: y - h / 2, width: w, height: h)
                    self.taken.append(thing); self.makeRoom(for: [thing], in: root.bounds)
                    let l = self.label(String(text.prefix(240)), near: CGPoint(x: x, y: y), below: h / 2, in: root.bounds,
                                       rightOf: [CGPoint(x: thing.maxX - 12, y: y)], beside: w / 2)
                    root.addSublayer(l); self.notes.append(l)
                case "box":
                    // around a thing: its centre and size, or two opposite corners
                    var rect = CGRect.null
                    if let x1 = num(item["x1"]), let y1 = num(item["y1"]), let x2 = num(item["x2"]), let y2 = num(item["y2"]) {
                        rect = CGRect(x: min(x1, x2), y: min(y1, y2), width: abs(x2 - x1), height: abs(y2 - y1))
                    } else if let x = num(item["x"]), let y = num(item["y"]) {
                        let w = max(24, num(item["w"]) ?? 60), h = max(18, num(item["h"]) ?? 30)
                        rect = CGRect(x: x - w / 2, y: y - h / 2, width: w, height: h)
                    }
                    guard !rect.isNull else { continue }
                    rect = rect.insetBy(dx: -5, dy: -5)
                    let box = CAShapeLayer()
                    box.path = CGPath(roundedRect: rect, cornerWidth: 7, cornerHeight: 7, transform: nil)
                    box.fillColor = NSColor.systemOrange.withAlphaComponent(0.08).cgColor
                    box.strokeColor = self.accent
                    box.lineWidth = 3
                    box.shadowColor = NSColor.black.cgColor; box.shadowOpacity = 0.4; box.shadowRadius = 3; box.shadowOffset = .zero
                    let draw = CABasicAnimation(keyPath: "strokeEnd"); draw.fromValue = 0; draw.toValue = 1; draw.duration = 0.3
                    box.add(draw, forKey: "draw")
                    root.addSublayer(box); self.notes.append(box)
                    self.taken.append(rect); self.makeRoom(for: [rect], in: root.bounds)
                    var made: [CALayer] = [box]
                    if let text = item["text"] as? String, !text.isEmpty {
                        let l = self.label(String(text.prefix(160)), near: CGPoint(x: rect.midX, y: rect.midY), below: rect.height / 2, in: root.bounds,
                                           beside: rect.width / 2)
                        root.addSublayer(l); self.notes.append(l); made.append(l)
                    }
                    self.spots.append((at: CGPoint(x: rect.midX, y: rect.midY), reach: max(rect.width, rect.height) / 2 + 8, layers: made))
                case "arrow":
                    guard let x1 = num(item["x1"]), let y1 = num(item["y1"]), let x2 = num(item["x2"]), let y2 = num(item["y2"]) else { continue }
                    let a = CGPoint(x: x1, y: y1), b = CGPoint(x: x2, y: y2)
                    let ang = atan2(b.y - a.y, b.x - a.x), head: CGFloat = 16
                    let path = CGMutablePath()
                    path.move(to: a); path.addLine(to: b)
                    path.move(to: b); path.addLine(to: CGPoint(x: b.x - head * cos(ang - 0.45), y: b.y - head * sin(ang - 0.45)))
                    path.move(to: b); path.addLine(to: CGPoint(x: b.x - head * cos(ang + 0.45), y: b.y - head * sin(ang + 0.45)))
                    let l = self.stroke([a, b], width: 4)
                    l.path = path
                    let draw = CABasicAnimation(keyPath: "strokeEnd"); draw.fromValue = 0; draw.toValue = 1; draw.duration = 0.35
                    l.add(draw, forKey: "draw")
                    root.addSublayer(l); self.notes.append(l)
                    // the whole line counts as taken (squares along it), with a little more room at its two ends
                    let length = hypot(b.x - a.x, b.y - a.y)
                    var along: [CGRect] = []
                    for k in 0...max(1, Int(length / 18)) {
                        let t = CGFloat(k) / CGFloat(max(1, Int(length / 18)))
                        along.append(CGRect(x: a.x + (b.x - a.x) * t - 9, y: a.y + (b.y - a.y) * t - 9, width: 18, height: 18))
                    }
                    along.append(CGRect(x: a.x - 14, y: a.y - 14, width: 28, height: 28))
                    along.append(CGRect(x: b.x - 14, y: b.y - 14, width: 28, height: 28))
                    self.taken.append(contentsOf: along); self.makeRoom(for: along, in: root.bounds)
                    if let text = item["text"] as? String, !text.isEmpty {
                        // beside the middle of the line, so it reads as belonging to the arrow
                        let mid = CGPoint(x: (a.x + b.x) / 2, y: (a.y + b.y) / 2)
                        let (left, right) = a.x <= b.x ? (a, b) : (b, a)  // outwards from the line's two ends
                        let t = self.label(String(text.prefix(160)), near: mid, below: 10, in: root.bounds, rightOf: [right], leftOf: [left])
                        // where it could not sit by the arrow, a thin line joins the two
                        let f = t.frame
                        let near = CGPoint(x: min(max(mid.x, f.minX), f.maxX), y: min(max(mid.y, f.minY), f.maxY))
                        let nearEnd = min(hypot(near.x - a.x, near.y - a.y), hypot(near.x - b.x, near.y - b.y), hypot(near.x - mid.x, near.y - mid.y))
                        if nearEnd > 44 {
                            let lead = CAShapeLayer()
                            let lp = CGMutablePath(); lp.move(to: mid); lp.addLine(to: near)
                            lead.path = lp
                            lead.strokeColor = NSColor.systemOrange.withAlphaComponent(0.75).cgColor
                            lead.lineWidth = 1.5; lead.lineDashPattern = [4, 3]; lead.fillColor = nil
                            root.addSublayer(lead); self.notes.append(lead)
                        }
                        root.addSublayer(t); self.notes.append(t)
                    }
                default: continue
                }
            }
            self.keepWatch()
            self.clearWork?.cancel()
            let work = DispatchWorkItem { self.removeNotes() }
            self.clearWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + max(1, min(seconds, 120)), execute: work)
        }
    }

    /// Where the first of these is, to know which display they are on.
    private static func first(_ items: [[String: Any]]) -> CGPoint? {
        for i in items {
            for (x, y) in [("x", "y"), ("x1", "y1")] {
                if let x = (i[x] as? NSNumber)?.doubleValue, let y = (i[y] as? NSNumber)?.doubleValue { return CGPoint(x: x, y: y) }
            }
            if let p = (i["points"] as? [[NSNumber]])?.first, p.count == 2 { return CGPoint(x: p[0].doubleValue, y: p[1].doubleValue) }
        }
        return nil
    }

    /// The same thing in points of the display it is drawn on.
    private func moved(_ item: [String: Any]) -> [String: Any] {
        guard !home.isNull, home.origin != .zero else { return item }
        var i = item
        for k in ["x", "x1", "x2"] { if let v = i[k] as? NSNumber { i[k] = NSNumber(value: v.doubleValue - Double(home.minX)) } }
        for k in ["y", "y1", "y2"] { if let v = i[k] as? NSNumber { i[k] = NSNumber(value: v.doubleValue - Double(home.minY)) } }
        if let p = i["points"] as? [[NSNumber]] {
            i["points"] = p.map { $0.count == 2 ? [NSNumber(value: $0[0].doubleValue - Double(home.minX)), NSNumber(value: $0[1].doubleValue - Double(home.minY))] : $0 }
        }
        return i
    }

    private func removeNotes() {
        for l in notes { l.removeFromSuperlayer() }
        notes.removeAll(); spots.removeAll(); taken.removeAll(); placed.removeAll()
        watch?.invalidate(); watch = nil
        if let m = clickMonitor { NSEvent.removeMonitor(m); clickMonitor = nil }
    }

    /// Marks stay until he no longer needs them: a click on the marked thing takes that mark away, and going to
    /// another app takes them all away (they belong to what was on screen when they were made).
    private func keepWatch() {
        drawnFor = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0
        if watch == nil {
            watch = Timer.scheduledTimer(withTimeInterval: 0.6, repeats: true) { [weak self] _ in
                guard let self, !self.notes.isEmpty else { return }
                let now = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0
                if now != self.drawnFor, now != getpid() { self.removeNotes() }
            }
        }
        if clickMonitor == nil {
            clickMonitor = NSEvent.addGlobalMonitorForEvents(matching: .leftMouseDown) { [weak self] e in
                guard let self, e.cgEvent?.getIntegerValueField(.eventSourceUserData) != SYNTH_TAG,
                      let p = (e.cgEvent?.location).map(self.here) else { return }   // top-left origin, like the marks
                for (i, s) in self.spots.enumerated().reversed() where hypot(p.x - s.at.x, p.y - s.at.y) <= s.reach {
                    for l in s.layers { l.removeFromSuperlayer(); self.notes.removeAll { $0 === l } }
                    self.spots.remove(at: i)
                }
            }
        }
    }

    func clear() {
        DispatchQueue.main.async { self.clearWork?.cancel(); self.removeNotes() }
    }
}
