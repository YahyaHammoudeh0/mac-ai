// Righthand: menu-bar app for local dictation, meeting capture and a live meeting copilot.
// Talks to the speech service on 127.0.0.1:8752 (which uses the local LLM on 127.0.0.1:8750).
//
// - Hold Right Option to dictate; release to paste the transcript into the frontmost app.
// - When any other app uses the microphone (Zoom, Teams, Meet in a browser, WhatsApp, FaceTime, Slack, ...),
//   records the mic and all system audio (Core Audio process tap) to a session folder and starts live captions.
// - Floating copilot panel (hidden from screen sharing) shows captions, suggestions and an ask box.

import AppKit
import AVFoundation
import CoreAudio
import AudioToolbox
import SwiftUI
import UserNotifications
import Combine

let SPEECH = URL(string: "http://127.0.0.1:8752")!
let MEETINGS_DIR = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Documents/Meetings")
let CONFIG_DIR = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/righthand")
let RIGHT_OPTION: UInt16 = 61

func log(_ s: String) {
    let f = DateFormatter(); f.dateFormat = "HH:mm:ss"
    FileHandle.standardError.write("\(f.string(from: Date())) \(s)\n".data(using: .utf8)!)
}

// MARK: - Typing into other apps

let SYNTH_TAG: Int64 = 0x4D41_4349  // marks key events Righthand itself posts, so its own key monitor ignores them

private func postKey(_ key: CGKeyCode, text: [UniChar]? = nil) {
    let src = CGEventSource(stateID: .privateState)  // private state: the held dictation key is not mixed in
    for down in [true, false] {
        guard let e = CGEvent(keyboardEventSource: src, virtualKey: key, keyDown: down) else { continue }
        if let text { e.keyboardSetUnicodeString(stringLength: text.count, unicodeString: text) }
        e.flags = []
        e.setIntegerValueField(.eventSourceUserData, value: SYNTH_TAG)
        e.post(tap: .cghidEventTap)
    }
    usleep(1500)
}

func typeText(_ s: String) { for ch in s { postKey(0, text: Array(String(ch).utf16)) } }
func pressBackspace(_ n: Int) { for _ in 0..<max(0, n) { postKey(51) } }

// MARK: - Settings

enum Pref {
    static let d = UserDefaults.standard
    static var autoRecord: Bool { get { d.object(forKey: "autoRecord") as? Bool ?? true } set { d.set(newValue, forKey: "autoRecord") } }
    static var showCopilot: Bool { get { d.object(forKey: "showCopilot") as? Bool ?? true } set { d.set(newValue, forKey: "showCopilot") } }
    /// During a recorded call, look at the call's window for who is talking (CallWindow.swift).
    static var callNames: Bool { get { d.object(forKey: "callNames") as? Bool ?? true } set { d.set(newValue, forKey: "callNames") } }
    static var cleanDictation: Bool { get { d.object(forKey: "cleanDictation") as? Bool ?? false } set { d.set(newValue, forKey: "cleanDictation") } }
    static var liveDictation: Bool { get { d.object(forKey: "liveDictation") as? Bool ?? true } set { d.set(newValue, forKey: "liveDictation") } }
    /// Where the meeting copilot shows: "bar" (under the camera, the original) or "notch" (Righthand's island).
    static var copilotStyle: String { get { d.string(forKey: "copilotStyle") ?? "bar" } set { d.set(newValue, forKey: "copilotStyle") } }
    /// Where the ask-anything assistant opens: "notch" or "bar" (a floating bar under the menu bar).
    static var assistantStyle: String { get { d.string(forKey: "assistantStyle") ?? "notch" } set { d.set(newValue, forKey: "assistantStyle") } }
    /// Show an Allow card before the assistant clicks, types or changes anything. Off: it just does it (Esc stops it).
    static var askBeforeActing: Bool { get { d.object(forKey: "askBeforeActing") as? Bool ?? false } set { d.set(newValue, forKey: "askBeforeActing") } }
    static var lookForUpdates: Bool { d.bool(forKey: "lookForUpdates") }
    static var reviewRisky: Bool { get { d.object(forKey: "reviewRisky") as? Bool ?? true } set { d.set(newValue, forKey: "reviewRisky") } }
    // Three ways to be faster, each of which can be switched off by itself (Settings > Ask Righthand > Speed)
    static var instant: Bool { d.object(forKey: "instantCommands") as? Bool ?? true }     // plain commands without a model (agent/quick.py)
    static var quickModel: Bool { d.object(forKey: "quickModel") as? Bool ?? true }       // the model on this Mac gets easy orders first
    static var early: Bool { d.object(forKey: "earlyAnswer") as? Bool ?? true }           // spoken questions are begun before the key is up (Early.swift)
    static var yieldToUser: Bool { get { d.object(forKey: "yieldToUser") as? Bool ?? true } set { d.set(newValue, forKey: "yieldToUser") } }
    static var showHands: Bool { get { d.object(forKey: "showHands") as? Bool ?? true } set { d.set(newValue, forKey: "showHands") } }
    static var smoothPointer: Bool { get { d.object(forKey: "smoothPointer") as? Bool ?? false } set { d.set(newValue, forKey: "smoothPointer") } }
    static var keepConversations: Bool { get { d.object(forKey: "keepConversations") as? Bool ?? true } set { d.set(newValue, forKey: "keepConversations") } }
    static var setupShown: Date { get { d.object(forKey: "setupShown") as? Date ?? .distantPast } set { d.set(newValue, forKey: "setupShown") } }
    static var setupOpen: Bool { get { d.bool(forKey: "setupOpen") } set { d.set(newValue, forKey: "setupOpen") } }  // go on with it after starting again
    static var ignored: [String] { get { d.stringArray(forKey: "ignoredBundles") ?? [] } set { d.set(newValue, forKey: "ignoredBundles") } }
}

// MARK: - HTTP helpers

func postJSON(_ path: String, _ body: [String: Any], timeout: TimeInterval = 10, done: ((Data?) -> Void)? = nil) {
    var req = URLRequest(url: SPEECH.appendingPathComponent(path))
    req.httpMethod = "POST"; req.timeoutInterval = timeout
    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    req.httpBody = try? JSONSerialization.data(withJSONObject: body)
    URLSession.shared.dataTask(with: req) { data, _, err in
        if let err { log("POST \(path) failed: \(err.localizedDescription)") }
        done?(data)
    }.resume()
}

// MARK: - Who is using the microphone

struct MicUser { let pid: pid_t; let bundle: String; var name: String }

let SYSTEM_MIC_USERS = ["com.apple.SpeechRecognitionCore", "com.apple.siri", "com.apple.corespeech", "com.apple.assistant",
                        "com.apple.dictation", "com.apple.accessibility", "com.apple.controlcenter", "com.apple.CoreSpeech",
                        "com.apple.replayd", "com.apple.screencaptureui", "com.apple.ScreenContinuity"]

