// What comes after a meeting, in the Meetings window: writing it up again from its sound (asr/again.py, in the speech
// service, which works through them one by one also when this window is closed), and drafting a follow-up from its note
// (agent/followup.py, in the assistant service). A draft is only shown, changed and copied here: nothing is sent.

import AppKit
import SwiftUI

final class AfterModel: ObservableObject {
    /// GET /again
    struct Desk: Decodable, Equatable {
        struct Now: Decodable, Equatable { var session: String?, step: String? }
        struct One: Decodable, Equatable { let seconds: Double, takes: Double, older: Bool, failed: String, kept: Bool, again: Double, back: Bool }
        let now: Now, waiting: [String], why: String, done: Int, of: Int, left: Double, left_now: Double, meetings: [String: One]
        var older: [One] { meetings.values.filter(\.older) }
    }
    struct Draft: Equatable {
        var title = "", text = "", note = "", error = "", busy = false
        var before: [String]?        // title and text of the one that was here until he had it written again
    }
    enum Kind { case message, issue }

    @Published private(set) var desk: Desk?         // nil: the speech service has not answered
    @Published var error = ""
    @Published var again: MeetingNote?              // the meeting whose question is open
    @Published var drafting: MeetingNote?
    @Published var kind = Kind.message
    @Published var todo = ""                        // the action item an issue is made of
    @Published var drafts: [String: Draft] = [:]    // kept while the app runs: closing the sheet loses nothing
    var changed: () -> Void = {}                    // a note may be another one now

    func one(_ n: MeetingNote) -> Desk.One? { desk?.meetings[n.session] }

    // MARK: writing up again

    func load() { ask("again", nil) { _ in } }

    /// What the speech service is to do, or with nothing only how things stand.
    private func ask(_ path: String, _ body: [String: Any]?, _ done: @escaping (String) -> Void) {
        var req = URLRequest(url: SPEECH.appendingPathComponent(path))
        req.timeoutInterval = 15
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONDecoder().decode(Desk.self, from: $0) }
            let why = data.flatMap { (try? JSONSerialization.jsonObject(with: $0) as? [String: Any])?["error"] as? String }
            DispatchQueue.main.async {
                let was = self.desk
                if got != nil || body == nil, got != was { self.desk = got }
                if let was, let got, was.waiting != got.waiting { self.changed() }
                done(got != nil ? "" : why ?? "The speech service is not answering.")
            }
        }.resume()
    }

    func post(_ body: [String: Any]) {
        error = ""
        ask("again", body) { self.error = $0; if $0.isEmpty { self.changed() } }
    }

    // MARK: drafting

    /// The action items an issue can be made of, his own open ones first.
    func todos(_ m: MeetingsModel, _ n: MeetingNote) -> [Todo] {
        let all = m.todos.todos.filter { ($0.note as NSString).lastPathComponent == n.id && $0.state != "dropped" }
        func rank(_ t: Todo) -> Int { (t.state == "open" ? 0 : 2) + (t.mine ? 0 : 1) }
        return all.enumerated().sorted { (rank($0.element), $0.offset) < (rank($1.element), $1.offset) }.map(\.element)
    }

    func key(_ n: MeetingNote) -> String { n.id + "\n" + (kind == .message ? "" : todo) }

    /// Has the one that is asked for written, unless it is there already.
    func draft(_ n: MeetingNote, afresh: Bool = false) {
        let k = key(n), old = drafts[k]
        if kind == .issue, todo.isEmpty { return }
        if let old, old.busy || (!afresh && old.error.isEmpty) { return }
        drafts[k] = Draft(busy: true)
        var req = URLRequest(url: AGENT.appendingPathComponent("followup"))
        req.httpMethod = "POST"; req.timeoutInterval = 150
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["note": n.id, "kind": kind == .message ? "message" : "issue", "todo": kind == .message ? "" : todo])
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                var d = Draft()
                let kept = old.flatMap { $0.text.isEmpty ? nil : [$0.title, $0.text] }
                if let text = got?["text"] as? String {
                    d.title = got?["title"] as? String ?? ""; d.text = text; d.note = got?["note"] as? String ?? ""; d.before = kept
                } else {
                    d.error = got?["error"] as? String ?? "The assistant service is not answering, so nothing could be drafted."
                    if let kept { d.title = kept[0]; d.text = kept[1] }
                }
                self.drafts[k] = d
            }
        }.resume()
    }

    static func copy(_ s: String) { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(s, forType: .string) }

    /// "about 4 minutes"
    static func words(_ s: Double) -> String {
        if s < 50 { return "less than a minute" }
        let m = Int((s / 60).rounded(.up))
        if m < 2 { return "about a minute" }
        if m <= 10 { return "about \(m) minutes" }
        let five = Int((Double(m) / 5).rounded(.up)) * 5
        if five < 60 { return "about \(five) minutes" }
        let half = Int((Double(five) / 30).rounded(.up))
        return half == 2 ? "about an hour" : "about \(half / 2)\(half % 2 == 1 ? "½" : "") hours"
    }
}

