// Subtitles for whatever this Mac plays: a strip near the lower edge of the screen, two rows at most, with what is said
// or with that in English or Arabic. The speech service finds the lines (asr/subtitles.py); here the Mac's sound is sent
// to it and its lines are shown, at a pace that can be read. A row that is on screen never changes: it moves up, and goes.
//
// The sound goes from memory to the service on this Mac and is kept nowhere. While a call is being recorded here, none is
// sent: the service has that call's captions already.

import AppKit
import AVFoundation
import CoreAudio
import SwiftUI

enum SubtitleLanguage: String, CaseIterable {
    case said = "original", english = "en", arabic = "ar"
    var title: String { ["original": "As It Is Said", "en": "In English", "ar": "In Arabic"][rawValue]! }
    var short: String { ["original": "As said", "en": "English", "ar": "العربية"][rawValue]! }
    var code: String { self == .said ? "" : rawValue }   // what the service calls it
}

// MARK: - The Mac's sound, in memory only

/// What the Mac plays, through the same tap as recorded calls (SystemAudio), into memory instead of a file.
final class PlayedSound {
    private static let most = 30 * 32000            // half a minute; the service does not want more either
    private var tap: SystemAudio?
    private var pipe: Pipe?
    private var got = Data()
    private let lock = NSLock()
    private(set) var silentSince = Date()           // not one sound since: nothing plays, or macOS lets nothing through
    var running: Bool { tap != nil }

    func start(failed: @escaping () -> Void) {
        guard tap == nil else { return }
        let p = Pipe(), t = SystemAudio()
        p.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if d.isEmpty { h.readabilityHandler = nil; return }  // the tap has closed its end
            guard let self else { return }
            self.lock.lock(); defer { self.lock.unlock() }
            self.got.append(d)
            if self.got.count > Self.most { self.got = Data(self.got.suffix(Self.most)) }
            if d.contains(where: { $0 != 0 }) { self.silentSince = Date() }
        }
        silentSince = Date()
        tap = t; pipe = p
        t.start(SoundFile(p.fileHandleForWriting, fills: false)) { [weak self] ok in
            guard !ok, let self, self.tap === t else { return }
            self.stop(); failed()
        }
    }

    /// What has come since it was last asked.
    func take() -> Data {
        lock.lock(); defer { lock.unlock() }
        let d = got.prefix(got.count & ~1)
        got = Data(got.suffix(got.count - d.count))
        return Data(d)
    }

    func stop() {
        tap?.stop()                                  // closes the writing end first: writing to a closed pipe ends a program
        tap = nil; pipe = nil
        lock.lock(); got = Data(); lock.unlock()
    }
}

// MARK: - Rows

struct SubtitleLine: Decodable, Equatable { let id: Int; let text: String; let who: String }

struct SubtitleRow: Identifiable, Equatable {
    let id: String, who: String, text: String, rtl: Bool

    /// One paragraph in its own direction. macOS goes by the first letter, which in an Arabic row may be of an English word:
    /// an invisible mark in front settles it.
    var mark: String { rtl ? "\u{200F}" : "\u{200E}" }
}

/// Breaks a line into rows no wider than the strip: as few as will do, and those about equally long, so that no single word
/// is left over on the last.
func subtitleRows(_ text: String, width: CGFloat, lead: CGFloat = 0, measure: (String) -> CGFloat) -> [String] {
    let words = text.split(whereSeparator: \.isWhitespace).map(String.init), space = measure(" ")
    let wide = words.map(measure)
    func fill(_ limit: CGFloat) -> [Range<Int>] {
        var out: [Range<Int>] = [], from = 0, used = lead
        for i in words.indices {
            let more = (i > from ? space : 0) + wide[i]
            if i > from, used + more > limit { out.append(from..<i); from = i; used = wide[i] } else { used += more }
        }
        if from < words.count { out.append(from..<words.count) }
        return out
    }
    var best = fill(width)
    if best.count > 1 {
        var low = width * 0.3, high = width
        while high - low > 4 {
            let mid = (low + high) / 2, rows = fill(mid)
            if rows.count == best.count { best = rows; high = mid } else { low = mid }
        }
    }
    return best.map { words[$0].joined(separator: " ") }
}

