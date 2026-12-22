// Settings > Model: which model Righthand uses, chosen here and not in Terminal.
// The choices and what each needs come from scripts/model.py, and so does applying one: it rewrites the lines for it
// in ~/.config/righthand/machine.env and restarts the services that use the model. Reading them goes through the
// assistant service (GET /model); applying one has no address on the network and happens only when someone presses
// Apply here.
import Foundation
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
    private var loading = false
    private var finished = false      // it said it was done
    var onApplied: () -> Void = {}

    /// How the assistant service is started: its Python, and Righthand's folder. Read from its launch agent.
    ///
    /// The app itself never opens anything in that folder. It may be on an external drive or in Documents, and then
    /// macOS asks whether Righthand may look there; while that question waits for an answer, every service that starts
    /// from such a drive hangs (seen on macOS 27.0). The services have that permission already, so they do the looking.
    static var service: (python: String, script: String)? {
        guard let args = NSDictionary(contentsOfFile: Health.plist("app.righthand.agent"))?["ProgramArguments"] as? [String],
              let python = args.first, let main = args.last, args.count > 1 else { return nil }
        let folder = URL(fileURLWithPath: main).deletingLastPathComponent().deletingLastPathComponent()
        return (python, folder.appendingPathComponent("scripts/model.py").path)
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

    /// Reads the choice as it is now. Called when Settings opens: the assistant service asks Claude Code and Codex
    /// whether they are signed in. Just after a change that service is starting again, so it is tried for a while.
    func load(tries: Int = 1) {
        guard !busy, !loading else { return }
        if !loaded, Self.applying {  // begun by an earlier copy of the app
            busy = true; step = "Applying"; finished = false; error = ""; follow(Self.said)
            return
        }
        guard Self.service != nil else { unavailable = "Righthand is not set up on this Mac yet: run ./install.sh in its folder."; return }
        loading = true
        var req = URLRequest(url: AGENT.appendingPathComponent("model"))
        req.timeoutInterval = 40
        URLSession.shared.dataTask(with: req) { [weak self] data, _, _ in
            let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                guard let self else { return }
                self.loading = false
                if let got, got["local"] != nil { self.take(got) }
                else if tries > 1 { DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { self.load(tries: tries - 1) } }
                else if !self.loaded { self.unavailable = (got?["error"] as? String) ?? "The assistant service is not answering, so the model cannot be shown or changed. See General." }
            }
        }.resume()
    }

    private func take(_ s: [String: Any]) {
        nowLocal = s["local"] as? String ?? ""
        nowAssistant = s["assistant"] as? String ?? ""
        nowClaude = s["claude"] as? String ?? ""
        localName = s["local_name"] as? String ?? ""
        customNote = s["custom"] as? String ?? ""
        ramGB = s["ram_gb"] as? Int ?? 0
        models = (s["models"] as? [String: [String: Any]] ?? [:]).mapValues {
            Local(name: $0["name"] as? String ?? "", ram: $0["ram"] as? Int ?? 0, gb: $0["gb"] as? Int ?? 0, downloaded: $0["downloaded"] as? Bool ?? false)
        }
        func tool(_ k: String) -> Tool {
            let t = (s["tools"] as? [String: [String: Any]])?[k] ?? [:]
            return Tool(path: t["path"] as? String ?? "", signedIn: t["signedIn"] as? Bool ?? false, plan: t["plan"] as? String ?? "")
        }
        claude = tool("claude"); codex = tool("codex")
        keyStored = s["key"] as? Bool ?? false
        recording = s["recording"] as? Bool ?? false
        downloadsOff = s["downloads_off"] as? Bool ?? false
        if !loaded || !changed {  // a choice he is in the middle of making is left alone
            local = startLocal; assistant = startAssistant
            claudeModel = nowClaude.isEmpty ? "opus" : nowClaude
        }
        unavailable = (s["installed"] as? Bool ?? true) ? "" : "Righthand is not set up on this Mac yet: run ./install.sh in its folder."
        loaded = true
    }

    // Applying a choice restarts the services, the assistant among them, so none of them can do it. It is a job of its
    // own under launchd, with the services' Python; what it says goes to a file, which is read here as it grows.
    static let job = "app.righthand.settings"
    static var jobTarget: String { "\(LoginAgent.domain)/\(job)" }
    static let said = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Righthand/settings.log")
    static var applying: Bool { LoginAgent.launchctl(["print", jobTarget]).contains("\tpid = ") }

    private func start(_ args: [String]) -> URL? {
        guard let service = Self.service else { return nil }
        if Self.applying { return Self.said }  // one is still being applied: follow that one, never cut it short
        let folder = Self.said.deletingLastPathComponent(), said = Self.said, plist = folder.appendingPathComponent("settings.plist")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: said.path, contents: Data(), attributes: [.posixPermissions: 0o600])
        let what: [String: Any] = ["Label": Self.job, "ProgramArguments": [service.python, "-I", service.script] + args,
                                   "RunAtLoad": true, "StandardOutPath": said.path, "StandardErrorPath": "/dev/null", "ProcessType": "Interactive",
                                   "EnvironmentVariables": ["PYTHONUNBUFFERED": "1", "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"]]
        guard (what as NSDictionary).write(to: plist, atomically: true) else { return nil }
        _ = LoginAgent.launchctl(["bootout", Self.jobTarget])
        _ = LoginAgent.launchctl(["bootstrap", LoginAgent.domain, plist.path])
        return LoginAgent.launchctl(["print", Self.jobTarget]).isEmpty ? nil : said
    }

    /// Follows the job's words until it has ended.
    private func follow(_ said: URL) {
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var at = 0, rest = Data(), quiet = 0
            func read() {
                guard let h = try? FileHandle(forReadingFrom: said) else { return }
                defer { try? h.close() }
                try? h.seek(toOffset: UInt64(at))
                guard let d = try? h.readToEnd(), !d.isEmpty else { return }
                at += d.count; rest.append(d)
                while let nl = rest.firstIndex(of: 10) {
                    let one = rest.subdata(in: rest.startIndex..<nl)
                    rest.removeSubrange(rest.startIndex...nl)
                    if let obj = try? JSONSerialization.jsonObject(with: one) as? [String: Any] { DispatchQueue.main.async { self?.heard(obj) } }
                }
            }
            while quiet < 2 {  // twice not running, so that its last words are in
                usleep(500_000); read()
                quiet = Self.applying ? 0 : quiet + 1
            }
            read()
            _ = LoginAgent.launchctl(["bootout", Self.jobTarget])
            DispatchQueue.main.async { self?.ended() }
        }
    }

    private func heard(_ s: [String: Any]) {
        if let e = s["error"] as? String { error = e }
        if s["done"] as? Bool == true { finished = true }
        if let t = s["step"] as? String {
            if let b = s["bytes"] as? Double, let gb = s["gb"] as? Int, gb > 0 {
                step = "Downloading the model · \(String(format: "%.1f", b / 1e9)) of about \(gb) GB"
            } else { step = t.hasPrefix("Downloading the model") ? "Downloading the model" : t }
            canStop = s["cancel"] as? Bool ?? canStop
        }
    }

    private func ended() {
        if !finished, error.isEmpty { error = "It ended without saying whether it worked. In Terminal, righthand doctor says how things stand." }
        busy = false; canStop = false
        loaded = false  // show what is in use now, whether it worked or went back
        load(tries: 12); onApplied()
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
        busy = true; step = "Applying"; canStop = false; finished = false
        guard let words = start(args) else { busy = false; error = "The change could not be started."; return }
        follow(words)
    }

    func stop() { _ = LoginAgent.launchctl(["kill", "TERM", Self.jobTarget]) }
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
