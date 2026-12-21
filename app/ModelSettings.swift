// Settings > Model: which model Righthand uses, chosen here and not in Terminal.
// The choices and what each needs come from scripts/model.py, and so does applying one: it rewrites the lines for it
// in ~/.config/righthand/machine.env and restarts the services that use the model. Nothing listens for this on the
// network; it happens only when someone presses Apply here.
import SwiftUI

final class ModelChoice: ObservableObject {
    struct Tool { var path = ""; var signedIn = false; var plan = "" }
    struct Local { var name = ""; var ram = 0; var gb = 0; var downloaded = false }

    @Published var loaded = false
    @Published var unavailable = ""   // why nothing can be chosen here (Righthand's folder was not found)
    // as it is now
    @Published var nowLocal = ""
    @Published var nowAssistant = ""
    @Published var nowClaude = ""
    @Published var localName = ""
    @Published var customNote = ""
    @Published var ramGB = 0
    @Published var models: [String: Local] = [:]
    @Published var claude = Tool()
    @Published var codex = Tool()
    @Published var keyStored = false
    @Published var recording = false
    @Published var downloadsOff = false
    // what is picked
    @Published var local = "keep"
    @Published var assistant = "keep"
    @Published var claudeModel = "opus"
    @Published var key = ""
    // applying it
    @Published var busy = false
    @Published var step = ""
    @Published var canStop = false
    @Published var error = ""
    private var process: Process?
    private var loading = false
    var onApplied: () -> Void = {}

    /// scripts/model.py in Righthand's folder, found through the assistant service, which runs from that folder.
    static var script: String? {
        let plist = NSHomeDirectory() + "/Library/LaunchAgents/app.righthand.agent.plist"
        guard let args = NSDictionary(contentsOfFile: plist)?["ProgramArguments"] as? [String], let service = args.last else { return nil }
        let path = URL(fileURLWithPath: service).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("scripts/model.py").path
        return FileManager.default.fileExists(atPath: path) ? path : nil
    }

    var startLocal: String { nowLocal == "custom" ? "keep" : nowLocal }
    var startAssistant: String { nowAssistant == "custom" ? "keep" : nowAssistant }
    var usesClaude: Bool { assistant == "claude-code" || assistant == "anthropic-key" }
    var paid: Bool { usesClaude || assistant == "codex" }
    var changed: Bool {
        local != startLocal || assistant != startAssistant || (usesClaude && claudeModel != nowClaude)
            || (assistant == "anthropic-key" && !key.isEmpty)
    }

