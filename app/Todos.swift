// To-dos from meetings: the action items of every meeting note in one window, to tick off, drop or turn into a
// reminder. The notes are the store (agent/todos.py): ticking one here ticks it in its note.

import AppKit
import SwiftUI

struct Todo: Decodable, Identifiable, Equatable {
    let id: String, text: String, who: String, mine: Bool, due: String, day: String, meeting: String, note: String
    var line: Int?                        // which line of the note it is, from 0
    var state: String
}

final class TodosModel: ObservableObject {
    @Published var todos: [Todo] = []
    @Published var loaded = false
    @Published var error = ""
    @Published var reminded: Set<String> = []
    @Published var whose = "me"           // me | others
    @Published var older = false          // more than RECENT days old, too
    static let RECENT = 21
    var all = false                       // those ticked off as well: for the Meetings window

    private struct Answer: Decodable { let todos: [Todo] }

    func load() {
        URLSession.shared.dataTask(with: URL(string: AGENT.absoluteString + "/todos" + (all ? "?all=1" : ""))!) { data, _, _ in
            let got = data.flatMap { try? JSONDecoder().decode(Answer.self, from: $0) }
            DispatchQueue.main.async {
                self.loaded = true
                guard let got else { self.error = "The assistant service is not answering, so the to-dos cannot be shown."; return }
                self.error = ""
                self.todos = got.todos
            }
        }.resume()
    }

    var openMine: Int { todos.filter { $0.mine && $0.state == "open" && isRecent($0) }.count }

    private static let day: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"; return f }()
    func isRecent(_ t: Todo) -> Bool { (Self.day.date(from: t.day) ?? .distantPast) > Date().addingTimeInterval(-Double(Self.RECENT) * 86400) }
    static func dayName(_ s: String) -> String {
        guard let d = day.date(from: s) else { return s }
        if Calendar.current.isDateInToday(d) { return "Today" }
        if Calendar.current.isDateInYesterday(d) { return "Yesterday" }
        let words = Date.FormatStyle.dateTime.weekday(.wide).day().month(.wide)
        return d.formatted(Calendar.current.isDate(d, equalTo: Date(), toGranularity: .year) ? words : words.year())
    }

    var listed: [Todo] { todos.filter { $0.mine == (whose == "me") } }
    var hidden: Int { older ? 0 : listed.filter { !isRecent($0) }.count }
    /// One group for each meeting, the newest first, in the order the service gives them.
    var groups: [(note: String, meeting: String, day: String, todos: [Todo])] {
        var out: [(note: String, meeting: String, day: String, todos: [Todo])] = []
        for t in listed where older || isRecent(t) {
            if let i = out.firstIndex(where: { $0.note == t.note }) { out[i].todos.append(t) } else { out.append((t.note, t.meeting, t.day, [t])) }
        }
        return out
    }

    private func post(_ path: String, _ body: [String: Any], _ done: @escaping ([String: Any]?) -> Void) {
        var req = URLRequest(url: AGENT.appendingPathComponent(path))
        req.httpMethod = "POST"; req.timeoutInterval = 120  // a reminder may wait for macOS's question to be answered
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async { done(obj) }
        }.resume()
    }

    /// Ticked ones stay where they are, struck through, until the window is opened again: a slip is one click to undo.
    func mark(_ t: Todo, _ state: String) {
        guard let i = todos.firstIndex(where: { $0.id == t.id }) else { return }
        let before = todos[i].state
        todos[i].state = state; error = ""
        post("todos", ["id": t.id, "state": state]) { r in
            guard r?["state"] as? String != state else { return }
            if let i = self.todos.firstIndex(where: { $0.id == t.id }) { self.todos[i].state = before }
            self.error = r?["error"] as? String ?? "The note could not be changed."
        }
    }

    func remind(_ t: Todo) {
        error = ""; reminded.insert(t.id)
        post("tool", ["name": "skill_reminders_add", "args": ["title": t.text + (t.due.isEmpty ? "" : " (\(t.due))")]]) { r in
            let said = r?["result"] as? String ?? "error: the assistant service is not answering"
            if said.hasPrefix("error") { self.reminded.remove(t.id); self.error = String(said.dropFirst(7)) }
        }
    }
}

