// Native-looking UI for Righthand: copilot panel, settings window, dictation HUD, main menu.
// System materials, colors and SF Symbols only, so everything follows light/dark mode and the accent color.

import AppKit
import AVFoundation
import SwiftUI

// MARK: - Shared window helpers

/// Vibrant window background (like Control Center / Spotlight) hosting a SwiftUI view.
func vibrantHost<V: View>(_ view: V, material: NSVisualEffectView.Material) -> NSView {
    let fx = NSVisualEffectView()
    fx.material = material
    fx.blendingMode = .behindWindow
    fx.state = .active
    let host = NSHostingView(rootView: view)
    host.translatesAutoresizingMaskIntoConstraints = false
    fx.addSubview(host)
    NSLayoutConstraint.activate([
        host.leadingAnchor.constraint(equalTo: fx.leadingAnchor), host.trailingAnchor.constraint(equalTo: fx.trailingAnchor),
        host.topAnchor.constraint(equalTo: fx.topAnchor), host.bottomAnchor.constraint(equalTo: fx.bottomAnchor),
    ])
    return fx
}

/// Set RIGHTHAND_SHOW_IN_CAPTURE=1 to let screenshots see the copilot (for testing); normally it is hidden from sharing.
let SHOW_IN_CAPTURE = ProcessInfo.processInfo.environment["RIGHTHAND_SHOW_IN_CAPTURE"] == "1"

// MARK: - Copilot panel

struct SuggestionStyle { let label: String; let symbol: String; let tint: Color }

func suggestionStyle(_ kind: String) -> SuggestionStyle {
    switch kind {
    case "answer": return .init(label: "Say", symbol: "text.bubble.fill", tint: .blue)
    case "ask": return .init(label: "Ask", symbol: "questionmark.bubble.fill", tint: .purple)
    case "point": return .init(label: "Raise", symbol: "lightbulb.fill", tint: .yellow)
    case "risk": return .init(label: "Check", symbol: "exclamationmark.triangle.fill", tint: .orange)
    case "ref": return .init(label: "GitHub", symbol: "arrow.triangle.pull", tint: .green)
    default: return .init(label: "Note", symbol: "note.text", tint: .secondary)
    }
}

struct SuggestionRow: View {
    let s: Suggestion
    @State private var hover = false

    var body: some View {
        let st = suggestionStyle(s.kind)
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: st.symbol).foregroundStyle(st.tint).font(.system(size: 15)).frame(width: 18).padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                Text(st.label).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                Text(s.text).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
            Button {
                NSPasteboard.general.clearContents(); NSPasteboard.general.setString(s.text, forType: .string)
            } label: { Image(systemName: "doc.on.doc") }
                .buttonStyle(.borderless).foregroundStyle(.secondary).help("Copy").opacity(hover ? 1 : 0)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .onHover { hover = $0 }
    }
}

/// "Your GitHub" brief fetched when the meeting starts: collapsed by default, one line per PR or issue.
struct BriefView: View {
    let text: String
    @AppStorage("briefExpanded") private var expanded = false

    struct Item: Identifiable { let title: String; var status = ""; var id: String { title } }
    struct Group: Identifiable { let title: String; var items: [Item] = []; var id: String { title } }
    /// The brief is plain text: "Group:" lines, "- item" lines, and indented status lines under an item.
    var groups: [Group] {
        var out: [Group] = []
        for line in text.split(separator: "\n").map(String.init) {
            if line.hasPrefix("- ") {
                guard !out.isEmpty, line != "- none" else { continue }
                out[out.count - 1].items.append(Item(title: short(String(line.dropFirst(2)))))
            } else if line.hasPrefix("  ") {
                guard let g = out.indices.last, let i = out[g].items.indices.last, out[g].items[i].status.isEmpty else { continue }
                out[g].items[i].status = line.trimmingCharacters(in: .whitespaces)
                    .replacingOccurrences(of: "pull request, ", with: "").replacingOccurrences(of: "issue, ", with: "")
                    .replacingOccurrences(of: "mergeable mergeable", with: "mergeable")
            } else {
                out.append(Group(title: line.components(separatedBy: " (").first!.replacingOccurrences(of: ":", with: "")))
            }
        }
        return out
    }