    /// What stops this choice from being applied, in words for the person choosing.
    var blocker: String? {
        if recording { return "A call is being recorded. Change the model after it: applying restarts the assistant." }
        if local == "none" && !paid { return "With no model on this Mac, Ask Righthand needs Claude or ChatGPT." }
        if assistant == "claude-code" && claude.path.isEmpty { return "Claude Code is not installed on this Mac. Install it, sign in (in Terminal: claude, then /login) and open Settings again." }
        if assistant == "codex" && codex.path.isEmpty { return "Codex is not installed on this Mac. Install it, sign in (in Terminal: codex login) and open Settings again." }
        if assistant == "anthropic-key" && !keyStored && key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "Type your Anthropic API key first." }
        if let m = models[local], !m.downloaded, downloadsOff { return "\(m.name) is not on this Mac, and downloads are switched off here." }
        return nil
    }

    /// Where what you ask and show goes with this choice: said in full, before it is applied.
    var whereItGoes: String {
        let company = assistant == "codex" ? "OpenAI" : "Anthropic"
        let name = assistant == "codex" ? "ChatGPT" : "Claude"
        if local == "none" && paid {
            return "Everything uses \(name): your questions, what is on your screen when you ask, what Righthand looks up to answer (notes, past meetings, GitHub) and the text of your meetings go to \(company)."
        }
        if paid {
            let rest = local == "keep" && !customNote.isEmpty ? "Everything else stays as it is set up now." : "Dictation and meeting notes stay on this Mac."
            return "Ask Righthand uses \(name): what you ask, what is on your screen when you ask, and what it looks up to answer (notes, past meetings, GitHub) go to \(company). \(rest)"
        }
        if local == "keep" && !customNote.isEmpty { return customNote + " What you ask and show goes there." }
        if assistant == "keep" { return "Ask Righthand uses a model at an address set up by hand; what you ask and show goes there." }
        return "Everything runs on this Mac: nothing you ask or show leaves it."
    }

    /// How the paid model is paid for, and the state of the tool it runs through.
    var howItIsPaid: (text: String, warn: Bool)? {
        switch assistant {
        case "claude-code", "codex":
            let tool = assistant == "codex" ? codex : claude
            let name = assistant == "codex" ? "Codex" : "Claude Code"
            if tool.path.isEmpty { return nil }  // said by the blocker
            if !tool.signedIn {
                return ("\(name) is not signed in on this Mac. In Terminal: \(assistant == "codex" ? "codex login" : "claude, then /login"). Until then Ask Righthand will only say so.", true)
            }
            return ("On your \(tool.plan.isEmpty ? "" : tool.plan + " ")plan, through \(name). Nothing is billed by use: it counts against your plan's limits. Righthand runs \(name) as you installed and signed in to it, and never sees the sign-in. Whether your plan's terms allow this use is for you to judge.", false)
        case "anthropic-key":
            return ("Billed by use, by Anthropic. The key is kept in ~/.config/righthand, readable only by your account, and is not shown again.", false)
        default: return nil
        }
    }

    var modelWarning: String? {
        guard let m = models[local] else { return nil }
        var parts: [String] = []
        if ramGB > 0 && ramGB < m.ram { parts.append("\(m.name) wants \(m.ram) GB of memory and this Mac has \(ramGB): it may be slow or fail to load.") }
        if !m.downloaded && !downloadsOff { parts.append("It is a \(m.gb) GB download, which starts when you press Apply.") }
        return parts.isEmpty ? nil : parts.joined(separator: " ")
    }

    private func run(_ args: [String], line: @escaping ([String: Any]) -> Void, done: @escaping (Int32) -> Void) -> Process? {
        guard let script = Self.script else { return nil }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = [script] + args
        let out = Pipe()
        p.standardOutput = out; p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return nil }
        DispatchQueue.global(qos: .userInitiated).async {  // lines as they come, then the end: in that order
            let h = out.fileHandleForReading
            var rest = Data()
            while true {
                let d = h.availableData
                if d.isEmpty { break }
                rest.append(d)
                while let nl = rest.firstIndex(of: 10) {
                    let one = rest.subdata(in: rest.startIndex..<nl)
                    rest.removeSubrange(rest.startIndex...nl)
                    if let obj = try? JSONSerialization.jsonObject(with: one) as? [String: Any] { DispatchQueue.main.async { line(obj) } }
                }
            }
            p.waitUntilExit()
            DispatchQueue.main.async { done(p.terminationStatus) }
        }
        return p
    }

    /// Reads the choice as it is now. Called when Settings opens: it asks Claude Code and Codex whether they are signed in.
    func load() {
        guard !busy, !loading else { return }
        guard Self.script != nil else { unavailable = "Righthand's folder was not found, so the model cannot be changed here. In Terminal, run ./install.sh --reconfigure in that folder."; return }
        loading = true
        let started = run(["status"], line: { [weak self] s in
            guard let self else { return }
            self.nowLocal = s["local"] as? String ?? ""
            self.nowAssistant = s["assistant"] as? String ?? ""
            self.nowClaude = s["claude"] as? String ?? ""
            self.localName = s["local_name"] as? String ?? ""
            self.customNote = s["custom"] as? String ?? ""
            self.ramGB = s["ram_gb"] as? Int ?? 0
            self.models = (s["models"] as? [String: [String: Any]] ?? [:]).mapValues {
                Local(name: $0["name"] as? String ?? "", ram: $0["ram"] as? Int ?? 0, gb: $0["gb"] as? Int ?? 0, downloaded: $0["downloaded"] as? Bool ?? false)
            }
            func tool(_ k: String) -> Tool {
                let t = (s["tools"] as? [String: [String: Any]])?[k] ?? [:]
                return Tool(path: t["path"] as? String ?? "", signedIn: t["signedIn"] as? Bool ?? false, plan: t["plan"] as? String ?? "")
            }
            self.claude = tool("claude"); self.codex = tool("codex")
            self.keyStored = s["key"] as? Bool ?? false
            self.recording = s["recording"] as? Bool ?? false
            self.downloadsOff = s["downloads_off"] as? Bool ?? false
            if !self.loaded || !self.changed {  // a choice he is in the middle of making is left alone
                self.local = self.startLocal; self.assistant = self.startAssistant
                self.claudeModel = self.nowClaude.isEmpty ? "opus" : self.nowClaude
            }
            self.unavailable = (s["installed"] as? Bool ?? true) ? "" : "Righthand is not set up on this Mac yet: run ./install.sh in its folder."
            self.loaded = true
        }, done: { [weak self] _ in self?.loading = false })
        if started == nil { loading = false }
    }

    func apply() {
        guard !busy, blocker == nil else { return }
        error = ""
        let typed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        if assistant == "anthropic-key", !typed.isEmpty {  // stored first, for this account only; never sent anywhere from here
            let file = CONFIG_DIR.appendingPathComponent("anthropic-api-key")
            let made = FileManager.default.createFile(atPath: file.path, contents: Data((typed + "\n").utf8), attributes: [.posixPermissions: 0o600])
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
            if !made { error = "The key could not be stored in \(file.path)."; return }
            key = ""; keyStored = true
        }
        var args = ["apply", "--local", local, "--assistant", assistant]
        if usesClaude { args += ["--claude-model", claudeModel] }
        busy = true; step = "Applying"; canStop = false
        process = run(args, line: { [weak self] s in
            guard let self else { return }
            if let e = s["error"] as? String { self.error = e }
            if let t = s["step"] as? String {
                if let b = s["bytes"] as? Double, let gb = s["gb"] as? Int, gb > 0 {
                    self.step = "Downloading the model · \(String(format: "%.1f", b / 1e9)) of about \(gb) GB"
                } else { self.step = t.hasPrefix("Downloading the model") ? "Downloading the model" : t }
                self.canStop = s["cancel"] as? Bool ?? self.canStop
            }
        }, done: { [weak self] _ in
            guard let self else { return }
            self.busy = false; self.process = nil; self.canStop = false
            self.loaded = false  // show what is in use now, whether it worked or went back
            self.load(); self.onApplied()
        })
        if process == nil { busy = false; error = "Righthand's folder was not found." }
    }

    func stop() { process?.terminate() }
}

