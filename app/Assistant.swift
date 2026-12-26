// "Ask anything": the Skydive-style assistant. Summoned anywhere (double-tap Right Option, or tap then hold it to
// speak), it sees the app you are in, answers from the local model through the agent (127.0.0.1:8753), and can act
// in your apps: it acts at once, except that anything that sends, posts, pays or deletes waits for a look from you
// (or every action, with "Ask before acting"). Say or type something while it works and it changes course; use the
// mouse or keyboard yourself and its hands wait. Answers can be inserted straight into the app you came from.

import AppKit
import SwiftUI

let AGENT = URL(string: "http://127.0.0.1:8753")!

struct PendingAction: Identifiable, Equatable {
    let id: String
    let tool: String
    let summary: String
    let args: [(String, String)]
    let shown = Date()
    var risky = false   // it sends, posts, pays for or deletes something: shown to him even when he allows everything
    static func == (a: PendingAction, b: PendingAction) -> Bool { a.id == b.id }
}

struct StepChip: Identifiable {
    let id = UUID(); let tool: String; var text: String? = nil; var failed = false
    var label: String { text ?? toolLabel(tool) }
}

func toolLabel(_ name: String) -> String {
    var n = name
    for p in ["skill_", "mac_", "gui_", "github_", "meetings_", "notes_"] where n.hasPrefix(p) { n = String(n.dropFirst(p.count)); break }
    return n.replacingOccurrences(of: "_", with: " ")
}

func toolSymbol(_ name: String) -> String {
    if name == "ui" { return "cursorarrow.click" }
    if let s = ["gui_see": "list.bullet.rectangle", "gui_look": "eye", "gui_click": "cursorarrow.click", "gui_type": "keyboard",
                "gui_hotkey": "command", "gui_scroll": "arrow.up.arrow.down", "gui_menu": "filemenu.and.selection"][name] { return s }
    if name.hasPrefix("gui_") { return "cursorarrow.click" }
    if name.hasPrefix("github") { return "chevron.left.forwardslash.chevron.right" }
    if name.hasPrefix("meetings") { return "person.2.wave.2" }
    if name.contains("note") { return "note.text" }
    if name.contains("calendar") { return "calendar" }
    if name.contains("remind") { return "checklist" }
    if name.contains("mail") { return "envelope" }
    if name.contains("browser") || name.contains("url") || name.contains("web") { return "safari" }
    if name.contains("music") { return "music.note" }
    if name.contains("storage") { return "internaldrive" }
    if name.contains("file") || name.contains("finder") { return "folder" }
    return "bolt.horizontal"
}

final class AssistantModel: ObservableObject {
    enum Phase: Equatable { case idle, listening, transcribing, working, done, failed(String) }

    @Published var question = "" { didSet { if question != oldValue { find.typed(question, most: asked.isEmpty ? 6 : 3, current: conversation.id) } } }
    @Published var asked = ""              // the question being answered
    @Published var answer = ""
    @Published var phase = Phase.idle
    @Published var steps: [StepChip] = []
    @Published var pending: PendingAction?
    @Published var context = ScreenContext()
    @Published var useContext = true
    @Published var turns = 0
    @Published var failures: [String] = [] // steps that did not work, as the tools reported them
    @Published var notice: String?         // e.g. Righthand cannot see the screen
    @Published var allowAll = false        // "Allow All" was chosen for the task in progress
    @Published var acting = false          // actions are running: the island shrinks and stays out of the way
    @Published var paused = false          // he is using the mouse or keyboard: Righthand's hands wait until he pauses
    var onAct: (() -> Void)?               // give the keyboard back to his apps before an action runs
    var onReview: (() -> Void)?            // a step waits for his yes: the island takes the keyboard for the card
    @Published var recent: [Conversation] = []  // what the empty island offers to go on with
    private(set) var conversation = Conversation()
    let find = FindModel()                 // what he has that fits the words in the field (Find.swift)
    private var kept = ""                  // the question as the conversation keeps it
    private var history: [[String: String]] = []
    private var task: Task<Void, Never>?
    var target: NSRunningApplication?      // the app he summoned from; answers are inserted there
    var onInsert: ((String) -> Void)?
    var onClose: (() -> Void)?