    /// "owner/repo#12 Title · updated 2026-12-05" -> "repo#12 Title"
    func short(_ item: String) -> String {
        let line = item.components(separatedBy: " · updated").first ?? item
        guard let hash = line.firstIndex(of: "#"), let slash = line[..<hash].lastIndex(of: "/") else { return line }
        return String(line[line.index(after: slash)...])
    }

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(groups) { g in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(g.title).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        if g.items.isEmpty { Text("None").font(.callout).foregroundStyle(.tertiary) }
                        ForEach(g.items) { item in
                            VStack(alignment: .leading, spacing: 0) {
                                Text(item.title).font(.callout).lineLimit(2).textSelection(.enabled)
                                if !item.status.isEmpty {
                                    Text(item.status).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                }
                            }
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 6)
        } label: {
            Label("Your GitHub", systemImage: "arrow.triangle.pull").font(.subheadline.weight(.semibold))
        }
        .padding(10)
        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

struct CopilotView: View {
    @ObservedObject var model: LiveModel

    var active: Bool { model.state?.active == true }
    var suggestions: [Suggestion] { model.state?.suggestions ?? [] }
    var captions: [Caption] { Array((model.state?.captions ?? []).suffix(5)) }
    func clock(_ s: Int) -> String { String(format: "%d:%02d", s / 60, s % 60) }

    var body: some View {
        VStack(spacing: 0) {
            header.padding(.horizontal, 14).padding(.bottom, 10)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    if let brief = model.state?.brief, !brief.isEmpty { BriefView(text: brief) }
                    if suggestions.isEmpty {
                        ContentUnavailableView {
                            Label(active ? "Listening" : "No Meeting", systemImage: active ? "waveform" : "moon.zzz")
                        } description: {
                            Text(active ? "Suggestions appear as the conversation develops." : "The copilot starts when a call begins.")
                        }
                        .padding(.top, 20)
                    }
                    ForEach(suggestions) { SuggestionRow(s: $0) }
                }
                .padding(12)
            }
            .frame(maxHeight: .infinity)
            if model.asking || model.answer != nil { answer }
            Divider()
            askBar.padding(12)
            if !captions.isEmpty {
                Divider()
                transcript.padding(.horizontal, 14).padding(.vertical, 10)
            }
        }
        .frame(minWidth: 320, minHeight: 380)
    }

    var header: some View {
        HStack(spacing: 10) {
            Image(systemName: active ? "record.circle.fill" : "record.circle")
                .font(.title2).foregroundStyle(active ? Color.red : Color.secondary)
                .symbolEffect(.pulse, isActive: active)
            VStack(alignment: .leading, spacing: 1) {
                Text(active ? (model.state?.app ?? "Meeting") : "Not Recording").font(.headline)
                Text(active ? "Recording · \(clock(model.state?.elapsed ?? 0))" : "Copilot")
                    .font(.subheadline).foregroundStyle(.secondary).monospacedDigit()
            }
            Spacer()
            if model.state?.thinking == true {
                if let status = model.state?.status, !status.isEmpty {
                    Text(status).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                }
                ProgressView().controlSize(.small)
            }
            Button(action: model.refresh) { Image(systemName: "arrow.clockwise") }
                .buttonStyle(.borderless).help("Refresh suggestions").disabled(!active)
        }
    }

    var answer: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label("Answer", systemImage: "sparkles").font(.subheadline.weight(.semibold)).foregroundStyle(.secondary)
                Spacer()
                if !model.asking {
                    Button { model.answer = nil } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.borderless).foregroundStyle(.secondary).help("Dismiss")
                }
            }
            if model.asking {
                // The answer streams in: show what has been written so far.
                let partial = model.state?.answer?.partial == true ? (model.state?.answer?.a ?? "") : ""
                if partial.isEmpty {
                    HStack(spacing: 6) { ProgressView().controlSize(.small); Text("Thinking…").foregroundStyle(.secondary) }
                } else {
                    ScrollView {
                        Text(partial).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 150)
                }
            } else {
                ScrollView {
                    Text(model.answer ?? "").textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 150)
            }
        }
        .padding(10)
        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .padding(.horizontal, 12).padding(.bottom, 10)
    }

    var askBar: some View {
        HStack(spacing: 8) {
            TextField("Ask about this meeting", text: $model.question)
                .textFieldStyle(.roundedBorder).controlSize(.large)
                .onSubmit(model.ask).disabled(model.asking)
            Button(action: model.ask) { Image(systemName: "arrow.up.circle.fill").font(.title2) }
                .buttonStyle(.borderless)
                .disabled(model.asking || model.question.trimmingCharacters(in: .whitespaces).isEmpty)
                .help("Ask")
        }
    }

    var transcript: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Live Transcript").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            ForEach(captions) { c in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(c.who == "Me" ? "You" : "Them").font(.caption.weight(.semibold))
                        .foregroundStyle(c.who == "Me" ? Color.accentColor : Color.secondary)
                        .frame(width: 34, alignment: .leading)
                    Text(c.text).font(.callout).lineLimit(2)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

