// Righthand's eyes and hands: screenshots and mouse/keyboard input for the agent, done by this app itself so they run
// under Righthand's own permissions (Accessibility for input, Screen Recording for screenshots), which macOS ties to
// this signed app and keeps across restarts. The agent (agent/tools/gui.py) calls it on 127.0.0.1:8756.
//
//   GET  /status                      -> {"accessibility": bool, "screen": bool, "sound": bool, "microphone": bool}
//   POST /screenshot {"width": 1024}  -> JPEG of the display with the window in front, without Righthand's own windows
//   POST /look                        -> {"x","y","w","h","displays"}: that display, in points
//   POST /input {"actions": [...]}    -> {"ok": true, "done": n}
//        {"do":"click","x":0-1000,"y":0-1000,"double"?,"right"?}   {"do":"type","text":"..."}
//        {"do":"key","keys":"cmd+shift+t"}   {"do":"scroll","direction":"down","amount":5,"x"?,"y"?}   {"do":"wait","seconds":1}
//        {"do":"click", ..., "count": 3, "mods": "shift+cmd"}   {"do":"move","x","y"}  (hover)
//        {"do":"drag","points":[[x,y],[x,y],...],"seconds"?,"hold"?,"mods"?}  (press at the first, release at the last; clicks and drags take "quick": true for drawing)
//   POST /annotate {"items":[{"kind":"ring","x","y","r"?,"text"?},{"kind":"stroke","points":[[x,y],...]},
//                   {"kind":"note","x","y","text"},{"kind":"box","x","y","w","h"} or {"kind":"box","x1","y1","x2","y2"},
//                   {"kind":"arrow","x1","y1","x2","y2","text"?}], "seconds"?: 8, "clear"?: true}   drawn over the
//                   screen for him; w, h and r are in points, positions 0-1000
//   POST /elements {"app"?: name}     -> {"app", "window", "elements": [{"role","label","value","x","y"}]}  (x,y 0-1000)
//   POST /guest {"do": "begin"|"check"|"review"|"end", ...} -> {"ok": bool, "why"?}   other agents (Guests.swift)
//   POST /menu {"app", "path": "File > New Note"} -> {"ok": true}
//   POST /calendar {"ask": bool}      -> {"events": [...]} of today and tomorrow (Before.swift)
//
// Every request needs "Authorization: Bearer <~/.config/righthand/hands-token>" (a random secret only this user can
// read), so neither a web page nor another user's process can drive the Mac through it.

import AppKit
import AVFoundation
import Network
import ScreenCaptureKit
import Vision

private let KEYCODES: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
    "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36, "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41,
    "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116,
    "pagedown": 121, "forwarddelete": 117, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
]
private let MODIFIERS: [String: CGEventFlags] = [
    "cmd": .maskCommand, "command": .maskCommand, "shift": .maskShift, "opt": .maskAlternate, "option": .maskAlternate,
    "alt": .maskAlternate, "ctrl": .maskControl, "control": .maskControl, "fn": .maskSecondaryFn,
]

struct HandsError: Error { let code: Int; let message: String }

final class Hands {
    static let port: UInt16 = 8756
    private var listener: NWListener?
    private let q = DispatchQueue(label: "righthand.hands")
    private let token: String
    var onInput: (() -> Bool)?  // called (on the main queue) just before input is posted; true if it had to move focus
    var onPause: ((Bool) -> Void)?  // (main queue) true while Righthand waits because he is using the mouse or keyboard
    let overlay = Overlay()         // the ring where it clicks, and what it points out for him

    // He always has the Mac: while he moves the mouse or types, Righthand's hands wait, and go on once he pauses.
    private let userLock = NSLock()
    private var userAt = 0.0
    /// Called for his own (not Righthand's) mouse and keyboard activity.
    func noteUser() { userLock.lock(); userAt = Date().timeIntervalSince1970; userLock.unlock() }
    /// He was typing or clicking a moment ago.
    var userActive: Bool { sinceUser < 2 }
    private var sinceUser: Double { userLock.lock(); defer { userLock.unlock() }; return Date().timeIntervalSince1970 - userAt }

    private func yieldToUser() throws {
        guard Pref.yieldToUser, sinceUser < 0.25 else { return }
        DispatchQueue.main.async { self.onPause?(true) }
        let began = Date()
        log("hands: waiting, he is using the Mac")
        defer {
            DispatchQueue.main.async { self.onPause?(false) }
            log("hands: going on after \(Int(Date().timeIntervalSince(began) * 1000)) ms")
        }
        while sinceUser < 0.7 {
            if Date().timeIntervalSince(began) > 30 {
                throw HandsError(code: 409, message: "he took over the mouse and keyboard, so this step and the ones after it were not done")
            }
            usleep(40_000)
        }
    }

    init() {
        let file = CONFIG_DIR.appendingPathComponent("hands-token")
        if let t = try? String(contentsOf: file, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines), t.count >= 32 {
            token = t
        } else {
            var bytes = [UInt8](repeating: 0, count: 32)
            _ = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
            token = bytes.map { String(format: "%02x", $0) }.joined()
            try? FileManager.default.createDirectory(at: CONFIG_DIR, withIntermediateDirectories: true)
            FileManager.default.createFile(atPath: file.path, contents: Data(token.utf8), attributes: [.posixPermissions: 0o600])
        }
    }

