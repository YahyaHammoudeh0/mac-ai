// Find anything: what Righthand already holds that fits the words in the ask field, listed under it while he types. The
// search is the assistant service's (agent/find.py) and asks no model. Nothing is picked until he presses the down
// arrow, so Return asks Righthand as always; once something is picked, Return opens that and nothing else.

import AppKit
import SwiftUI

/// Where in a meeting he is to be brought: a line of the note's file, and the words he looked for.
struct Spot: Equatable { let line: Int; let words: [String] }

struct Found: Decodable, Identifiable, Equatable {
    let id: String, kind: String          // meeting | todo | note | conversation | memory | doc
    let title: String, text: String       // text: the place in it, or the first thing it says
    let `where`: String                   // "12:05 Tom", or the heading the place stands under
    let at: Double, done: Bool
    let line: Int                         // -1: its title
    let marks: [String]                   // the words looked for, as they are written there
    let note: String?, path: String?, url: String?, conversation: String?, turn: Int?
    let `in`: String?                     // the folder of a note, the project of a page

    var symbol: String {
        switch kind {
        case "meeting": return "person.2.wave.2"
        case "todo": return done ? "checkmark.circle" : "circle"
        case "note": return "note.text"
        case "conversation": return "clock.arrow.circlepath"  // as the recent ones above the field
        case "memory": return "bookmark"
        default: return "chevron.left.forwardslash.chevron.right"
        }
    }
    /// What Return does with it.
    var opens: String {
        switch kind {
        case "meeting": return line < 0 ? "opens this meeting" : "opens this meeting there"
        case "todo": return "opens it in its meeting"
        case "note": return "opens this note"
        case "conversation": return "goes on with this conversation"
        case "memory": return "shows what Righthand remembers"
        default: return "opens it on GitHub"
        }
    }
    var day: String {
        let d = Date(timeIntervalSince1970: at), c = Calendar.current
        if c.isDateInToday(d) { return "Today" }
        if c.isDateInYesterday(d) { return "Yesterday" }
        let short = Date.FormatStyle.dateTime.day().month(.abbreviated)
        return d.formatted(c.isDate(d, equalTo: Date(), toGranularity: .year) ? short : short.year())
    }
    /// The second line: where it is, then its words.
    var place: String {
        let inside = [kind == "note" || kind == "doc" ? self.in ?? "" : "", self.where].filter { !$0.isEmpty }.joined(separator: " · ")
        return [inside, text].filter { !$0.isEmpty }.joined(separator: ": ")
    }
}

final class FindModel: ObservableObject {
    struct Answer: Decodable { let typed: String; let hits: [Found]; let wait: Bool }

    @Published private(set) var found: [Found] = []
    @Published private(set) var picked: Found?     // never set by a search, nor by where the mouse happens to be
    @Published var trouble = ""
    private var typed = "", most = 6, current: UUID?
    private var asking = false                     // one search at a time; the newest words are next
    private var later: DispatchWorkItem?           // to show, or to take away, unless he types on
    private static let session = URLSession(configuration: .ephemeral)  // what he types and finds is written down nowhere

    /// The island opens: the service looks for what is new, and the list is empty.
    func begin() { clear(); Self.changed() }
    /// What is new can be found, and what he has cleared cannot, from now on.
    static func changed() { post("find", [:]) { _, _ in } }
    func clear() { typed = ""; later?.cancel(); found = []; picked = nil; trouble = "" }

    /// The field has changed. What was picked belonged to other words. current: the conversation he is in, which is not
    /// something to find.
    func typed(_ text: String, most: Int, current: UUID) {
        later?.cancel(); picked = nil; trouble = ""
        typed = text.trimmingCharacters(in: .whitespaces).isEmpty ? "" : text
        self.most = most; self.current = current
        if typed.isEmpty { found = []; return }
        // The old list stays for the moment the search takes, so it does not flicker, but not under words it is not for.
        if !found.isEmpty { after(0.25) { if self.picked == nil { self.found = [] } } }
        look()
    }

    private func after(_ s: Double, _ what: @escaping () -> Void) {
        later?.cancel()
        let w = DispatchWorkItem(block: what)
        later = w
        DispatchQueue.main.asyncAfter(deadline: .now() + s, execute: w)
    }

    private func look() {
        guard !asking, !typed.isEmpty else { return }
        asking = true
        let text = typed
        Self.post("find", ["typed": text]) { data, _ in
            self.asking = false
            guard self.typed == text else { self.look(); return }  // he has typed on, or taken it all away
            self.show(data.flatMap { try? JSONDecoder().decode(Answer.self, from: $0) })
        }
    }

    func show(_ a: Answer?) {
        guard picked == nil else { return }        // what he has picked stays where it is, and so does what is around it
        let kept = Pref.keepConversations ? Set(Conversations.all.map(\.id).filter { $0 != current }.map(\.uuidString)) : []
        let hits = Array((a?.hits ?? []).filter { $0.kind != "conversation" || kept.contains($0.conversation ?? "") }.prefix(most))
        // "exp" may become "explain this": such a list comes only when he pauses, so that it does not flash up under
        // everything he asks.
        if a?.wait == true, found.isEmpty, !hits.isEmpty { after(0.35) { self.found = hits } } else { later?.cancel(); found = hits }
    }

    /// The arrow keys. False when there is nothing to move in: then the key is the field's.
    func move(_ by: Int) -> Bool {
        guard !found.isEmpty else { return false }
        // While an input method shows its own list (Japanese, Chinese), the arrows are for that one.
        if (NSApp.keyWindow?.firstResponder as? NSTextView)?.hasMarkedText() == true { return false }
        later?.cancel()                            // from here on nothing comes, goes or moves until he types
        guard let p = picked, let i = found.firstIndex(of: p) else {
            if by > 0 { picked = found.first }
            return by > 0
        }
        if i + by < 0 { picked = nil; look() } else { picked = found[min(i + by, found.count - 1)] }
        return true
    }