final class CopilotPanel: NSPanel {
    override var canBecomeKey: Bool { true }

    static func make(model: LiveModel) -> CopilotPanel {
        let p = CopilotPanel(contentRect: NSRect(x: 0, y: 0, width: 360, height: 540),
                             styleMask: [.titled, .closable, .resizable, .nonactivatingPanel, .fullSizeContentView],
                             backing: .buffered, defer: false)
        p.title = "Copilot"
        p.titleVisibility = .hidden
        p.titlebarAppearsTransparent = true
        p.isMovableByWindowBackground = true
        p.isFloatingPanel = true
        p.level = .floating
        p.hidesOnDeactivate = false
        p.isReleasedWhenClosed = false
        p.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none  // invisible to screen sharing and screenshots
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.standardWindowButton(.miniaturizeButton)?.isHidden = true
        p.standardWindowButton(.zoomButton)?.isHidden = true
        p.contentView = vibrantHost(CopilotView(model: model), material: .sidebar)
        if let screen = NSScreen.main?.visibleFrame {
            p.setFrameOrigin(NSPoint(x: screen.maxX - 376, y: screen.maxY - 556))
        }
        p.setFrameAutosaveName("RighthandCopilot")
        return p
    }
}

// MARK: - Dictation HUD

final class HUDModel: ObservableObject {
    enum Phase { case listening, transcribing, blocked }  // blocked: it heard you but macOS will not let it type
    @Published var phase = Phase.listening
}

struct HUDView: View {
    @ObservedObject var m: HUDModel
    var body: some View {
        if m.phase == .blocked {
            Button { openPrivacyPane("Privacy_Accessibility") } label: {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill").font(.system(size: 14, weight: .semibold)).foregroundStyle(.orange)
                    Text("Righthand needs Accessibility to type. Your words are copied: click here to allow it, then paste.")
                        .font(.system(size: 12.5, weight: .medium)).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 16).frame(maxWidth: .infinity, maxHeight: .infinity).contentShape(Rectangle())
            }.buttonStyle(.plain)
        } else { status }
    }

    var status: some View {
        HStack(spacing: 8) {
            Image(systemName: m.phase == .listening ? "waveform" : "text.bubble")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(m.phase == .listening ? Color.accentColor : Color.secondary)
                .symbolEffect(.variableColor.iterative, isActive: m.phase == .listening)
            Text(m.phase == .listening ? "Listening" : "Transcribing").font(.system(size: 13, weight: .medium))
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

final class DictationHUD {
    let model = HUDModel()
    private lazy var panel: NSPanel = {
        let size = NSSize(width: 150, height: 38)
        let p = NSPanel(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = true
        p.level = .statusBar
        p.ignoresMouseEvents = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let fx = vibrantHost(HUDView(m: model), material: .hudWindow) as! NSVisualEffectView
        let r = size.height / 2
        fx.maskImage = NSImage(size: NSSize(width: r * 2 + 1, height: r * 2), flipped: false) { rect in
            NSBezierPath(roundedRect: rect, xRadius: r, yRadius: r).fill(); return true
        }
        fx.maskImage?.capInsets = NSEdgeInsets(top: r, left: r, bottom: r, right: r)
        fx.maskImage?.resizingMode = .stretch
        p.contentView = fx
        return p
    }()

    private var shown = 0

    func show(_ phase: HUDModel.Phase) {
        model.phase = phase
        shown += 1
        let blocked = phase == .blocked
        panel.setContentSize(blocked ? NSSize(width: 400, height: 52) : NSSize(width: 150, height: 38))
        panel.ignoresMouseEvents = !blocked
        if blocked {  // stays long enough to read, and goes by itself
            let this = shown
            DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in if self?.shown == this { self?.hide() } }
        }
        let screen = NSScreen.screens.first { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) } ?? NSScreen.main
        if let f = screen?.visibleFrame {
            panel.setFrameOrigin(NSPoint(x: f.midX - panel.frame.width / 2, y: f.minY + 72))
        }
        panel.orderFrontRegardless()
    }

    func hide() { shown += 1; panel.orderOut(nil) }
}

// MARK: - Settings window

func appDisplayName(_ bundle: String) -> String {
    if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) {
        return FileManager.default.displayName(atPath: url.path).replacingOccurrences(of: ".app", with: "")
    }
    return bundle
}

func openPrivacyPane(_ anchor: String) {
    NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?\(anchor)")!)
}

/// Login start is handled by the app.righthand.app launch agent; this flips its enabled state.
enum LoginAgent {
    static let label = "app.righthand.app"
    static var domain: String { "gui/\(getuid())" }

