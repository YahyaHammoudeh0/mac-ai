// Settings > Model: which model Righthand uses, chosen here and not in Terminal.
// The choices and what each needs come from scripts/model.py, and so does applying one: it rewrites the lines for it
// in ~/.config/righthand/machine.env and restarts the services that take part in it. Reading them goes through the
// assistant service (GET /model); applying one has no address on the network and happens only when someone presses
// Apply here. Another model of the same company is the exception: picked, it is written down here and counts from the
// next question on, as nothing goes anywhere new and nothing has to start again for it.
import Foundation
import SwiftUI

final class ModelChoice: ObservableObject {
    struct Tool { var path = ""; var signedIn = false; var plan = "" }
    struct Local { var name = ""; var ram = 0; var gb = 0; var downloaded = false }
    struct Paid: Identifiable, Equatable { let id: String, name: String; var kind = "", usual = false }

    @Published var loaded = false
    @Published var unavailable = ""   // why nothing can be chosen here (Righthand's folder was not found)
    // as it is now
    @Published var nowLocal = ""
    @Published var nowAssistant = ""
    @Published var nowClaude = ""      // a kind ("opus": always the newest) or exactly one ("claude-opus-5-6")
    @Published var nowCodex = "usual"  // "usual": the one the plan itself offers
    @Published var claudeModels: [Paid] = []   // as they are today, the newest of each kind first
    @Published var codexModels: [Paid] = []
    @Published var switched = ""       // said for a moment after another model was picked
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
    @Published var codexModel = "usual"
    @Published var key = ""
    // applying it
    @Published var busy = false
    @Published var step = ""
    @Published var canStop = false
    @Published var error = ""
    private var loading = false
    private var picks = 0             // how often another model was picked: an answer asked for before that does not know of it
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
        local != startLocal || assistant != startAssistant || (usesClaude && claudeModel != nowClaude) || (assistant == "codex" && codexModel != nowCodex)
            || (assistant == "anthropic-key" && !key.isEmpty)
    }

    /// The kinds there are, each with the newest of it.
    var kinds: [Paid] { claudeModels.reduce(into: []) { all, m in if !all.contains(where: { $0.kind == m.kind }) { all.append(m) } } }
    /// The three newest of each kind, and the one in use if it is older.
    var single: [Paid] { claudeModels.filter { m in m.id == claudeModel || claudeModels.filter { $0.kind == m.kind }.prefix(3).contains(m) } }
    static let whatFor = ["opus": "for most things", "sonnet": "quicker, for simpler things", "haiku": "the smallest", "fable": "the most able, slower"]

    /// He has settled on one version, and there is a newer one of its kind.
    var newer: String? {
        guard usesClaude, let mine = claudeModels.first(where: { $0.id == claudeModel }), let best = kinds.first(where: { $0.kind == mine.kind }), best.id != mine.id else { return nil }
        return "\(best.name) is newer. Pick Newest \(mine.kind.capitalized), and Righthand goes along with new ones by itself."
    }

    /// Another model of the same company was picked: written down at once. The adapter reads it for the next question.
    func picked() {
        guard loaded, !busy, local == startLocal, assistant == startAssistant, key.isEmpty else { return }
        let value: String
        if usesClaude, claudeModel != nowClaude { value = claudeModel } else if assistant == "codex", codexModel != nowCodex { value = codexModel == "usual" ? "" : codexModel } else { return }
        let file = CONFIG_DIR.appendingPathComponent("machine.env"), new = CONFIG_DIR.appendingPathComponent("machine.env.new")
        guard let text = try? String(contentsOf: file, encoding: .utf8), !text.contains("RIGHTHAND_LLM_CLOUD_MODEL=\"claude-"),  // from before: Apply puts it right
              FileManager.default.createFile(atPath: new.path, contents: Data(settingLine(text, "RIGHTHAND_ASSISTANT_MODEL", value).utf8), attributes: [.posixPermissions: 0o600]),
              rename(new.path, file.path) == 0 else { return }  // it stays "not applied yet", with its button
        if usesClaude { nowClaude = claudeModel } else { nowCodex = codexModel }
        picks += 1; error = ""
        let name = usesClaude ? (claudeModels.first { $0.id == claudeModel } ?? kinds.first { $0.kind == claudeModel })?.name ?? claudeModel
                              : codexModels.first { codexModel == "usual" ? $0.usual : $0.id == codexModel }?.name ?? "the plan's own model"
        switched = "\(name), from your next question on"
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self] in if self?.switched.hasPrefix(name) == true { self?.switched = "" } }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in self?.onApplied() }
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
        if !loaded, job.running { follow(); return }  // begun by an earlier copy of the app
        guard Self.service != nil else { unavailable = "Righthand is not set up on this Mac yet: run ./install.sh in its folder."; return }
        loading = true
        ask(look: false, tries: tries)
    }

    /// First what is known already, which is there at once; then, with look, whether there are new models and whether the
    /// tools are still signed in.
    private func ask(look: Bool, tries: Int) {
        let picksThen = picks
        var req = URLRequest(url: URL(string: AGENT.absoluteString + "/model" + (look ? "?look=1" : ""))!)
        req.timeoutInterval = 40
        URLSession.shared.dataTask(with: req) { [weak self] data, _, _ in
            let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                guard let self else { return }
                self.loading = false
                if let got, got["local"] != nil {
                    self.take(got, late: picksThen != self.picks)
                    if !look { self.ask(look: true, tries: 1) }
                } else if look { return }  // what is shown stays
                else if tries > 1 { DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { self.load(tries: tries - 1) } }
                else if !self.loaded { self.unavailable = (got?["error"] as? String) ?? "The assistant service is not answering, so the model cannot be shown or changed. See General." }
            }
        }.resume()
    }

    private func take(_ s: [String: Any], late: Bool = false) {
        nowLocal = s["local"] as? String ?? ""
        nowAssistant = s["assistant"] as? String ?? ""
        if !late { nowClaude = s["claude"] as? String ?? "" }
        let codexNow = s["codex"] as? String ?? ""
        if !late { nowCodex = codexNow.isEmpty ? "usual" : codexNow }
        claudeModels = (s["claude_models"] as? [[String: Any]] ?? []).compactMap { m in (m["id"] as? String).map { Paid(id: $0, name: m["name"] as? String ?? $0, kind: m["kind"] as? String ?? "") } }
        codexModels = (s["codex_models"] as? [[String: Any]] ?? []).compactMap { m in (m["id"] as? String).map { Paid(id: $0, name: m["name"] as? String ?? $0, usual: m["usual"] as? Bool ?? false) } }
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
            claudeModel = nowClaude.isEmpty ? "opus" : nowClaude; codexModel = nowCodex
        }
        unavailable = (s["installed"] as? Bool ?? true) ? "" : "Righthand is not set up on this Mac yet: run ./install.sh in its folder."
        loaded = true
    }

    private let job = Job("settings")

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
        if assistant == "codex" { args += ["--codex-model", codexModel] }
        guard job.start("model.py", args) else { error = "The change could not be started."; return }
        follow()
    }

    private func follow() {
        busy = true; step = "Applying"; canStop = false; finished = false; error = ""
        job.follow(heard: { [weak self] in self?.heard($0) }, ended: { [weak self] in self?.ended() })
    }

    func stop() { job.stop() }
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
                        Section("Always the newest") {
                            ForEach(c.kinds) { m in Text("Newest \(m.name.replacingOccurrences(of: "Claude ", with: "").replacingOccurrences(of: " ", with: " (")))\(ModelChoice.whatFor[m.kind].map { ", \($0)" } ?? "")").tag(m.kind) }
                        }
                        Section("Exactly this one") {
                            ForEach(c.single) { m in Text(m.name).tag(m.id) }
                        }
                        if !c.kinds.contains(where: { $0.kind == c.claudeModel }), !c.claudeModels.contains(where: { $0.id == c.claudeModel }) { Text(c.claudeModel).tag(c.claudeModel) }
                    }
                    if let n = c.newer { note(n) }
                }
                if c.assistant == "codex" {
                    Picker("ChatGPT model", selection: $c.codexModel) {
                        Text("What your plan offers\(c.codexModels.first { $0.usual }.map { " (\($0.name))" } ?? "")").tag("usual")
                        ForEach(c.codexModels) { m in Text(m.name).tag(m.id) }
                        if c.codexModel != "usual", !c.codexModels.contains(where: { $0.id == c.codexModel }) { Text(c.codexModel).tag(c.codexModel) }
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
                    Text(c.busy ? c.step : c.changed ? "Not applied yet" : c.switched.isEmpty ? "In use" : c.switched)
                    if c.busy { Text(c.canStop ? "A download goes on from where it was if you stop it." : "Ask Righthand is away for a moment while its services restart.") }
                }
            }
        } header: { Text("Model") }
        .onChange(of: c.claudeModel) { _, _ in c.picked() }
        .onChange(of: c.codexModel) { _, _ in c.picked() }
        .onChange(of: c.local) { _, new in if new == "none" && c.assistant == "local" { c.assistant = c.claude.path.isEmpty && !c.codex.path.isEmpty ? "codex" : "claude-code" } }
    }
}