/// Apps that use the microphone for dictation or recording, never for calls. They must not start a meeting.
let NON_CALL_APPS = ["com.t3tools.t3code", "com.anthropic.claudefordesktop", "com.openai.chat", "com.electron.wispr-flow",
                     "com.superduper.superwhisper", "com.goodsnooze.MacWhisper", "com.prakashjoshipax.VoiceInk",
                     "com.apple.VoiceMemos", "com.apple.QuickTimePlayerX", "com.obsproject.obs-studio", "com.apple.garageband",
                     "com.raycast.macos", "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp"]

/// Part of macOS itself, not an app: a program without a bundle id that lives in a system folder. Some of these
/// (historicalaudiod on macOS 27) open the microphone whenever anything else does, Righthand's own dictation included,
/// and keep it open, which looked like a call that never ended.
func isSystemDaemon(pid: pid_t) -> Bool {
    var buf = [CChar](repeating: 0, count: 4096)
    guard proc_pidpath(pid, &buf, UInt32(buf.count)) > 0 else { return false }
    let path = String(cString: buf)
    return path.hasPrefix("/usr/libexec/") || path.hasPrefix("/usr/sbin/") || path.hasPrefix("/System/Library/")
}

func micUsers() -> [MicUser] {
    let sys = AudioObjectID(kAudioObjectSystemObject)
    var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(sys, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(sys, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    let me = getpid()
    var out: [MicUser] = []
    for id in ids {
        var running: UInt32 = 0
        var sz = UInt32(MemoryLayout<UInt32>.size)
        var a = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyIsRunningInput, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(id, &a, 0, nil, &sz, &running) == noErr, running != 0 else { continue }
        var pid: pid_t = 0
        sz = UInt32(MemoryLayout<pid_t>.size)
        a.mSelector = kAudioProcessPropertyPID
        AudioObjectGetPropertyData(id, &a, 0, nil, &sz, &pid)
        if pid == me { continue }
        var cf: Unmanaged<CFString>?
        sz = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        a.mSelector = kAudioProcessPropertyBundleID
        var bundle = ""
        if AudioObjectGetPropertyData(id, &a, 0, nil, &sz, &cf) == noErr, let cf { bundle = cf.takeRetainedValue() as String }
        if SYSTEM_MIC_USERS.contains(where: { bundle.hasPrefix($0) }) { continue }
        if NON_CALL_APPS.contains(where: { bundle.hasPrefix($0) }) { continue }
        if bundle.isEmpty, isSystemDaemon(pid: pid) { continue }
        out.append(MicUser(pid: pid, bundle: bundle, name: appName(pid: pid, bundle: bundle)))
    }
    return out
}

func appName(pid: pid_t, bundle: String) -> String {
    let known: [(String, String)] = [("us.zoom", "Zoom"), ("com.microsoft.teams", "Teams"), ("com.microsoft.Teams", "Teams"),
                                    ("net.whatsapp", "WhatsApp"), ("desktop.WhatsApp", "WhatsApp"), ("com.apple.FaceTime", "FaceTime"),
                                    ("com.tinyspeck.slackmacgap", "Slack"), ("com.hnc.Discord", "Discord"), ("com.cisco.webex", "Webex"),
                                    ("com.brave.Browser", "Brave"), ("com.google.Chrome", "Chrome"), ("com.apple.Safari", "Safari"),
                                    ("com.apple.WebKit", "Safari"), ("company.thebrowser", "Arc"), ("org.mozilla.firefox", "Firefox"),
                                    ("ru.keepcoder.Telegram", "Telegram"), ("org.whispersystems.signal", "Signal")]
    if let k = known.first(where: { bundle.hasPrefix($0.0) }) { return k.1 }
    var name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? bundle
    if let r = name.range(of: #"\s+Helper.*$"#, options: .regularExpression) { name.removeSubrange(r) }
    if name.contains("."), !name.contains(" ") {  // a bare bundle id: use its app part ("com.x.myapp.helper" -> "Myapp")
        name = name.split(separator: ".").last { !["helper", "renderer", "gpu", "plugin"].contains($0.lowercased()) }.map { $0.capitalized } ?? name
    }
    return name.isEmpty ? "Meeting" : name
}

/// For a call in a browser: which service it is, by the titles of the browser's windows. Asked of Accessibility, which is
/// allowed anyway (AppleScript would bring up a question of macOS's as the call begins, and hold everything up until it is
/// answered), and never on the main thread: a busy browser may take its time.
func callService(_ bundle: String) -> String? {
    guard let owner = CallWindow.owner(of: bundle), owner.browser else { return nil }
    for app in NSRunningApplication.runningApplications(withBundleIdentifier: owner.bundle) {
        let el = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(el, 1)
        var v: AnyObject?
        guard AXUIElementCopyAttributeValue(el, kAXWindowsAttribute as CFString, &v) == .success, let windows = v as? [AXUIElement] else { continue }
        for w in windows.prefix(30) {
            var title: AnyObject?
            guard AXUIElementCopyAttributeValue(w, kAXTitleAttribute as CFString, &title) == .success, let s = title as? String else { continue }
            if let name = serviceNamed(in: s) { return name }
        }
    }
    return nil
}

// MARK: - Meeting session

final class Meeting {
    let dir: URL
    private(set) var app: String
    let bundle: String
    let auto: Bool
    let started = Date()
    private let mic: Mic
    private let sys = SystemAudio()
    private var window: CallWindow?
    private(set) var hasSystemAudio = false
    private var looks = 0, ended = false

    init?(app: String, bundle: String, auto: Bool, mic: Mic) {
        self.app = app; self.bundle = bundle; self.auto = auto; self.mic = mic
        let f = DateFormatter(); f.dateFormat = "yyyyMMdd-HHmmss"
        dir = MEETINGS_DIR.appendingPathComponent(".audio/\(f.string(from: started))")
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            try writeMeta()
            fm.createFile(atPath: dir.appendingPathComponent("recording").path, contents: nil)
            for n in ["mic.pcm", "system.pcm"] { fm.createFile(atPath: dir.appendingPathComponent(n).path, contents: nil) }
            let micH = try FileHandle(forWritingTo: dir.appendingPathComponent("mic.pcm"))
            let sysH = try FileHandle(forWritingTo: dir.appendingPathComponent("system.pcm"))
            let now = SoundFile.now  // one beginning for both
            mic.startMeeting(SoundFile(micH, now: now))
            hasSystemAudio = HearsMac.may == .yes
            sys.start(SoundFile(sysH, now: now)) { [weak self] ok in self?.hears(ok) }
        } catch {
            log("meeting start failed: \(error)"); return nil
        }
        postJSON("meeting/start", ["dir": dir.path])
        watchWindow()
        log("meeting started: \(app) -> \(dir.path) (system audio: \(hasSystemAudio), names from its window: \(window != nil))")
        for after in [0.0, 6, 25] {  // the page may only take its name once the call has begun
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + after) { [weak self] in
                guard let self, self.app == app, let name = callService(bundle) else { return }
                DispatchQueue.main.async { self.rename(name) }
            }
        }
    }

    private func watchWindow() {
        if hasSystemAudio, Pref.callNames, window == nil { window = CallWindow(bundle: bundle, folder: dir) }
    }

    /// The other side of the call can be heard, or cannot: known a moment after the beginning, or once he has answered macOS.
    private func hears(_ ok: Bool) {
        guard !ended, ok != hasSystemAudio else { return }
        log("meeting: the other side is \(ok ? "heard now" : "not heard")")
        hasSystemAudio = ok
        watchWindow()
    }

    private func writeMeta() throws {
        let meta: [String: Any] = ["app": app, "bundle": bundle, "started": started.timeIntervalSince1970]
        try JSONSerialization.data(withJSONObject: meta).write(to: dir.appendingPathComponent("meta.json"), options: .atomic)
    }

    private func rename(_ name: String) {
        guard !ended, name != app else { return }
        app = name
        try? writeMeta()
        postJSON("meeting/start", ["dir": dir.path])  // it follows this one already, and only reads the name again
    }

    /// Every two seconds: is the sound still coming, and does the speech service still follow this call? One that has been
    /// started again in the meantime knows nothing of it.
    func check() {
        mic.check(); sys.check()
        looks += 1
        guard looks % 5 == 0 else { return }
        URLSession.shared.dataTask(with: SPEECH.appendingPathComponent("live")) { data, _, _ in
            guard let data, let s = try? JSONDecoder().decode(LiveState.self, from: data), !s.active else { return }
            DispatchQueue.main.async {
                guard !self.ended else { return }
                log("meeting: the speech service does not follow it, telling it again")
                postJSON("meeting/start", ["dir": self.dir.path])
            }
        }.resume()
    }

    /// discardIfSolo: let the speech service throw the recording away if nobody else was ever heard.
    func stop(discardIfSolo: Bool = false) {
        ended = true
        window?.stop(); window = nil
        mic.stopMeeting()
        sys.stop()
        try? FileManager.default.removeItem(at: dir.appendingPathComponent("recording"))
        postJSON("meeting/stop", ["dir": dir.path, "discard_if_solo": discardIfSolo])
        log("meeting stopped: \(dir.lastPathComponent)")
    }
}

// MARK: - Copilot panel

struct Caption: Decodable, Identifiable { let who: String; let start: Double; let text: String; var id: String { "\(who)\(start)" } }
struct Suggestion: Decodable, Identifiable { let kind: String; let text: String; let at: Double; var id: String { "\(at)\(text)" } }
struct Answer: Decodable { let q: String?; let a: String?; let partial: Bool? }
struct LiveState: Decodable {
    let active: Bool
    let app: String?
    let elapsed: Int?
    let captions: [Caption]?
    let suggestions: [Suggestion]?
    let thinking: Bool?
    let answer: Answer?
    let brief: String?
    let status: String?
}

final class LiveModel: ObservableObject {
    @Published var state: LiveState?
    @Published var question = ""
    @Published var asking = false
    @Published var answer: String?
    private var timer: Timer?

    func start() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.6, repeats: true) { [weak self] _ in self?.poll() }
        poll()
    }
    func stop() { timer?.invalidate(); timer = nil }

    func poll() {
        URLSession.shared.dataTask(with: SPEECH.appendingPathComponent("live")) { data, _, _ in
            guard let data, let s = try? JSONDecoder().decode(LiveState.self, from: data) else { return }
            DispatchQueue.main.async { self.state = s }
        }.resume()
    }

    func ask() {
        let q = question.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return }
        asking = true; answer = nil
        postJSON("live/ask", ["q": q], timeout: 200) { data in
            let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            let a = (obj?["answer"] as? String) ?? (obj?["error"] as? String) ?? "No answer (is the local LLM running?)"
            DispatchQueue.main.async { self.answer = a; self.asking = false; self.question = "" }
        }
    }

    func refresh() { postJSON("live/suggest", [:]) }
}