    func start() {
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        params.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: Hands.port)!)
        do {
            let l = try NWListener(using: params)
            l.newConnectionHandler = { [weak self] c in
                guard let self else { return }
                c.start(queue: self.q); self.read(c, Data())
            }
            l.stateUpdateHandler = { s in if case .failed(let e) = s { log("hands: listener failed: \(e)") } }
            l.start(queue: q)
            listener = l
            if !UserDefaults.standard.bool(forKey: "axReset2") {  // one-time: early builds switched these on in other apps
                for app in NSWorkspace.shared.runningApplications where app.activationPolicy == .regular {
                    let el = AXUIElementCreateApplication(app.processIdentifier)
                    AXUIElementSetAttributeValue(el, "AXManualAccessibility" as CFString, kCFBooleanFalse)
                    AXUIElementSetAttributeValue(el, "AXEnhancedUserInterface" as CFString, kCFBooleanFalse)
                }
                UserDefaults.standard.set(true, forKey: "axReset2")
            }
            // The text recogniser takes many seconds the first time it is used after launch: use it once now.
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 4) {
                Task { _ = try? await self.readText(fast: false, window: true) }
            }
            log("hands: listening on 127.0.0.1:\(Hands.port) (accessibility: \(AXIsProcessTrusted()), screen recording: \(CGPreflightScreenCaptureAccess()))")
        } catch { log("hands: could not listen: \(error)") }
    }

    // MARK: a very small HTTP server

    private func read(_ c: NWConnection, _ soFar: Data) {
        c.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { [weak self] data, _, done, err in
            guard let self else { return }
            var buf = soFar
            if let data { buf.append(data) }
            if let sep = buf.range(of: Data("\r\n\r\n".utf8)) {
                let head = String(decoding: buf[..<sep.lowerBound], as: UTF8.self).components(separatedBy: "\r\n")
                var headers: [String: String] = [:]
                for line in head.dropFirst() {
                    if let i = line.firstIndex(of: ":") { headers[line[..<i].lowercased()] = line[line.index(after: i)...].trimmingCharacters(in: .whitespaces) }
                }
                let body = buf[sep.upperBound...]
                if body.count >= Int(headers["content-length"] ?? "0") ?? 0 {
                    let first = head.first?.split(separator: " ").map(String.init) ?? []
                    self.handle(method: first.first ?? "", path: first.count > 1 ? first[1] : "", headers: headers, body: Data(body), c)
                    return
                }
            }
            if done || err != nil || buf.count > 4 << 20 { c.cancel() } else { self.read(c, buf) }
        }
    }

    private func send(_ c: NWConnection, _ code: Int, _ body: Data, type: String = "application/json", extra: [String: String] = [:]) {
        var head = "HTTP/1.1 \(code) \(code == 200 ? "OK" : "Error")\r\nContent-Type: \(type)\r\nContent-Length: \(body.count)\r\nConnection: close\r\n"
        for (k, v) in extra { head += "\(k): \(v)\r\n" }
        c.send(content: Data((head + "\r\n").utf8) + body, completion: .contentProcessed { _ in c.cancel() })
    }

    private func json(_ c: NWConnection, _ code: Int, _ obj: [String: Any]) {
        send(c, code, (try? JSONSerialization.data(withJSONObject: obj)) ?? Data("{}".utf8))
    }

    private func handle(method: String, path: String, headers: [String: String], body: Data, _ c: NWConnection) {
        guard headers["authorization"] == "Bearer \(token)", headers["origin"] == nil else { return json(c, 403, ["error": "not allowed"]) }
        let args = (try? JSONSerialization.jsonObject(with: body) as? [String: Any]) ?? [:]
        switch (method, path) {
        case ("GET", "/front"):  // cheap: no Accessibility calls
            let front = NSWorkspace.shared.frontmostApplication
            json(c, 200, ["app": front?.localizedName ?? "", "bundle": front?.bundleIdentifier ?? "", "pid": Int(front?.processIdentifier ?? 0)])
        case ("POST", "/state"):  // with {"since", "wait"}: once the facts differ from `since` (or after `wait` s)
            if let since = args["since"] as? String { awaitChange(since: since, limit: (args["wait"] as? NSNumber)?.doubleValue ?? 0.15) }
            let front = NSWorkspace.shared.frontmostApplication
            json(c, 200, ["now": state(), "app": front?.localizedName ?? "", "bundle": front?.bundleIdentifier ?? "",
                          "waited_ms": Int(lastWait * 1000)])
        case ("GET", "/state"):
            let front = NSWorkspace.shared.frontmostApplication
            json(c, 200, ["now": state(), "app": front?.localizedName ?? "", "bundle": front?.bundleIdentifier ?? ""])
        case ("POST", "/text"):
            let app = NSWorkspace.shared.frontmostApplication
            json(c, 200, ["app": app?.localizedName ?? "", "text": captureContext(of: app).visible])
        case ("GET", "/status"):
            json(c, 200, ["accessibility": AXIsProcessTrusted(), "screen": CGPreflightScreenCaptureAccess(), "sound": HearsMac.may == .yes,
                          "microphone": AVCaptureDevice.authorizationStatus(for: .audio) == .authorized])
        case ("POST", "/calendar"):  // today and tomorrow; with "ask" macOS may ask him whether that is allowed (Before.swift)
            DispatchQueue.main.async { Diary.shared.answer(ask: args["ask"] as? Bool == true) { self.json(c, $0, $1) } }
        case ("POST", "/screenshot"):
            Task {
                do {
                    let area = (args["rect"] as? [NSNumber]).flatMap { $0.count == 4 ? $0.map(\.doubleValue) : nil }  // x, y, w, h in 0-1000
                    let (jpeg, size, rect) = try await self.screenshot(width: args["width"] as? Int ?? 1024, window: args["window"] as? Bool == true,
                                                                       maxPixels: (args["max_pixels"] as? NSNumber)?.doubleValue, area: area)
                    self.send(c, 200, jpeg, type: "image/jpeg", extra: [
                        "X-Screen-Width": "\(Int(size.width))", "X-Screen-Height": "\(Int(size.height))",
                        "X-Rect": "\(Int(rect.minX)),\(Int(rect.minY)),\(Int(rect.width)),\(Int(rect.height))"])
                } catch let e as HandsError { self.json(c, e.code, ["error": e.message])
                } catch { self.json(c, 500, ["error": "screenshot failed: \(error.localizedDescription)"]) }
            }
        case ("POST", "/ocr"):
            Task {
                do { self.json(c, 200, try await self.readText(fast: args["fast"] as? Bool == true, window: args["screen"] as? Bool != true)) }
                catch let e as HandsError { self.json(c, e.code, ["error": e.message]) }
                catch { self.json(c, 500, ["error": "could not read the screen: \(error.localizedDescription)"]) }
            }
        case ("POST", "/osascript"):
            // Scripts that drive other apps (the agent's skills) run as a child of this app, so macOS asks once
            // "Righthand wants to control Notes" and remembers it. Run by a background service they hang unseen.
            DispatchQueue.global(qos: .userInitiated).async {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
                p.arguments = (args["language"] as? String == "JavaScript" ? ["-l", "JavaScript"] : []) + ["-"] + (args["args"] as? [String] ?? [])
                let stdin = Pipe(), out = Pipe(), err = Pipe()
                p.standardInput = stdin; p.standardOutput = out; p.standardError = err
                do { try p.run() } catch { return self.json(c, 500, ["error": "could not run the script: \(error.localizedDescription)"]) }
                stdin.fileHandleForWriting.write(Data((args["source"] as? String ?? "").utf8))
                try? stdin.fileHandleForWriting.close()
                let limit = (args["timeout"] as? NSNumber)?.doubleValue ?? 15
                // A script that has not finished by then is almost always waiting on macOS's "Righthand wants to control
                // ..." dialog. The caller is told so now, but the script is left running for three more minutes:
                // ending it would take the dialog off the screen before he can answer it.
                var answered = false
                let lock = NSLock()
                DispatchQueue.global().asyncAfter(deadline: .now() + limit) {
                    lock.lock(); defer { lock.unlock() }
                    if !answered { answered = true; self.json(c, 200, ["code": 1, "out": "", "err": "", "timed_out": true]) }
                }
                DispatchQueue.global().asyncAfter(deadline: .now() + limit + 180) { if p.isRunning { p.terminate() } }
                let o = out.fileHandleForReading.readDataToEndOfFile(), e = err.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                lock.lock(); defer { lock.unlock() }
                if !answered {
                    answered = true
                    self.json(c, 200, ["code": Int(p.terminationStatus), "out": String(decoding: o, as: UTF8.self),
                                       "err": String(decoding: e, as: UTF8.self), "timed_out": false])
                }
            }
        case ("POST", "/elements"):
            do {
                if let since = args["since"] as? String { awaitChange(since: since, limit: (args["wait"] as? NSNumber)?.doubleValue ?? 0.15) }
                json(c, 200, try elements(app: args["app"] as? String ?? "",
                                          budget: (args["budget"] as? NSNumber)?.doubleValue ?? 1.2,
                                          words: (args["words"] as? [String]).map(Set.init),
                                          exact: (args["exact"] as? String)?.lowercased(),
                                          anyRole: args["all"] as? Bool == true,
                                          labelMax: (args["long"] as? Bool == true) ? 500 : 70,
                                          exactAll: args["exact_all"] as? Bool == true))
            }
            catch let e as HandsError { json(c, e.code, ["error": e.message]) } catch { json(c, 500, ["error": "\(error)"]) }
        case ("POST", "/menu"):
            do { try menu(app: args["app"] as? String ?? "", path: args["path"] as? String ?? "", inFull: args["in_full"] as? String ?? "",
                          who: Who(args)); json(c, 200, ["ok": true]) }
            catch let e as HandsError { json(c, e.code, ["error": e.message]) } catch { json(c, 500, ["error": "\(error)"]) }
        case ("GET", "/lands"):  // what Return, Space or a click on "Continue" would answer now
            json(c, 200, lands())
        case ("GET", "/dialog"):  // a macOS permission or password dialog on screen, in front or not
            json(c, 200, systemDialog())
        case ("POST", "/look"):  // which display positions are on from here on, in points
            choose()
            let b = display
            json(c, 200, ["x": b.minX, "y": b.minY, "w": b.width, "h": b.height, "displays": Self.displays().count])
        case ("POST", "/annotate"):
            let b = display
            func pt(_ x: Any?, _ y: Any?) -> (Double, Double)? {
                guard let x = (x as? NSNumber)?.doubleValue, let y = (y as? NSNumber)?.doubleValue else { return nil }
                return (b.minX + x / 1000 * b.width, b.minY + y / 1000 * b.height)
            }
            var items: [[String: Any]] = []
            for var item in args["items"] as? [[String: Any]] ?? [] {
                if let p = pt(item["x"], item["y"]) { item["x"] = p.0; item["y"] = p.1 }
                if let p = pt(item["x1"], item["y1"]) { item["x1"] = p.0; item["y1"] = p.1 }
                if let p = pt(item["x2"], item["y2"]) { item["x2"] = p.0; item["y2"] = p.1 }
                if let pts = item["points"] as? [[NSNumber]] {
                    item["points"] = pts.compactMap { $0.count == 2 ? pt($0[0], $0[1]).map { [NSNumber(value: $0.0), NSNumber(value: $0.1)] } : nil }
                }
                items.append(item)
            }
            if items.isEmpty, args["clear"] as? Bool == true { overlay.clear() }
            else { overlay.show(items, seconds: (args["seconds"] as? NSNumber)?.doubleValue ?? 8, clearFirst: args["clear"] as? Bool == true) }
            json(c, 200, ["ok": true, "shown": items.count])
        case ("POST", "/yield"):  // before a step that does not go through here (opening an app, a click inside a page)
            do { try yieldToUser(); try stillWelcome(Who(args)); json(c, 200, ["ok": true]) }
            catch let e as HandsError { json(c, e.code, ["error": e.message]) } catch { json(c, 500, ["error": "\(error)"]) }
        case ("POST", "/guest"):  // another agent asks to see or work this Mac: he decides (Guests.swift)
            Guests.shared.handle(args) { self.json(c, 200, $0) }
        case ("POST", "/input"):
            do {
                let n = try input(args["actions"] as? [[String: Any]] ?? [], who: Who(args), only: (args["only"] as? NSNumber)?.int32Value)
                json(c, 200, ["ok": true, "done": n])
            } catch let e as HandsError { json(c, e.code, ["error": e.message])
            } catch { json(c, 500, ["error": "\(error)"]) }
        default:
            json(c, 404, ["error": "not found"])
        }
    }

    // MARK: which display

    /// Positions are 0-1000 across one display: the one with the window that is being worked in, as it was last looked at.
    /// (It was always the one with the menu bar, so on a second screen Righthand saw and clicked what is on the first.)
    private let displayLock = NSLock()
    private var chosen = CGMainDisplayID()
    private var display: CGRect { displayLock.lock(); defer { displayLock.unlock() }; return CGDisplayBounds(CGDisplayIsActive(chosen) != 0 ? chosen : CGMainDisplayID()) }

    static func displays() -> [(id: CGDirectDisplayID, bounds: CGRect)] {
        var ids = [CGDirectDisplayID](repeating: 0, count: 16), n: UInt32 = 0
        guard CGGetActiveDisplayList(16, &ids, &n) == .success else { return [] }
        return ids.prefix(Int(n)).map { ($0, CGDisplayBounds($0)) }
    }

    private func frame(of window: AXUIElement) -> CGRect? {
        guard let p = attr(window, kAXPositionAttribute), let s = attr(window, kAXSizeAttribute),
              CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
        var pos = CGPoint.zero, size = CGSize.zero
        AXValueGetValue(p as! AXValue, .cgPoint, &pos); AXValueGetValue(s as! AXValue, .cgSize, &size)
        return CGRect(origin: pos, size: size)
    }

    /// Looks where the window is (without one: the app in front's), and keeps to that display from here on.
    @discardableResult private func choose(_ window: AXUIElement? = nil) -> CGDirectDisplayID {
        let all = Self.displays()
        var id = CGMainDisplayID()
        if all.count > 1 {
            var w = window
            if w == nil, let app = NSWorkspace.shared.frontmostApplication {
                let root = AXUIElementCreateApplication(app.processIdentifier)
                AXUIElementSetMessagingTimeout(root, 0.3)
                if let f = attr(root, kAXFocusedWindowAttribute) { w = (f as! AXUIElement) }
            }
            if let w, let f = frame(of: w), let on = displayHolding(f, among: all) { id = on }
        }
        displayLock.lock(); chosen = id; displayLock.unlock()
        return id
    }

    // MARK: eyes

    /// `width` is the pixel width a whole-screen picture would have. With `window`, only the front window is
    /// captured, at that same scale: a model reads a picture in time proportional to its area, so a window that
    /// fills a third of the screen is read three times faster, with nothing lost.
    private func screenshot(width: Int, window: Bool, maxPixels: Double? = nil, area: [Double]? = nil) async throws -> (Data, CGSize, CGRect) {
        guard CGPreflightScreenCaptureAccess() else {
            CGRequestScreenCaptureAccess()  // shows the system prompt the first time
            throw HandsError(code: 403, message: "Righthand is not allowed to see the screen. In System Settings > Privacy & Security > "
                             + "Screen & System Audio Recording, turn on Righthand, then quit and reopen Righthand.")
        }
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let on = choose()
        guard let display = content.displays.first(where: { $0.displayID == on }) ?? content.displays.first else {
            throw HandsError(code: 500, message: "no display found")
        }
        // (the whole screen neither: it would show what lies behind the vault, and clicks meant for that would land in the vault)
        if Vaults.inFront() { throw HandsError(code: 403, message: Vaults.note) }
        let mine = content.windows.filter { $0.owningApplication?.processID == getpid()
            || Vaults.has(bundle: $0.owningApplication?.bundleIdentifier, name: $0.owningApplication?.applicationName) }
        let cfg = SCStreamConfiguration()
        let w = max(640, min(width, display.width * 2))
        var scale = Double(w) / Double(display.width)
        let full = CGRect(x: 0, y: 0, width: display.width, height: display.height)
        var rect = full
        if window, let app = NSWorkspace.shared.frontmostApplication {
            let root = AXUIElementCreateApplication(app.processIdentifier)
            AXUIElementSetMessagingTimeout(root, 0.3)
            if let win = attr(root, kAXFocusedWindowAttribute), let f = frame(of: win as! AXUIElement) {
                let b = CGDisplayBounds(display.displayID)
                let r = f.offsetBy(dx: -b.minX, dy: -b.minY).intersection(full)
                if r.width > 200, r.height > 150, r.width * r.height < full.width * full.height * 0.85 { rect = r.integral }
            }
        }
        if let a = area {  // one part of the screen (a page's drawing area), given in 0-1000 of the display
            let r = CGRect(x: a[0] / 1000 * full.width, y: a[1] / 1000 * full.height, width: a[2] / 1000 * full.width,
                           height: a[3] / 1000 * full.height).intersection(full)
            if r.width > 40, r.height > 40 { rect = r.integral }
        }
        if let maxPixels { scale = min(scale, (maxPixels / Double(rect.width * rect.height)).squareRoot()) }
        cfg.sourceRect = rect
        cfg.width = max(64, Int((Double(rect.width) * scale).rounded()))
        cfg.height = max(64, Int((Double(rect.height) * scale).rounded()))
        cfg.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: SCContentFilter(display: display, excludingWindows: mine), configuration: cfg)
        lastImage = image
        guard let jpeg = NSBitmapImageRep(cgImage: image).representation(using: .jpeg, properties: [.compressionFactor: 0.7]) else {
            throw HandsError(code: 500, message: "could not encode the screenshot")
        }
        return (jpeg, CGSize(width: display.width, height: display.height), rect)
    }

    private var lastImage: CGImage?

    /// The words visible in the front window and where they are, read by the Mac's own text recognition (no model
    /// involved, about a tenth of a second). For apps that do not describe themselves this replaces a picture the
    /// model would need most of a second to look at: it gets the names on screen as text, and a click on one of
    /// them goes to the recognised position.
    private func readText(fast: Bool, window: Bool = true) async throws -> [String: Any] {
        // the front window, or (window: false) the whole screen: the menu bar, the Dock, other windows
        let (_, size, rect) = try await screenshot(width: Int(size2x), window: window, maxPixels: window ? 2_400_000 : 4_000_000)
        guard let image = lastImage else { throw HandsError(code: 500, message: "no picture to read") }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = fast ? .fast : .accurate
        request.usesLanguageCorrection = false
        do { try VNImageRequestHandler(cgImage: image, options: [:]).perform([request]) } catch {
            // The better reading can fail for as long as the app runs (seen 2026-12-24 to 26: CRImageReaderError 1, each time,
            // while another program could). The quick one reads Latin letters well enough to find a word.
            guard !fast else { throw error }
            log("hands: the better text recognition does not work (\(error.localizedDescription)); using the quick one")
            request.recognitionLevel = .fast
            try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
        }
        var out: [[String: Any]] = []
        for o in request.results ?? [] {
            guard let best = o.topCandidates(1).first, best.confidence > 0.3 else { continue }
            let b = o.boundingBox  // 0-1 within the picture, origin bottom-left
            let x = (rect.minX + (b.midX) * rect.width) / size.width * 1000
            let y = (rect.minY + (1 - b.midY) * rect.height) / size.height * 1000
            out.append(["text": best.string, "x": Int(x.rounded()), "y": Int(y.rounded())])
        }
        return ["texts": out, "app": NSWorkspace.shared.frontmostApplication?.localizedName ?? ""]
    }

    private var size2x: CGFloat { display.width * 2 }

    // MARK: reading an app's controls, and its menus (Accessibility)

    private func attr(_ el: AXUIElement, _ name: String) -> AnyObject? {
        var v: AnyObject?
        return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
    }

    private func text(_ el: AXUIElement, _ name: String) -> String {
        ((attr(el, name) as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func running(_ name: String) throws -> NSRunningApplication {
        if name.isEmpty, let f = NSWorkspace.shared.frontmostApplication { return f }
        let apps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        let n = name.lowercased()
        if let a = apps.first(where: { $0.localizedName?.lowercased() == n }) ?? apps.first(where: { $0.localizedName?.lowercased().contains(n) == true }) {
            return a
        }
        throw HandsError(code: 404, message: "\(name) is not running. Open it first with mac_open_app.")
    }

    /// Ground truth after an action, read from the system rather than from a picture: which app and window are in
    /// front, and what the focused field contains. The agent passes it to the model so its report can be checked.
    private func state() -> String {
        guard let app = NSWorkspace.shared.frontmostApplication else { return "" }
        if Vaults.inFront(app) { return "In front: \(app.localizedName ?? "?")." }
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.3)
        var s = "In front: \(app.localizedName ?? "?")"
        if let w = attr(root, kAXFocusedWindowAttribute) {
            let title = text(w as! AXUIElement, kAXTitleAttribute)
            if !title.isEmpty { s += ", window \"\(title.prefix(80))\"" }
        }
        if let f = attr(root, kAXFocusedUIElementAttribute) {
            let el = f as! AXUIElement
            let role = text(el, kAXRoleAttribute)
            if ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"].contains(role) {
                let v = attr(el, kAXValueAttribute) as? String ?? ""
                let shown = v.count > 400 ? "…" + v.suffix(400) : v
                s += ". The focused \(role.dropFirst(2).lowercased()) contains exactly: \"\(shown)\""
            }
        }
        return s + "."
    }

    /// What the next Return or Space presses, and the words of the dialog it answers: {"button" (Return), "focused" (Space),
    /// "dialog", "secret"}. "Continue" says nothing about what goes on; the dialog above it does (gui.py, `risky`).
    private func lands() -> [String: Any] {
        guard let app = NSWorkspace.shared.frontmostApplication, !Vaults.inFront(app) else { return [:] }
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.3)
        func name(_ el: AXUIElement) -> String {
            let t = text(el, kAXTitleAttribute)
            return String((t.isEmpty ? text(el, kAXDescriptionAttribute) : t).prefix(80))
        }
        var out: [String: Any] = [:], writing = false
        if let f = attr(root, kAXFocusedUIElementAttribute) {
            let el = f as! AXUIElement, role = text(el, kAXRoleAttribute)
            if text(el, kAXSubroleAttribute) == kAXSecureTextFieldSubrole { out["secret"] = true }
            if role == "AXButton" { out["focused"] = name(el) }
            writing = role == "AXTextArea"  // there Return begins a new line
        }
        guard let w = attr(root, kAXFocusedWindowAttribute) else { return out }
        let window = w as! AXUIElement
        // A sheet can be a part of the window or, as a save dialog is, the focused window itself.
        let kids = attr(window, kAXChildrenAttribute) as? [AXUIElement] ?? []
        let box = text(window, kAXRoleAttribute) == "AXSheet" ? window : kids.first { text($0, kAXRoleAttribute) == "AXSheet" } ?? window
        if !writing, let d = attr(box, kAXDefaultButtonAttribute) { out["button"] = name(d as! AXUIElement) }
        guard text(box, kAXRoleAttribute) == "AXSheet" || ["AXDialog", "AXSystemDialog"].contains(text(box, kAXSubroleAttribute)) else { return out }
        var queue = [box], said: [String] = [], buttons: [(String, CGRect)] = [], visited = 0
        while !queue.isEmpty, visited < 150, said.count < 12 {
            let el = queue.removeFirst(); visited += 1
            let role = text(el, kAXRoleAttribute)
            if role == "AXStaticText" {
                let t = text(el, kAXValueAttribute)
                if t.count > 3 { said.append(String(t.prefix(300))) }
            }
            if role == "AXButton", let f = frame(of: el), f.width > 40, !name(el).isEmpty { buttons.append((name(el), f)) }
            queue.append(contentsOf: attr(el, kAXChildrenAttribute) as? [AXUIElement] ?? [])
        }
        // Not every dialog says which button Return presses. macOS puts it at the right, or on top where they are stacked.
        if out["button"] == nil, !writing, let low = buttons.map({ $0.1.midY }).max() {
            let row = buttons.filter { abs($0.1.midY - low) < 12 }
            out["button"] = (row.count > 1 || buttons.count == 1 ? row.max { $0.1.midX < $1.1.midX } : buttons.min { $0.1.midY < $1.1.midY })?.0
        }
        out["dialog"] = said.joined(separator: " ")
        return out
    }

    /// macOS's own "X wants access to control Y" and password dialogs. They float over everything without their
    /// process being the app in front, so they are looked for among the windows on screen. Righthand reads them out
    /// and never answers them.
    private func systemDialog() -> [String: Any] {
        let owners: Set<String> = ["UserNotificationCenter", "SecurityAgent", "CoreServicesUIAgent"]
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return [:] }
        for w in list {
            guard let owner = w[kCGWindowOwnerName as String] as? String, owners.contains(owner),
                  let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value,
                  let b = w[kCGWindowBounds as String] as? [String: Any],
                  ((b["Width"] as? NSNumber)?.doubleValue ?? 0) > 150, ((b["Height"] as? NSNumber)?.doubleValue ?? 0) > 100 else { continue }
            let root = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(root, 0.3)
            var texts: [String] = [], buttons: [String] = []
            var queue = (attr(root, kAXWindowsAttribute) as? [AXUIElement]) ?? []
            var visited = 0
            while !queue.isEmpty, visited < 200 {
                let el = queue.removeFirst(); visited += 1
                let role = text(el, kAXRoleAttribute)
                var label = text(el, kAXTitleAttribute)
                if label.isEmpty { label = (attr(el, kAXValueAttribute) as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
                if label.isEmpty { label = text(el, kAXDescriptionAttribute) }
                if role == "AXStaticText", label.count > 3 { texts.append(String(label.prefix(400))) }
                if role == "AXButton", !label.isEmpty, label != "?", label != "Help" { buttons.append(label) }
                queue.append(contentsOf: (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? [])
            }
            return ["owner": owner, "text": texts.joined(separator: " "), "buttons": buttons]
        }
        return [:]
    }

    private func trusted() throws {
        guard AXIsProcessTrusted() else {
            throw HandsError(code: 403, message: "Righthand is not allowed to control the Mac. In System Settings > Privacy & Security > "
                             + "Accessibility, turn on Righthand.")
        }
    }

    /// With `words`, only controls whose whole label is made of those words are returned (to find the control a
    /// description names), and `budget` seconds bounds the walk: Electron apps have enormous trees.
    /// With `exact`, the walk stops at the first control labelled exactly that (the usual case: "click Documents").
    /// Apps built on Electron (VS Code, Discord, Spotify, T3 Code...) describe their buttons and fields only when
    /// asked to, with the switch Electron provides for tools like this one. Described, their controls, icons
    /// included, are found by name in a tenth of a second; undescribed, each one costs the model a look at a
    /// picture (about 0.6 s, and 1 in 10 wrong). The switch is put back when the island closes (`release`).
    private var described = Set<pid_t>()
    private var electron: [String: Bool] = [:]

    private func describe(_ app: NSRunningApplication, _ root: AXUIElement) {
        guard !described.contains(app.processIdentifier), let url = app.bundleURL else { return }
        let key = url.path
        if electron[key] == nil {
            electron[key] = url.path.hasPrefix("/Volumes/")  // not looked into: macOS would ask about the drive
                || FileManager.default.fileExists(atPath: url.appendingPathComponent("Contents/Frameworks/Electron Framework.framework").path)
        }
        guard electron[key] == true else { return }
        // (Electron answers this request with an error code even when it honours it, so the result is not checked)
        AXUIElementSetAttributeValue(root, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        described.insert(app.processIdentifier)
    }

    /// Put apps back as they were (called when the island closes).
    func release() {
        q.async {
            for pid in self.described {
                AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid), "AXManualAccessibility" as CFString, kCFBooleanFalse)
            }
            self.described.removeAll()
        }
    }

    /// After input, a window needs a moment to react: 30 ms for some, 150 for others. Rather than always waiting
    /// for the slowest, watch the one line of facts until it differs from `since` and then holds still.
    private var lastWait = 0.0  // how long the last awaitChange took, for the agent's log

    private func awaitChange(since: String, limit: Double) {
        let began = Date()
        defer { lastWait = Date().timeIntervalSince(began) }
        let end = Date().addingTimeInterval(limit)
        var last = state()
        while Date() < end {
            usleep(8_000)
            let now = state()
            if now != since, now == last { return }  // changed, and the same twice running
            last = now
        }
    }

    private func elements(app name: String, budget: Double = 1.2, words: Set<String>? = nil, exact: String? = nil, anyRole: Bool = false, labelMax: Int = 70, exactAll: Bool = false) throws -> [String: Any] {
        var exactHits: [([String: Any], Bool)] = []  // with exactAll: every control with exactly that name, and whether it is the selected one
        try trusted()
        let app = try running(name)
        if Vaults.inFront(app) { throw HandsError(code: 403, message: Vaults.note) }
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.4)
        describe(app, root)
        guard let w = attr(root, kAXFocusedWindowAttribute) ?? (attr(root, kAXWindowsAttribute) as? [AXUIElement])?.first else {
            throw HandsError(code: 404, message: "\(app.localizedName ?? name) has no open window.")
        }
        let window = w as! AXUIElement
        choose(window)
        let screen = display
        let roles: Set<String> = ["AXButton", "AXTextField", "AXTextArea", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
                                  "AXLink", "AXComboBox", "AXSearchField", "AXSlider", "AXTab", "AXDisclosureTriangle", "AXIncrementor",
                                  "AXStaticText", "AXImage", "AXCell", "AXRow"]
        let deadline = Date().addingTimeInterval(budget)
        var queue = [window], out: [[String: Any]] = [], seen = Set<String>(), visited = 0
        // Everything about a control in one round trip to its app (asked for one at a time it is seven, and those
        // round trips are what reading a window costs).
        let wanted7 = [kAXRoleAttribute, kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute, kAXPositionAttribute,
                       kAXSizeAttribute, kAXChildrenAttribute] as CFArray
        func str(_ v: AnyObject?) -> String { ((v as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
        var firstHit: Date?  // with exactAll: when the first control with that name turned up
        while !queue.isEmpty, out.count < 320, visited < 6000, Date() < deadline {
            // Looking for others with the same name must not cost what a full walk of a big window does (a browser
            // with many tabs): once the selected one is found, or 60 ms after the first, that is enough.
            if exactAll, let t = firstHit, exactHits.contains(where: { $0.1 }) || Date().timeIntervalSince(t) > 0.06 { break }
            let el = queue.removeFirst(); visited += 1
            var raw: CFArray?
            guard AXUIElementCopyMultipleAttributeValues(el, wanted7, AXCopyMultipleAttributeOptions(rawValue: 0), &raw) == .success,
                  let got = raw as? [AnyObject], got.count == 7 else { continue }
            let role = str(got[0])
            let kids = got[6] as? [AXUIElement]
            if roles.contains(role) || (anyRole && !role.isEmpty) {
                var label = str(got[1])
                if label.isEmpty { label = str(got[2]) }
                let value = str(got[3])
                if label.isEmpty, ["AXStaticText", "AXCell", "AXRow", "AXImage"].contains(role) { label = value }
                var pos = CGPoint.zero, size = CGSize.zero
                if CFGetTypeID(got[4]) == AXValueGetTypeID(), CFGetTypeID(got[5]) == AXValueGetTypeID() {
                    AXValueGetValue(got[4] as! AXValue, .cgPoint, &pos); AXValueGetValue(got[5] as! AXValue, .cgSize, &size)
                }
                let cx = pos.x + size.width / 2, cy = pos.y + size.height / 2
                let key = "\(role)|\(label)|\(Int(cx))|\(Int(cy))"
                let editable = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"].contains(role)
                var wanted = true
                if let words {
                    let tokens = label.lowercased().split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init)
                    wanted = !tokens.isEmpty && tokens.allSatisfy(words.contains)
                }
                if wanted, (!label.isEmpty || editable), size.width > 2, size.height > 2, screen.contains(CGPoint(x: cx, y: cy)), !seen.contains(key) {
                    seen.insert(key)
                    if let exact, label.lowercased() == exact {
                        let hit: [String: Any] = ["role": String(role.dropFirst(2)).lowercased(), "label": String(label.prefix(70)), "value": "",
                                "w": Int(size.width), "h": Int(size.height),
                                "x": Int(((cx - screen.minX) / screen.width * 1000).rounded()),
                                "y": Int(((cy - screen.minY) / screen.height * 1000).rounded())]
                        if !exactAll {
                            out = [hit]
                            queue = []
                            break
                        }
                        // the one that is selected or has the keyboard: a tab's value is 1 when it is the tab in front
                        let on = (got[3] as? NSNumber)?.intValue == 1 || (attr(el, kAXSelectedAttribute) as? Bool) == true
                            || (attr(el, kAXFocusedAttribute) as? Bool) == true
                        exactHits.append((hit, on))
                        if firstHit == nil { firstHit = Date() }
                        if let kids { queue.append(contentsOf: kids.prefix(120)) }
                        continue
                    }
                    out.append(["role": String(role.dropFirst(2)).lowercased(), "label": String(label.prefix(labelMax)),
                                "value": value == label ? "" : String(value.prefix(40)), "w": Int(size.width), "h": Int(size.height),
                                "x": Int(((cx - screen.minX) / screen.width * 1000).rounded()),
                                "y": Int(((cy - screen.minY) / screen.height * 1000).rounded())])
                }
            }
            if let kids { queue.append(contentsOf: kids.prefix(120)) }
        }
        var picked = ""
        if exactAll, !exactHits.isEmpty {
            let chosen = exactHits.first(where: { $0.1 }) ?? exactHits[0]
            picked = exactHits.count == 1 ? "only" : (chosen.1 ? "selected" : "first")
            out = [chosen.0]
        }
        return ["app": app.localizedName ?? name, "bundle": app.bundleIdentifier ?? "", "window": text(window, kAXTitleAttribute),
                "elements": out, "truncated": !queue.isEmpty, "now": words == nil ? state() : "",
                "described": described.contains(app.processIdentifier), "matches": exactHits.count, "picked": picked]
    }

    /// `inFull`: an item that these words fit has to be named in full, not by its beginning: "Mov" for "Move to Trash" would
    /// get past the question that such a step brings up.
    private func menu(app name: String, path: String, inFull: String = "", who: Who = Who([:])) throws {
        try trusted()
        try yieldToUser()
        try stillWelcome(who)
        let app = try running(name)
        let parts = path.split(separator: ">").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        guard !parts.isEmpty else { throw HandsError(code: 400, message: "path must look like 'File > New Note'") }
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 1)
        guard let bar = attr(root, kAXMenuBarAttribute) else { throw HandsError(code: 404, message: "\(name) has no menu bar.") }
        if let onInput { _ = DispatchQueue.main.sync(execute: onInput) }
        app.activate(); usleep(200_000)
        var level = attr(bar as! AXUIElement, kAXChildrenAttribute) as? [AXUIElement] ?? []
        for (i, part) in parts.enumerated() {
            let want = part.lowercased().replacingOccurrences(of: "...", with: "…")
            guard let item = level.first(where: { text($0, kAXTitleAttribute).lowercased() == want })
                    ?? level.first(where: { text($0, kAXTitleAttribute).lowercased().hasPrefix(want) }) else {
                let have = level.map { text($0, kAXTitleAttribute) }.filter { !$0.isEmpty }.prefix(25).joined(separator: ", ")
                if i > 0 { post(CGEvent(keyboardEventSource: source, virtualKey: 53, keyDown: true)); post(CGEvent(keyboardEventSource: source, virtualKey: 53, keyDown: false)) }
                throw HandsError(code: 404, message: "no menu item '\(part)'. Items here: \(have)")
            }
            let title = text(item, kAXTitleAttribute)
            if !inFull.isEmpty, title.lowercased() != want, title.range(of: inFull, options: [.regularExpression, .caseInsensitive]) != nil,
               part.range(of: inFull, options: [.regularExpression, .caseInsensitive]) == nil {
                if i > 0 { post(CGEvent(keyboardEventSource: source, virtualKey: 53, keyDown: true)); post(CGEvent(keyboardEventSource: source, virtualKey: 53, keyDown: false)) }
                throw HandsError(code: 409, message: "nothing was chosen: that item is called '\(title)'. If it is what is wanted, write its name in full")
            }
            try stillWelcome(who)
            if i == parts.count - 1, attr(item, kAXEnabledAttribute) as? Bool == false {
                throw HandsError(code: 409, message: "'\(part)' is greyed out right now.")
            }
            guard AXUIElementPerformAction(item, kAXPressAction as CFString) == .success else {
                throw HandsError(code: 500, message: "could not choose '\(part)'")
            }
            usleep(180_000)
            let sub = attr(item, kAXChildrenAttribute) as? [AXUIElement] ?? []   // the AXMenu under a title
            level = sub.first.flatMap { attr($0, kAXChildrenAttribute) as? [AXUIElement] } ?? []
        }
    }

    // MARK: hands

    private let source = CGEventSource(stateID: .privateState)

    private func post(_ e: CGEvent?) {
        guard let e else { return }
        e.setIntegerValueField(.eventSourceUserData, value: SYNTH_TAG)
        e.post(tap: .cghidEventTap)
    }

    /// 0-1000 across the display -> global points (top-left origin, as CGEvent wants).
    private func point(_ a: [String: Any]) throws -> CGPoint {
        guard let x = (a["x"] as? NSNumber)?.doubleValue, let y = (a["y"] as? NSNumber)?.doubleValue,
              (0...1000).contains(x), (0...1000).contains(y) else {
            throw HandsError(code: 400, message: "x and y must be numbers from 0 to 1000")
        }
        let b = display
        return CGPoint(x: b.minX + x / 1000 * b.width, y: b.minY + y / 1000 * b.height)
    }

    /// Whose step it is: another agent's (Guests.swift), or a request to Righthand itself (AssistantModel.run). Neither
    /// is given for a script of his own, which nobody stops with Esc.
    struct Who {
        let guest: String, run: String
        init(_ a: [String: Any]) { guest = a["guest"] as? String ?? ""; run = a["run"] as? String ?? "" }
        var welcome: Bool { (guest.isEmpty || Guests.isWelcome(guest)) && (run.isEmpty || AssistantModel.isCurrent(run)) }
    }

    // Letters can be sent faster than macOS passes them on. Then they wait in line, thousands of them, and his Esc waits
    // behind them: in a long text it was heard four seconds late, and all that was in the line was typed. So only a few are
    // ever under way. (The app's own key monitor sees them go by, in the order in which it sees his.)
    private let passLock = NSLock()
    private var sent = 0, passed = 0, unseen = false
    /// One of Righthand's own keys has gone by.
    func keyPassed() { passLock.withLock { passed += 1 } }
    private func letThemPass(most: Int = 12) {
        if unseen { usleep(1500); return }
        let until = Date().addingTimeInterval(0.4)
        while passLock.withLock({ sent - passed }) > most {
            if Date() > until { unseen = true; return }  // nobody sees them here (a password field, Righthand's own window)
            usleep(1000)
        }
    }

    /// Once he has pressed Esc, not one more letter of it.
    private func stillWelcome(_ who: Who) throws {
        if !who.welcome { throw HandsError(code: 409, message: "the person at the Mac stopped this") }
    }

    /// only: the process this is meant for. A drawing goes on for many seconds, and he may turn to another app meanwhile.
    private func input(_ actions: [[String: Any]], who: Who, only: Int32? = nil) throws -> Int {
        guard AXIsProcessTrusted() else {
            throw HandsError(code: 403, message: "Righthand is not allowed to control the Mac. In System Settings > Privacy & Security > "
                             + "Accessibility, turn on Righthand.")
        }
        guard !actions.isEmpty else { throw HandsError(code: 400, message: "no actions") }
        if let onInput, DispatchQueue.main.sync(execute: onInput) { usleep(120_000) }  // focus is going back to his app
        var done = 0
        for a in actions.prefix(12) {
            try yieldToUser()
            try stillWelcome(who)
            if let only, let front = NSWorkspace.shared.frontmostApplication, front.processIdentifier != only {
                throw HandsError(code: 409, message: "\(front.localizedName ?? "another app") is in front now, so this step was not done")
            }
            // a stroke on a drawing area: the page takes them as fast as they come. (A file or a slider needs the pauses.)
            let quick = a["quick"] as? Bool == true
            switch (a["do"] as? String ?? "").lowercased() {
            case "click":
                let p = try point(a)
                let right = a["right"] as? Bool == true
                let (down, up, button): (CGEventType, CGEventType, CGMouseButton) = right
                    ? (.rightMouseDown, .rightMouseUp, .right) : (.leftMouseDown, .leftMouseUp, .left)
                let flags = try mods(a["mods"] as? String)
                if !quick { glide(to: p) }
                post(CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left))
                usleep(quick ? 9_000 : 10_000)  // a page looks at where the pointer is once a frame
                let presses = a["double"] as? Bool == true ? 2 : max(1, min((a["count"] as? NSNumber)?.intValue ?? 1, 3))
                if Pref.showHands && !quick { overlay.ripple(at: p) }
                for n in 1...presses {
                    for type in [down, up] {
                        let e = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: p, mouseButton: button)
                        e?.setIntegerValueField(.mouseEventClickState, value: Int64(n))
                        e?.flags = flags
                        post(e)
                        if !(type == up && n == presses) { usleep(quick ? 5_000 : 12_000) }  // between events only: nothing waits on the last one
                    }
                }
            case "move":  // hover: menus that open and tooltips that show when the pointer rests on something
                let p = try point(a)
                glide(to: p)
                post(CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left))
                usleep(30_000)
            case "drag":
                // Press at the first point, pass through the others, release at the last: moving a file or a
                // window, selecting text, dragging a slider, drawing a shape or a freehand line on a canvas.
                let raw = (a["points"] as? [[NSNumber]] ?? []).filter { $0.count == 2 }
                guard raw.count >= 2 else { throw HandsError(code: 400, message: "drag needs at least two points") }
                let pts = try raw.prefix(400).map { try point(["x": $0[0], "y": $0[1]]) }
                let flags = try mods(a["mods"] as? String)
                var length = 0.0
                for i in 1..<pts.count { length += hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y) }
                let seconds = max(quick ? 0.03 : 0.08, min((a["seconds"] as? NSNumber)?.doubleValue ?? (0.12 + length / 3500), 5))
                let hold = quick ? 0.006 : max(0.02, min((a["hold"] as? NSNumber)?.doubleValue ?? 0.06, 1.5))
                if !quick { glide(to: pts[0]) }
                post(CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: pts[0], mouseButton: .left))
                usleep(quick ? 5_000 : 20_000)
                if Pref.showHands { overlay.trail(pts) }
                let downEvent = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: pts[0], mouseButton: .left)
                downEvent?.setIntegerValueField(.mouseEventClickState, value: 1); downEvent?.flags = flags
                post(downEvent)
                usleep(UInt32(hold * 1_000_000))  // a file or a window is only picked up after a moment's hold
                let steps = max(pts.count * 2, min(Int(seconds / 0.008), 500))
                var last = pts[0]
                for i in 1...steps {
                    // the point a fraction of the way along the whole line
                    var want = length * Double(i) / Double(steps), q = pts[pts.count - 1]
                    for j in 1..<pts.count {
                        let seg = hypot(pts[j].x - pts[j - 1].x, pts[j].y - pts[j - 1].y)
                        if want <= seg || j == pts.count - 1 {
                            let t = seg > 0 ? min(1, want / seg) : 1
                            q = CGPoint(x: pts[j - 1].x + (pts[j].x - pts[j - 1].x) * t, y: pts[j - 1].y + (pts[j].y - pts[j - 1].y) * t)
                            break
                        }
                        want -= seg
                    }
                    let e = CGEvent(mouseEventSource: source, mouseType: .leftMouseDragged, mouseCursorPosition: q, mouseButton: .left)
                    e?.setIntegerValueField(.mouseEventDeltaX, value: Int64((q.x - last.x).rounded()))
                    e?.setIntegerValueField(.mouseEventDeltaY, value: Int64((q.y - last.y).rounded()))
                    e?.flags = flags
                    post(e)
                    last = q
                    if !who.welcome { break }  // the button comes up below
                    usleep(UInt32(seconds / Double(steps) * 1_000_000))
                }
                usleep(quick ? 9_000 : 25_000)  // the app must see the pointer at rest at the end before the button comes up
                let upEvent = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: pts[pts.count - 1], mouseButton: .left)
                upEvent?.setIntegerValueField(.mouseEventClickState, value: 1); upEvent?.flags = flags
                post(upEvent)
            case "type":
                passLock.withLock { sent = 0; passed = 0 }
                unseen = false
                for ch in a["text"] as? String ?? "" {
                    letThemPass()
                    try stillWelcome(who)
                    try yieldToUser()  // or its letters land where he has just clicked
                    passLock.withLock { sent += 1 }
                    if ch == "\n" { key(36, []) } else {
                        let u = Array(String(ch).utf16)
                        for d in [true, false] {
                            let e = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: d)
                            e?.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u)
                            e?.flags = []
                            post(e)
                        }
                        usleep(2500)
                    }
                }
            case "key":
                for chord in (a["keys"] as? String ?? "").lowercased().split(separator: " ") {
                    try stillWelcome(who)
                    var flags: CGEventFlags = []
                    var code: CGKeyCode?
                    for part in chord.split(separator: "+").map(String.init) {
                        if let m = MODIFIERS[part] { flags.insert(m) } else if let k = KEYCODES[part] { code = k }
                        else { throw HandsError(code: 400, message: "unknown key '\(part)' in '\(chord)'") }
                    }
                    guard let code else { throw HandsError(code: 400, message: "no key in '\(chord)'") }
                    key(code, flags); usleep(60_000)
                }
            case "scroll":
                if a["x"] != nil, a["y"] != nil {
                    post(CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: try point(a), mouseButton: .left))
                    usleep(40_000)
                }
                let n = Int32(max(1, min((a["amount"] as? NSNumber)?.intValue ?? 5, 40)))
                let (dy, dx): (Int32, Int32) = ["up": (n, 0), "down": (-n, 0), "left": (0, n), "right": (0, -n)][a["direction"] as? String ?? "down"] ?? (-n, 0)
                post(CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0))
            case "wait":
                let until = Date().addingTimeInterval(max(0.05, min((a["seconds"] as? NSNumber)?.doubleValue ?? 1, 10)))
                while Date() < until { usleep(UInt32(max(1000, min(until.timeIntervalSinceNow, 0.05) * 1_000_000))); try stillWelcome(who) }
            default:
                throw HandsError(code: 400, message: "unknown action '\(a["do"] ?? "")' (after \(done) done)")
            }
            done += 1
            if done < min(actions.count, 12) { usleep(quick ? 4_000 : 15_000) }
        }
        return done
    }

    private func mods(_ spec: String?) throws -> CGEventFlags {
        var flags: CGEventFlags = []
        for part in (spec ?? "").lowercased().split(whereSeparator: { $0 == "+" || $0 == " " }).map(String.init) {
            guard let m = MODIFIERS[part] else { throw HandsError(code: 400, message: "unknown modifier '\(part)'") }
            flags.insert(m)
        }
        return flags
    }

    /// With "Show the pointer moving" on, the pointer travels to where it will act instead of jumping there, so
    /// he can follow it (about a tenth of a second per move).
    private func glide(to p: CGPoint) {
        guard Pref.smoothPointer, let from = CGEvent(source: nil)?.location else { return }
        let d = hypot(p.x - from.x, p.y - from.y)
        guard d > 40 else { return }
        let steps = max(6, min(Int(d / 40), 18))
        for i in 1..<steps {
            let t = Double(i) / Double(steps), ease = t * t * (3 - 2 * t)
            post(CGEvent(mouseEventSource: source, mouseType: .mouseMoved,
                         mouseCursorPosition: CGPoint(x: from.x + (p.x - from.x) * ease, y: from.y + (p.y - from.y) * ease), mouseButton: .left))
            usleep(7_000)
        }
    }

    private func key(_ code: CGKeyCode, _ flags: CGEventFlags) {
        for d in [true, false] {
            let e = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: d)
            e?.flags = flags
            post(e); usleep(8000)
        }
    }
}
