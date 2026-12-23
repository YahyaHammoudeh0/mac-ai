// Is everything Righthand needs there? Its services (do they answer?) and what macOS lets it do. When something is
// missing the menu bar icon gets an orange dot, the menu says what, and the setup window walks through the permissions.
// Without this a service that hung, or a permission that went away with a new build, showed only as nothing happening.

import AppKit
import AVFoundation
import SwiftUI

struct Trouble: Identifiable, Equatable {
    let id: String          // the launchd label
    let title: String       // "Dictation is not answering"
    var tried = false       // restarted from here already, and it is still not answering
}

final class Health: ObservableObject {
    static let shared = Health()

    @Published var troubles: [Trouble] = []
    @Published var micOK = true
    @Published var typeOK = true      // Accessibility
    @Published var seeOK = true       // Screen Recording, as this running copy has it
    @Published var soundOK = true     // what the Mac plays: the other side of calls
    @Published var restarting: Set<String> = []
    @Published var question = false   // a service is down while macOS waits for an answer to a question on screen
    /// Accessibility was allowed after this copy started: the key that summons Righthand is heard only by a new copy.
    @Published var needsRestart = false
    var recording: () -> Bool = { false }   // starting again would cut a recording in two: it waits for the end of it
    var onChange: () -> Void = {}
    private let couldType = AXIsProcessTrusted()
    private var missed: [String: Int] = [:]
    private var restarted: [String: Date] = [:]
    private var timer: Timer?
    private var relaunching = false

    private struct Service { let label: String; let name: String; let port: Int; let path: String }

    /// The adapter for a paid model runs only where one was chosen, on a port that can be changed.
    private var services: [Service] {
        var all = [Service(label: "app.righthand.speech", name: "Dictation", port: 8752, path: "status"),
                   Service(label: "app.righthand.agent", name: "The assistant", port: 8753, path: "status"),
                   Service(label: "app.righthand.llm", name: "The language model", port: 8750, path: "health")]
        if let d = NSDictionary(contentsOfFile: Self.plist("app.righthand.assistant")) {
            let env = d["EnvironmentVariables"] as? [String: String] ?? [:]
            all.append(Service(label: "app.righthand.assistant", name: "The link to \(env["RIGHTHAND_ASSISTANT_VIA"] == "codex" ? "ChatGPT" : "Claude")",
                               port: Int(env["RIGHTHAND_ASSISTANT_PORT"] ?? "") ?? 8757, path: "health"))
        }
        return all
    }

    static func plist(_ label: String) -> String { NSHomeDirectory() + "/Library/LaunchAgents/\(label).plist" }

    var ready: Bool { micOK && typeOK && seeOK && soundOK }
    var fine: Bool { ready && troubles.isEmpty }