    static let readFirst = 0.8             // so long after a card has come up, Allow does nothing yet
    @Published private(set) var run = ""   // which request its hands may work for; "" once he has stopped it
    static let runLock = NSLock()
    nonisolated(unsafe) private static var current = ""
    /// For the thread that moves the mouse (Hands.swift).
    static func isCurrent(_ id: String) -> Bool { runLock.withLock { current == id } }
    private func setRun(_ id: String) { run = id; Self.runLock.withLock { Self.current = id } }

    var busy: Bool { phase == .working || phase == .transcribing }

    /// A new session: read the screen of the app he is in.
    func begin() {
        unprepare(); task?.cancel(); task = nil; setRun("")
        question = ""; asked = ""; answer = ""; steps = []; pending = nil; phase = .idle; history = []; turns = 0; useContext = true
        allowAll = false; acting = false; failures = []; notice = nil
        conversation = Conversation(); recent = Pref.keepConversations ? Array(Conversations.all.prefix(3)) : []
        target = NSWorkspace.shared.frontmostApplication
        if target?.processIdentifier == getpid() { target = nil }
        context = ScreenContext(app: target?.localizedName ?? "")
        prewarm(); find.begin()
        let app = target
        DispatchQueue.global(qos: .userInitiated).async {
            let c = captureContext(of: app)
            DispatchQueue.main.async { if self.target == app { self.context = c } }
        }
    }

