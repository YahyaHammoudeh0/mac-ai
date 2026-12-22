// People, the other half of the Meetings window: everybody the notes name, and for one of them the calls together, what
// was promised either way and what was decided. The assistant service reads that out of the notes (agent/people.py says
// how it knows who is who and what counts as a promise). Joining two names, or taking one apart, never changes a note.

import AppKit
import SwiftUI

struct Person: Decodable, Identifiable {
    let name: String, also: [String], calls: Int, named: Int, last: String  // named: calls whose to-dos name them, and no more
    var id: String { name }
}

struct PersonPage: Decodable {
    struct Call: Decodable, Identifiable {
        let note: String, title: String, at: String, app: String, minutes: Int, summary: String
        var id: String { note }
    }
    struct Decision: Decodable { let text: String, line: Int, note: String, title: String, at: String }
    let name: String, also: [String], maybe: [String]    // maybe: with a first name only, the people it could be
    let calls: [Call], named: [Call], mine: [Todo], theirs: [Todo], rest: [Todo], decisions: [Decision]
}

final class PeopleModel: ObservableObject {
    @Published var on = false                     // the window shows people, and not meetings
    @Published var query = "" { didSet { if !listed.contains(where: { $0.name == picked }), let first = listed.first { picked = first.name } } }
    @Published var picked: String? { didSet { if picked != oldValue { turned() } } }
    @Published private(set) var people: [Person] = []
    @Published private(set) var me: [String] = [] // names he has said are himself
    @Published private(set) var page: PersonPage?
    @Published private(set) var kept: Set<String> = []  // to-dos that were open when he came here: a ticked one stays in sight
    @Published private(set) var loaded = false
    private(set) var away = false                 // the assistant service did not answer: the window asks again
    @Published var error = ""
    @Published var everyCall = false
    @Published var everyDecision = false

    private struct Everybody: Decodable { let error: String, me: [String], people: [Person] }

    var listed: [Person] {
        let w = MeetingNote.words(query)
        return people.filter { p in let s = MeetingNote.fold(([p.name] + p.also).joined(separator: " ")); return w.allSatisfy { s.contains($0) } }
    }

    private func ask(_ name: String? = nil, _ body: [String: Any]? = nil, _ done: @escaping (Data?) -> Void) {
        var u = URLComponents(url: AGENT.appendingPathComponent("people"), resolvingAgainstBaseURL: false)!
        if let name { u.queryItems = [URLQueryItem(name: "name", value: name)] }
        var req = URLRequest(url: u.url!)
        req.timeoutInterval = 15
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        URLSession.shared.dataTask(with: req) { data, _, _ in DispatchQueue.main.async { done(data) } }.resume()
    }

    /// The window is opened: for one meeting, or else as it was left, and read again.
    func opened(for note: String?) { if note != nil { on = false } else if on { kept = []; load() } }

    func load() {
        ask { data in
            let got = data.flatMap { try? JSONDecoder().decode(Everybody.self, from: $0) }
            self.loaded = true; self.away = got == nil
            guard let got else {
                self.error = "The assistant service is not answering, so this cannot be shown or changed right now."; return
            }
            self.error = got.error
            self.people = got.people; self.me = got.me
            if !got.people.contains(where: { $0.name == self.picked }) { self.picked = got.people.first?.name } else { self.read() }
        }
    }

    private func turned() {
        page = nil; kept = []; everyCall = false; everyDecision = false
        read()
    }

    private func read() {
        guard let who = picked else { return }
        ask(who) { data in
            guard self.picked == who, let got = data.flatMap({ try? JSONDecoder().decode(PersonPage.self, from: $0) }) else { return }
            self.page = got
            self.kept.formUnion((got.mine + got.theirs + got.rest).filter { $0.state == "open" }.map(\.id))
        }
    }

    /// Two names are one person, or (part) one of the ways somebody is written is not them. Shows whom that leaves.
    func say(_ body: [String: Any]) {
        ask(nil, body) { data in
            let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            guard let name = got?["name"] as? String else {
                self.error = got?["error"] as? String ?? "The assistant service is not answering, so that was not changed."; return
            }
            if name != "Me" { self.picked = name }
            self.load()
        }
    }