struct TodosView: View {
    @ObservedObject var m: TodosModel
    var onOpen: (String) -> Void = { _ in }   // a note's path

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $m.whose) {
                Text("Yours").tag("me"); Text("Other people's").tag("others")
            }
            .pickerStyle(.segmented).labelsHidden().frame(maxWidth: 280).padding(.vertical, 10)
            Divider()
            if !m.error.isEmpty {
                Label(m.error, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
            }
            if m.groups.isEmpty {
                ContentUnavailableView {
                    Label(m.loaded ? "Nothing Open" : "Reading Your Notes", systemImage: m.loaded ? "checkmark.circle" : "text.magnifyingglass")
                } description: {
                    if m.loaded { Text(m.whose == "me" ? "What you take on in a meeting shows up here once its notes are written." : "What other people take on shows up here.") }
                } actions: { olderButton }
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 18) {
                        ForEach(m.groups, id: \.note) { g in
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(alignment: .firstTextBaseline, spacing: 8) {
                                    Text(g.meeting).font(.headline).lineLimit(1)
                                    Text(TodosModel.dayName(g.day)).font(.subheadline).foregroundStyle(.secondary)
                                    Spacer()
                                    Button("Open Notes") { onOpen(g.note) }.buttonStyle(.link).font(.subheadline)
                                }
                                ForEach(g.todos) { TodoRow(m: m, t: $0) }
                            }
                        }
                        olderButton.frame(maxWidth: .infinity)
                    }
                    .padding(16)
                }
            }
        }
        .frame(minWidth: 460, minHeight: 360)
    }

    @ViewBuilder private var olderButton: some View {
        if m.hidden > 0 { Button("Show \(m.hidden) Older") { m.older = true }.controlSize(.small) }
    }
}

struct TodoRow: View {
    @ObservedObject var m: TodosModel
    let t: Todo
    @State private var hover = false

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 9) {
            Button { m.mark(t, t.state == "open" ? "done" : "open") } label: {
                Image(systemName: t.state == "done" ? "checkmark.circle.fill" : t.state == "dropped" ? "minus.circle" : "circle")
                    .foregroundStyle(t.state == "done" ? Color.accentColor : Color.secondary)
            }
            .buttonStyle(.plain).accessibilityLabel(t.state == "open" ? "Done" : "Not done yet")
            VStack(alignment: .leading, spacing: 1) {
                Text(t.text).strikethrough(t.state != "open").foregroundStyle(t.state == "open" ? Color.primary : Color.secondary)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                if !t.due.isEmpty || !(t.mine || t.who.isEmpty) {
                    Text([t.mine ? "" : t.who, t.due].filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 6)
            if t.state == "open" {
                Group {
                    if m.reminded.contains(t.id) { Image(systemName: "bell.fill").foregroundStyle(Color.accentColor).help("In Reminders") }
                    else { icon("bell", "Add to Reminders") { m.remind(t) } }
                    icon("minus.circle", "Not a to-do") { m.mark(t, "dropped") }
                }
                .opacity(hover || m.reminded.contains(t.id) ? 1 : 0)
            }
        }
        .padding(.vertical, 3).reads(rightToLeft: readsRightToLeft(t.text)).contentShape(Rectangle())
        .onHover { hover = $0 }
        .contextMenu {
            Button("Done") { m.mark(t, "done") }
            Button("Not a To-Do") { m.mark(t, "dropped") }
            Button("Add to Reminders") { m.remind(t) }
            Button("Copy") { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(t.text, forType: .string) }
        }
    }

    private func icon(_ symbol: String, _ help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Image(systemName: symbol) }.buttonStyle(.plain).foregroundStyle(.secondary).help(help).accessibilityLabel(help)
    }
}

final class TodosWindow {
    private var window: NSWindow?
    let model = TodosModel()
    var onOpen: (String) -> Void = { _ in }

    func show() {
        if window == nil {
            let w = NSWindow(contentViewController: NSHostingController(rootView: TodosView(m: model, onOpen: { [weak self] in self?.onOpen($0) })))
            w.title = "To-Dos from Meetings"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            w.isReleasedWhenClosed = false
            w.setContentSize(NSSize(width: 560, height: 600))
            w.center()
            w.setFrameAutosaveName("RighthandTodos")
            window = w
        }
        model.reminded = []
        model.load()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }
}