    static func launchctl(_ args: [String]) -> String {
        let p = Process(); p.executableURL = URL(fileURLWithPath: "/bin/launchctl"); p.arguments = args
        let out = Pipe(); p.standardOutput = out; p.standardError = Pipe()
        do { try p.run() } catch { return "" }
        let data = out.fileHandleForReading.readDataToEndOfFile(); p.waitUntilExit()
        return String(decoding: data, as: UTF8.self)
    }

    static var enabled: Bool {
        let line = launchctl(["print-disabled", domain]).split(separator: "\n").first { $0.contains("\"\(label)\"") }
        guard let line else { return true }
        return !(line.contains("disabled") || line.contains("true"))
    }

    static func set(_ on: Bool) { _ = launchctl([on ? "enable" : "disable", "\(domain)/\(label)"]) }
}

final class SettingsModel: ObservableObject {
    @Published var ignored = Pref.ignored
    @Published var speechUp = false
    @Published var llmUp = false
    @Published var llmDetail = "Checking…"
    @Published var micOK = false
    @Published var axOK = false
    @Published var screenOK = false
    @Published var openAtLogin = LoginAgent.enabled
    // Connections: what the agent reports (GET /connections), kept as the few values the rows show
    @Published var ghInstalled = true
    @Published var ghConnected = false
    @Published var ghAccount = ""
    @Published var ghCode = ""
    @Published var ghError = ""
    @Published var noteFolders: [(path: String, source: String, notes: Int, missing: Bool)] = []
    @Published var copilot: [String: Bool] = [:]
    @Published var profileFilled = true
    @Published var scriptsOff: [String] = []
    @Published var agentUp = true
    @Published var cloudModel = ""
    @Published var assistantModel = ""   // set when Ask Righthand has a model of its own (Claude): "claude-haiku-5-5 at Anthropic"
    @Published var assistantDetail = ""
    @Published var assistantUp = false
    @Published var assistantShown = false
    @Published var assistantRow = "Ask Righthand's model"   // "Claude" when it is the model for everything