// MARK: - Where they are asked for

struct AfterButtons: View {
    @ObservedObject var m: MeetingsModel
    @ObservedObject var a: AfterModel

    var body: some View {
        Button { a.drafting = m.note } label: { Label("Draft a Follow-up…", systemImage: "square.and.pencil") }
            .help("Draft a message to the people of this call, or a GitHub issue")
        Button { a.again = m.note } label: { Label("Write Up Again…", systemImage: "arrow.clockwise") }
            .help("Transcribe and summarise this meeting again from its sound")
    }
}

struct AfterMenu: View {
    let a: AfterModel, note: MeetingNote

    var body: some View {
        Button("Draft a Follow-up…") { a.drafting = note }
        Button("Write Up Again…") { a.again = note }
    }
}

struct AfterSheets: ViewModifier {
    @ObservedObject var m: MeetingsModel
    @ObservedObject var a: AfterModel

    func body(content: Content) -> some View {
        content
            .sheet(item: $a.again) { AgainSheet(a: a, note: $0) }
            .sheet(item: $a.drafting) { DraftSheet(m: m, list: m.todos, a: a, note: $0) }
    }
}

// MARK: - How it stands

/// Under the title of a note: that it is being written up again, waits for it, failed, or has another version.
struct AfterLine: View {
    @ObservedObject var a: AfterModel
    let note: MeetingNote

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let d = a.desk, let one = a.one(note) {
                if d.now.session == note.session {
                    row("Writing this up again. \(d.now.step.map { $0.isEmpty ? "Starting" : $0 } ?? "Starting"), \(AfterModel.words(d.left_now)) left.", busy: true) {
                        Button("Stop") { a.post(["stop": note.session]) }
                    }
                } else if d.waiting.contains(note.session) {
                    row(waits(d), symbol: "clock") { Button("Leave It") { a.post(["stop": note.session]) } }
                } else if !one.failed.isEmpty {
                    row("Not written up again. \(one.failed) The note is as it was.", symbol: "exclamationmark.triangle", warn: true) {
                        if one.seconds > 0 { Button("Try Again") { a.post(["write": [note.session]]) } }
                        Button("OK") { a.post(["forget": note.session]) }
                    }
                } else if one.kept {
                    row(one.back ? "This is the version from before it was written up again."
                        : "Written up again on \(Date(timeIntervalSince1970: one.again).formatted(.dateTime.day().month(.wide).hour().minute())).", symbol: "clock.arrow.circlepath") {
                        Button(one.back ? "Show the Newer One" : "Bring Back the Earlier Version") { a.post(["back": note.session]) }
                            .help("What you have ticked stays ticked. The version shown now is kept, and comes back the same way.")
                    }
                }
            }
            if !a.error.isEmpty { Label(a.error, systemImage: "exclamationmark.triangle").foregroundStyle(.orange) }
        }
        .font(.callout)
    }

    private func waits(_ d: AfterModel.Desk) -> String {
        switch d.why {
        case "call": return "Will be written up again after the call that is being recorded."
        case "notes": return "Will be written up again once the notes of the last call are done."
        default:
            let before = d.waiting.firstIndex(of: note.session) ?? 0
            return before > 0 ? "Will be written up again after \(before == 1 ? "one other" : "\(before) others")." : "Will be written up again in a moment."
        }
    }

    private func row(_ says: String, symbol: String = "", busy: Bool = false, warn: Bool = false, @ViewBuilder _ buttons: () -> some View) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 7) {
            if busy { ProgressView().controlSize(.small).scaleEffect(0.75).frame(width: 14, height: 10) }
            else { Image(systemName: symbol).foregroundStyle(warn ? AnyShapeStyle(.orange) : AnyShapeStyle(.secondary)) }
            Text(says).foregroundStyle(warn ? AnyShapeStyle(.orange) : AnyShapeStyle(.secondary)).fixedSize(horizontal: false, vertical: true)
            buttons().buttonStyle(.link)
        }
        .padding(.top, 4)
    }
}