    // MARK: said in words

    private static let stamp: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd'T'HH:mm"; return f }()
    /// "18 Dec", or how long ago where that says it sooner.
    static func short(_ at: String) -> String {
        guard let d = stamp.date(from: at.count == 10 ? at + "T00:00" : at) else { return at }
        if Calendar.current.isDateInToday(d) { return "Today" }
        if Calendar.current.isDateInYesterday(d) { return "Yesterday" }
        let words = Date.FormatStyle.dateTime.day().month(.abbreviated)
        return d.formatted(Calendar.current.isDate(d, equalTo: Date(), toGranularity: .year) ? words : words.year())
    }
    /// "on Friday 18 December, 10:00", "today, 10:00"
    static func on(_ at: String) -> String {
        let s = long(at), near = s.hasPrefix("Today") || s.hasPrefix("Yesterday")
        return near ? s.prefix(1).lowercased() + s.dropFirst() : "on " + s
    }
    /// "Friday 18 December, 10:00"
    static func long(_ at: String) -> String {
        let day = TodosModel.dayName(String(at.prefix(10)))
        guard at.count > 10, let d = stamp.date(from: at) else { return day }
        return "\(day), \(d.formatted(date: .omitted, time: .shortened))"
    }
}

/// Two names of one person, or one name of two people: in the toolbar, where a meeting has its buttons.
struct WhoIsWho: ToolbarContent {
    @ObservedObject var p: PeopleModel

    var body: some ToolbarContent {
        ToolbarItem(placement: .primaryAction) {
            Menu {
                if let who = p.page {
                    Menu("\(who.name) Is the Same Person As") {
                        ForEach(p.people.filter { $0.name != who.name }) { x in Button(x.name) { p.say(["join": [who.name, x.name]]) } }
                        Divider()
                        Button("Me") { p.say(["join": [who.name, "Me"]]) }
                    }
                    if !who.also.isEmpty {
                        Divider()
                        ForEach([who.name] + who.also, id: \.self) { name in Button("“\(name)” Is Somebody Else") { p.say(["part": name, "of": who.name]) } }
                    }
                }
            } label: { Label("Who Is Who", systemImage: "person.2").labelStyle(.titleAndIcon) }
            .disabled(p.page == nil).help("Join two names of one person, or take one apart. Your notes stay as they are.")
        }
    }
}

/// The sidebar: meetings or people, with the list that goes with it.
struct PeopleSidebar<Meetings: View>: View {
    @ObservedObject var p: PeopleModel
    @ObservedObject var m: MeetingsModel
    @ViewBuilder let meetings: Meetings

    var body: some View {
        VStack(spacing: 0) {
            Picker("Show", selection: $p.on) { Text("Meetings").tag(false); Text("People").tag(true) }
                .pickerStyle(.segmented).labelsHidden().padding(.horizontal, 12).padding(.bottom, 8)
            if p.on { people } else { meetings }
        }
        .onChange(of: p.on) { _, on in if on { m.player.pause(); load() } }   // its buttons are not in sight from here
        .onChange(of: m.notes) { if p.on { load() } }
    }

    private func load() { p.load(); m.todos.load() }

    private var people: some View {
        let on = p.listed.filter { $0.calls > 0 }, named = p.listed.filter { $0.calls == 0 }
        return List(selection: $p.picked) {
            if !on.isEmpty { Section("On Your Calls") { ForEach(on) { row($0) } } }
            if !named.isEmpty { Section("Only Named in To-Dos") { ForEach(named) { row($0) } } }
            if !p.me.isEmpty, p.query.isEmpty {
                Section("You") {
                    ForEach(p.me, id: \.self) { name in
                        HStack {
                            Text(name).foregroundStyle(.secondary)
                            Spacer()
                            Button("Not Me") { p.say(["part": name]) }.buttonStyle(.link).font(.caption)
                        }
                    }
                }
            }
        }
        .overlay {
            if !p.loaded { ProgressView().controlSize(.small) }
            else if !p.people.isEmpty, p.listed.isEmpty { ContentUnavailableView.search(text: p.query) }
        }
    }