    private func agentPost(_ path: String, _ body: [String: Any], then: (([String: Any]) -> Void)? = nil) {
        var req = URLRequest(url: AGENT.appendingPathComponent(path))
        req.httpMethod = "POST"; req.timeoutInterval = 40
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
            DispatchQueue.main.async { then?(obj); self.refreshConnections() }
        }.resume()
    }

    /// Where what he asks and shows goes: said in full wherever the model is named.
    var modelNote: String {
        let change = "To change this, run ./install.sh --reconfigure in Righthand's folder."
        if !cloudModel.isEmpty {
            return "The model is in the cloud (\(cloudModel)): your questions, what is on your screen when you ask, what Righthand looks up to answer (notes, meetings, GitHub), and the text of your meetings are sent there. \(change)"
        }
        if !assistantModel.isEmpty {
            return "Ask Righthand uses \(assistantModel): what you ask, what is on your screen when you ask, and what it looks up to answer (notes, past meetings, GitHub) are sent there. Dictation and meeting notes use the model on this Mac and stay here. \(change)"
        }
        return "The model runs on this Mac: nothing you ask or show leaves it. To choose another, run ./install.sh --reconfigure in Righthand's folder."
    }

    func refreshConnections() {
        URLSession.shared.dataTask(with: AGENT.appendingPathComponent("connections")) { data, _, _ in
            let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                self.agentUp = obj != nil
                guard let obj else { return }
                let gh = obj["github"] as? [String: Any] ?? [:]
                self.ghInstalled = gh["installed"] as? Bool ?? false
                self.ghConnected = gh["connected"] as? Bool ?? false
                self.ghAccount = gh["account"] as? String ?? ""
                self.ghCode = gh["code"] as? String ?? ""
                if self.ghConnected { self.ghError = "" } else if let e = gh["error"] as? String, !e.isEmpty { self.ghError = e }
                self.noteFolders = ((obj["notes"] as? [String: Any])?["folders"] as? [[String: Any]] ?? []).map {
                    (path: $0["path"] as? String ?? "", source: $0["source"] as? String ?? "", notes: $0["notes"] as? Int ?? 0,
                     missing: $0["missing"] as? Bool ?? false)
                }
                self.copilot = obj["copilot"] as? [String: Bool] ?? [:]
                self.profileFilled = (obj["profile"] as? [String: Any])?["filled"] as? Bool ?? true
                self.scriptsOff = (obj["browsers"] as? [[String: Any]] ?? []).compactMap { $0["app"] as? String }
                let a = obj["assistant"] as? [String: Any] ?? [:]
                if let host = a["host"] as? String {
                    let everything = (a["scope"] as? String) == "all"
                    self.assistantRow = everything ? "Claude" : "Ask Righthand's model"
                    let model = a["model"] as? String ?? ""
                    let service = a["service"] as? String ?? host
                    let up = a["up"] as? Bool ?? false
                    self.assistantUp = up && (a["key"] as? Bool ?? true)
                    self.assistantModel = everything ? "" : (model.isEmpty ? "a model at \(service)" : "\(model) at \(service)")
                    self.assistantShown = true
                    if !up {
                        self.assistantDetail = "Not running"
                    } else if (a["via"] as? String) == "subscription" {
                        let plan = a["plan"] as? String ?? ""
                        let n = a["requests"] as? Int ?? 0
                        let codex = (a["tool"] as? String) == "codex"
                        if !(a["key"] as? Bool ?? true) {
                            self.assistantDetail = "\(model) · \(codex ? "Codex is not signed in (in Terminal: codex login)" : "Claude Code is not signed in (in Terminal: claude, then /login)")"
                        } else {
                            self.assistantDetail = "\(model) · on your \(plan.isEmpty ? "" : plan + " ")plan, through \(codex ? "Codex" : "Claude Code")" + (n > 0 ? " · \(n) requests since it started" : "")
                        }
                    } else if !(a["key"] as? Bool ?? true) {
                        self.assistantDetail = "\(model) · no key"
                    } else if let spent = a["spent_usd"] as? Double, let n = a["requests"] as? Int, n > 0 {
                        self.assistantDetail = "\(model) · about $\(String(format: spent < 0.1 ? "%.3f" : "%.2f", spent)) for \(n) requests since it started"
                    } else {
                        self.assistantDetail = model
                    }
                } else {
                    self.assistantModel = ""; self.assistantDetail = ""; self.assistantUp = false; self.assistantShown = false
                }
            }
        }.resume()
    }

    func turnOffGitHub() { agentPost("connections/github/off", [:]) }

    /// GitHub's own sign-in: it gives a one-time code, which he types in on github.com. Nothing to restart after.
    func connectGitHub() {
        ghError = ""
        agentPost("connections/github/login", [:]) { r in
            if let code = r["code"] as? String, !code.isEmpty {
                self.ghCode = code
                NSPasteboard.general.clearContents(); NSPasteboard.general.setString(code, forType: .string)
                if let url = URL(string: r["url"] as? String ?? "https://github.com/login/device") { NSWorkspace.shared.open(url) }
            } else if r["connected"] as? Bool != true {  // already signed in on this Mac: pressing Connect was the yes
                self.ghError = r["error"] as? String ?? "Could not start the sign-in."
            }
        }
    }

    func addNotesFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true; panel.canChooseFiles = false; panel.allowsMultipleSelection = false
        panel.prompt = "Add"; panel.message = "Choose a folder of notes (Markdown files). Righthand only reads them."
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK, let url = panel.url { agentPost("connections/notes", ["add": url.path]) }
    }

    func removeNotesFolder(_ path: String) { agentPost("connections/notes", ["remove": path]) }
    func setCopilot(_ source: String, _ on: Bool) { copilot[source] = on; agentPost("connections/copilot", ["sources": [source: on]]) }

    func refresh() {
        refreshConnections()
        ignored = Pref.ignored
        micOK = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        axOK = AXIsProcessTrusted()
        screenOK = CGPreflightScreenCaptureAccess()
        URLSession.shared.dataTask(with: SPEECH.appendingPathComponent("status")) { data, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200 && data != nil
            DispatchQueue.main.async { self.speechUp = ok }
        }.resume()
        URLSession.shared.dataTask(with: URL(string: "http://127.0.0.1:8750/status")!) { data, _, _ in
            let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            let state = obj?["backend"] as? String ?? "offline"
            let path = obj?["model"] as? String ?? ""
            let name = path.split(separator: "/").first { $0.hasPrefix("models--") }.map { String($0.dropFirst(8)) }
                ?? (path.isEmpty ? "" : URL(fileURLWithPath: path).lastPathComponent)
            let label = ["running": "Loaded", "starting": "Loading…", "stopped": "Not loaded"][state] ?? "Offline"
            let cloud = obj?["cloud"] as? String ?? ""
            DispatchQueue.main.async {
                self.llmUp = state == "running"
                let host = URL(string: cloud)?.host ?? cloud
                // an address on this Mac is an adapter in front of the real service, not where the model is
                self.cloudModel = cloud.isEmpty ? "" : (["127.0.0.1", "localhost", "::1"].contains(host) ? "\(name), through an adapter on this Mac" : "\(name) at \(host)")
                self.llmDetail = !cloud.isEmpty ? "\(name) · in the cloud" : (name.isEmpty ? label : "\(name) · \(label)")
            }
        }.resume()
    }

    func allow(_ bundle: String) { Pref.ignored.removeAll { $0 == bundle }; ignored = Pref.ignored }
    func setLogin(_ on: Bool) { LoginAgent.set(on); openAtLogin = LoginAgent.enabled }
}