    /// Have the model read its instructions and tool list while he is still typing, so the first answer is fast.
    private func prewarm() {
        var req = URLRequest(url: AGENT.appendingPathComponent("prewarm"))
        req.httpMethod = "POST"; req.timeoutInterval = 30
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["screen": true, "actions": true, "look": true, "quick": Pref.quickModel])
        URLSession.shared.dataTask(with: req).resume()
    }

    /// He says something new while it is still working: what it was doing stops, and it goes on from his words,
    /// knowing what it had been asked and how far it got.
    func interrupt() {
        unprepare()
        guard phase == .working else { return }
        setRun("")
        let did = steps.map { $0.label }.joined(separator: "; ")
        if pending != nil { decide(false) }
        task?.cancel(); task = nil
        let so = did.isEmpty ? "(Interrupted before anything was done.)" : "(Interrupted. Done up to then: \(did))"
        history += [["role": "user", "content": kept], ["role": "assistant", "content": so]]
        remember(kept, so)
        history = Array(history.suffix(12)); turns += 1
        acting = false; paused = false; phase = .idle
    }

    /// Go on with an earlier conversation: its last question and answer are shown again, and what he asks next follows them.
    func resume(_ c: Conversation) {
        conversation = c
        history = c.turns.suffix(12).map { ["role": $0.role, "content": $0.content] }
        turns = c.turns.count / 2
        question = ""; asked = c.question; answer = c.answer; steps = []; failures = []; notice = nil; phase = .done
    }

    private func remember(_ q: String, _ a: String) {
        if conversation.turns.isEmpty { conversation.app = target?.localizedName ?? "" }
        conversation.at = Date()
        conversation.turns = Array((conversation.turns + [.init(role: "user", content: q), .init(role: "assistant", content: a)]).suffix(24))
        Conversations.save(conversation)
    }

    /// One of the buttons for a selection. The island shows the button's name, not the instruction behind it; and what
    /// is kept of it names the text it was about, so that "shorter" still makes sense as the next thing he says.
    func ask(about task: (label: String, symbol: String, ask: String)) {
        let text = context.selected
        ask(task.ask)
        guard phase == .working else { return }
        asked = task.label
        kept = "\(task.label): \(text.count > 600 ? String(text.prefix(600)) + "…" : text)"
    }

    func ask(_ text: String? = nil) {
        let q = (text ?? question).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, phase != .transcribing else { return }
        let begun = takePrepared(q)
        interrupt()  // typing or speaking while it works steers it
        question = ""; asked = q; kept = q; answer = ""; steps = []; pending = nil; phase = .working; acting = false
        failures = []; notice = nil; paused = false
        allowAll = !Pref.askBeforeActing
        if let begun { return goOn(with: begun) }
        setRun(UUID().uuidString)
        let body = request(q, run: run)
        task = Task { [weak self] in await self?.stream(body) }
    }

    private func request(_ q: String, run id: String) -> [String: Any] {
        // "all": he allows each action. "risky": only what sends, posts, pays or deletes waits for him.
        let confirm: Any = Pref.askBeforeActing ? "all" : (Pref.reviewRisky ? "risky" : false)
        var body: [String: Any] = ["prompt": q, "stream": true, "actions": true, "confirm": confirm, "screen": true,
                                   "max_steps": 24, "max_tokens": 900, "history": history]
        if useContext, !context.isEmpty { body["context"] = context.promptBrief }
        body["run"] = id  // its hands stop in the middle of a word once this is no longer the one (Hands.stillWelcome)
        if useContext { body["look"] = true }  // it starts with a screenshot of what he is looking at
        if Pref.instant { body["instant"] = true }
        if Pref.quickModel { body["quick"] = true }
        return body
    }

    // MARK: an answer begun before he has let go of the key (Early.swift)

    /// A request that is under way and held: the service does nothing before /ask/go, and what it says is kept here.
    private final class Prepared {
        let text: String, run = UUID().uuidString
        var task: Task<Void, Never>?
        var said: [[String: Any]] = [], over = false, failed = false, live = false
        init(_ text: String) { self.text = text }
    }
    private var prepared: Prepared?
    private var preparedTimes = 0  // for this press: each one is a question to the model, and may be paid for

    func prepare(_ text: String) {
        guard phase == .listening, prepared?.text != text else { return }
        prepared?.task?.cancel(); prepared = nil
        guard preparedTimes < 2 else { return }
        preparedTimes += 1
        let p = Prepared(text)
        prepared = p
        var body = request(text, run: p.run)
        body["held"] = true
        p.task = Task { [weak self] in await self?.stream(body, into: p) }
    }

    func unprepare() {
        prepared?.task?.cancel(); prepared = nil; preparedTimes = 0
    }

    private func takePrepared(_ q: String) -> Prepared? {
        guard let p = prepared, p.text == q, !p.failed else { return nil }
        prepared = nil; preparedTimes = 0
        return p
    }

    private func goOn(with p: Prepared) {
        setRun(p.run); task = p.task
        var req = URLRequest(url: AGENT.appendingPathComponent("ask/go"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["run": p.run])
        URLSession.shared.dataTask(with: req).resume()
        p.live = true
        MainActor.assumeIsolated { for o in p.said { apply(o) } }
        if p.over { finished() }
        log("ask: it was begun before the key came up")
    }

    @MainActor private func apply(_ obj: [String: Any]) {
        if let d = obj["delta"] as? String { answer += d }
        if let t = obj["tool"] as? String {
            // for `ui`, show what it is doing ("click Applications") rather than the tool's name
            let doing = ((obj["args"] as? [String: Any])?["do"] as? [String])?.joined(separator: ", ")
            let fact = ["remember", "forget"].contains(t) ? ((obj["args"] as? [String: Any])?["fact"] as? String).map { "\(t): \($0)" } : nil
            steps.append(StepChip(tool: t, text: (doing ?? fact).map { String($0.prefix(fact == nil ? 48 : 90)) })); answer = ""
            if t == "ui", allowAll, !acting { acting = true; onAct?() }  // its hands are at work: get out of the way
        }
        if let n = obj["notice"] as? String { notice = n }
        if let w = obj["working"] as? String, !steps.isEmpty { steps[steps.count - 1].text = String(w.prefix(48)) }
        if let r = obj["result"] as? [String: Any], r["ok"] as? Bool == false {
            if let i = steps.lastIndex(where: { $0.tool == r["tool"] as? String }) { steps[i].failed = true }
            let line = "\(toolLabel(r["tool"] as? String ?? "step")): \(r["error"] as? String ?? "failed")"
            if !failures.contains(line) { failures.append(line) }
        }
        if let c = obj["confirm"] as? [String: Any], let id = c["id"] as? String {
            var raw = c["args"] as? [String: Any] ?? [:]
            if raw["target"] != nil { raw["x"] = nil; raw["y"] = nil }  // "the Send button" says more than 512, 80
            let args = raw.sorted { $0.key < $1.key }.map { ($0.key, "\($0.value)") }
            let risky = c["risky"] as? Bool == true
            pending = PendingAction(id: id, tool: c["tool"] as? String ?? "", summary: c["summary"] as? String ?? "", args: args, risky: risky)
            if allowAll, !(risky && Pref.reviewRisky), c["always"] as? Bool != true { decide(true) }
            else { acting = false; onReview?() }  // show the card, with the keyboard on it unless he is typing
        }
        if let done = obj["done"] as? [String: Any] {
            let a = (done["answer"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !a.isEmpty { answer = a }
            phase = .done; acting = false; paused = false
        }
        if let e = obj["error"] as? String { phase = .failed(e); acting = false; paused = false }
    }

    private func finished() {
        if phase == .working { phase = .done }
        if phase == .done {
            history += [["role": "user", "content": kept], ["role": "assistant", "content": answer]]
            history = Array(history.suffix(12)); turns += 1
            if !answer.isEmpty { remember(kept, answer) }
        }
    }

    private func stream(_ body: [String: Any], into p: Prepared? = nil) async {
        var req = URLRequest(url: AGENT.appendingPathComponent("ask"))
        req.httpMethod = "POST"; req.timeoutInterval = 600
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (bytes, resp) = try await URLSession.shared.bytes(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                await MainActor.run {
                    if let p, !p.live { p.failed = true; return }
                    phase = .failed("The assistant service answered \((resp as? HTTPURLResponse)?.statusCode ?? 0).")
                }
                return
            }
            for try await line in bytes.lines {
                if Task.isCancelled { return }
                guard let obj = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else { continue }
                await MainActor.run {
                    if let p, !p.live { p.said.append(obj); if obj["error"] != nil { p.failed = true } } else { apply(obj) }
                }
            }
            await MainActor.run { if let p, !p.live { p.over = true } else { finished() } }
        } catch {
            if Task.isCancelled { return }
            await MainActor.run {
                if let p, !p.live { p.failed = true; return }
                phase = .failed("Can't reach the assistant (\(error.localizedDescription)). Is app.righthand.agent running?") }
        }
    }

    /// Allow on the card. A key or a click that was meant for what was there a moment ago says yes to nothing.
    func allowed(all: Bool = false) {
        guard let p = pending, Date().timeIntervalSince(p.shown) >= Self.readFirst else { return }
        decide(true, all: all)
    }

    func decide(_ allow: Bool, all: Bool = false) {
        guard let p = pending else { return }
        pending = nil
        if all { allowAll = true }
        if allow { acting = true; onAct?() }
        var req = URLRequest(url: AGENT.appendingPathComponent("confirm"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["id": p.id, "allow": allow])
        URLSession.shared.dataTask(with: req).resume()
    }

    func stop() {
        unprepare(); setRun("")
        if pending != nil { decide(false) }
        task?.cancel(); task = nil
        acting = false; allowAll = false; paused = false
        if busy { phase = answer.isEmpty ? .idle : .done }
    }

    func reset() {
        stop(); history = []; turns = 0; asked = ""; answer = ""; steps = []; phase = .idle
        conversation = Conversation(); recent = Pref.keepConversations ? Array(Conversations.all.prefix(3)) : []
    }

    /// Things one often wants done to a selection, as one click. The answer can then replace the selection (⌘↩).
    static let selectionTasks: [(label: String, symbol: String, ask: String)] = {
        let only = " Answer with only the text itself."
        let langs = Locale.preferredLanguages.prefix(2).compactMap { Locale(identifier: "en").localizedString(forLanguageCode: Locale(identifier: $0).language.languageCode?.identifier ?? "") }
        let first = langs.first ?? "English", second = langs.dropFirst().first { $0 != first }
        let translate = second.map { "Translate the selected text into \(first), or into \($0) if it is already in \(first)." } ?? "Translate the selected text into \(first)."
        return [("Fix Writing", "checkmark.seal", "Correct the spelling, grammar and punctuation of the selected text. Keep its words, tone, language and line breaks." + only),
                ("Shorten", "arrow.down.right.and.arrow.up.left", "Make the selected text shorter and clearer, in the same language and tone, without losing any fact." + only),
                ("Translate", "globe", translate + only),
                ("Explain", "questionmark.circle", "Explain the selected text in two or three plain sentences.")]
    }()

    func copy() { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(answer, forType: .string) }

    /// Speech for "tap then hold Right Option": transcribe the recording, then ask.
    func askSpoken(_ pcm: Data, early: EarlyEar? = nil) {
        if phase == .working { interrupt() }
        phase = .transcribing
        func asked(_ text: String) {
            guard phase == .transcribing else { return }  // stopped, or closed, in the meantime
            phase = .idle
            if text.isEmpty { unprepare(); phase = .failed("Didn't catch that. Hold Right Option and try again.") } else { ask(text) }
        }
        guard let early else { return written(pcm) { asked($0 ?? "") } }
        early.end(pcm) { [weak self] said in
            if let said { asked(said) } else { self?.written(pcm) { asked($0 ?? "") } }
        }
    }

    /// What was said in this recording (main queue); nil when the speech service does not answer.
    func written(_ pcm: Data, _ done: @escaping (String?) -> Void) {
        var req = URLRequest(url: URL(string: "\(SPEECH.absoluteString)/dictate?clean=0")!)
        req.httpMethod = "POST"; req.timeoutInterval = 60
        req.setValue("audio/wav", forHTTPHeaderField: "Content-Type")
        req.httpBody = wavData(pcm)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let text = (data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }?["text"] as? String)?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            DispatchQueue.main.async { done(text) }
        }.resume()
    }
}