final class SubtitlesModel: ObservableObject {
    static let sizes: [CGFloat] = [18, 22, 26, 31, 37, 44, 52]
    @Published private(set) var rows: [SubtitleRow] = []
    @Published var hint = ""                          // what to know, in place of words: that it listens, or why it cannot
    @Published var hover = false
    @Published var language = SubtitleLanguage.said
    @Published var size: CGFloat { didSet { UserDefaults.standard.set(Double(size), forKey: "subtitlesSize"); again() } }
    @Published var width: CGFloat { didSet { again() } }

    private var shown: [SubtitleLine] = []            // the last two, to set them anew when the strip changes size
    private var waiting: [[SubtitleRow]] = []         // one or two rows at a time
    private var free = Date.distantPast, gone = Date.distantPast, hintGone = Date.distantPast
    private var speaker = ""

    init() {
        let s = UserDefaults.standard.double(forKey: "subtitlesSize"), w = UserDefaults.standard.double(forKey: "subtitlesWidth")
        size = s > 0 ? s : 26
        width = w > 0 ? w : 860
    }

    static let edge: CGFloat = 20
    static func font(_ size: CGFloat) -> NSFont { .systemFont(ofSize: size, weight: .semibold) }
    static func rowHeight(_ size: CGFloat) -> CGFloat { (size * 1.38).rounded(.up) }

    private func set(_ line: SubtitleLine) -> [SubtitleRow] {
        let font = Self.font(size), rtl = readsRightToLeft(line.text)
        let measure = { (s: String) -> CGFloat in (s as NSString).size(withAttributes: [.font: font]).width }
        let lead = line.who.isEmpty ? 0 : measure(line.who + ": ")
        return subtitleRows(line.text, width: width - 2 * Self.edge - 6, lead: lead, measure: measure).enumerated().map { n, text in
            SubtitleRow(id: "\(line.id).\(n)", who: n == 0 ? line.who : "", text: text, rtl: rtl)
        }
    }

    /// A finished line. Who says it is written in front when it is somebody else than before.
    func add(_ line: SubtitleLine) {
        let who = line.who == speaker ? "" : line.who.isEmpty ? "Others" : line.who  // as in the transcript, where the call window showed no name
        speaker = line.who
        let line = SubtitleLine(id: line.id, text: line.text, who: who), rows = set(line)
        shown = Array((shown + [line]).suffix(2))
        waiting += stride(from: 0, to: rows.count, by: 2).map { Array(rows[$0..<min($0 + 2, rows.count)]) }
        turn()
    }

    /// Called several times a second: shows what waits once the rows before it could be read, and clears the strip when
    /// nothing has been said for a while.
    func turn(_ now: Date = Date()) {
        if !hint.isEmpty, now > hintGone { hint = "" }
        if !waiting.isEmpty, now >= free {
            let next = waiting.removeFirst(), letters = Double(next.map(\.text.count).reduce(0, +))
            hint = ""
            rows = Array((rows + next).suffix(2))
            free = now.addingTimeInterval(max(0.7, letters / 24) * (waiting.count > 2 ? 0.6 : 1))  // behind: a little faster
            gone = now.addingTimeInterval(8)
        } else if waiting.isEmpty, !rows.isEmpty, now > gone, !hover { rows = []; shown = []; speaker = "" }
    }

    func tell(_ words: String, seconds: Double = 5) {
        guard !words.isEmpty else { return }
        if hint != words { hint = words }
        hintGone = Date().addingTimeInterval(seconds)
    }