struct SettingsView: View {
    @ObservedObject var m: SettingsModel
    @AppStorage("autoRecord") var autoRecord = true
    @AppStorage("showCopilot") var showCopilot = true
    @AppStorage("barTextSize") var barTextSize = 21.0
    @AppStorage("cleanDictation") var cleanDictation = false
    @AppStorage("liveDictation") var liveDictation = true
    @AppStorage("copilotStyle") var copilotStyle = "bar"
    @AppStorage("assistantStyle") var assistantStyle = "notch"
    @AppStorage("askBeforeActing") var askBeforeActing = false
    @AppStorage("reviewRisky") var reviewRisky = true
    @AppStorage("yieldToUser") var yieldToUser = true
    @AppStorage("showHands") var showHands = true
    @AppStorage("smoothPointer") var smoothPointer = false

    var body: some View {
        Form {
            Section {
                // GitHub
                LabeledContent {
                    if !m.ghInstalled {
                        Button("Copy Command") {
                            NSPasteboard.general.clearContents(); NSPasteboard.general.setString("brew install gh", forType: .string)
                        }
                    } else if !m.ghCode.isEmpty {
                        HStack(spacing: 8) {
                            Text(m.ghCode).font(.system(.body, design: .monospaced).weight(.semibold)).textSelection(.enabled)
                            ProgressView().controlSize(.small)
                        }
                    } else if m.ghConnected {
                        HStack(spacing: 8) {
                            Circle().fill(Color.green).frame(width: 8, height: 8); Text(m.ghAccount).foregroundStyle(.secondary)
                            Button("Turn Off") { m.turnOffGitHub() }
                        }
                    } else {
                        Button("Connect…") { m.connectGitHub() }
                    }
                } label: {
                    Text("GitHub")
                    if !m.ghInstalled {
                        Text("Needs GitHub's command line tool. In Terminal: brew install gh, then come back here.")
                    } else if !m.ghCode.isEmpty {
                        Text("Type this code on the GitHub page that just opened (it is copied already). This row updates by itself.")
                    } else if !m.ghError.isEmpty {
                        Text(m.ghError).foregroundStyle(.orange)
                    } else {
                        Text(m.ghConnected ? "Righthand reads your open pull requests and issues, and what your projects are: each repository's README, documentation and files. It never writes. Turn Off stops Righthand reading it; the Mac's own GitHub command line sign-in, which other tools use too, stays (gh auth logout in Terminal ends that)."
                                           : "Lets Righthand read your open pull requests and issues and your repositories' documentation, for meetings and questions. It never writes.")
                    }
                }
                // Notes
                ForEach(m.noteFolders, id: \.path) { f in
                    LabeledContent {
                        HStack(spacing: 8) {
                            Text(f.missing ? "Not found" : "\(f.notes) notes").foregroundStyle(f.missing ? Color.orange : Color.secondary)
                            if f.source == "added" { Button("Remove") { m.removeNotesFolder(f.path) } }
                        }
                    } label: {
                        Text((f.path as NSString).lastPathComponent)
                        Text(f.source == "obsidian" ? "Obsidian vault · \((f.path as NSString).abbreviatingWithTildeInPath)"
                                                    : (f.path as NSString).abbreviatingWithTildeInPath)
                    }
                }
                LabeledContent {
                    Button("Add Folder…") { m.addNotesFolder() }
                } label: {
                    Text(m.noteFolders.isEmpty ? "Notes" : "More notes")
                    Text(m.noteFolders.isEmpty ? "Any folder of Markdown notes. Obsidian vaults on this Mac are found by themselves."
                                               : "Any folder of Markdown notes. Righthand only reads them.")
                }
                // What the meeting copilot may read
                LabeledContent {
                    HStack(spacing: 12) {
                        ForEach(["github", "notes", "meetings"], id: \.self) { src in
                            Toggle(["github": "GitHub", "notes": "Notes", "meetings": "Past meetings"][src] ?? src,
                                   isOn: Binding(get: { m.copilot[src] ?? true }, set: { m.setCopilot(src, $0) }))
                                .toggleStyle(.checkbox)
                        }
                    }
                } label: { Text("In meetings, read"); Text("What the copilot may look things up in during a call.") }
                ForEach(m.scriptsOff, id: \.self) { app in
                    LabeledContent {
                        Circle().fill(Color.orange).frame(width: 8, height: 8)
                    } label: {
                        Text("\(app): pages are read from pictures")
                        Text("Slower, and it misses things. To fix: in \(app)'s menu bar, View > Developer > Allow JavaScript from Apple Events.")
                    }
                }
                LabeledContent("Model") {
                    HStack(spacing: 6) { Circle().fill(m.llmUp ? Color.green : Color.orange).frame(width: 8, height: 8); Text(m.llmDetail).foregroundStyle(.secondary) }
                }
                if m.assistantShown {
                    LabeledContent(m.assistantRow) {
                        HStack(spacing: 6) { Circle().fill(m.assistantUp ? Color.green : Color.orange).frame(width: 8, height: 8); Text(m.assistantDetail).foregroundStyle(.secondary) }
                    }
                }
                Text(m.modelNote).font(.footnote).foregroundStyle(.secondary)
                if !m.profileFilled {
                    LabeledContent {
                        Button("Edit…") { NSWorkspace.shared.open(CONFIG_DIR.appendingPathComponent("copilot-context.md")) }
                    } label: {
                        Text("About you").foregroundStyle(.orange)
                        Text("Not filled in yet. A few lines on who you are and what you work on make answers and meeting suggestions fit you.")
                    }
                }
                if !m.agentUp { Text("The assistant service is not answering, so connections cannot be shown.").foregroundStyle(.orange) }
            } header: { Text("Connections") }

            Section {
                LabeledContent("Shortcut") { Text("Hold Right Option").foregroundStyle(.secondary) }
                Toggle(isOn: $liveDictation) {
                    Text("Type as you speak")
                    Text("Words appear while you hold the key and are corrected in place. Off: the text arrives in one piece when you let go.")
                }
                Toggle(isOn: $cleanDictation) {
                    Text("Clean up with AI")
                    Text("Removes filler words and applies corrections like “no, I mean…”. A little slower.")
                }
            } header: { Text("Dictation") }

            Section {
                LabeledContent("Shortcut") {
                    Text("Double-tap Right Option").foregroundStyle(.secondary)
                }
                LabeledContent("Speak") {
                    Text("Tap, then hold Right Option").foregroundStyle(.secondary)
                }
                Picker("Opens in", selection: $assistantStyle) {
                    Text("The notch").tag("notch"); Text("A floating bar").tag("bar")
                }
                Toggle(isOn: $askBeforeActing) {
                    Text("Ask before acting")
                    Text("Off (the default): Righthand clicks and types without asking first. Esc stops it. On: an Allow card before every action.")
                }
                Toggle(isOn: $reviewRisky) {
                    Text("Look first before it sends or deletes")
                    Text("Anything that sends, posts, pays for or deletes something waits for your yes, even when it acts without asking.")
                }
                Toggle(isOn: $yieldToUser) {
                    Text("Wait while I use the Mac")
                    Text("Move the mouse or type while it works and its hands stop; they go on when you pause. Speak or type to it to change what it does.")
                }
                Toggle(isOn: $showHands) {
                    Text("Show where it clicks")
                    Text("A ring where it clicks and a line where it drags.")
                }
                Toggle(isOn: $smoothPointer) {
                    Text("Show the pointer moving")
                    Text("The pointer travels to where it acts instead of jumping there. Easier to follow, a tenth of a second slower per step.")
                }
            } header: { Text("Ask Righthand") } footer: {
                Text("Sees the app you are in, answers with the local model, and can work your Mac for you: it looks at the screen, clicks, drags, types and uses your apps, and can point things out on screen. Press Esc to stop it.")
            }

            Section("Meetings") {
                Toggle(isOn: $autoRecord) {
                    Text("Record calls automatically")
                    Text("Starts when any app uses the microphone for a few seconds.")
                }
                Toggle("Show copilot during calls", isOn: $showCopilot)
                Picker("Copilot shows as", selection: $copilotStyle) {
                    Text("Bar under the camera").tag("bar"); Text("The notch").tag("notch")
                }
                Picker("Copilot text size", selection: $barTextSize) {
                    Text("Small").tag(17.0); Text("Medium").tag(21.0); Text("Large").tag(26.0); Text("Extra large").tag(32.0)
                }
                LabeledContent("Notes") { Button("Open Meetings Folder") { NSWorkspace.shared.open(MEETINGS_DIR) } }
            }

            if !m.ignored.isEmpty {
                Section("Never Recorded") {
                    ForEach(m.ignored, id: \.self) { b in
                        LabeledContent(appDisplayName(b)) { Button("Allow") { m.allow(b) } }
                    }
                }
            }

            Section("Personalization") {
                LabeledContent {
                    HStack(spacing: 8) {
                        if !m.profileFilled { Text("Not filled in yet").foregroundStyle(.orange) }
                        Button("Edit…") { NSWorkspace.shared.open(CONFIG_DIR.appendingPathComponent("copilot-context.md")) }
                    }
                } label: { Text("About you"); Text("A few lines on who you are and what you work on, so answers and meeting suggestions fit you.") }
                LabeledContent {
                    Button("Edit…") { NSWorkspace.shared.open(CONFIG_DIR.appendingPathComponent("hotwords.txt")) }
                } label: { Text("Names and terms"); Text("Words the recognizer should always get right.") }
            }

            Section("Status") {
                status("Speech", ok: m.speechUp, m.speechUp ? "Running" : "Not running")
                status("Language model", ok: m.llmUp, m.llmDetail)
                if m.assistantShown { status(m.assistantRow, ok: m.assistantUp, m.assistantDetail) }
                if !m.cloudModel.isEmpty || !m.assistantModel.isEmpty {
                    Text(m.modelNote).font(.footnote).foregroundStyle(.secondary)
                }
                permission("Microphone", ok: m.micOK, pane: "Privacy_Microphone")
                permission("Accessibility", ok: m.axOK, pane: "Privacy_Accessibility", note: "Needed for dictation and for Ask Righthand to click and type.")
                permission("Screen Recording", ok: m.screenOK, pane: "Privacy_ScreenCapture",
                           note: "Needed for Ask Righthand to see the screen. Turn on Righthand, then quit and reopen it.")
                LabeledContent {
                    Button("Open Settings") { openPrivacyPane("Privacy_ScreenCapture") }
                } label: { Text("System audio"); Text("Allow under Screen & System Audio Recording to capture calls.") }
            }

            Section {
                Toggle("Open at login", isOn: Binding(get: { m.openAtLogin }, set: { m.setLogin($0) }))
            }
        }
        .formStyle(.grouped)
        .frame(minWidth: 460, idealWidth: 480, minHeight: 420, idealHeight: 640)
        .task {
            while !Task.isCancelled {
                m.refresh()
                try? await Task.sleep(nanoseconds: 3_000_000_000)
            }
        }
    }