// MARK: - View

struct AssistantView: View {
    @ObservedObject var m: AssistantModel
    let width: CGFloat
    @FocusState private var focused: Bool
    @State private var hoverStop = false

    /// Offer Insert only where there is text to insert into: a selection, or a text field he was typing in.
    private var canInsert: Bool {
        m.phase == .done && !m.answer.isEmpty && m.target != nil && m.steps.isEmpty
            && (!m.context.selected.isEmpty || ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXWebArea"].contains(m.context.fieldRole))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            contextRow
            if !m.asked.isEmpty { Text(m.asked).font(.system(size: 13, weight: .medium)).foregroundStyle(.secondary).lineLimit(2) }
            if !m.steps.isEmpty { stepsRow }
            if let p = m.pending { confirmCard(p) }
            if m.notice != nil || !m.failures.isEmpty { problems }
            answerArea
            inputRow
            if m.findable { FindList(f: m.find) { m.open($0) } }
        }
        .padding(.horizontal, 18).padding(.top, 6).padding(.bottom, 14)
        .frame(width: width, alignment: .leading)
        .environment(\.colorScheme, .dark)
        .onAppear { focused = true }
        .onChange(of: m.turns) { _, _ in focused = true }
    }

    private var contextRow: some View {
        HStack(spacing: 6) {
            if !m.context.isEmpty {
                Button { m.useContext.toggle() } label: {
                    HStack(spacing: 5) {
                        if let icon = m.target?.icon { Image(nsImage: icon).resizable().frame(width: 14, height: 14) }
                        Text(m.context.chip).lineLimit(1)
                        if !m.context.selected.isEmpty { Text("· selection").foregroundStyle(.tertiary) }
                    }
                    .font(.system(size: 11.5, weight: .medium))
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(.white.opacity(m.useContext ? 0.12 : 0.04), in: Capsule())
                    .strikethrough(!m.useContext)
                    .opacity(m.useContext ? 1 : 0.5)
                }
                .buttonStyle(.plain)
                .help(m.useContext ? "Righthand can see this app. Click to leave it out." : "Click to let Righthand see this app.")
            }
            Spacer()
            if m.turns > 0 { iconButton("square.and.pencil", "New conversation") { m.reset() } }
            iconButton("xmark", "Close (Esc)") { m.onClose?() }
        }
    }

