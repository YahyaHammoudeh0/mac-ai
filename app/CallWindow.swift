import AppKit
import ApplicationServices
import ScreenCaptureKit
import Vision

// Who is talking, read from the window of the call. Teams, Meet, Zoom and the others mix everybody into one sound, but
// they all draw a coloured frame around whoever is speaking. So, a few times a second while a call is recorded: take a
// picture of the call's window (of that window only, also when others cover it), look for such a frame, and read the name
// inside it. The picture is looked at in memory and dropped. What is kept is a line in the meeting's folder, such as
// {"at": 12.4, "speaking": ["Priya Nair"]}; asr/onscreen.py cleans the names and puts them into the transcript.

// MARK: - watching

final class CallWindow {
    /// Which windows may be looked at, by the app that uses the microphone. Of a browser only the ones that show a call:
    /// its other windows are none of this program's business.
    private static let callPages = ["Meet -", "Meet –", "Google Meet", "Microsoft Teams", "Zoom", "Whereby", "Jitsi", "Webex", "Huddle", "Discord"]
    static let everySeconds = 0.4, saidAgainAfter = 3.0

    private let bundle: String, browser: Bool
    private let file: FileHandle, sound: String
    private let q = DispatchQueue(label: "righthand.callwindow", qos: .utility)
    private var going = true, turn = 0, answered = false, late = 0
    private var window: SCWindow?, lookedForWindowAt = Date.distantPast
    private var asked = 0, tells = false
    private var asksFor: (pid: pid_t, before: Bool)?  // the app that was asked to describe its window, and how it was before
    private var labels: [Labelled] = [], labelsAt = Date.distantPast, labelsFor: Set<String> = []
    private var lastSaid: Seen?, lastSaidAt = Date.distantPast
    private var read: [String: (name: String, at: Date)] = [:]  // names that had to be read from the picture, by where the frame is
    private enum Reading { case cold, loading, ready }
    private var reading = Reading.cold
    private(set) var framesSeen = 0, named = 0

    /// `bundle` is the program that holds the microphone (often a helper of the app that has the window).
    init?(bundle: String, folder: URL) {
        guard let app = Self.owner(of: bundle) else { return nil }
        self.bundle = app.bundle; browser = app.browser
        sound = folder.appendingPathComponent("system.pcm").path
        let to = folder.appendingPathComponent("who.jsonl")
        FileManager.default.createFile(atPath: to.path, contents: nil)
        guard let f = try? FileHandle(forWritingTo: to) else { return nil }
        file = f
        next()
    }

    static func owner(of bundle: String) -> (bundle: String, browser: Bool)? {
        if let b = BROWSERS.keys.first(where: { bundle == $0 || bundle.hasPrefix($0 + ".") }) { return (b, true) }
        if bundle.hasPrefix("com.apple.WebKit") { return ("com.apple.Safari", true) }
        let apps = ["com.microsoft.teams2", "com.microsoft.teams", "us.zoom.xos", "com.tinyspeck.slackmacgap", "com.hnc.Discord",
                    "com.cisco.webexmeetingsapp", "com.webex.meetingmanager", "net.whatsapp.WhatsApp", "ru.keepcoder.Telegram"]
        return apps.first { bundle == $0 || bundle.hasPrefix($0 + ".") }.map { ($0, false) }
    }