    func status(_ title: String, ok: Bool, _ detail: String) -> some View {
        LabeledContent(title) {
            HStack(spacing: 6) {
                Circle().fill(ok ? Color.green : Color.orange).frame(width: 8, height: 8)
                Text(detail).foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder
    func permission(_ title: String, ok: Bool, pane: String, note: String? = nil) -> some View {
        LabeledContent {
            if ok {
                Label("Allowed", systemImage: "checkmark.circle.fill").foregroundStyle(.green).labelStyle(.titleAndIcon)
            } else {
                Button("Allow…") { openPrivacyPane(pane) }
            }
        } label: {
            Text(title)
            if let note, !ok { Text(note) }
        }
    }
}

final class SettingsWindow {
    private var window: NSWindow?
    private let model = SettingsModel()

    func show() {
        if window == nil {
            let w = NSWindow(contentViewController: NSHostingController(rootView: SettingsView(m: model)))
            w.title = "Righthand Settings"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            w.isReleasedWhenClosed = false
            w.setContentSize(NSSize(width: 480, height: 640))
            w.center()
            w.setFrameAutosaveName("RighthandSettings")
            window = w
        }
        model.refresh()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }
}

// MARK: - Main menu (gives text fields Cut/Copy/Paste/Undo and ⌘W, as in any Mac app)

func installMainMenu(settingsTarget: AnyObject, settingsAction: Selector) {
    let main = NSMenu()

    let appItem = NSMenuItem(); main.addItem(appItem)
    let app = NSMenu()
    app.addItem(withTitle: "About Righthand", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
    app.addItem(.separator())
    let s = app.addItem(withTitle: "Settings…", action: settingsAction, keyEquivalent: ","); s.target = settingsTarget
    app.addItem(.separator())
    app.addItem(withTitle: "Hide Righthand", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
    app.addItem(withTitle: "Quit Righthand", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    appItem.submenu = app

    let editItem = NSMenuItem(); main.addItem(editItem)
    let edit = NSMenu(title: "Edit")
    edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
    let redo = edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z"); redo.keyEquivalentModifierMask = [.command, .shift]
    edit.addItem(.separator())
    edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = edit

    let winItem = NSMenuItem(); main.addItem(winItem)
    let win = NSMenu(title: "Window")
    win.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
    winItem.submenu = win

    NSApp.mainMenu = main
}