    /// What did not work, straight from the tools: shown whatever the model's answer says.
    private var problems: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let n = m.notice {
                Label(n, systemImage: "eye.slash").font(.system(size: 12, weight: .medium))
            }
            if !m.failures.isEmpty {
                Label(m.failures.count == 1 ? "1 step did not work" : "\(m.failures.count) steps did not work",
                      systemImage: "exclamationmark.triangle.fill").font(.system(size: 12, weight: .semibold))
                ForEach(m.failures.suffix(3), id: \.self) { f in
                    Text(f).font(.system(size: 11.5)).lineLimit(3).foregroundStyle(.secondary).textSelection(.enabled)
                }
            }
            if (m.notice ?? "").contains("Screen") || m.failures.contains(where: { $0.contains("Privacy & Security") }) {
                Button("Open Privacy Settings") {
                    openPrivacyPane(m.failures.contains(where: { $0.contains("Accessibility") }) ? "Privacy_Accessibility" : "Privacy_ScreenCapture")
                }.controlSize(.small)
            }
        }
        .foregroundStyle(.orange)
        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var stepsRow: some View {
        HStack(spacing: 6) {
            ForEach(m.steps.suffix(4)) { s in
                Label(s.label, systemImage: toolSymbol(s.tool))
                    .font(.system(size: 11)).foregroundStyle(s.failed ? Color.orange : Color.secondary)
                    .padding(.horizontal, 7).padding(.vertical, 2)
                    .background((s.failed ? Color.orange : Color.white).opacity(s.failed ? 0.16 : 0.07), in: Capsule())
            }
        }
    }

    private func confirmCard(_ p: PendingAction) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(p.risky ? "Have a look before Righthand does this" : "Allow Righthand to \(toolLabel(p.tool))?",
                  systemImage: p.risky ? "exclamationmark.shield" : toolSymbol(p.tool))
                .font(.system(size: 14, weight: .semibold))
            if p.summary.contains("\n") {   // a list of what it is about to delete: all of it can be read, and the buttons stay in view
                let lines = p.summary.components(separatedBy: "\n")
                Text(lines[0]).font(.system(size: 12)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                ScrollView {
                    VStack(alignment: .leading, spacing: 3) {
                        ForEach(Array(lines.dropFirst().enumerated()), id: \.offset) { _, line in
                            Text(line).font(.system(size: 12)).lineLimit(1).truncationMode(.middle).help(line).frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }.padding(8)
                }
                .frame(height: min(CGFloat(lines.count - 1) * 18 + 16, 170))
                .background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            } else if !p.summary.isEmpty { Text(p.summary).font(.system(size: 12)).foregroundStyle(.secondary) }
            if !p.args.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(p.args, id: \.0) { k, v in
                        (Text(k + "  ").foregroundStyle(.secondary) + Text(v.count > 400 ? String(v.prefix(400)) + "…" : v))
                            .font(.system(size: 12, design: .monospaced)).lineLimit(6).textSelection(.enabled)
                    }
                }
                .padding(8).frame(maxWidth: .infinity, alignment: .leading)
                .background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            }
            HStack {
                Spacer()
                Button("Don't Allow") { m.decide(false) }.keyboardShortcut(.cancelAction)
                if !p.risky {
                    Button("Allow All") { m.allowed(all: true) }
                        .help("Allow every action for this request. Press Esc to stop it at any time.")
                }
                // Return would be the end of a sentence he is writing just as this comes up: for what sends or deletes
                // it takes ⌘Return, or a click.
                Button("Allow") { m.allowed() }.keyboardShortcut(p.risky ? KeyboardShortcut(.return, modifiers: .command) : .defaultAction)
                    .buttonStyle(.borderedProminent).help(p.risky ? "⌘Return" : "Return")
            }
            .controlSize(.regular)
        }
        .padding(12)
        .background(Color.accentColor.opacity(0.14), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Color.accentColor.opacity(0.5)))
    }

    @ViewBuilder private var answerArea: some View {
        switch m.phase {
        case .idle where m.asked.isEmpty:
            Text(m.context.isEmpty ? "Ask anything, or tell Righthand what to do." :
                    "Ask about \(m.context.app), or tell Righthand what to do. Hold Right Option to speak.")
                .font(.system(size: 13)).foregroundStyle(.tertiary)
            if !m.context.selected.isEmpty, m.useContext { selectionRow } else if !m.recent.isEmpty, m.turns == 0 { recentRows }
        case .listening:
            Label("Listening… let go of Right Option to send", systemImage: "waveform")
                .symbolEffect(.variableColor.iterative).font(.system(size: 15, weight: .medium)).foregroundStyle(Color.accentColor)
        case .transcribing:
            Label("Transcribing…", systemImage: "text.bubble").font(.system(size: 14)).foregroundStyle(.secondary)
        case .failed(let e):
            Label(e, systemImage: "exclamationmark.triangle").font(.system(size: 13)).foregroundStyle(.orange)
        default:
            if m.answer.isEmpty, m.phase == .working, m.pending == nil {
                HStack(spacing: 8) { ProgressView().controlSize(.small); Text(m.steps.isEmpty ? "Thinking…" : "Working…").foregroundStyle(.secondary) }
                    .font(.system(size: 13))
            } else if !m.answer.isEmpty {
                let text = Text(m.phase == .done ? inlineMarkdown(m.answer) : AttributedString(m.answer)).font(.system(size: 15)).lineSpacing(3).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if m.answer.count < 700 {
                    text.fixedSize(horizontal: false, vertical: true)
                } else {
                    ScrollView { text }.frame(height: 320)
                }
                if m.phase == .done { answerActions }
            }
        }
    }

    private var selectionRow: some View {
        HStack(spacing: 7) {
            ForEach(AssistantModel.selectionTasks, id: \.label) { t in
                Button { m.ask(about: t) } label: {
                    Label(t.label, systemImage: t.symbol).font(.system(size: 12, weight: .medium))
                        .padding(.horizontal, 10).padding(.vertical, 5).background(.white.opacity(0.1), in: Capsule())
                }.buttonStyle(.plain)
            }
        }
    }

    private var recentRows: some View {
        VStack(alignment: .leading, spacing: 1) {
            ForEach(m.recent) { c in
                Button { m.resume(c) } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "clock.arrow.circlepath").font(.system(size: 11)).foregroundStyle(.tertiary)
                        Text(c.title).lineLimit(1).truncationMode(.tail)
                        Spacer(minLength: 8)
                        Text(c.at, format: .relative(presentation: .named)).foregroundStyle(.tertiary)
                    }
                    .font(.system(size: 12.5)).foregroundStyle(.secondary)
                    .padding(.vertical, 4).contentShape(Rectangle())
                }
                .buttonStyle(.plain).help("Go on with this conversation")
            }
        }
    }

    private var answerActions: some View {
        HStack(spacing: 8) {
            if canInsert {
                Button { m.onInsert?(m.answer) } label: {
                    Label(m.context.selected.isEmpty ? "Insert into \(m.target?.localizedName ?? "app")" : "Replace selection", systemImage: "text.insert")
                }
                .keyboardShortcut(.return, modifiers: .command)
                .help("⌘↩")
            }
            Button { m.copy() } label: { Label("Copy", systemImage: "doc.on.doc") }
                .keyboardShortcut("c", modifiers: [.command, .shift])
            Spacer()
        }
        .buttonStyle(.bordered).controlSize(.small)
    }

    private var inputRow: some View {
        HStack(spacing: 8) {
            TextField(m.turns > 0 ? "Follow up…" : "Ask Righthand…", text: $m.question, axis: .vertical)
                .textFieldStyle(.plain).font(.system(size: 17)).lineLimit(1...4)
                .focused($focused)
                .onSubmit { m.enter() }
                .onKeyPress(.downArrow) { m.findable && m.find.move(1) ? .handled : .ignored }
                .onKeyPress(.upArrow) {  // in the list; else as in a terminal: the last question again
                    if m.findable, m.find.move(-1) { return .handled }
                    guard m.question.isEmpty, let last = m.asked.isEmpty ? m.recent.first?.question : m.asked else { return .ignored }
                    m.question = last; return .handled
                }
                .disabled(m.pending != nil)
            if m.busy {
                Button { m.stop() } label: { Image(systemName: "stop.circle.fill").font(.system(size: 20)) }
                    .buttonStyle(.plain).foregroundStyle(.secondary).help("Stop (Esc)")
            } else {
                Button { m.ask() } label: { Image(systemName: "arrow.up.circle.fill").font(.system(size: 22)) }
                    .buttonStyle(.plain).foregroundStyle(m.question.isEmpty ? Color.secondary : Color.accentColor)
                    .disabled(m.question.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 9)
        .background(.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func iconButton(_ symbol: String, _ help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Image(systemName: symbol).font(.system(size: 12, weight: .semibold)) }
            .buttonStyle(.plain).foregroundStyle(.secondary).help(help)
    }
}

/// While actions run: a small strip under the notch, so the island does not cover what it is working on.
struct ActingView: View {
    @ObservedObject var m: AssistantModel
    let width: CGFloat
    var body: some View {
        HStack(spacing: 8) {
            if m.paused { Image(systemName: "pause.circle.fill").foregroundStyle(.orange) } else { ProgressView().controlSize(.small) }
            Text(m.paused ? "Paused while you use the Mac" : (m.steps.last.map { $0.label.capitalized } ?? "Working"))
                .font(.system(size: 12.5, weight: .medium)).lineLimit(1)
            Spacer(minLength: 4)
            Text("esc").font(.system(size: 10.5, design: .monospaced)).foregroundStyle(.tertiary)
            Button { m.stop() } label: { Image(systemName: "stop.circle.fill").font(.system(size: 17)) }
                .buttonStyle(.plain).foregroundStyle(.secondary).help("Stop (Esc)")
        }
        .padding(.horizontal, 12).padding(.top, 2).padding(.bottom, 9)
        .frame(width: width)
        .environment(\.colorScheme, .dark)
    }
}