    /// Why it is not as he asked: that comes before the next words.
    func explain(_ why: String) {
        guard !why.isEmpty else { return }
        rows = []; free = Date().addingTimeInterval(4)
        tell(why, seconds: 9)
    }

    func clear() { rows = []; shown = []; waiting = []; hint = ""; speaker = ""; free = .distantPast }

    /// The strip has another width or size of text: the same words, set again.
    private func again() {
        guard !rows.isEmpty else { return }
        rows = Array(shown.flatMap(set).suffix(2))
    }

    var smaller: CGFloat? { Self.sizes.last { $0 < size - 0.5 } }
    var larger: CGFloat? { Self.sizes.first { $0 > size + 0.5 } }
}

// MARK: - The strip

private let INK = Color(red: 0x0E / 255, green: 0x11 / 255, blue: 0x14 / 255)
private let PAPER = Color(red: 0xF5 / 255, green: 0xF1 / 255, blue: 0xE9 / 255)
private let YELLOW = Color(red: 1, green: 0xD1 / 255, blue: 0x1A / 255)

struct SubtitlesView: View {
    @ObservedObject var m: SubtitlesModel
    var onLanguage: (SubtitleLanguage) -> Void = { _ in }
    var onSize: (CGFloat) -> Void = { _ in }
    var onClose: () -> Void = {}
    var onWidth: (CGFloat) -> Void = { _ in }         // by how much an edge was pulled outwards

    static let controls: CGFloat = 34
    static func height(_ size: CGFloat) -> CGFloat { controls + 2 * SubtitlesModel.rowHeight(size) + 18 }