struct ModelSection: View {
    @ObservedObject var c: ModelChoice

    func note(_ text: String, warn: Bool = false) -> some View {
        Text(text).font(.footnote).foregroundStyle(warn ? Color.orange : Color.secondary).fixedSize(horizontal: false, vertical: true)
    }

    /// A line about the model picked for this Mac: the menu itself has room for the name only.
    var localDetail: String {
        if c.local == "none" { return "Nothing runs on this Mac: a paid model does everything." }
        guard let m = c.models[c.local] else { return "Set up by hand: \(c.localName)." }
        let what = c.local == "qwen4-35b" ? "The most able." : "Much less able: fine for moving around and simple questions."
        return "Private. Does dictation clean-up and meeting notes. \(what) Wants \(m.ram) GB of memory."
    }

    var body: some View {
        Section {
            if !c.unavailable.isEmpty {
                note(c.unavailable)
            } else if !c.loaded {
                LabeledContent("Model") { ProgressView().controlSize(.small) }
            } else {
                Picker(selection: $c.local) {
                    if c.nowLocal == "custom" { Text("As set up now").tag("keep") }
                    Text(c.models["qwen4-35b"]?.name ?? "Qwen4 35B").tag("qwen4-35b")
                    Text(c.models["qwen3.5-9b"]?.name ?? "Qwen3.5 9B").tag("qwen3.5-9b")
                    Text("None").tag("none")
                } label: { Text("On this Mac"); Text(localDetail) }
                Picker(selection: $c.assistant) {
                    if c.nowAssistant == "custom" { Text("As set up now").tag("keep") }
                    if c.local != "none" { Text(c.local == "keep" && !c.customNote.isEmpty ? "The same model" : "The model on this Mac").tag("local") }
                    Text("Claude subscription").tag("claude-code")
                    Text("ChatGPT subscription").tag("codex")
                    Text("Claude API key").tag("anthropic-key")
                } label: { Text("Ask Righthand uses"); Text("The assistant in the notch. Claude and ChatGPT are much more able at long tasks.") }
                if c.usesClaude {
                    Picker("Claude model", selection: $c.claudeModel) {
                        Text("Haiku 5.5 (fastest)").tag("haiku")
                        Text("Sonnet 5.5").tag("sonnet")
                        Text("Opus 5.5 (most able)").tag("opus")
                    }
                }
                if c.assistant == "anthropic-key" {
                    LabeledContent("API key") {
                        SecureField("", text: $c.key, prompt: Text(c.keyStored ? "Stored. Type a new one to replace it" : "sk-ant-…"))
                            .textFieldStyle(.roundedBorder).frame(maxWidth: 260)
                    }
                }
                note(c.whereItGoes)
                if let paid = c.howItIsPaid { note(paid.text, warn: paid.warn) }
                if let w = c.modelWarning { note(w, warn: true) }
                if let b = c.blocker, c.changed || c.recording { note(b, warn: true) }
                if !c.error.isEmpty { note(c.error, warn: true) }
                LabeledContent {
                    if c.busy {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            if c.canStop { Button("Stop") { c.stop() } }
                        }
                    } else {
                        Button("Apply") { c.apply() }.disabled(!c.changed || c.blocker != nil)
                    }
                } label: {
                    Text(c.busy ? c.step : (c.changed ? "Not applied yet" : "In use"))
                    if c.busy { Text(c.canStop ? "A download goes on from where it was if you stop it." : "Ask Righthand is away for a moment while its services restart.") }
                }
            }
        } header: { Text("Model") }
        .onChange(of: c.local) { _, new in if new == "none" && c.assistant == "local" { c.assistant = c.claude.path.isEmpty && !c.codex.path.isEmpty ? "codex" : "claude-code" } }
    }
}