    func start() {
        checkPermissions()
        timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in self?.check() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in self?.check() }
    }

    func checkPermissions() {
        let was = [micOK, typeOK, seeOK, soundOK]
        micOK = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        typeOK = AXIsProcessTrusted()
        seeOK = CGPreflightScreenCaptureAccess()
        soundOK = HearsMac.may == .yes
        if was != [micOK, typeOK, seeOK, soundOK] { onChange() }
        if typeOK, !couldType { needsRestart = true }
        if needsRestart, !recording() { relaunch() }
    }

    /// A service counts as down after three checks in a row (45 s): a restart or a busy moment is not trouble.
    func check() {
        checkPermissions()
        for s in services where FileManager.default.fileExists(atPath: Self.plist(s.label)) {
            var req = URLRequest(url: URL(string: "http://127.0.0.1:\(s.port)/\(s.path)")!)
            req.timeoutInterval = 6
            URLSession.shared.dataTask(with: req) { [weak self] _, resp, _ in
                DispatchQueue.main.async { self?.heard(s.label, s.name, answered: resp != nil) }  // any answer will do
            }.resume()
        }
    }

    /// While a permission question of macOS's waits on screen, programs that start from an external drive hang until
    /// it is answered (macOS 27.0). Its window belongs to one known program; whose it is can be read without any permission.
    static func questionOnScreen() -> Bool {
        (CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? [])
            .contains { $0[kCGWindowOwnerName as String] as? String == "UserNotificationCenter" }
    }

    private func heard(_ label: String, _ name: String, answered: Bool) {
        let before = troubles, asked = question
        defer {
            question = !troubles.isEmpty && Self.questionOnScreen()
            if troubles != before || question != asked { onChange() }
        }
        if answered {
            missed[label] = 0; restarted[label] = nil; restarting.remove(label)
            troubles.removeAll { $0.id == label }
        } else if let at = restarted[label], Date().timeIntervalSince(at) < 45 {
            return  // it was just started again: give it time to end, start and load
        } else {
            missed[label, default: 0] += 1
            if missed[label]! >= 3 {
                restarting.remove(label)
                let t = Trouble(id: label, title: "\(name) is not answering", tried: restarted[label] != nil)
                if let i = troubles.firstIndex(where: { $0.id == label }) { troubles[i] = t } else { troubles.append(t); log("health: \(label) is not answering") }
            }
        }
    }

    func restart(_ label: String) {
        restarting.insert(label); restarted[label] = Date(); missed[label] = 0
        log("health: restarting \(label)")
        DispatchQueue.global(qos: .userInitiated).async {
            let target = "\(LoginAgent.domain)/\(label)"
            if LoginAgent.launchctl(["print", target]).isEmpty {  // not loaded at all: load it
                _ = LoginAgent.launchctl(["bootstrap", LoginAgent.domain, Self.plist(label)])
            } else {
                _ = LoginAgent.launchctl(["kickstart", "-k", target])
            }
        }
    }

    /// This running copy only learns that Screen Recording was allowed when it starts again. A second copy of the same
    /// program, started from here, is told the truth now.
    static func screenAllowedByNow(_ done: @escaping (Bool) -> Void) {
        DispatchQueue.global(qos: .utility).async {
            let p = Process(), out = Pipe()
            p.executableURL = Bundle.main.executableURL; p.arguments = ["--check-screen"]
            p.standardOutput = out; p.standardError = FileHandle.nullDevice
            var ok = false
            if (try? p.run()) != nil {
                ok = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self).contains("true")
                p.waitUntilExit()
            }
            DispatchQueue.main.async { done(ok) }
        }
    }

    /// Start again under the launch agent (macOS hands some permissions to a program only as it starts).
    func relaunch() {
        guard !relaunching else { return }
        relaunching = true
        Pref.setupOpen = true      // the new copy goes on with the setup window
        log("starting again, to pick up a permission")
        let target = "\(LoginAgent.domain)/\(LoginAgent.label)"
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = LoginAgent.launchctl(["print", target]).isEmpty
            ? ["-c", "sleep 1; /usr/bin/open -n \"$0\"", Bundle.main.bundlePath]
            : ["-c", "sleep 0.5; /bin/launchctl kickstart -k \(target)"]
        try? p.run()
        if p.arguments?[1].contains("open -n") == true { NSApp.terminate(nil) }
    }
}

// MARK: - The setup window

final class SetupModel: ObservableObject {
    @Published var health = Health.shared
    @Published var asked: Set<String> = []     // permissions whose button was pressed in this window
    private var timer: Timer?

    func watch() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in self?.look() }
        look()
    }
    func rest() { timer?.invalidate(); timer = nil }

    private func look() {
        health.checkPermissions()  // starts Righthand again by itself once that is what is missing
        objectWillChange.send()
        if !health.seeOK, !health.needsRestart, asked.contains("see") {
            Health.screenAllowedByNow { [weak self] ok in if ok { self?.health.needsRestart = true } }
        }
    }

    func allow(_ what: String) {
        let again = asked.contains(what)
        asked.insert(what)
        switch what {
        case "hear":
            if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined { AVCaptureDevice.requestAccess(for: .audio) { _ in } }
            else { openPrivacyPane("Privacy_Microphone") }
        case "sound":
            if HearsMac.may == .unasked, !again { HearsMac.ask() } else { openPrivacyPane("Privacy_ScreenCapture") }
        case "type":
            // macOS puts Righthand in the list only when it asks this way; its window has a button to the list
            if again { openPrivacyPane("Privacy_Accessibility") }
            else { _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary) }
        default:
            if again || !CGRequestScreenCaptureAccess() { openPrivacyPane("Privacy_ScreenCapture") }
        }
    }
}