// Views live in UI.swift.

// MARK: - App

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var status: NSStatusItem!
    let mic = Mic()
    var meeting: Meeting?
    var soundCheck: SoundCheck?
    var panel: CopilotPanel?      // details: everything so far and the GitHub list
    var bar: CopilotBar?          // the main copilot view: a bar under the camera
    var revealed = true           // false while an automatic recording has not yet heard anyone else
    var revealWatch: AnyCancellable?
    let live = LiveModel()
    let hud = DictationHUD()
    let settings = SettingsWindow()
    let setup = SetupWindow()
    let todos = TodosWindow()
    let meetings = MeetingsWindow()
    let subtitles = Subtitles()
    let routines = Routines()
    let before = BeforeCall()
    let health = Health.shared
    let ended = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    var dictated: [String] = []     // the last few dictations, in memory only: what was said is never lost to a wrong click
    let dot = NSView(frame: .zero)  // orange, on the menu bar icon: something needs looking at
    let assistant = AssistantModel()
    let hands = Hands()             // screenshots and input for the agent, under this app's permissions
    lazy var island = NotchIsland(live: live, assistant: assistant, onDetails: { [weak self] in self?.toggleDetails() },
                                  onHideMeeting: { [weak self] in self?.hidePanel() })
    var lastTap = Date.distantPast  // a quick tap of Right Option; a second press soon after talks to the assistant
    var assistantPress = false      // the held Right Option is a question for the assistant, not dictation

    // dictation
    var liveID: String?            // streaming dictation session, while the key is held and until the final text lands
    var liveSent = 0               // audio bytes the speech service has
    var liveTyped = ""             // what has been typed into the app so far
    var liveLast: [String] = []    // the previous transcript, word by word
    var liveBusy = false
    var liveFrozen = false         // stop touching the app's text (the user typed, clicked or switched apps)
    var liveFinal: Data?           // set on release: the complete recording
    var liveApp: pid_t?
    let typist = DispatchQueue(label: "righthand.typist")
    lazy var writer = DictationWriter(hud: hud, typist: typist)  // the app's style, and what is typed and taken back (Dictation.swift)
    var optionDown = false
    var comboUsed = false
    private var early: EarlyEar?   // what listens for the pause at the end of a spoken question
    var pressAt = Date(), releasedAt = Date()

    // meeting detection
    var activeSince: Date?
    var lastActive = Date.distantPast
    var currentUsers: [MicUser] = []

    func applicationDidFinishLaunching(_ n: Notification) {
        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        let menu = NSMenu(); menu.delegate = self; status.menu = menu
        setIcon()
        installMainMenu(settingsTarget: self, settingsAction: #selector(openSettings))
        if let b = status.button {
            dot.wantsLayer = true; dot.layer?.backgroundColor = NSColor.systemOrange.cgColor; dot.layer?.cornerRadius = 3
            dot.isHidden = true; dot.translatesAutoresizingMaskIntoConstraints = false
            b.addSubview(dot)
            NSLayoutConstraint.activate([dot.widthAnchor.constraint(equalToConstant: 6), dot.heightAnchor.constraint(equalToConstant: 6),
                                         dot.trailingAnchor.constraint(equalTo: b.trailingAnchor, constant: -3), dot.topAnchor.constraint(equalTo: b.topAnchor, constant: 4)])
        }
        health.onChange = { [weak self] in
            guard let self else { return }
            self.dot.isHidden = self.health.fine
            self.status.button?.toolTip = self.health.fine ? "Righthand" : (self.health.question ? "macOS is asking you something. Until it is answered, Righthand's services cannot start." : self.health.troubles.first?.title ?? "Righthand needs a permission")
        }
        settings.onSetup = { [weak self] in self?.openSetup() }
        setup.onTry = { [weak self] in self?.summon() }
        todos.onOpen = { [weak self] in self?.meetings.show(note: $0) }
        health.recording = { [weak self] in self?.meeting != nil }
        subtitles.inCall = { [weak self] in self?.meeting != nil }
        // Stopped from outside (an update, a restart, logging out): a recording in progress is closed properly first,
        // so that its notes get written.
        signal(SIGTERM, SIG_IGN)
        ended.setEventHandler { [weak self] in
            let m = self?.meeting
            m?.stop(); self?.meeting = nil
            DispatchQueue.main.asyncAfter(deadline: .now() + (m == nil ? 0 : 0.7)) { exit(0) }
        }
        ended.resume()

        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        AVCaptureDevice.requestAccess(for: .audio) { ok in log("microphone access: \(ok)") }
        if !AXIsProcessTrusted() { log("accessibility not granted yet (needed for hotkey + paste)") }
        health.start()
        Updates.shared.said = { [weak self] in self?.notify($0, $1) }
        Updates.shared.goOn()
        // The setup window asks for what is missing, in place of macOS's bare dialogs: by itself at most once a day.
        if Pref.setupOpen || (!health.ready && Date().timeIntervalSince(Pref.setupShown) > 86400) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in self?.setup.show() }
        }

        NSEvent.addGlobalMonitorForEvents(matching: .flagsChanged) { [weak self] e in self?.flags(e) }
        NSEvent.addLocalMonitorForEvents(matching: .flagsChanged) { [weak self] e in self?.flags(e); return e }
        NSEvent.addGlobalMonitorForEvents(matching: [.keyDown, .leftMouseDown]) { [weak self] e in
            guard let self, self.optionDown || self.liveID != nil else { return }  // also between letting go and the last words
            if e.cgEvent?.getIntegerValueField(.eventSourceUserData) == SYNTH_TAG { return }  // our own typing
            if e.type == .keyDown, self.optionDown { self.comboUsed = true }
            self.liveFrozen = true  // the user typed or clicked: stop editing their text
            if e.type == .keyDown, !e.modifierFlags.contains(.option) { self.keyIsUp("a key was typed without it") }
        }

        for (center, name) in [(NSWorkspace.shared.notificationCenter as NotificationCenter, NSWorkspace.screensDidSleepNotification),
                               (NSWorkspace.shared.notificationCenter, NSWorkspace.sessionDidResignActiveNotification),
                               (DistributedNotificationCenter.default(), Notification.Name("com.apple.screenIsLocked"))] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in self?.keyIsUp("the screen is off or locked") }
        }

        assistant.onInsert = { [weak self] text in self?.island.insert(text) { self?.paste($0) } }
        assistant.onClose = { [weak self] in self?.island.closeAssistant() }
        island.onClose = { [weak self] in self?.hands.release(); self?.hands.overlay.clear() }  // apps asked to describe themselves go back as they were
        assistant.onAct = { [weak self] in self?.island.yieldKey() }
        hands.onInput = { [weak self] in self?.island.yieldKey() ?? false }  // typing must land in his app, not in the island
        hands.onPause = { [weak self] paused in self?.assistant.paused = paused }
        assistant.onReview = { [weak self] in  // while he types, the keyboard stays where it is: he clicks, or goes to the card himself
            guard let self else { return }
            if self.hands.userActive { self.island.showCard() } else { NSApp.activate(ignoringOtherApps: true); self.island.openAssistant() }
        }
        // His own mouse and keyboard activity (never Righthand's): while it lasts, Righthand's hands wait.
        var lastMouse = NSEvent.mouseLocation
        NSEvent.addGlobalMonitorForEvents(matching: [.mouseMoved, .leftMouseDown, .rightMouseDown, .leftMouseDragged, .keyDown, .scrollWheel]) { [weak self] e in
            guard let self, self.assistant.busy || Guests.shared.active, e.cgEvent?.getIntegerValueField(.eventSourceUserData) != SYNTH_TAG else { return }
            if e.type == .mouseMoved {  // a hand resting on the trackpad is not taking over
                let p = NSEvent.mouseLocation
                defer { lastMouse = p }
                if hypot(p.x - lastMouse.x, p.y - lastMouse.y) < 6 { return }
            }
            if e.type == .keyDown, e.keyCode == 53 { return }  // Esc is the stop key, handled below
            self.hands.noteUser()
        }
        // Another agent waits while Righthand itself is at work or being asked something, and leaves apps as it found them.
        Guests.shared.ownAssistantBusy = { [weak self] in self?.assistant.busy == true || self?.island.assistantOpen == true }
        Guests.shared.onRest = { [weak self] in self?.hands.release() }
        // What he does in Righthand's own windows counts too; the monitors above do not see that.
        NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .leftMouseDragged, .keyDown, .scrollWheel]) { [weak self] e in
            if Guests.shared.active, e.cgEvent?.getIntegerValueField(.eventSourceUserData) != SYNTH_TAG { self?.hands.noteUser() }
            return e
        }
        hands.start()
        routines.start(island: island)
        before.start(self)
        // Esc, anywhere: once stops whatever the assistant is doing; when it is doing nothing, it closes the island.
        NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] e in
            guard e.cgEvent?.getIntegerValueField(.eventSourceUserData) != SYNTH_TAG else { self?.hands.keyPassed(); return }  // also not the agent's own Esc
            guard let self, e.keyCode == 53, self.island.assistantOpen else { return }
            if self.assistant.busy { self.assistant.stop(); log("assistant stopped by Esc") } else { self.island.closeAssistant() }
        }

        Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.detect() }
        // Scriptable control (Shortcuts, Raycast, shell): post these distributed notifications.
        let dnc = DistributedNotificationCenter.default()
        dnc.addObserver(forName: .init("app.righthand.startMeeting"), object: nil, queue: .main) { [weak self] _ in
            if self?.meeting == nil, self?.soundCheck == nil { self?.startManual() }
        }
        dnc.addObserver(forName: .init("app.righthand.stopMeeting"), object: nil, queue: .main) { [weak self] _ in self?.stopMeeting() }
        dnc.addObserver(forName: .init("app.righthand.soundCheck"), object: nil, queue: .main) { [weak self] _ in
            guard let self, self.meeting == nil, !self.optionDown, self.soundCheck == nil else { return log("sound check: not now") }
            self.soundCheck = SoundCheck(mic: self.mic)
            self.soundCheck?.run { [weak self] in self?.soundCheck = nil }
        }
        dnc.addObserver(forName: .init("app.righthand.togglePanel"), object: nil, queue: .main) { [weak self] _ in self?.togglePanel() }
        dnc.addObserver(forName: .init("app.righthand.summon"), object: nil, queue: .main) { [weak self] _ in self?.island.toggleAssistant() }
        dnc.addObserver(forName: .init("app.righthand.ask"), object: nil, queue: .main) { [weak self] n in
            guard let self, let q = n.object as? String else { return }
            self.island.openAssistant(); self.assistant.ask(q)
        }
        dnc.addObserver(forName: .init("app.righthand.openTodos"), object: nil, queue: .main) { [weak self] _ in self?.openTodos() }
        dnc.addObserver(forName: .init("app.righthand.openMeetings"), object: nil, queue: .main) { [weak self] n in self?.meetings.show(note: n.object as? String) }
        dnc.addObserver(forName: .init("app.righthand.subtitles"), object: nil, queue: .main) { [weak self] n in self?.subtitles.set(n.object as? String) }
        dnc.addObserver(forName: .init("app.righthand.restart"), object: nil, queue: .main) { [weak self] n in
            if let label = n.object as? String, ["speech", "agent", "llm", "assistant"].contains(label) { self?.health.restart("app.righthand.\(label)") }
        }
        dnc.addObserver(forName: .init("app.righthand.openSetup"), object: nil, queue: .main) { [weak self] _ in self?.openSetup() }
        dnc.addObserver(forName: .init("app.righthand.openSettings"), object: nil, queue: .main) { [weak self] n in self?.settings.show(pane: n.object as? String) }
        dnc.addObserver(forName: .init("app.righthand.injectDictation"), object: nil, queue: .main) { [weak self] n in
            guard let self, self.optionDown, let path = n.object as? String, let pcm = try? Data(contentsOf: URL(fileURLWithPath: path)) else { return }
            self.mic.inject(pcm)
        }
        if !FileManager.default.fileExists(atPath: MEETINGS_DIR.path) {
            try? FileManager.default.createDirectory(at: MEETINGS_DIR, withIntermediateDirectories: true)
        }
        log("Righthand running")
    }

    func applicationWillTerminate(_ n: Notification) { meeting?.stop() }

    // MARK: icon + menu

    func setIcon() {
        let name: String, tint: NSColor?
        if mic.dictating { name = "mic.fill"; tint = .systemOrange }
        else if meeting != nil { name = "record.circle.fill"; tint = .systemRed }
        else { name = "option"; tint = nil }  // the key that summons it, as in the mark
        let img = NSImage(systemSymbolName: name, accessibilityDescription: "Righthand")
        if let tint, let img {
            let cfg = NSImage.SymbolConfiguration(paletteColors: [tint])
            status.button?.image = img.withSymbolConfiguration(cfg)
        } else {
            img?.isTemplate = true
            status.button?.image = img
        }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        @discardableResult
        func item(_ t: String, _ a: Selector?, symbol: String? = nil, key: String = "") -> NSMenuItem {
            let i = NSMenuItem(title: t, action: a, keyEquivalent: key)
            i.target = self; i.isEnabled = a != nil
            if let symbol { i.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil) }
            menu.addItem(i)
            return i
        }
        if !health.ready { item("Finish Setting Up…", #selector(openSetup), symbol: "exclamationmark.triangle"); menu.addItem(.separator()) }
        if health.question { item("macOS Is Asking You Something: Answer It First", nil, symbol: "questionmark.bubble").toolTip = "Until its window is answered, Righthand's services cannot start." }
        for t in health.troubles {
            let busy = health.restarting.contains(t.id)
            let i = item(busy ? "\(t.title) · restarting…" : t.tried ? "\(t.title), restarting did not help" : "\(t.title) · Restart It",
                         busy ? nil : t.tried ? #selector(openLogs) : #selector(restartService(_:)), symbol: "exclamationmark.triangle")
            i.representedObject = t.id
            if t.tried { i.toolTip = "Opens the logs. In Terminal, righthand doctor says more." }
        }
        if !health.troubles.isEmpty { menu.addItem(.separator()) }
        if let m = meeting {
            let mins = Int(Date().timeIntervalSince(m.started) / 60)
            menu.addItem(.sectionHeader(title: "Recording \(m.app) · \(mins) min\(m.hasSystemAudio ? "" : " · mic only")"))
            item("Stop Recording", #selector(stopMeeting), symbol: "stop.circle")
            if m.auto, !m.bundle.isEmpty { item("Never Record \(m.app)", #selector(ignoreCurrent), symbol: "nosign") }
        } else {
            menu.addItem(.sectionHeader(title: "Righthand"))
            item("Record Meeting", #selector(startManual), symbol: "record.circle")
            item("Dictate: Hold Right Option", nil, symbol: "mic")
        }
        item("Ask Righthand…  (double-tap Right Option)", #selector(summon), symbol: "sparkle")
        item(copilotVisible ? "Hide Copilot" : "Show Copilot", #selector(togglePanel), symbol: "rectangle.topthird.inset.filled")
        item(panel?.isVisible == true ? "Hide Copilot Details" : "Show Copilot Details", #selector(toggleDetails), symbol: "list.bullet.rectangle")
        menu.addItem(subtitles.menuItem())
        menu.addItem(.separator())
        if !dictated.isEmpty {
            let recent = NSMenu()
            for (n, text) in dictated.enumerated() {
                let line = text.replacingOccurrences(of: "\n", with: " ")
                let i = NSMenuItem(title: line.count > 56 ? String(line.prefix(56)) + "…" : line, action: #selector(copyDictation(_:)), keyEquivalent: "")
                i.target = self; i.tag = n; i.toolTip = "Copy"
                recent.addItem(i)
            }
            item("Copy a Recent Dictation", nil, symbol: "text.quote").submenu = recent
            menu.items.last?.isEnabled = true
        }
        let mine = todos.model.openMine
        item(mine > 0 ? "To-Dos from Meetings (\(mine))…" : "To-Dos from Meetings…", #selector(openTodos), symbol: "checklist")
        todos.model.load()  // so the number is right the next time the menu opens
        item(routines.menuTitle, #selector(openRoutines), symbol: "bell")
        item("Meetings…", #selector(openMeetings), symbol: "person.2.wave.2")
        if let t = before.menuTitle { item(t, #selector(showBefore), symbol: "person.wave.2") }
        item("Settings…", #selector(openSettings), symbol: "gearshape", key: ",")
        menu.addItem(.separator())
        item("Quit Righthand", #selector(quit), key: "q")
    }

    @objc func openSettings() { settings.show() }
    @objc func openSetup() { setup.show() }
    @objc func openTodos() { todos.show() }
    @objc func openLogs() { NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/righthand")) }
    @objc func restartService(_ i: NSMenuItem) { if let label = i.representedObject as? String { health.restart(label) } }
    @objc func copyDictation(_ i: NSMenuItem) {
        guard dictated.indices.contains(i.tag) else { return }
        NSPasteboard.general.clearContents(); NSPasteboard.general.setString(dictated[i.tag], forType: .string)
    }

    /// Keeps what was said, for the menu, until Righthand quits.
    func keep(_ text: String) {
        guard !text.isEmpty, dictated.first != text else { return }
        dictated = Array(([text] + dictated).prefix(10))
    }
    @objc func summon() { DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { self.island.toggleAssistant() } }
    @objc func openMeetings() { meetings.show() }
    @objc func openRoutines() { routines.show() }
    @objc func showBefore() { before.again() }
    @objc func quit() { meeting?.stop(); NSApp.terminate(nil) }
    @objc func ignoreCurrent() {
        guard let m = meeting else { return }
        Pref.ignored = Array(Set(Pref.ignored + [m.bundle]))
        stopMeeting()
    }

    // MARK: dictation

    func flags(_ e: NSEvent) {
        guard e.keyCode == RIGHT_OPTION else {
            if optionDown { comboUsed = true }
            return
        }
        option(down: isRightOptionDown(e.modifierFlags.rawValue))
    }

    /// The key came up and Righthand was not told: the screen was locked or went to sleep, or somebody types without it.
    /// (macOS's own tables of what is held are no help: they forget the key as soon as Righthand types a letter.)
    private func keyIsUp(_ why: String) {
        guard optionDown else { return }
        log("dictation: the key is taken to be up (\(why))")
        option(down: false)
    }

    private func watchKey(_ press: Date) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 15 * 60) { [weak self] in
            if let self, self.pressAt == press { self.keyIsUp("held for a quarter of an hour") }
        }
    }

    /// He speaks again while the last dictation still waits for the speech service. Its text does not go into the app any
    /// more, where he is writing something new by now, but it is kept.
    private func finishAside() {
        guard liveID != nil, let pcm = liveFinal else { return }
        let ended = releasedAt, query = "clean=0\(writer.query)"
        liveFinal = nil
        func send() {
            var req = URLRequest(url: URL(string: "\(SPEECH.absoluteString)/dictate?\(query)")!)
            req.httpMethod = "POST"; req.timeoutInterval = 60
            req.setValue("audio/wav", forHTTPHeaderField: "Content-Type")
            req.httpBody = wavData(pcm)
            URLSession.shared.dataTask(with: req) { data, _, _ in
                let text = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }?["text"] as? String
                DispatchQueue.main.async {
                    if let text { self.keep(text); log("dictation: the one before was finished aside, \(text.count) characters (Copy a Recent Dictation)") }
                    else if Date().timeIntervalSince(ended) < 120 { DispatchQueue.main.asyncAfter(deadline: .now() + 2, execute: send) }
                    else { log("dictation: the one before was lost, the speech service does not answer") }
                }
            }.resume()
        }
        send()
    }

    func option(down: Bool) {
        if down, !optionDown { finishAside() }
        if down && !optionDown, Date().timeIntervalSince(lastTap) < 0.45 || island.assistantKey || assistant.phase == .working {
            // Tap then press again (or press while the assistant is open): this press is for the assistant.
            // Released quickly it just opens the assistant for typing; held, it is a spoken question.
            optionDown = true; assistantPress = true; comboUsed = false; pressAt = Date(); watchKey(pressAt)
            lastTap = .distantPast; liveID = nil; hud.hide()
            mic.startDictation(); setIcon()
            island.openAssistant()
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in
                guard let self, self.optionDown, self.assistantPress, !self.comboUsed else { return }
                self.assistant.interrupt()  // speaking while it works: it stops and listens
                self.assistant.phase = .listening
                if Pref.early { self.listenEarly(self.pressAt) }
            }
            return
        }
        if !down && optionDown && assistantPress {
            optionDown = false; assistantPress = false
            let pcm = mic.stopDictation(); setIcon()
            let held = Date().timeIntervalSince(pressAt)
            let ear = early; early = nil
            if assistant.phase == .listening { assistant.phase = .idle }
            if !island.assistantOpen { assistant.unprepare(); return }  // closed with Esc while speaking: he thought better of it
            if comboUsed || held < 0.3 || pcm.count < 16000 { assistant.unprepare(); return }  // a tap: the assistant is open for typing
            assistant.askSpoken(pcm, early: ear)
            return
        }
        if down && !optionDown {
            optionDown = true; comboUsed = false; pressAt = Date(); watchKey(pressAt)
            mic.startDictation(); setIcon()
            liveID = Pref.liveDictation ? UUID().uuidString : nil
            liveSent = 0; liveTyped = ""; liveLast = []; liveBusy = false; liveFrozen = false; liveFinal = nil
            liveApp = NSWorkspace.shared.frontmostApplication?.processIdentifier
            writer.begin(NSWorkspace.shared.frontmostApplication)
            log("dictation started in \(NSWorkspace.shared.frontmostApplication?.localizedName ?? "?")\(liveID == nil ? "" : " (live)")")
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in  // skip the HUD for taps and shortcuts
                guard let self, self.optionDown, !self.comboUsed, !self.assistantPress else { return }
                self.hud.show(.listening)
                self.liveTick()
            }
        } else if !down && optionDown {
            optionDown = false
            let pcm = mic.stopDictation(); setIcon()
            let held = Date().timeIntervalSince(pressAt)
            if comboUsed || held < 0.3 || pcm.count < 16000 {  // shortcut use or a tap, not dictation
                hud.hide(); liveID = nil
                if !comboUsed, held < 0.3 { lastTap = Date() }
                return
            }
            hud.show(.transcribing)
            if liveID != nil {
                liveFinal = pcm; releasedAt = Date()
                if !liveBusy { liveTick() }
            } else {
                transcribeAndPaste(pcm)
            }
        }
    }

    /// While he holds the key and speaks a question: what he has said is written down in his pauses, and the last of them is
    /// usually the end (Early.swift).
    private func listenEarly(_ press: Date) {
        let ear = EarlyEar { [weak self] pcm, done in self?.assistant.written(pcm, done) }
        ear.onText = { [weak self, weak ear] said in if let ear, self?.early === ear { self?.assistant.prepare(said) } }
        early = ear
        func tick() {
            guard early === ear, optionDown, assistantPress, pressAt == press else { return }
            guard island.assistantOpen else { early = nil; assistant.unprepare(); return }  // Esc: he thought better of it
            ear.hear(mic.dictationSnapshot())
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.04) { tick() }
        }
        tick()
    }

    // Streaming dictation: while the key is held, send the new audio every fraction of a second, get back the
    // transcript so far, and type it. Only words that two transcripts in a row agree on are typed, so the text
    // rarely needs fixing; when the recognizer does change its mind, the changed tail is deleted and retyped.

    func liveTick() {
        guard let id = liveID, !liveBusy else { return }
        let finalPCM = liveFinal
        let all = finalPCM ?? mic.dictationSnapshot()
        if finalPCM == nil {
            guard optionDown, !comboUsed else { return }
            if all.count - liveSent < 9600 {  // under 0.3 s of new audio: wait a little
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in self?.liveTick() }
                return
            }
        }
        let chunk = liveSent < all.count ? all.subdata(in: liveSent..<all.count) : Data()
        let upTo = all.count, from = min(liveSent, upTo)
        liveBusy = true
        let final = finalPCM != nil
        var req = URLRequest(url: URL(string: "\(SPEECH.absoluteString)/dictate/stream?id=\(id)&from=\(from)&final=\(final ? 1 : 0)&clean=\(Pref.cleanDictation ? 1 : 0)\(writer.query)")!)
        req.httpMethod = "POST"; req.timeoutInterval = 60
        req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        req.httpBody = chunk
        URLSession.shared.dataTask(with: req) { data, resp, _ in
            let answer = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            DispatchQueue.main.async {
                guard self.liveID == id else { return }  // a newer dictation has started
                self.liveBusy = false
                if code == 200, answer?["text"] is String { self.liveSent = upTo }
                else if !final || Date().timeIntervalSince(self.releasedAt) < 40 {
                    // Not there, still loading its models, or started again and without what it had been sent: then it says
                    // how much it has, and gets the rest once more. What was typed so far stays until it knows all of it.
                    let has = code == 409 ? answer?["have"] as? Int : nil
                    if let has { self.liveSent = max(0, min(has, upTo)); log("dictation: sending it again from \(self.liveSent / 32000) s") }
                    self.liveBusy = true  // or letting go of the key would begin a second row of these
                    DispatchQueue.main.asyncAfter(deadline: .now() + (has == nil ? 1 : 0)) {
                        if self.liveID == id { self.liveBusy = false; self.liveTick() }
                    }
                    return
                }
                var text = self.writer.read(answer)
                // Nothing at all after words were typed is a slip of the recogniser, not a wish to have them deleted.
                if final, text == "", !self.liveTyped.isEmpty, (answer?["taken"] as? Int ?? 0) == 0 { text = nil }
                if final {
                    self.hud.hide(); self.liveID = nil; self.liveFinal = nil
                    if let text { self.keep(self.writer.everything ?? ""); self.keep(text); self.applyLive(text, final: true); self.writer.finished(text) }
                    else if self.liveTyped.isEmpty, let pcm = finalPCM { self.transcribeAndPaste(pcm) }  // streaming failed: old way
                    else { self.hud.show(.said("Dictation stopped before the end. Check the last words.")) }
                    return
                }
                if let text { self.applyLive(text, final: false) }
                if self.liveFinal != nil { self.liveTick() }  // the key was released while this was in flight
                else { DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) { self.liveTick() } }
            }
        }.resume()
    }

    func applyLive(_ text: String, final: Bool) {
        if NSWorkspace.shared.frontmostApplication?.processIdentifier != liveApp { liveFrozen = true }
        if liveFrozen {  // the rest was said all the same: offer it, and never type it into the wrong place
            if final {
                log("dictation: left alone (you typed, clicked or switched apps)")
                if text != liveTyped, !text.isEmpty { hud.show(writer.refused ? .offer("The text here could not be corrected. Click to copy all of it.") : .kept) { [weak self] in
                    NSPasteboard.general.clearContents(); NSPasteboard.general.setString(text, forType: .string)
                    self?.hud.show(.said("Copied"))
                } }
            }
            return
        }
        if !AXIsProcessTrusted() { if final, !text.isEmpty { _ = canType(text) }; return }
        var target = text
        if !final {
            let words = text.split(separator: " ").map(String.init)
            var n = 0
            while n < min(words.count, liveLast.count), words[n] == liveLast[n] { n += 1 }
            liveLast = words
            target = words.prefix(n).joined(separator: " ")
        }
        if final, liveTyped.isEmpty, writer.idle { if !target.isEmpty { paste(target) }; return }
        let a = Array(liveTyped), b = Array(target)
        var same = 0
        while same < min(a.count, b.count), a[same] == b[same] { same += 1 }
        let delete = a.count - same
        if !final, !writer.allows(delete: delete, adds: b.count > same, whole: target == text) { return }  // while speaking: only add, or fix a short tail
        if delete == 0, b.count == same { return }
        let add = String(b[same...])
        if final || delete > 0 { log("dictation\(final ? " final" : ""): -\(delete) +\(add.count) characters, \(target.count) in total") }
        liveTyped = target
        let here = liveApp
        writer.change(into: target, in: here, last: final, still: { !self.liveFrozen && NSWorkspace.shared.frontmostApplication?.processIdentifier == here }) { typed in
            self.liveTyped = typed  // the text there is not what was typed: it was left alone, and the rest is offered
            if final || self.liveID == nil, self.writer.idle { self.writer.refused = !self.liveFrozen; self.liveFrozen = true; self.applyLive(text, final: true) }
        }
    }

    func transcribeAndPaste(_ pcm: Data) {
        var req = URLRequest(url: URL(string: "\(SPEECH.absoluteString)/dictate?clean=\(Pref.cleanDictation ? 1 : 0)\(writer.query)")!)
        req.httpMethod = "POST"; req.timeoutInterval = 60
        req.setValue("audio/wav", forHTTPHeaderField: "Content-Type")
        req.httpBody = wavData(pcm)
        URLSession.shared.dataTask(with: req) { data, _, err in
            guard let data, let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let text = obj["text"] as? String, !text.isEmpty || obj["taken"] != nil else {
                log("dictation failed: \(err?.localizedDescription ?? "no text")")
                DispatchQueue.main.async { self.hud.show(.said(err == nil ? "Didn't catch that" : "Dictation is not answering. See Righthand's menu.")) }
                return
            }
            DispatchQueue.main.async {
                self.hud.hide()
                guard let text = self.writer.read(obj) else { return }
                self.keep(self.writer.everything ?? ""); self.keep(text)
                if !text.isEmpty { self.paste(text); self.writer.finished(text) }  // empty: he took all of it back
            }
        }.resume()
    }

    /// Typing into another app needs Accessibility. Without it macOS drops the keys and says nothing, so say it
    /// here and leave the words on the clipboard.
    func canType(_ text: String) -> Bool {
        if AXIsProcessTrusted() { return true }
        NSPasteboard.general.clearContents(); NSPasteboard.general.setString(text, forType: .string)
        log("not typed: \(text.count) characters are on the clipboard, because Accessibility is not allowed for Righthand")
        hud.show(.blocked)
        return false
    }

    func paste(_ text: String) {
        guard canType(text) else { return }
        log("pasted \(text.count) characters")
        writer.paste(text)
    }

    // MARK: meetings

    func detect() {
        if let meeting { meeting.check() } else if optionDown { mic.check() }
        let users = micUsers().filter { !Pref.ignored.contains($0.bundle) }
        currentUsers = users
        let now = Date()
        if !users.isEmpty {
            if activeSince == nil { activeSince = now }
            lastActive = now
            if meeting == nil, soundCheck == nil, Pref.autoRecord, now.timeIntervalSince(activeSince!) >= 4 {
                let u = users[0]
                startMeeting(app: u.name, bundle: u.bundle, auto: true)
            }
        } else {
            activeSince = nil
            if let m = meeting, m.auto, now.timeIntervalSince(lastActive) >= 15 { stopMeeting() }
        }
    }

    func startMeeting(app: String, bundle: String, auto: Bool) {
        guard let m = Meeting(app: app, bundle: bundle, auto: auto, mic: mic) else { return }
        meeting = m
        meetings.quiet()  // an old meeting that is being listened to would be heard in the new one
        setIcon()
        // An automatic recording stays out of the way until someone else is heard on the call: dictation and
        // voice notes also use the microphone, and they should never bring up the copilot.
        revealed = !auto || !m.hasSystemAudio
        if revealed { announce(m); return }
        live.start()
        revealWatch = live.$state.receive(on: DispatchQueue.main).sink { [weak self] s in
            guard let self, !self.revealed, let m = self.meeting, s?.active == true,
                  (s?.captions ?? []).contains(where: { $0.who != "Me" }) else { return }
            self.revealed = true
            self.announce(m)
        }
    }

    func announce(_ m: Meeting) {
        notify("Recording \(m.app)", m.hasSystemAudio ? "Transcribing locally. Copilot is on." :
               "Only your side is heard. Righthand's menu > Finish Setting Up lets it hear the others.")
        if Pref.showCopilot { showPanel() }
        before.callStarted(live, began: m.started)
    }

    @objc func startManual() {
        let u = currentUsers.first
        startMeeting(app: u?.name ?? "Meeting", bundle: u?.bundle ?? "", auto: false)
    }

    @objc func stopMeeting() {
        guard let m = meeting else { return }
        let silent = !revealed && Date().timeIntervalSince(m.started) < 180  // nobody else spoke: it was not a call
        m.stop(discardIfSolo: m.auto && m.hasSystemAudio); meeting = nil; setIcon()
        revealWatch = nil; revealed = true
        if silent { live.stop(); return }
        notify("Meeting ended", "Writing transcript and notes…")
        watchForNotes(m.dir)
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in
            if self?.meeting == nil { self?.hidePanel() }
        }
    }

    func watchForNotes(_ dir: URL, tries: Int = 0) {
        guard tries < 360 else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
            let done = dir.appendingPathComponent("done.json")
            if let data = try? Data(contentsOf: done),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                if let note = obj["note"] as? String { self.notify("Meeting notes ready", URL(fileURLWithPath: note).deletingPathExtension().lastPathComponent, open: note) }
                return
            }
            self.watchForNotes(dir, tries: tries + 1)
        }
    }

    // MARK: panel

    var copilotVisible: Bool { bar?.isVisible == true || island.meetingVisible }
    @objc func togglePanel() { copilotVisible ? hidePanel() : showPanel() }
    func hidePanel() { bar?.hide(); island.hideMeeting(); panel?.orderOut(nil); live.stop() }

    func showPanel() {
        if Pref.copilotStyle == "notch" {
            bar?.hide()
            island.showMeeting()
            live.start()
            return
        }
        island.hideMeeting()
        if bar == nil {
            bar = CopilotBar(model: live, onDetails: { [weak self] in self?.toggleDetails() },
                             onHide: { [weak self] in self?.hidePanel() })
        }
        bar?.show()
        live.start()
    }

    @objc func toggleDetails() {
        if panel?.isVisible == true { panel?.orderOut(nil); return }
        if panel == nil { panel = CopilotPanel.make(model: live) }
        panel?.orderFrontRegardless()
        live.start()
    }

    // MARK: notifications

    func notify(_ title: String, _ body: String, open path: String? = nil) {
        let c = UNMutableNotificationContent(); c.title = title; c.body = body
        if let path { c.userInfo = ["open": path] }  // a meeting's note: clicking it opens the Meetings window there
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
    }
}

final class NotificationOpener: NSObject, UNUserNotificationCenterDelegate {
    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse, withCompletionHandler done: @escaping () -> Void) {
        if let p = r.notification.request.content.userInfo["open"] as? String { DispatchQueue.main.async { Main.delegate.meetings.show(note: p) } }
        done()
    }
    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification, withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .sound])
    }
}

/// Righthand is kept running by its launch agent. When macOS reopens it by itself (it does after Screen Recording
/// is granted: "Quit & Reopen"), or someone opens it from Finder, this copy is outside that agent: nothing would
/// bring it back after a crash, and stopping the agent would not stop it. So it gives its place to the agent's own.
func handBackToLaunchd() {
    let label = LoginAgent.label, target = "\(LoginAgent.domain)/\(label)"
    if ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"] == label { return }  // started by the agent
    let job = LoginAgent.launchctl(["print", target])
    if job.isEmpty { return }                                                       // no agent loaded: run as started
    if job.contains("state = running") { log("another Righthand is running under its launch agent; this one ends"); exit(0) }
    log("started outside the launch agent: handing over to it")
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/sh")
    p.arguments = ["-c", "sleep 1; /bin/launchctl kickstart \(target)"]
    try? p.run()
    exit(0)
}

@main
struct Main {
    static let delegate = AppDelegate()
    static let opener = NotificationOpener()
    static func main() {
        if CommandLine.arguments.contains("--check-screen") {  // for scripts: is Screen Recording granted to Righthand?
            let ok = CGPreflightScreenCaptureAccess()  // true only reflects Righthand itself when started with `open -n`
            try? "\(ok)".write(to: CONFIG_DIR.appendingPathComponent("screen-check"), atomically: true, encoding: .utf8)
            print(ok); exit(0)
        }
        let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/righthand")
        try? FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        freopen(logs.appendingPathComponent("app.log").path, "a", stderr)
        handBackToLaunchd()
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        UNUserNotificationCenter.current().delegate = opener
        app.delegate = delegate
        app.run()
    }
}