/// At the foot of the list while meetings are written up again, whichever one is open.
struct AfterBar: View {
    @ObservedObject var m: MeetingsModel     // the notes may be read after the service has answered
    @ObservedObject var a: AfterModel

    var body: some View {
        if let d = a.desk, d.waiting.isEmpty, let n = failed(d) {
            Divider()
            HStack {
                Text(n.count == 1 ? "One was not written up again" : "\(n.count) were not written up again").font(.callout).lineLimit(1)
                Spacer()
                Button("Show") { m.query = ""; m.picked = n[0].id }.buttonStyle(.link).font(.callout).help("Open the first of them, which says why")
            }
            .padding(.horizontal, 16).padding(.vertical, 9)
        } else if let d = a.desk, !d.waiting.isEmpty, d.of > 1 {
            Divider()
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(d.now.session == nil && !d.why.isEmpty ? "Waiting to write up again" : "Writing up \(min(d.done + 1, d.of)) of \(d.of) again").font(.callout)
                    Spacer()
                    Button("Stop") { a.post(["stop": true]) }.buttonStyle(.link).font(.callout).help("The ones that are done stay done")
                }
                ProgressView(value: Double(d.done), total: Double(max(d.of, 1))).controlSize(.small)
                Text(d.why == "call" ? "It goes on after the call." : d.why == "notes" ? "The notes of the last call come first." : AfterModel.words(d.left).capitalizedFirst + " left")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .padding(.horizontal, 16).padding(.vertical, 9)
        }
    }

    private func failed(_ d: AfterModel.Desk) -> [MeetingNote]? {
        let n = m.notes.filter { d.meetings[$0.session]?.failed.isEmpty == false }
        return n.isEmpty || n.count == 1 && n[0].id == m.picked ? nil : n  // the open one says it itself
    }
}

private extension String { var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() } }

// MARK: - The question before

private struct AgainSheet: View {
    @ObservedObject var a: AfterModel
    let note: MeetingNote
    @State private var all = false
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let one = a.one(note), older = a.desk?.older ?? [], sound = (one?.seconds ?? 0) > 0
        VStack(alignment: .leading, spacing: 14) {
            Text("Write Up Again").font(.headline)
            if a.desk == nil {
                Label("The speech service is not answering, so nothing can be written up right now.", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            } else {
                let this = choice(note.title, sound ? AfterModel.words(one?.takes ?? 0) : "The sound of this meeting has been deleted, so it cannot be written up again.")
                if older.isEmpty || sound && older.count == 1 && one?.older == true { this } else {
                    Picker("", selection: Binding(get: { all || !sound }, set: { all = $0 })) {
                        this.tag(false)
                        choice(older.count == 1 ? "The one older meeting" : older.count == 2 ? "Both older meetings" : "All \(older.count) older meetings",
                               AfterModel.words(older.reduce(0) { $0 + $1.takes }) + ". Those written before this version of Righthand, where the sound is still there.").tag(true)
                    }
                    .pickerStyle(.radioGroup).labelsHidden()
                }
                Text("The sound is transcribed and summarised afresh with what Righthand can do today: telling the other people apart, and clearer notes. What you ticked or dropped, the names you gave, sections of your own and your lines under Action items are carried over. Changes inside the summary or the decisions stay in the version you have now.")
                    .fixedSize(horizontal: false, vertical: true)
                Text("The note you have now is kept, and one click brings it back. This goes on in the background and waits while a call is recorded.")
                    .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Write Up Again") {
                    a.post(["write": all || !sound ? "older" as Any : [note.session]])
                    dismiss()
                }
                .keyboardShortcut(.defaultAction).disabled(a.desk == nil || !sound && older.isEmpty)
            }
        }
        .padding(20).frame(width: 440)
        .onAppear { a.load() }
    }

    private func choice(_ title: String, _ more: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(title).lineLimit(1)
            Text(more.capitalizedFirst).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        .padding(.bottom, 4)
    }
}