    func stop() {
        q.sync {
            going = false
            say(Seen(), at: at)
            try? file.close()
        }
        if let a = asksFor {
            let app = AXUIElementCreateApplication(a.pid)
            AXUIElementSetMessagingTimeout(app, 0.3)
            AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanFalse)
            if !a.before { AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanFalse) }
        }
        log("call window: \(framesSeen) times somebody was shown talking, \(named) with a name\(late > 0 ? "; \(late) looks took too long" : "")")  // counts, never who
    }

    /// One look after the other. An app that is busy may take its time to answer, or a picture may never come: after
    /// four seconds the next look goes ahead without it, and what the late one says no longer counts.
    private func next() {
        q.asyncAfter(deadline: .now() + Self.everySeconds) { [weak self] in
            guard let self, self.going else { return }
            self.turn += 1; self.answered = false
            let turn = self.turn, at = self.at
            Task.detached(priority: .utility) {
                let found = await self.look()
                self.q.async {
                    guard self.going, self.turn == turn, !self.answered else { return }
                    self.answered = true
                    if let found { self.say(found, at: at) }
                    self.next()
                }
            }
            self.q.asyncAfter(deadline: .now() + 4) { [weak self] in
                guard let self, self.going, self.turn == turn, !self.answered else { return }
                self.answered = true
                self.late += 1
                self.next()
            }
        }
    }

    /// Seconds of the call so far, by the sound that was recorded: that is the clock the transcript goes by.
    private var at: Double {
        let size = (try? FileManager.default.attributesOfItem(atPath: sound)[.size] as? NSNumber)?.doubleValue ?? 0
        return size / 32000
    }

    /// Who is shown talking, "?" for somebody whose name could not be read. `guess`: a name was read from the picture
    /// rather than told by the app, so it may be off by a letter.
    private struct Seen: Equatable { var names: [String] = []; var guess = false }

    private func say(_ seen: Seen, at: Double) {
        guard seen != lastSaid || Date().timeIntervalSince(lastSaidAt) >= Self.saidAgainAfter else { return }
        lastSaid = seen; lastSaidAt = Date()
        var line: [String: Any] = ["at": (at * 100).rounded() / 100, "speaking": seen.names]
        if seen.guess { line["guess"] = true }
        guard var d = try? JSONSerialization.data(withJSONObject: line) else { return }
        d.append(0x0A)
        try? file.write(contentsOf: d)
    }

    /// Who is shown talking now; nil if the window cannot be seen.
    private func look() async -> Seen? {
        guard CGPreflightScreenCaptureAccess() else { return nil }  // never ask in the middle of a call
        if window == nil || Date().timeIntervalSince(lookedForWindowAt) > 5 {
            lookedForWindowAt = Date()
            window = await findWindow()
        }
        guard let window else { return nil }
        // one pixel for each point of the window, or fewer for a very large one
        let scale = min(1, 1700 / max(window.frame.width, 1))
        let cfg = SCStreamConfiguration()
        cfg.width = Int(window.frame.width * scale); cfg.height = Int(window.frame.height * scale)
        cfg.showsCursor = false; cfg.ignoreShadowsSingleWindow = true
        guard let image = try? await SCScreenshotManager.captureImage(contentFilter: SCContentFilter(desktopIndependentWindow: window), configuration: cfg),
              let pixels = Pixels(image) else { self.window = nil; return nil }
        let frames = SpeakerFrame.find(pixels).prefix(12)
        if asked == 0 { relabel(window) }  // browsers begin to describe a page only when they are first asked
        if frames.isEmpty { return Seen() }
        framesSeen += 1
        // Tiles change places, so a label read a while ago may be somebody else's by now: whenever another frame is lit,
        // and every few seconds in any case, they are read again.
        let places = Set(frames.map(Self.place))
        let age = Date().timeIntervalSince(labelsAt)
        if age > 3 || (age > 0.8 && places != labelsFor) {
            labelsFor = places; relabel(window)
        } else if places != labelsFor {
            return nil  // too soon to ask again: say nothing rather than a name that may be wrong
        }
        var seen = Seen()
        for f in frames {
            let onScreen = CGRect(x: f.minX / scale + window.frame.minX, y: f.minY / scale + window.frame.minY, width: f.width / scale, height: f.height / scale)
            if let told = TileName.pick(labels, in: onScreen) { seen.names.append(told); tells = true }
            // An app that never told a name, though it was asked a few times, does not describe its window: read the picture.
            else if !tells, asked >= 3, let read = await inPicture(f, of: window, scale: scale) { seen.names.append(read); seen.guess = true }
            else { seen.names.append("?") }
        }
        if seen.names.contains(where: { $0 != "?" }) { named += 1 }
        seen.names = Array(Set(seen.names)).sorted()
        return seen
    }

    private static func place(_ f: CGRect) -> String { "\(Int(f.midX / 12)),\(Int(f.midY / 12)),\(Int(f.width / 24))" }

    private func findWindow() async -> SCWindow? {
        guard let content = try? await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: false) else { return nil }
        let mine = content.windows.filter {
            $0.owningApplication?.bundleIdentifier == bundle && $0.windowLayer == 0 && $0.frame.width >= 280 && $0.frame.height >= 180
                && ($0.isOnScreen || !($0.title ?? "").isEmpty)  // apps keep windows that nobody ever sees
                && (!browser || Self.isCall($0.title ?? ""))
        }
        // The one on screen and the largest; Teams keeps its main window ("Chat | ...", "Calendar | ...") beside the call's.
        func rank(_ w: SCWindow) -> Double {
            let title = w.title ?? "", main = ["Chat", "Calendar", "Activity", "Teams", "Calls", "Files", "OneDrive"].contains { title.hasPrefix($0 + " |") }
            return Double(w.frame.width * w.frame.height) * (w.isOnScreen ? 10 : 1) * (main ? 0.01 : 1)
        }
        return mine.max { rank($0) < rank($1) }
    }

    static func isCall(_ title: String) -> Bool { callPages.contains { title.contains($0) } || title.hasPrefix("Meet ") }

    private func relabel(_ window: SCWindow) { asked += 1; labelsAt = Date(); labels = readLabels(window) }

    private func readLabels(_ window: SCWindow) -> [Labelled] {
        guard AXIsProcessTrusted(), let pid = window.owningApplication?.processID else { return [] }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.3)
        var v: AnyObject?
        guard AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &v) == .success, let all = v as? [AXUIElement] else { return [] }
        for w in all {
            AXUIElementSetMessagingTimeout(w, 0.3)
            var p: AnyObject?, s: AnyObject?
            guard AXUIElementCopyAttributeValue(w, kAXPositionAttribute as CFString, &p) == .success, AXUIElementCopyAttributeValue(w, kAXSizeAttribute as CFString, &s) == .success,
                  let p, let s else { continue }
            var pos = CGPoint.zero, size = CGSize.zero
            AXValueGetValue(p as! AXValue, .cgPoint, &pos); AXValueGetValue(s as! AXValue, .cgSize, &size)
            if abs(pos.x - window.frame.minX) < 4, abs(pos.y - window.frame.minY) < 4, abs(size.width - window.frame.width) < 4 {
                let told = TileName.read(w)
                if told.count < 12, asksFor == nil {
                    // Electron apps and Teams describe a page only for those who ask; Teams answers to the second name only
                    // (2 labels without it, 473 with it). An app that had it on already keeps it on afterwards.
                    var on: AnyObject?
                    AXUIElementCopyAttributeValue(app, "AXEnhancedUserInterface" as CFString, &on)
                    asksFor = (pid, (on as? Bool) == true)
                    AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
                    AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
                }
                return told
            }
        }
        return []
    }

    /// For apps that do not describe themselves: the Mac reads the lower part of the tile, where the name is written.
    private func inPicture(_ frame: CGRect, of window: SCWindow, scale: Double) async -> String? {
        let key = Self.place(frame)
        if let known = read[key], Date().timeIntervalSince(known.at) < 3 { return known.name.isEmpty ? nil : known.name }
        // taken again, twice as sharp: at one pixel a point "Priya" is easily read as "Priva"
        let cfg = SCStreamConfiguration(), sharp = 2 / scale
        cfg.width = Int(window.frame.width * 2); cfg.height = Int(window.frame.height * 2)
        cfg.showsCursor = false; cfg.ignoreShadowsSingleWindow = true
        let strip = CGRect(x: (frame.minX + 4) * sharp, y: (frame.minY + frame.height * 0.6) * sharp, width: (frame.width - 8) * sharp, height: (frame.height * 0.4 - 4) * sharp)
        guard let image = try? await SCScreenshotManager.captureImage(contentFilter: SCContentFilter(desktopIndependentWindow: window), configuration: cfg),
              let part = image.cropping(to: strip) else { return nil }
        // The first time, the Mac loads what it needs for this, for up to half a minute. Nothing waits for that.
        guard reading == .ready else {
            if reading == .cold {
                reading = .loading
                DispatchQueue.global(qos: .utility).async { [weak self] in _ = Self.words(part); self?.reading = .ready }
            }
            return nil
        }
        let who = Self.words(part).lazy.compactMap(TileName.name).first
        if read.count > 200 { read = [:] }  // tiles that move about for hours
        read[key] = (who ?? "", Date())
        return who
    }

    /// The lines of text in a picture, lowest first.
    private static func words(_ image: CGImage) -> [String] {
        let ask = VNRecognizeTextRequest()
        ask.recognitionLevel = .accurate; ask.usesLanguageCorrection = false
        ask.automaticallyDetectsLanguage = true  // without it an Arabic name comes out as Latin letters
        try? VNImageRequestHandler(cgImage: image, options: [:]).perform([ask])
        return (ask.results ?? []).filter { ($0.topCandidates(1).first?.confidence ?? 0) > 0.5 }
            .sorted { $0.boundingBox.minY < $1.boundingBox.minY }.compactMap { $0.topCandidates(1).first?.string }
    }
}