    var body: some View {
        VStack(spacing: 0) {
            Group { if m.hover { bar } else { Color.clear } }.frame(height: Self.controls)
            Spacer(minLength: 0)
            words.onHover { if $0 { m.hover = true } }  // Subtitles.tick sees when the pointer has left
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background { if m.hover { RoundedRectangle(cornerRadius: 14, style: .continuous).fill(INK.opacity(0.8)) } }
        .overlay {
            if m.hover {
                HStack { Edge { onWidth(-$0) }.frame(width: 14); Spacer(); Edge { onWidth($0) }.frame(width: 14) }
                    .padding(.top, Self.controls)
            }
        }
        .environment(\.colorScheme, .dark)
        .environment(\.layoutDirection, .leftToRight)
    }

    @ViewBuilder private var words: some View {
        if !m.rows.isEmpty {
            VStack(spacing: 0) {
                ForEach(m.rows) { r in
                    (Text(r.mark + (r.who.isEmpty ? "" : r.who + ": ")).foregroundColor(YELLOW) + Text(r.text).foregroundColor(PAPER))
                        .font(Font(SubtitlesModel.font(m.size))).lineLimit(1).minimumScaleFactor(0.5)
                        .frame(height: SubtitlesModel.rowHeight(m.size))
                }
            }
            .padding(.horizontal, SubtitlesModel.edge).padding(.vertical, 9)
            .background(INK.opacity(0.92), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        } else if !m.hint.isEmpty {
            Text(m.hint).font(.system(size: 14, weight: .medium)).foregroundStyle(PAPER.opacity(0.85)).multilineTextAlignment(.center)
                .lineLimit(3).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16).padding(.vertical, 9)
                .background(INK.opacity(0.92), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }

    private var bar: some View {
        HStack(spacing: 14) {
            ForEach(SubtitleLanguage.allCases, id: \.self) { l in
                Button { onLanguage(l) } label: {
                    Text(l.short).font(.system(size: 12.5, weight: l == m.language ? .bold : .medium))
                        .foregroundStyle(l == m.language ? YELLOW : PAPER.opacity(0.8)).contentShape(Rectangle())
                }
                .help(l.title).accessibilityAddTraits(l == m.language ? .isSelected : [])
            }
            Spacer()
            button("textformat.size.smaller", "Smaller text", m.smaller == nil) { m.smaller.map(onSize) }
            button("textformat.size.larger", "Larger text", m.larger == nil) { m.larger.map(onSize) }
            button("xmark", "Turn subtitles off", false, onClose)
        }
        .buttonStyle(.plain).padding(.horizontal, 16)
    }

    private func button(_ symbol: String, _ help: String, _ off: Bool, _ action: @escaping () -> Void) -> some View {
        Button(action: action) { Image(systemName: symbol).font(.system(size: 13, weight: .medium)).frame(width: 22, height: 22).contentShape(Rectangle()) }
            .foregroundStyle(PAPER.opacity(off ? 0.3 : 0.8)).disabled(off).help(help).accessibilityLabel(help)
    }
}

/// An end of the strip, to pull. An AppKit view, because in a window that is moved by its background SwiftUI's own drags
/// move the window.
private struct Edge: NSViewRepresentable {
    let pulled: (CGFloat) -> Void
    init(_ pulled: @escaping (CGFloat) -> Void) { self.pulled = pulled }
    func makeNSView(context: Context) -> Handle { Handle() }
    func updateNSView(_ v: Handle, context: Context) { v.pulled = pulled }

    final class Handle: NSView {
        var pulled: (CGFloat) -> Void = { _ in }
        private var at: CGFloat = 0
        override var mouseDownCanMoveWindow: Bool { false }
        override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
        override func resetCursorRects() { addCursorRect(bounds, cursor: .resizeLeftRight) }
        private func x(_ e: NSEvent) -> CGFloat { window.map { $0.convertPoint(toScreen: e.locationInWindow).x } ?? 0 }
        override func mouseDown(with e: NSEvent) { at = x(e) }
        override func mouseDragged(with e: NSEvent) { let now = x(e); pulled(now - at); at = now }
        override func draw(_ r: NSRect) {
            NSColor(white: 1, alpha: 0.55).setFill()
            NSBezierPath(roundedRect: NSRect(x: bounds.midX - 1.5, y: bounds.midY - 13, width: 3, height: 26), xRadius: 1.5, yRadius: 1.5).fill()
        }
    }
}

// MARK: - On and off

final class Subtitles: NSObject {
    let model = SubtitlesModel()
    private(set) var on = false
    var inCall: () -> Bool = { false }                // a call is being recorded on this Mac: its captions are used
    private let sound = PlayedSound()
    private var timer: Timer?
    private var asking = false, fresh = true, last = 0, failed = 0, note = ""
    private var moving = false
    private lazy var panel = makePanel()

    // MARK: what he can ask for

    /// "en", "ar", "original" or "off": from the menu, the strip, the assistant's tool, or bin/righthand-post app.righthand.subtitles.
    func set(_ word: String?) {
        if let l = SubtitleLanguage(rawValue: word ?? "") { show(l) } else if word == "off" { stop() }
    }

    func show(_ l: SubtitleLanguage) {
        model.language = l
        note = ""
        if !on {
            on = true; fresh = true; last = 0; failed = 0
            log("subtitles on (\(l.rawValue))")
            NotificationCenter.default.addObserver(self, selector: #selector(place), name: NSApplication.didChangeScreenParametersNotification, object: nil)
            NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(listenAgain), name: NSWorkspace.didWakeNotification, object: nil)
            watchOutput(true)
            timer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in self?.tick() }
        }
        model.tell(["original": "Subtitles are on", "en": "Subtitles are on, in English", "ar": "Subtitles are on, in Arabic"][l.rawValue]!, seconds: 4)
        place(); panel.orderFrontRegardless()
        tick()
    }

    func stop() {
        guard on else { return }
        on = false
        timer?.invalidate(); timer = nil
        sound.stop(); watchOutput(false)
        NotificationCenter.default.removeObserver(self, name: NSApplication.didChangeScreenParametersNotification, object: nil)
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        panel.orderOut(nil); model.clear(); model.hover = false
        postJSON("subtitles/stop", [:])
        log("subtitles off")
    }

    func menuItem() -> NSMenuItem {
        let top = NSMenuItem(title: on ? "Subtitles: \(model.language.title)" : "Subtitles", action: nil, keyEquivalent: "")
        top.image = NSImage(systemSymbolName: "captions.bubble", accessibilityDescription: nil)
        let menu = NSMenu()
        func item(_ title: String, _ action: Selector?, _ value: String = "", ticked: Bool = false) {
            let i = NSMenuItem(title: title, action: action, keyEquivalent: "")
            i.target = self; i.representedObject = value; i.state = ticked ? .on : .off
            menu.addItem(i)
        }
        item("Off", #selector(choose(_:)), "off", ticked: !on)
        for l in SubtitleLanguage.allCases { item(l.title, #selector(choose(_:)), l.rawValue, ticked: on && l == model.language) }
        if on, !note.isEmpty { menu.addItem(.separator()); item(note.components(separatedBy: ", so ").first ?? note, nil) }
        menu.addItem(.separator())
        if model.larger != nil { item("Larger Text", #selector(resize(_:)), "larger") }
        if model.smaller != nil { item("Smaller Text", #selector(resize(_:)), "smaller") }
        if UserDefaults.standard.object(forKey: "subtitlesMidX") != nil { item("Back to the Lower Edge", #selector(back)) }
        menu.addItem(.separator())
        item("Show in Screenshots and Shared Screens", #selector(share), ticked: Self.shared)
        top.submenu = menu
        return top
    }

    @objc private func choose(_ i: NSMenuItem) { set(i.representedObject as? String) }
    @objc private func resize(_ i: NSMenuItem) {
        guard let s = i.representedObject as? String == "larger" ? model.larger : model.smaller else { return }
        setSize(s)
    }
    private func setSize(_ s: CGFloat) { model.size = s; place() }
    @objc private func back() { for k in ["subtitlesMidX", "subtitlesBottom", "subtitlesWidth"] { UserDefaults.standard.removeObject(forKey: k) }; model.width = 860; place() }

    private static var shared: Bool { UserDefaults.standard.bool(forKey: "subtitlesShared") }
    @objc private func share() {
        UserDefaults.standard.set(!Self.shared, forKey: "subtitlesShared")
        panel.sharingType = Self.shared || SHOW_IN_CAPTURE ? .readOnly : .none
    }

    // MARK: sound out, lines in

    private var triedAt = Date.distantPast

    private func tick() {
        if model.hover, !panel.frame.contains(NSEvent.mouseLocation) { model.hover = false }
        model.turn()
        let call = inCall()
        if !call, !sound.running, Date().timeIntervalSince(triedAt) < 5 { return }   // it did not start a moment ago: not five times a second
        if call { sound.stop() } else if !sound.running {
            triedAt = Date()
            sound.start { [weak self] in self?.model.tell("Righthand cannot hear what this Mac plays. Allow it in System Settings, Privacy & Security, Screen & System Audio Recording.") }
        }
        if !call, Date().timeIntervalSince(sound.silentSince) > 8, HearsMac.may != .yes, model.rows.isEmpty {
            model.tell("Righthand hears nothing. If something is playing, allow Righthand in System Settings, Privacy & Security, Screen & System Audio Recording.")
        }
        guard !asking else { return }                 // the service is slow: the sound waits here, half a minute at most
        asking = true
        let new = fresh ? "&new=1" : ""
        fresh = false
        var req = URLRequest(url: URL(string: "\(SPEECH.absoluteString)/subtitles/sound?to=\(model.language.code)&after=\(last)\(new)")!)
        req.httpMethod = "POST"; req.timeoutInterval = 10
        req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        req.httpBody = call ? Data() : sound.take()
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONDecoder().decode(Answer.self, from: $0) }
            DispatchQueue.main.async { self.asking = false; if self.on { self.take(got) } }
        }.resume()
    }

    private struct Answer: Decodable { let on: Bool; let lines: [SubtitleLine]; let last: Int; let note: String }

    private func take(_ got: Answer?) {
        guard let got else {
            failed += 1
            if failed > 5 { model.tell("Speech is not answering, so there are no subtitles. See Righthand's menu.") }
            return
        }
        failed = 0; last = got.last; fresh = !got.on  // it was started again and knows nothing of this
        if got.note != note { note = got.note; model.explain(note) }  // why it is not translated
        got.lines.forEach(model.add)
    }

    /// Other loudspeakers or headphones: the tap belongs to those it was made for.
    private func watchOutput(_ yes: Bool) {
        var a = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultSystemOutputDevice, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        let sys = AudioObjectID(kAudioObjectSystemObject)
        if yes { AudioObjectAddPropertyListenerBlock(sys, &a, .main, changed) } else { AudioObjectRemovePropertyListenerBlock(sys, &a, .main, changed) }
    }
    private lazy var changed: AudioObjectPropertyListenerBlock = { [weak self] _, _ in self?.listenAgain() }
    @objc private func listenAgain() { sound.stop() }  // the next tick starts it again

    // MARK: the window

    private func makePanel() -> NSPanel {
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: model.width, height: SubtitlesView.height(model.size)),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isOpaque = false; p.backgroundColor = .clear; p.hasShadow = false
        p.isFloatingPanel = true; p.level = .floating; p.hidesOnDeactivate = false
        p.isMovableByWindowBackground = true; p.isReleasedWhenClosed = false
        p.sharingType = Self.shared || SHOW_IN_CAPTURE ? .readOnly : .none  // not in screenshots and shared screens, unless he wants it
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.contentView = NSHostingView(rootView: SubtitlesView(m: model, onLanguage: { [weak self] in self?.show($0) }, onSize: { [weak self] in self?.setSize($0) }, onClose: { [weak self] in self?.stop() },
                                                              onWidth: { [weak self] in self?.widen($0) }))
        NotificationCenter.default.addObserver(self, selector: #selector(moved), name: NSWindow.didMoveNotification, object: p)
        return p
    }

    /// The middle of its lower edge: where he dragged it, or a little above the lower edge of the screen, clear of a video's
    /// own controls and of where dictation says that it listens.
    @objc private func place() {
        let d = UserDefaults.standard, f = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        var at = NSPoint(x: f.midX, y: f.minY + 118)
        if d.object(forKey: "subtitlesMidX") != nil {
            let p = NSPoint(x: d.double(forKey: "subtitlesMidX"), y: d.double(forKey: "subtitlesBottom"))
            if NSScreen.screens.contains(where: { $0.frame.insetBy(dx: -20, dy: -20).contains(p) }) { at = p }
        }
        let room = (NSScreen.screens.first { $0.frame.contains(at) } ?? NSScreen.main)?.frame.width ?? 1440
        let w = min(model.width, room - 40)
        if w != model.width { model.width = w }
        moving = true
        panel.setFrame(NSRect(x: at.x - w / 2, y: at.y, width: w, height: SubtitlesView.height(model.size)), display: true)
        moving = false
    }

    private func widen(_ by: CGFloat) {               // both ends move, so the words stay in the middle
        let w = min(max(model.width + 2 * by, 360), (panel.screen?.frame.width ?? 1440) - 40)
        model.width = w
        UserDefaults.standard.set(Double(w), forKey: "subtitlesWidth")
        place()
    }

    @objc private func moved() {
        guard !moving, on else { return }             // only remember moves he made
        UserDefaults.standard.set(Double(panel.frame.midX), forKey: "subtitlesMidX")
        UserDefaults.standard.set(Double(panel.frame.minY), forKey: "subtitlesBottom")
    }
}