// MARK: - The draft

private struct DraftSheet: View {
    let m: MeetingsModel
    @ObservedObject var list: TodosModel     // the action items, which may come in while this is open
    @ObservedObject var a: AfterModel
    let note: MeetingNote
    @State private var copied = ""
    @Environment(\.dismiss) private var dismiss

    private var draft: AfterModel.Draft { a.drafts[a.key(note)] ?? .init(busy: true) }
    private func part(_ p: WritableKeyPath<AfterModel.Draft, String>) -> Binding<String> {
        let k = a.key(note)
        return Binding(get: { a.drafts[k]?[keyPath: p] ?? "" }, set: { a.drafts[k]?[keyPath: p] = $0; copied = "" })
    }

    var body: some View {
        let todos = a.todos(m, note), d = draft, issue = a.kind == .issue
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Follow-up").font(.headline)
                    Text(note.title).font(.callout).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer()
                Picker("", selection: $a.kind) { Text("Message").tag(AfterModel.Kind.message); Text("GitHub Issue").tag(AfterModel.Kind.issue) }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
            }
            if issue, todos.isEmpty {
                ContentUnavailableView("No Action Items", systemImage: "checklist", description: Text(m.todos.error.isEmpty ? "An issue is made from one action item, and this note has none." : m.todos.error)).frame(maxHeight: .infinity)
            } else {
                if issue {
                    Picker("From", selection: $a.todo) { ForEach(todos) { t in Text(short(t)).tag(t.id) } }
                    HStack {
                        TextField("Title", text: part(\.title)).textFieldStyle(.roundedBorder).disabled(d.busy)
                        button("Copy Title", d.title)
                    }
                }
                TextEditor(text: part(\.text)).font(.body).scrollContentBackground(.hidden).padding(6)
                    .environment(\.layoutDirection, readsRightToLeft(d.text) ? .rightToLeft : .leftToRight)
                    .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Color(nsColor: .separatorColor)))
                    .disabled(d.busy)
                    .overlay { if d.busy { HStack(spacing: 8) { ProgressView().controlSize(.small); Text("Writing it from the note…").foregroundStyle(.secondary) } } }
                if !d.error.isEmpty { Label(d.error, systemImage: "exclamationmark.triangle").foregroundStyle(.orange).font(.callout) }
                else if !d.note.isEmpty { Label(d.note, systemImage: "info.circle").foregroundStyle(.secondary).font(.callout) }
            }
            HStack {
                Text(issue ? "Read it before you post it. Nothing is sent from here." : "Nothing is sent from here.").font(.callout).foregroundStyle(.secondary)
                Spacer()
                if let b = d.before { Button("Undo") { a.drafts[a.key(note)] = .init(title: b[0], text: b[1]) }.help("Back to the text that was here before") }
                Button(d.error.isEmpty ? "Write Again" : "Try Again") { copied = ""; a.draft(note, afresh: true) }.disabled(d.busy || issue && todos.isEmpty)
                Button("Close") { dismiss() }.keyboardShortcut(.cancelAction)
                button(issue ? "Copy Text" : "Copy", d.text).keyboardShortcut(.defaultAction)
            }
        }
        .padding(20).frame(width: 600, height: 520)
        .onAppear { choose(todos); a.draft(note) }
        .onChange(of: a.kind) { copied = ""; choose(todos); a.draft(note) }
        .onChange(of: a.todo) { copied = ""; a.draft(note) }
        .onChange(of: todos.map(\.id)) { choose(a.todos(m, note)) }
    }

    private func choose(_ todos: [Todo]) { if !todos.contains(where: { $0.id == a.todo }) { a.todo = todos.first?.id ?? "" } }

    private func short(_ t: Todo) -> String {
        let s = (t.mine || t.who.isEmpty ? "" : t.who + ": ") + t.text
        return s.count > 70 ? s.prefix(68) + "…" : s
    }

    private func button(_ name: String, _ text: String) -> some View {
        Button { AfterModel.copy(text); copied = name } label: { Text(copied == name ? "Copied" : name).frame(minWidth: 62) }
            .disabled(draft.busy || text.isEmpty)
    }
}
