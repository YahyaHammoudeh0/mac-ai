// A web page nobody sees, for trying out drawing: no window on the screen, nothing kept, no pointer moved.
// Reads one JSON object per line: {"js": "..."} | {"shot": "/path.jpg", "max_pixels": n} | {"wait": seconds}; answers with {"ok", "r"|"e"}.
import AppKit
import WebKit
let W = 1685.0, H = 956.0
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let conf = WKWebViewConfiguration()
conf.websiteDataStore = .nonPersistent()
conf.preferences.inactiveSchedulingPolicy = .none
// what a page nobody sees goes without: frames, and which button is down (macOS answers that for the real mouse)
conf.userContentController.addUserScript(WKUserScript(source: """
(() => { let b = 0; for (const t of ['pointerdown', 'mousedown']) addEventListener(t, () => { b = 1; }, true);
  addEventListener('pointerup', () => { b = 0; }, true);
  Object.defineProperty(MouseEvent.prototype, 'buttons', {get() { return /down|move/.test(this.type) ? b : 0; }});
  window.requestAnimationFrame = f => setTimeout(() => f(performance.now()), 12); window.cancelAnimationFrame = i => clearTimeout(i);
  Object.defineProperty(document, 'visibilityState', {get: () => 'visible'}); Object.defineProperty(document, 'hidden', {get: () => false});
  document.hasFocus = () => true; })()
""", injectionTime: .atDocumentStart, forMainFrameOnly: true))
let web = WKWebView(frame: NSRect(x: 0, y: 0, width: W, height: H), configuration: conf)
let win = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: W, height: H), styleMask: [.borderless], backing: .buffered, defer: false)
win.contentView = web
win.orderBack(nil)
web.load(URLRequest(url: URL(string: CommandLine.arguments[1])!))
var n = 0
func say(_ o: [String: Any]) {
    FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: o) + "\n".data(using: .utf8)!)
}
func handle(_ line: String) {
    guard let d = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else { return say(["ok": false, "e": "not JSON"]) }
    if let js = d["js"] as? String {
        web.evaluateJavaScript(js) { r, e in
            if let e { say(["ok": false, "e": "\(e)"]) } else { say(["ok": true, "r": r.map { "\($0)" } ?? ""]) }
        }
    } else if let kind = d["mouse"] as? String, let x = d["x"] as? Double, let y = d["y"] as? Double {
        // handed to the page itself: the pointer on the screen stays where it is
        let type: NSEvent.EventType = ["down": .leftMouseDown, "up": .leftMouseUp, "drag": .leftMouseDragged][kind] ?? .mouseMoved
        n += 1
        let e = NSEvent.mouseEvent(with: type, location: NSPoint(x: x, y: H - y), modifierFlags: d["shift"] as? Bool == true ? .shift : [], timestamp: ProcessInfo.processInfo.systemUptime,
                                   windowNumber: win.windowNumber, context: nil, eventNumber: n, clickCount: d["count"] as? Int ?? 1, pressure: kind == "up" ? 0 : 1)!
        switch type {
        case .leftMouseDown: web.mouseDown(with: e)
        case .leftMouseUp: web.mouseUp(with: e)
        case .leftMouseDragged: web.mouseDragged(with: e)
        default: web.mouseMoved(with: e)
        }
        say(["ok": true, "r": ""])
    } else if let path = d["shot"] as? String {
        let c = WKSnapshotConfiguration()
        let most = d["max_pixels"] as? Double ?? 420_000
        c.snapshotWidth = NSNumber(value: min(W, (most * W / H).squareRoot()) / (NSScreen.main?.backingScaleFactor ?? 2))
        web.takeSnapshot(with: c) { img, e in
            guard let img, let t = img.tiffRepresentation, let b = NSBitmapImageRep(data: t),
                  let j = b.representation(using: .jpeg, properties: [.compressionFactor: 0.8]) else { return say(["ok": false, "e": "\(String(describing: e))"]) }
            try? j.write(to: URL(fileURLWithPath: path))
            say(["ok": true, "r": "\(b.pixelsWide)x\(b.pixelsHigh)"])
        }
    }
}
Thread.detachNewThread {
    while let l = readLine() { DispatchQueue.main.async { handle(l) } }
    exit(0)
}
app.run()