struct SetupView: View {
    @ObservedObject var m: SetupModel
    var onDone: () -> Void
    var onTry: () -> Void
    private var done: Bool { m.health.ready && !m.health.needsRestart }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 14) {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 52, height: 52)
                VStack(alignment: .leading, spacing: 3) {
                    Text(done ? "Righthand is ready" : "Righthand needs your permission").font(.title2.weight(.semibold))
                    Text(done ? "Three things to know:" : "macOS asks you to allow each of these once. This window follows along.")
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.bottom, 18)
            if done { howTo } else { steps }
            Spacer(minLength: 16)
            footer
        }
        .padding(24)
        .frame(width: 540, height: 560, alignment: .topLeading)
    }

    private var steps: some View {
        VStack(alignment: .leading, spacing: 10) {
            row("hear", "Microphone", "To hear you when you dictate, and to record calls.", "mic.fill", m.health.micOK, nil)
            row("type", "Accessibility", "To notice the Right Option key, and to type and click for you.", "keyboard.fill", m.health.typeOK,
                "In the list that opens, turn on Righthand. If it is already on and this still waits, turn it off and on again.")
            row("sound", "System Audio Recording", "To hear the other side of calls, and what the Mac plays when you want subtitles.", "speaker.wave.2.fill", m.health.soundOK,
                "In the list that opens, further down under System Audio Recording Only, turn on Righthand.")
            row("see", "Screen Recording", "To see what you ask about, and who is talking in a call.", "eye.fill", m.health.seeOK,
                "In the list that opens, turn on Righthand. If macOS offers to quit and reopen it, say yes; otherwise it starts again by itself.")
            if m.health.needsRestart {
                HStack {
                    Text("Allowed. Righthand starts again to use it as soon as the call being recorded is over.").foregroundStyle(.secondary)
                    Button("Start Again Now") { m.health.relaunch() }.help("The recording ends here, and its notes are written.")
                }.font(.callout)
            }
        }
    }

    private func row(_ id: String, _ title: String, _ why: String, _ symbol: String, _ ok: Bool, _ how: String?) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: symbol).font(.system(size: 15)).foregroundStyle(ok ? Color.secondary : Color.accentColor).frame(width: 22).padding(.top, 2)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).fontWeight(.medium)
                Text(why).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if !ok, m.asked.contains(id), let how { Text(how).font(.callout).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true) }
            }
            Spacer(minLength: 8)
            if ok { Label("Allowed", systemImage: "checkmark.circle.fill").foregroundStyle(.green) }
            else { Button(m.asked.contains(id) ? "Open the List" : "Allow…") { m.allow(id) } }
        }
        .padding(12)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var howTo: some View {
        VStack(alignment: .leading, spacing: 14) {
            tip("mic.fill", "Hold Right Option and talk", "Let go, and your words are typed into the app you are in.")
            tip("option", "Double-tap Right Option", "Ask about what is on your screen, or say what to do. Tap, then hold, to speak instead of typing.")
            tip("escape", "Press Esc", "Stops whatever it is doing. Moving the mouse or typing makes it wait for you.")
        }
    }

    private func tip(_ symbol: String, _ title: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: symbol).font(.system(size: 17)).foregroundStyle(Color.accentColor).frame(width: 26).padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) { Text(title).fontWeight(.medium); Text(text).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
        }
    }

    private var footer: some View {
        HStack {
            if done {
                Spacer()
                Button("Try It") { onTry() }
                Button("Done") { onDone() }.keyboardShortcut(.defaultAction)
            } else {
                Button("Show Righthand in Finder") { NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL]) }
                    .help("If Righthand is not in the list, drag it there from Finder.")
                Spacer()
                Button("Later") { onDone() }
            }
        }
    }
}

final class SetupWindow: NSObject, NSWindowDelegate {
    private var window: NSWindow?
    let model = SetupModel()
    var onTry: () -> Void = {}

    func show() {
        if window == nil {
            let view = SetupView(m: model, onDone: { [weak self] in self?.window?.close() },
                                 onTry: { [weak self] in self?.window?.close(); self?.onTry() })
            let w = NSWindow(contentViewController: NSHostingController(rootView: view))
            w.title = "Set Up Righthand"
            w.styleMask = [.titled, .closable]
            w.isReleasedWhenClosed = false
            w.delegate = self
            w.center()
            window = w
        }
        Pref.setupShown = Date()
        model.watch()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ n: Notification) { model.rest(); Pref.setupOpen = false }
}