    private func row(_ x: Person) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(x.name).lineLimit(1)
            Text((x.calls > 0 ? "\(x.calls) call\(x.calls == 1 ? "" : "s")" : "in \(x.named) meeting\(x.named == 1 ? "" : "s")") + " · " + PeopleModel.short(x.last))
                .font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
        }
        .padding(.vertical, 3).tag(x.name)
    }
}

struct PersonDetail: View {
    @ObservedObject var p: PeopleModel
    @ObservedObject var m: MeetingsModel
    @ObservedObject var todos: TodosModel

    var body: some View {
        if p.loaded, p.people.isEmpty { empty }
        else if let who = p.page {
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    heading(who)
                    promises("You owe \(who.name)", who.mine, who, none: "Nothing open. What counts here: your to-dos from a call of just the two of you, and those that say they go to \(who.name).")
                    promises("\(who.name) owes you", who.theirs, who, none: "Nothing open.")
                    let rest = shown(who.rest)
                    if !rest.isEmpty {
                        title("Also about \(who.name)", "These name them, but promise nothing between the two of you, as far as the notes say.")
                        ForEach(rest) { todo($0) }
                    }
                    calls(who)
                    decisions(who)
                }
                .frame(maxWidth: 720).padding(.horizontal, 24).padding(.vertical, 20).frame(maxWidth: .infinity)
            }
            .id(who.name)                                  // another person starts at the top
        } else { Color.clear.overlay(alignment: .top) { trouble.padding(20) } }
    }

    private var empty: some View {
        ContentUnavailableView {
            Label(p.error.isEmpty ? "No Names Yet" : "Nobody to Show", systemImage: "person.2")
        } description: {
            Text(p.error.isEmpty ? "Once the notes of a call say who was talking, those people show up here. Where only one other person was on a call, you can also right-click “Others” in its transcript and say who that was." : p.error)
        }
    }

    @ViewBuilder private var trouble: some View {
        let said = p.error.isEmpty ? todos.error : p.error
        if !said.isEmpty { Label(said, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange).padding(.top, 4) }
    }

    // MARK: its parts

    private func heading(_ who: PersonPage) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(who.name).font(.title2.weight(.semibold)).textSelection(.enabled)
            if let last = who.calls.first {
                Text("\(who.calls.count == 1 ? "One call," : "\(who.calls.count) calls, the last") \(PeopleModel.on(last.at))").foregroundStyle(.secondary)
            } else {
                Text("Named in to-dos, and never heard by name on a call").foregroundStyle(.secondary)
            }
            if !who.also.isEmpty { Text("Also written " + who.also.map { "“\($0)”" }.joined(separator: ", ")).foregroundStyle(.secondary) }
            if !who.maybe.isEmpty {
                HStack(spacing: 8) {
                    Text("These notes say only “\(who.name)”. Is it").foregroundStyle(.secondary)
                    ForEach(who.maybe.prefix(3), id: \.self) { name in Button("\(name)?") { p.say(["join": [who.name, name]]) }.controlSize(.small) }
                }
                .padding(.top, 2)
            }
            trouble
        }
        .padding(.bottom, 6)
    }

    private func title(_ s: String, _ more: String = "") -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(s).font(.headline)
            if !more.isEmpty { Text(more).font(.caption).foregroundStyle(.secondary) }
        }
        .padding(.top, 18).padding(.bottom, 6)
    }

    private func shown(_ those: [Todo]) -> [Todo] {
        those.filter { p.kept.contains($0.id) }.map { t in todos.todos.first { $0.id == t.id }.map { var now = t; now.state = $0.state; return now } ?? t }
    }

    @ViewBuilder private func promises(_ s: String, _ those: [Todo], _ who: PersonPage, none: String) -> some View {
        let open = shown(those)
        title(s)
        if open.isEmpty { Text(none).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
        ForEach(open) { todo($0, of: [who.name] + who.also) }  // whose it is goes without saying under "Tom owes you"
    }

    /// A to-do as everywhere else, and under it the meeting it is from.
    private func todo(_ t: Todo, of names: [String] = []) -> some View {
        let row = names.contains(t.who) ? Todo(id: t.id, text: t.text, who: "", mine: t.mine, due: t.due, day: t.day, meeting: t.meeting, note: t.note, line: t.line, state: t.state) : t
        return VStack(alignment: .leading, spacing: 0) {
            TodoRow(m: todos, t: row)
            from(t.meeting, t.day, t.note, t.line).padding(.leading, 25).padding(.bottom, 4)
        }
        .reads(rightToLeft: readsRightToLeft(t.text))
    }

    private func from(_ meeting: String, _ at: String, _ note: String, _ line: Int?) -> some View {
        Button { open(note, line) } label: { Text("\(meeting) · \(PeopleModel.short(at))").lineLimit(1) }
            .buttonStyle(.link).font(.caption).help("Open this meeting")
    }

    private func open(_ note: String, _ line: Int?) {
        p.on = false
        m.show((note as NSString).lastPathComponent, line: line)
    }

    @ViewBuilder private func calls(_ who: PersonPage) -> some View {
        let every = who.calls.isEmpty ? who.named : who.calls, most = 4
        if who.calls.isEmpty { title("Meetings that name \(who.name)", "Not every voice in them has a name. If only one other person was on a call, open it and right-click “Others” to say who that was.") }
        else { title("Calls") }
        ForEach(p.everyCall ? every : Array(every.prefix(most))) { c in CallRow(c: c) { open(c.note, nil) } }
        if !p.everyCall, every.count > most { Button("Show All \(every.count)") { p.everyCall = true }.controlSize(.small).padding(.top, 6) }
    }

    @ViewBuilder private func decisions(_ who: PersonPage) -> some View {
        let every = who.decisions, most = 6
        if !every.isEmpty {
            title("Decided on those calls")
            ForEach(Array((p.everyDecision ? every : Array(every.prefix(most))).enumerated()), id: \.offset) { i, d in
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("•").foregroundStyle(.secondary)
                        words(d.text)
                    }
                    if i == every.count - 1 || every[i + 1].note != d.note || (!p.everyDecision && i == most - 1) {  // once under those of one meeting
                        from(d.title, d.at, d.note, d.line).padding(.leading, 16).padding(.bottom, 4)
                    }
                }
                .padding(.vertical, 2).reads(rightToLeft: readsRightToLeft(d.text))
            }
            if !p.everyDecision, every.count > most { Button("Show All \(every.count)") { p.everyDecision = true }.controlSize(.small).padding(.top, 6) }
        }
    }

    private func words(_ s: String) -> some View {
        // macOS goes by the first letter; an invisible mark in front settles the direction (see marked in Meetings.swift)
        Text(readsRightToLeft(s) ? AttributedString("\u{200F}") + inlineMarkdown(s) : inlineMarkdown(s))
            .lineSpacing(3).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
    }
}

private struct CallRow: View {
    let c: PersonPage.Call, open: () -> Void
    @State private var hover = false

    var body: some View {
        Button(action: open) {
            VStack(alignment: .leading, spacing: 2) {
                Text(c.title).fontWeight(.medium).lineLimit(1)
                Text([PeopleModel.long(c.at), c.app, c.minutes > 0 ? "\(c.minutes) min" : ""].filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                if !c.summary.isEmpty { Text(inlineMarkdown(c.summary)).font(.callout).foregroundStyle(.secondary).lineLimit(2).padding(.top, 1) }
            }
            .padding(.vertical, 6).padding(.horizontal, 8)
            .reads(rightToLeft: readsRightToLeft(c.title))
            .background(RoundedRectangle(cornerRadius: 6).fill(hover ? Color.primary.opacity(0.05) : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain).padding(.horizontal, -8).onHover { hover = $0 }.help("Open this meeting")
    }
}