    func openNote(_ path: String, done: @escaping (Bool) -> Void) {
        Self.post("find/open", ["path": path]) { data, code in
            let said = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            if code == 200 { done(true); return }
            self.found = []; self.picked = nil
            self.trouble = said?["error"] as? String ?? "The assistant service is not answering, so the note could not be opened."
            done(false)
        }
    }

    private static func post(_ path: String, _ body: [String: Any], _ done: @escaping (Data?, Int) -> Void) {
        var req = URLRequest(url: AGENT.appendingPathComponent(path))
        req.httpMethod = "POST"; req.timeoutInterval = path == "find" ? 3 : 20  // an app that has to start first takes a while
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        session.dataTask(with: req) { data, r, _ in
            let code = (r as? HTTPURLResponse)?.statusCode ?? 0
            DispatchQueue.main.async { done(data, code) }
        }.resume()
    }
}

extension AssistantModel {
    /// Whether the list is shown: not while it works, listens, or waits for his yes.
    var findable: Bool { !busy && phase != .listening && pending == nil }

    /// Return in the field: opens what is picked in the list he sees; otherwise asks.
    func enter() { if findable, let f = find.picked { open(f) } else { ask() } }

    func open(_ f: Found) {
        switch f.kind {
        case "meeting", "todo":
            onClose?()
            Main.delegate.meetings.show(note: f.note, at: f.line < 0 ? nil : Spot(line: f.line, words: f.marks))
        case "conversation":
            guard let c = Conversations.all.first(where: { $0.id.uuidString == f.conversation }) else { find.clear(); find.trouble = "That conversation is no longer kept."; return }
            resume(c); find.clear()
            let asks = c.turns.indices.filter { c.turns[$0].role == "user" }
            if let n = f.turn, asks.indices.contains(n) {   // the question the words were found at, and its answer
                asked = c.turns[asks[n]].content
                answer = c.turns[(asks[n] + 1)...].prefix { $0.role != "user" }.map(\.content).joined(separator: "\n\n")
            }
        case "memory":
            onClose?()
            Main.delegate.settings.show(pane: "you")
        case "doc":
            guard let u = f.url.flatMap(URL.init(string:)), u.scheme == "https", u.host == "github.com" else { return }
            onClose?()
            NSWorkspace.shared.open(u)
        default:
            find.openNote(f.path ?? "") { ok in if ok { self.onClose?() } }
        }
    }
}

struct FindList: View {
    @ObservedObject var f: FindModel
    let open: (Found) -> Void
    @State private var under: String?     // the row under the mouse: lit a little, but not picked

    var body: some View {
        if !f.trouble.isEmpty {
            Label(f.trouble, systemImage: "exclamationmark.triangle").font(.system(size: 12)).foregroundStyle(.orange)
        } else if !f.found.isEmpty {
            VStack(alignment: .leading, spacing: 1) {
                ForEach(f.found) { row($0, picked: f.picked == $0) }
                HStack(spacing: 14) {
                    if let p = f.picked { hint("↩", p.opens) } else { hint("↓", "to pick one"); hint("↩", "asks Righthand") }
                }
                .padding(.leading, 10).padding(.top, 5)
            }
            .padding(.horizontal, -4)
        }
    }

    private func hint(_ key: String, _ does: String) -> some View {
        (Text(key).fontWeight(.semibold) + Text(" " + does)).font(.system(size: 11)).foregroundStyle(.white.opacity(0.45))
    }

    private func row(_ h: Found, picked: Bool) -> some View {
        Button { open(h) } label: {
            HStack(alignment: .firstTextBaseline, spacing: 9) {
                Image(systemName: h.symbol).font(.system(size: 11.5)).frame(width: 18)
                    .foregroundStyle(picked ? AnyShapeStyle(.white) : AnyShapeStyle(.secondary))
                VStack(alignment: .leading, spacing: 1) {
                    Text(marked(h.title, h.marks)).font(.system(size: 13, weight: .medium)).strikethrough(h.done).lineLimit(1)
                    if !h.place.isEmpty {
                        Text(marked(h.place, h.marks)).font(.system(size: 11.5)).lineLimit(1)
                            .foregroundStyle(picked ? AnyShapeStyle(.white.opacity(0.75)) : AnyShapeStyle(.secondary))
                    }
                }
                Spacer(minLength: 8)
                Text(h.day).font(.system(size: 11)).monospacedDigit()
                    .foregroundStyle(picked ? AnyShapeStyle(.white.opacity(0.75)) : AnyShapeStyle(.white.opacity(0.45)))
            }
            .padding(.horizontal, 6).padding(.vertical, 4)
            .background(picked ? Color.accentColor : .white.opacity(under == h.id ? 0.07 : 0), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { over in if over { under = h.id } else if under == h.id { under = nil } }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(picked ? [.isButton, .isSelected] : .isButton)
    }

    /// The words he looks for stand out where they are found.
    private func marked(_ s: String, _ words: [String]) -> AttributedString {
        var out = AttributedString(s)
        for w in words {
            var from = out.startIndex
            while from < out.endIndex, let r = out[from...].range(of: w) {
                out[r].inlinePresentationIntent = .stronglyEmphasized
                out[r].foregroundColor = .white
                from = r.upperBound
            }
        }
        return readsRightToLeft(s) ? AttributedString("\u{200F}") + out : out   // as in the Meetings window
    }
}
