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
    static let everySeconds = 0.4, saidAgainAfter = 3.0

    private let bundle: String, browser: Bool
    private let file: FileHandle, sound: String
    private let q = DispatchQueue(label: "righthand.callwindow", qos: .utility)
    private var going = true, turn = 0, answered = false, late = 0   // these and all below: on `q` only
    private var known = Known()
    private var lastSaid: Seen?, lastSaidAt = Date.distantPast
    private var framesSeen = 0, named = 0

    /// What one look leaves for the next. Each look gets a copy and gives back its own; one that comes too late is
    /// dropped with all it found, so that two looks never work on the same thing.
    private struct Known {
        var window: SCWindow?, lookedForWindowAt = Date.distantPast
        var good: CGWindowID?, tried = Set<CGWindowID>(), since = Date()  // the window that has shown a speaker; those that have not; since when this one has not
        var labels: [Labelled] = [], labelsAt = Date.distantPast, labelsTook = 0.0
        var asked = 0, tells = false
        var asksFor: (pid: pid_t, before: Bool)?       // the app that was asked to describe its window, and how it was before
        var read: [String: (name: String, at: Date)] = [:]  // names that had to be read from the picture, by where the frame is
        var picture = 0, pictureSince = Date()         // the last picture's checksum, and since when it is the same
    }

    /// Who is shown talking, "?" for somebody whose name could not be read. `guess`: a name was read from the picture
    /// rather than told by the app, so it may be off by a letter. `blind`: the window cannot be seen now, so that nobody
    /// is named; that is not the same as nobody talking.
    private struct Seen: Equatable {
        var names: [String] = [], guess = false, blind = false
        static let nothing = Seen(blind: true)
    }

    /// `bundle` is the program that holds the microphone (often a helper of the app that has the window).
    init?(bundle: String, folder: URL) {
        guard let app = Self.owner(of: bundle) else { return nil }
        self.bundle = app.bundle; browser = app.browser
        sound = folder.appendingPathComponent("system.pcm").path
        let to = folder.appendingPathComponent("who.jsonl")
        FileManager.default.createFile(atPath: to.path, contents: nil)
        guard let f = try? FileHandle(forWritingTo: to) else { return nil }
        file = f
        q.async { self.next() }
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
            if let a = known.asksFor {
                let app = AXUIElementCreateApplication(a.pid)
                AXUIElementSetMessagingTimeout(app, 0.3)
                AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanFalse)
                if !a.before { AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanFalse) }
            }
            log("call window: \(framesSeen) times somebody was shown talking, \(named) with a name\(late > 0 ? "; \(late) looks took too long" : "")")  // counts, never who
        }
    }

    /// One look after the other. An app that is busy may take its time to answer, or a picture may never come: after
    /// four seconds the next look goes ahead without it, and what the late one says no longer counts.
    private func next() {
        q.asyncAfter(deadline: .now() + Self.everySeconds) { [weak self] in
            guard let self, self.going else { return }
            self.turn += 1; self.answered = false
            let turn = self.turn, at = self.at, known = self.known
            Task.detached(priority: .utility) {
                let (seen, after) = await self.look(known)
                self.q.async {
                    guard self.going, self.turn == turn, !self.answered else {
                        if let a = after.asksFor, self.known.asksFor == nil { self.known.asksFor = a }  // still to be put back
                        return
                    }
                    self.answered = true
                    self.known = after
                    if !seen.names.isEmpty { self.framesSeen += 1; if seen.names.contains(where: { $0 != "?" }) { self.named += 1 } }
                    self.say(seen, at: at)
                    self.next()
                }
            }
            self.q.asyncAfter(deadline: .now() + 4) { [weak self] in
                guard let self, self.going, self.turn == turn, !self.answered else { return }
                self.answered = true
                self.late += 1
                self.say(.nothing, at: at)
                self.next()
            }
        }
    }

    /// Seconds of the call so far, by the sound that was recorded: that is the clock the transcript goes by.
    private var at: Double {
        let size = (try? FileManager.default.attributesOfItem(atPath: sound)[.size] as? NSNumber)?.doubleValue ?? 0
        return size / 32000
    }

    private func say(_ seen: Seen, at: Double) {
        if lastSaid == nil, seen.names.isEmpty { return }  // nothing to say yet
        guard seen != lastSaid || Date().timeIntervalSince(lastSaidAt) >= Self.saidAgainAfter else { return }
        lastSaid = seen; lastSaidAt = Date()
        var line: [String: Any] = ["at": (at * 100).rounded() / 100, "speaking": seen.names]
        if seen.guess { line["guess"] = true }
        if seen.blind { line["blind"] = true }
        guard var d = try? JSONSerialization.data(withJSONObject: line) else { return }
        d.append(0x0A)
        try? file.write(contentsOf: d)
    }

    // MARK: one look

    private func look(_ before: Known) async -> (Seen, Known) {
        var k = before
        guard CGPreflightScreenCaptureAccess() else { return (.nothing, k) }  // never ask in the middle of a call
        if k.window == nil || Date().timeIntervalSince(k.lookedForWindowAt) > 5 {
            k.lookedForWindowAt = Date()
            if k.good == nil, let w = k.window, Date().timeIntervalSince(k.since) > 20 { k.tried.insert(w.windowID); if k.tried.count > 6 { k.tried = [] } }
            let before = k.window?.windowID
            k.window = await findWindow(good: k.good, not: k.tried)
            if k.window?.windowID != before { k.since = Date() }
        }
        // where it is now and what it shows now: he may have moved it, or gone to another tab
        guard let window = k.window, let now = Self.facts(window.windowID), now.onScreen, !browser || Self.isCall(now.title) else {
            k.window = nil
            return (.nothing, k)
        }
        // one pixel for each point of the window, or fewer for a very large one
        let scale = min(1, 1700 / max(now.frame.width, 1))
        guard let image = await Self.picture(of: window, now.frame.size, scale), let pixels = Pixels(image) else { k.window = nil; return (.nothing, k) }
        if browser, !Self.isCall(Self.facts(window.windowID)?.title ?? "") { return (.nothing, k) }  // he went to another tab meanwhile
        // Browsers stop drawing a window that is covered or put away, and whoever had the frame then would have it for the
        // rest of the call. A picture that does not change at all for three seconds counts as not seen.
        let sum = pixels.checksum
        if sum != k.picture { k.picture = sum; k.pictureSince = Date() }
        if Date().timeIntervalSince(k.pictureSince) > 3 { return (.nothing, k) }

        let frames = SpeakerFrame.find(pixels).prefix(12)
        // browsers begin to describe a page only when they are first asked; the text of any other window is not read before
        // somebody is shown talking in it
        if k.asked == 0, browser || !frames.isEmpty { relabel(&k, window, now.frame) }
        if frames.isEmpty { return (k.good == nil ? .nothing : Seen(), k) }
        let places = frames.map { CGRect(x: $0.minX / scale + now.frame.minX, y: $0.minY / scale + now.frame.minY, width: $0.width / scale, height: $0.height / scale) }

        // A name that was read a while ago may be somebody else's by now: people change places, or the frame stays where it
        // is and another person is shown in it. So each name is checked where it stands, which costs a fraction of a
        // millisecond, and all are read again when one has changed.
        func names() -> [String?] { places.map { p in TileName.pick(k.labels, in: p).flatMap { $0.label.isStill(in: p) ? $0.name : nil } } }
        var told = names()
        let age = Date().timeIntervalSince(k.labelsAt)
        if told.contains(where: { $0 == nil }) || age > 3 {
            // not more than about a tenth of the time, whatever a large page takes
            guard age > max(0.3, 8 * k.labelsTook) else { return told.contains { $0 == nil } ? (.nothing, k) : (Seen(names: Self.each(told)), k) }
            relabel(&k, window, now.frame)
            told = names()
            if told.contains(where: { $0 == nil }), k.asksFor == nil { k.asksFor = Self.askToDescribe(window) }
        }
        if told.contains(where: { $0 != nil }) { k.tells = true; k.good = window.windowID }
        var seen = Seen(names: Self.each(told))
        // An app that never told a name, though it was asked a few times, does not describe its window: read the picture.
        // Many frames at once are not people talking but boxes on a slide.
        if !k.tells, k.asked >= 3, frames.count <= 3 {
            seen.names = []; seen.guess = true
            for f in frames { seen.names.append(await inPicture(&k, f, of: window, now.frame.size, scale: scale) ?? "?") }
            seen.names = Array(Set(seen.names)).sorted()
        }
        return (seen, k)
    }

    private static func each(_ names: [String?]) -> [String] { Array(Set(names.map { $0 ?? "?" })).sorted() }

    private static func picture(of window: SCWindow, _ size: CGSize, _ scale: Double) async -> CGImage? {
        let cfg = SCStreamConfiguration()
        cfg.width = Int(size.width * scale); cfg.height = Int(size.height * scale)
        cfg.showsCursor = false; cfg.ignoreShadowsSingleWindow = true
        return try? await SCScreenshotManager.captureImage(contentFilter: SCContentFilter(desktopIndependentWindow: window), configuration: cfg)
    }

    private static func facts(_ id: CGWindowID) -> (title: String, frame: CGRect, onScreen: Bool)? {
        guard let w = (CGWindowListCopyWindowInfo([.optionIncludingWindow], id) as? [[String: Any]])?.first,
              let b = w[kCGWindowBounds as String] as? NSDictionary, let f = CGRect(dictionaryRepresentation: b as CFDictionary) else { return nil }
        return (w[kCGWindowName as String] as? String ?? "", f, w[kCGWindowIsOnscreen as String] as? Bool == true)
    }

    // MARK: which window

    /// Of a browser only the windows that show a call may be looked at: the others are none of this program's business.
    /// It goes by how these pages name themselves; a mail about a "Zoom invoice" is not one.
    static func isCall(_ title: String) -> Bool {
        title.range(of: #"^(\(\d+\) )?(Meet( [-–—:]|$)|Google Meet|Zoom Meeting|Zoom Webinar|Whereby|Jitsi Meet|Webex)|\| Jitsi Meet|\| Microsoft Teams( [-–—] [^|]{0,40})?$"#, options: .regularExpression) != nil
    }

    private func findWindow(good: CGWindowID?, not tried: Set<CGWindowID>) async -> SCWindow? {
        guard let content = try? await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true) else { return nil }
        let mine = content.windows.filter {
            $0.owningApplication?.bundleIdentifier == bundle && $0.windowLayer == 0 && $0.frame.width >= 280 && $0.frame.height >= 180
        }
        // Teams and Slack keep their main window beside the call's. It has no frames, but plenty that is private.
        func rank(_ w: SCWindow) -> Double {
            let title = w.title ?? "", size = Double(w.frame.width * w.frame.height)
            if browser { return Self.isCall(title) ? size : 0 }
            if bundle.hasPrefix("com.tinyspeck") { return title.localizedCaseInsensitiveContains("huddle") ? size : 0 }
            // "Zoom Meeting" before "Zoom Workplace", however large that is
            if bundle.hasPrefix("us.zoom") { return Self.isCall(title) ? size : 0 }
            let main = ["Chat", "Calendar", "Activity", "Teams", "Calls", "Files", "OneDrive", "Copilot"].contains { title.hasPrefix($0 + " |") }
            return title.isEmpty || main ? size / 1e6 : size
        }
        // In another language the main window cannot be told by its title. So one that has shown nobody talking for a while
        // makes room for the next, and one that has shown somebody is kept.
        let all = mine.filter { rank($0) > 0 }.sorted { rank($0) > rank($1) }
        if let good, let w = all.first(where: { $0.windowID == good }) { return w }
        return all.first { !tried.contains($0.windowID) } ?? all.first
    }

    // MARK: the names in it

    private func relabel(_ k: inout Known, _ window: SCWindow, _ frame: CGRect) {
        let began = Date()
        k.asked += 1
        k.labels = Self.labels(of: window, at: frame)
        k.labelsAt = Date(); k.labelsTook = k.labelsAt.timeIntervalSince(began)
    }

    private static func labels(of window: SCWindow, at frame: CGRect) -> [Labelled] {
        guard AXIsProcessTrusted(), let pid = window.owningApplication?.processID else { return [] }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.3)
        var v: AnyObject?
        guard AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &v) == .success, let all = v as? [AXUIElement] else { return [] }
        for w in all {
            AXUIElementSetMessagingTimeout(w, 0.3)
            if let r = Labelled.place(of: w), abs(r.minX - frame.minX) < 4, abs(r.minY - frame.minY) < 4, abs(r.width - frame.width) < 4 { return TileName.read(w) }
        }
        return []
    }

    /// Electron apps, browsers and Teams describe a page only for those who ask. Teams answers to the second name only: 2
    /// labels without it, 473 with it. An app that had it on already keeps it on afterwards.
    private static func askToDescribe(_ window: SCWindow) -> (pid: pid_t, before: Bool)? {
        guard AXIsProcessTrusted(), let pid = window.owningApplication?.processID else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.3)
        var on: AnyObject?
        AXUIElementCopyAttributeValue(app, "AXEnhancedUserInterface" as CFString, &on)
        AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        return (pid, (on as? Bool) == true)
    }

    // MARK: apps that do not describe themselves

    /// Text recognition: the first time, the Mac loads what it needs for this, for up to half a minute. Nothing waits
    /// for that. One for the whole app.
    private enum Reading { case cold, loading, ready }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var reading = Reading.cold

    /// The Mac reads the lower part of the tile, where the name is written.
    private func inPicture(_ k: inout Known, _ frame: CGRect, of window: SCWindow, _ size: CGSize, scale: Double) async -> String? {
        let key = "\(Int(frame.midX / 12)),\(Int(frame.midY / 12)),\(Int(frame.width / 24))"
        if let known = k.read[key], Date().timeIntervalSince(known.at) < 1.5 { return known.name.isEmpty ? nil : known.name }
        // taken again, twice as sharp: at one pixel a point "Priya" is easily read as "Priva"
        let sharp = 2 / scale
        let strip = CGRect(x: (frame.minX + 4) * sharp, y: (frame.minY + frame.height * 0.6) * sharp, width: (frame.width - 8) * sharp, height: (frame.height * 0.4 - 4) * sharp)
        guard let image = await Self.picture(of: window, size, 2), let part = image.cropping(to: strip) else { return nil }
        let state = Self.lock.withLock { () -> Reading in
            defer { if Self.reading == .cold { Self.reading = .loading } }
            return Self.reading
        }
        guard state == .ready else {
            if state == .cold { DispatchQueue.global(qos: .utility).async { _ = Self.words(part); Self.lock.withLock { Self.reading = .ready } } }
            return nil
        }
        let who = Self.words(part).lazy.compactMap { TileName.name($0) }.first
        if k.read.count > 200 { k.read = [:] }  // tiles that move about for hours
        k.read[key] = (who ?? "", Date())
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
