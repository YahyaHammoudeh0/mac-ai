// The Settings window: one pane for each part of Righthand, in a sidebar. What the panes show comes from the services
// (SettingsModel); switches that concern only the app are kept in its preferences.

import AppKit
import AVFoundation
import SwiftUI

enum SettingsPane: String, CaseIterable, Identifiable {
    case general, model, ask, dictation, meetings, connections, you
    var id: String { rawValue }
    var title: String {
        switch self {
        case .general: return "General"
        case .model: return "Model"
        case .ask: return "Ask Righthand"
        case .dictation: return "Dictation"
        case .meetings: return "Meetings"
        case .connections: return "Connections"
        case .you: return "You"
        }
    }
    var symbol: String {
        switch self {
        case .general: return "gearshape"
        case .model: return "cpu"
        case .ask: return "option"
        case .dictation: return "mic"
        case .meetings: return "person.2.wave.2"
        case .connections: return "link"
        case .you: return "person.crop.circle"
        }
    }
}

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
    @Published var soundOK = false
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
    @Published var webAvailable = false
    @Published var webOn = false
    @Published var webWhy = ""
    @Published var profileFilled = true
    @Published var scriptsOff: [String] = []
    @Published var agentUp = true
    @Published var cloudModel = ""
    @Published var assistantModel = ""   // set when Ask Righthand has a model of its own (Claude): "claude-haiku-5-5 at Anthropic"
    @Published var assistantDetail = ""
    @Published var assistantUp = false
    @Published var assistantShown = false
    @Published var assistantRow = "Ask Righthand's model"   // "Claude" when it is the model for everything
    @Published var facts: [String] = []       // what Righthand was told to remember
    @Published var memoryError = ""
    @Published var audioDays = 0
    @Published var audioBytes = 0.0
    @Published var audioError = ""
    @Published var pane = SettingsPane.general
    let choice = ModelChoice()   // Settings > Model

    init() { choice.onApplied = { [weak self] in self?.refresh() } }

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
        let change = "Change it under Model."
        if !cloudModel.isEmpty {
            return "The model is in the cloud (\(cloudModel)): your questions, what is on your screen when you ask, what Righthand looks up to answer (notes, meetings, GitHub), and the text of your meetings are sent there. \(change)"
        }
        if !assistantModel.isEmpty {
            return "Ask Righthand uses \(assistantModel): what you ask, what is on your screen when you ask, and what it looks up to answer (notes, past meetings, GitHub) are sent there. Dictation and meeting notes use the model on this Mac and stay here. \(change)"
        }
        return "The model runs on this Mac: nothing you ask or show leaves it."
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
                let web = obj["web"] as? [String: Any] ?? [:]
                self.webAvailable = web["available"] as? Bool ?? false
                self.webOn = web["enabled"] as? Bool ?? false
                self.webWhy = web["why"] as? String ?? "The assistant service is not answering."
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
                                + ((a["first_ms"] as? Int ?? 0) > 0 ? " · first words after \(String(format: "%.1f", Double(a["first_ms"] as? Int ?? 0) / 1000)) s" : "")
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

    private func agentGet(_ path: String, then: @escaping ([String: Any]) -> Void) {
        URLSession.shared.dataTask(with: AGENT.appendingPathComponent(path)) { data, _, _ in
            guard let obj = data.flatMap({ try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }) else { return }
            DispatchQueue.main.async { then(obj) }
        }.resume()
    }

    func refreshYou() { agentGet("memory") { self.facts = $0["facts"] as? [String] ?? self.facts } }
    func refreshRecordings() {
        agentGet("preferences") { self.audioDays = $0["audio_days"] as? Int ?? 0; self.audioBytes = $0["audio_bytes"] as? Double ?? 0 }
    }
    func changeMemory(_ body: [String: String]) {
        memoryError = ""
        agentPost("memory", body) { r in
            if let f = r["facts"] as? [String] { self.facts = f } else { self.memoryError = r["error"] as? String ?? "The assistant service is not answering." }
        }
    }
    /// The picker shows what is really set: when the change did not get through, it goes back and says so.
    func setAudioDays(_ days: Int) {
        let before = audioDays
        audioDays = days; audioError = ""
        agentPost("preferences", ["audio_days": days]) { r in
            if let now = r["audio_days"] as? Int { self.audioDays = now }
            else { self.audioDays = before; self.audioError = "Not changed: the assistant service is not answering. Try again in a moment." }
        }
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
    func setWeb(_ on: Bool) { webOn = on; agentPost("connections/web", ["enabled": on]) }
    func setCopilot(_ source: String, _ on: Bool) { copilot[source] = on; agentPost("connections/copilot", ["sources": [source: on]]) }

    func refresh() {
        refreshConnections()
        ignored = Pref.ignored
        micOK = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        soundOK = HearsMac.may == .yes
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
    @ObservedObject var health = Health.shared
    @ObservedObject var updates = Updates.shared
    var onSetup: () -> Void = {}
    @AppStorage("autoRecord") var autoRecord = true
    @AppStorage("showCopilot") var showCopilot = true
    @AppStorage("callNames") var callNames = true
    @AppStorage("barTextSize") var barTextSize = 21.0
    @AppStorage("cleanDictation") var cleanDictation = false
    @AppStorage("liveDictation") var liveDictation = true
    @AppStorage("copilotStyle") var copilotStyle = "bar"
    @AppStorage("assistantStyle") var assistantStyle = "notch"
    @AppStorage("askBeforeActing") var askBeforeActing = false
    @AppStorage("reviewRisky") var reviewRisky = true
    @AppStorage("instantCommands") private var instantCommands = true
    @AppStorage("quickModel") private var quickModel = true
    @AppStorage("earlyAnswer") private var earlyAnswer = true
    @AppStorage("yieldToUser") var yieldToUser = true
    @AppStorage("showHands") var showHands = true
    @AppStorage("smoothPointer") var smoothPointer = false
    @AppStorage("keepConversations") var keepConversations = true
    @AppStorage("lookForUpdates") var lookForUpdates = false
    @State private var newFact = ""
    @State private var cleared = false

    var body: some View {
        NavigationSplitView {
            List(SettingsPane.allCases, selection: Binding(get: { m.pane }, set: { if let p = $0 { m.pane = p } })) { p in
                Label(p.title, systemImage: p.symbol).tag(p)
            }
            .navigationSplitViewColumnWidth(min: 170, ideal: 180, max: 220)
        } detail: {
            Form { pane }.formStyle(.grouped).navigationTitle(m.pane.title)
        }
        .frame(minWidth: 680, minHeight: 440)
        .task {
            while !Task.isCancelled {
                m.refresh()
                try? await Task.sleep(nanoseconds: 3_000_000_000)
            }
        }
        .task(id: m.pane) {  // what only one pane shows is read when that pane is opened
            if m.pane == .general { updates.check(look: false) }
            if m.pane == .you { m.refreshYou() }
            if m.pane == .meetings { m.refreshRecordings() }
        }
    }

    @ViewBuilder private var pane: some View {
        switch m.pane {
        case .general: general
        case .model: ModelSection(c: m.choice)
        case .ask: ask
        case .dictation: dictation
        case .meetings: meetings
        case .connections: connections
        case .you: you
        }
    }

    // MARK: panes

    @ViewBuilder private var general: some View {
        Section("Permissions") {
            permission("Microphone", ok: m.micOK, pane: "Privacy_Microphone")
            permission("Accessibility", ok: m.axOK, pane: "Privacy_Accessibility", note: "Needed for dictation and for Ask Righthand to click and type.")
            permission("Screen Recording", ok: m.screenOK, pane: "Privacy_ScreenCapture", note: "Needed to see the screen.")
            permission("System Audio Recording", ok: m.soundOK, pane: "Privacy_ScreenCapture",
                       note: "Needed to hear the other side of calls. In the list it is further down, under System Audio Recording Only.")
            if !(m.micOK && m.axOK && m.screenOK && m.soundOK) {
                LabeledContent("Righthand cannot do everything yet") { Button("Set Up…") { onSetup() } }
            }
        }
        Section {
            status("Speech", ok: m.speechUp, m.speechUp ? "Running" : "Not running")
            status("Assistant", ok: m.agentUp, m.agentUp ? "Running" : "Not running")
            status("Language model", ok: m.llmUp, m.llmDetail)
            if m.assistantShown { status(m.assistantRow, ok: m.assistantUp, m.assistantDetail) }
            if health.question {
                Text("macOS is waiting for your answer to a question on screen. Until then Righthand's services cannot start.")
                    .foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
            }
            ForEach(health.troubles) { t in
                LabeledContent {
                    if health.restarting.contains(t.id) { ProgressView().controlSize(.small) } else { Button("Restart It") { health.restart(t.id) } }
                } label: {
                    Text(t.title).foregroundStyle(.orange)
                    if t.tried { Text("Restarting did not help. In Terminal, righthand doctor says more.") }
                }
            }
        } header: { Text("Status") } footer: {
            if !m.cloudModel.isEmpty || !m.assistantModel.isEmpty { Text(m.modelNote) }
        }
        Section {
            Toggle("Open at login", isOn: Binding(get: { m.openAtLogin }, set: { m.setLogin($0) }))
            LabeledContent {
                if updates.busy { ProgressView().controlSize(.small) }
                else if updates.new.isEmpty { Button("Check for Updates") { updates.check(look: true) } }
                else { Button("Update") { updates.update() }.buttonStyle(.borderedProminent).disabled(health.recording()) }
            } label: {
                Text(updates.version.isEmpty ? "Version" : "Version \(updates.version)")
                if updates.busy { Text(updates.step) }
                else if !updates.error.isEmpty { Text(updates.error).foregroundStyle(.orange) }
                else if !updates.new.isEmpty {
                    Text("Newer: " + updates.new.prefix(4).joined(separator: "; ") + (updates.new.count > 4 ? "; and \(updates.new.count - 4) more" : ""))
                    Text(health.recording() ? "Update after the call: Righthand starts again for it." : "It is fetched from \(updates.from.isEmpty ? "GitHub" : updates.from), built on this Mac, and Righthand starts again. A few minutes.")
                } else if updates.checked { Text(updates.date.isEmpty ? "This is the newest." : "This is the newest, from \(updates.date).") }
                else { Text(lookForUpdates ? "Righthand looks once a day." : "Righthand looks only when you press this.") }
            }
            Toggle(isOn: $lookForUpdates) {
                Text("Look for a newer version once a day")
                Text("It tells you when there is one. Nothing is installed until you press Update.")
            }
        }
    }

    @ViewBuilder private var ask: some View {
        Section("Summon It") {
            LabeledContent("Type") { Text("Double-tap Right Option").foregroundStyle(.secondary) }
            LabeledContent("Speak") { Text("Tap, then hold Right Option").foregroundStyle(.secondary) }
                Picker("Opens in", selection: $assistantStyle) {
                    Text("The notch").tag("notch"); Text("A floating bar").tag("bar")
                }
        }
        Section {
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
        } header: { Text("Acting") } footer: { Text("Esc stops it, from any app.") }
        Section {
                Toggle(isOn: $instantCommands) {
                    Text("Simple commands at once")
                    Text("“Scroll down”, “next tab” or “open Safari” are done without asking a model.")
                }
                Toggle(isOn: $quickModel) {
                    Text("Easy tasks on the model on this Mac")
                    Text("When Ask Righthand uses Claude or another service, short orders like “click Reply” go to the model on this Mac first. The other one takes over where it gets stuck.")
                }
                Toggle(isOn: $earlyAnswer) {
                    Text("Start before I let go of the key")
                    Text("It writes down what you said when you pause, and gets the answer ready. It does nothing until the key is up.")
                }
        } header: { Text("Speed") } footer: { Text("Turn off whatever gets things wrong. It counts from your next question.") }
        Section("On Screen") {
                Toggle(isOn: $showHands) {
                    Text("Show where it clicks")
                    Text("A ring where it clicks and a line where it drags.")
                }
                Toggle(isOn: $smoothPointer) {
                    Text("Show the pointer moving")
                    Text("The pointer travels to where it acts instead of jumping there. Easier to follow, a tenth of a second slower per step.")
                }
        }
        Section {
            Toggle(isOn: $keepConversations) {
                Text("Keep recent conversations")
                Text("The last \(Conversations.keep) are kept on this Mac, so you can close the island and go on later. Off: closing it forgets them.")
            }
            LabeledContent("Recent conversations") {
                Button(cleared ? "Cleared" : "Clear") { Conversations.clear(); cleared = true }.disabled(cleared)
            }
        } header: { Text("Conversations") }
        .onChange(of: keepConversations) { _, on in if !on { Conversations.clear() } }
        .onAppear { cleared = Conversations.all.isEmpty }
    }

    @ViewBuilder private var dictation: some View {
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
        } footer: { Text("Your last ten dictations are in the menu bar menu until Righthand quits, in case the words went to the wrong place.") }
        DictationSections()
    }

    @ViewBuilder private var meetings: some View {
        Section("Recording") {
            Toggle(isOn: $autoRecord) {
                Text("Record calls automatically")
                Text("Starts when any app uses the microphone for a few seconds. The people you talk to are not told.")
            }
            Toggle(isOn: $callNames) {
                Text("Name the people who talk")
                Text("Looks at the call's window while it is recorded: Teams, Meet and others draw a frame around whoever is speaking. Names and times are kept, never a picture.")
            }
            Picker(selection: Binding(get: { m.audioDays }, set: { m.setAudioDays($0) })) {
                Text("For good").tag(0); Text("90 days").tag(90); Text("30 days").tag(30); Text("7 days").tag(7)
            } label: {
                Text("Keep the sound")
                Text(m.audioBytes > 0 ? "\(ByteCountFormatter.string(fromByteCount: Int64(m.audioBytes), countStyle: .file)) now. Notes and transcripts always stay; a meeting without its sound cannot be written up again."
                                      : "Notes and transcripts always stay; a meeting without its sound cannot be written up again.")
            }
            if !m.audioError.isEmpty { Text(m.audioError).font(.footnote).foregroundStyle(.orange) }
            LabeledContent("Notes") { Button("Open Meetings Folder") { NSWorkspace.shared.open(MEETINGS_DIR) } }
        }
        Section("Copilot") {
            Toggle("Show copilot during calls", isOn: $showCopilot)
            Picker("Copilot shows as", selection: $copilotStyle) {
                Text("Bar under the camera").tag("bar"); Text("The notch").tag("notch")
            }
            Picker("Copilot text size", selection: $barTextSize) {
                Text("Small").tag(17.0); Text("Medium").tag(21.0); Text("Large").tag(26.0); Text("Extra large").tag(32.0)
            }
                LabeledContent {
                    HStack(spacing: 12) {
                        ForEach(["github", "notes", "meetings"], id: \.self) { src in
                            Toggle(["github": "GitHub", "notes": "Notes", "meetings": "Past meetings"][src] ?? src,
                                   isOn: Binding(get: { m.copilot[src] ?? true }, set: { m.setCopilot(src, $0) }))
                                .toggleStyle(.checkbox)
                        }
                    }
                } label: { Text("In meetings, read"); Text("What the copilot may look things up in during a call.") }
        }
        BeforeCallSettings()
        if !m.ignored.isEmpty {
                Section("Never Recorded") {
                    ForEach(m.ignored, id: \.self) { b in
                        LabeledContent(appDisplayName(b)) { Button("Allow") { m.allow(b) } }
                    }
                }
            }
    }

    @ViewBuilder private var connections: some View {
        Section("GitHub") {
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
                        Text(m.ghConnected ? "Reads your open pull requests and issues, and your repositories' documentation and files. It never writes. Turning it off leaves this Mac's own GitHub sign-in as it is."
                                           : "Lets Righthand read your open pull requests and issues and your repositories' documentation, for meetings and questions. It never writes.")
                    }
                }
        }
        GuestSettings()
        Section("Web") {
            Toggle(isOn: Binding(get: { m.webAvailable && m.webOn }, set: { m.setWeb($0) })) {
                Text("Look things up on the web")
                Text(m.webAvailable ? "For what may have changed: versions, prices, news. Only the question is sent, through your Claude plan, and no page is opened. Off: it can still use your browser on screen."
                                    : m.webWhy)
            }
            .disabled(!m.webAvailable)
        }
        Section("Notes") {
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
        }
        if !m.scriptsOff.isEmpty {
            Section("Browsers") {
                ForEach(m.scriptsOff, id: \.self) { app in
                    LabeledContent {
                        Circle().fill(Color.orange).frame(width: 8, height: 8)
                    } label: {
                        Text("\(app): pages are read from pictures")
                        Text("Slower, and it misses things. To fix: in \(app)'s menu bar, View > Developer > Allow JavaScript from Apple Events.")
                    }
                }
            }
        }
        if !m.agentUp { Section { Text("The assistant service is not answering, so connections cannot be shown.").foregroundStyle(.orange) } }
    }

    @ViewBuilder private var you: some View {
        Section {
            LabeledContent {
                Button("Edit…") { NSWorkspace.shared.open(CONFIG_DIR.appendingPathComponent("copilot-context.md")) }
            } label: {
                Text("About you")
                Text(m.profileFilled ? "A few lines on who you are and what you work on, so answers and meeting suggestions fit you."
                                     : "Not filled in yet. A few lines on who you are and what you work on make answers and meeting suggestions fit you.")
                    .foregroundStyle(m.profileFilled ? Color.secondary : Color.orange)
            }
            LabeledContent {
                Button("Show") { m.pane = .dictation }
            } label: { Text("Names and terms"); Text("Words the recognizer should always get right. They are under Dictation.") }
        }
        Section {
            ForEach(m.facts, id: \.self) { f in
                LabeledContent {
                    Button { m.changeMemory(["forget": f]) } label: { Image(systemName: "minus.circle") }
                        .buttonStyle(.borderless).help("Forget this").accessibilityLabel("Forget: \(f)")
                } label: { Text(f).textSelection(.enabled) }
            }
            HStack {
                TextField("", text: $newFact, prompt: Text(m.facts.isEmpty ? "e.g. I write dates as 24 March, not 3/24" : "Something else to remember"))
                    .labelsHidden().onSubmit(add)
                Button("Add", action: add).disabled(newFact.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if !m.memoryError.isEmpty { Text(m.memoryError).font(.footnote).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true) }
        } header: { Text("What It Remembers") } footer: {
            Text("Or say “remember that…” to Righthand. It goes along with every question\(m.assistantModel.isEmpty && m.cloudModel.isEmpty ? "" : ", so it is sent to the model you chose"), and is kept in ~/.config/righthand/memory.md.")
        }
    }

    private func add() {
        let f = newFact.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !f.isEmpty else { return }
        m.changeMemory(["remember": f]); newFact = ""
    }

    // MARK: rows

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
    var onSetup: () -> Void = {}

    func show(pane: String? = nil) {
        if let p = pane.flatMap(SettingsPane.init(rawValue:)) { model.pane = p }
        if window == nil {
            let w = NSWindow(contentViewController: NSHostingController(rootView: SettingsView(m: model, onSetup: { [weak self] in self?.onSetup() })))
            w.title = "Righthand Settings"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            w.isReleasedWhenClosed = false
            w.setContentSize(NSSize(width: 720, height: 560))
            w.center()
            w.setFrameAutosaveName("RighthandSettingsPanes")
            window = w
        }
        model.refresh()
        model.choice.load()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }
}
