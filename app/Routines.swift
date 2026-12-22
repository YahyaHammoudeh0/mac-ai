// Reminders and routines: what comes up by itself at its time. The agent service keeps them, watches the clock and puts
// everything into words (agent/routines.py); here they are shown, made and changed in one window, and come up as a card
// (RoutineCard.swift).

import AppKit
import SwiftUI

extension Pref {
    static var reminderSound: Bool { get { d.object(forKey: "reminderSound") as? Bool ?? true } set { d.set(newValue, forKey: "reminderSound") } }
}

struct RoutineItem: Decodable, Identifiable, Equatable {
    struct Answer: Decodable, Equatable {
        let at: Double, when: String, ask: String, text: String, error: String, state: String, model: String, looked: [String], failed: [String]
        var isNew: Bool { state == "new" }
        /// What it opens with: the model is told to begin with the most important thing.
        var firstLine: String { (error.isEmpty ? text : error).split(separator: "\n").first.map(String.init) ?? "" }
    }
    let id: String, kind: String, name: String, text: String
    let when: String, next: String           // "Every weekday at 09:00", "Next tomorrow"
    let paused: Bool, running: Bool
    let at: String, date: String, days: [Int], monthday: Int   // for changing it; days count from Monday, 0
    let up: Double, due: String, late: Bool  // a reminder that has come up, and waits for Done
    let model: String
    let answer: Answer?
    var isRoutine: Bool { kind == "routine" }
}

struct RoutineList: Decodable {
    struct Choice: Decodable, Identifiable, Equatable { let id: String, name: String, paid: Bool, cost: String, short: String }
    var error = "", items: [RoutineItem] = [], models: [Choice] = [], limit = 10, limits = [5, 10, 20, 50], ran = 0
    var workdays: [Int]? = [0, 1, 2, 3, 4]
    var call: Bool? = false   // one is being recorded, here or on another device
}

final class RoutinesModel: ObservableObject {
    @Published var list = RoutineList()
    @Published var loaded = false
    @Published var error = ""
    private var told = false
    @Published var editing: RoutineDraft?
    var onOpen: (RoutineItem) -> Bool = { _ in false }   // the answer of a routine, in the island; false while that is busy

    var reminders: [RoutineItem] { list.items.filter { !$0.isRoutine } }
    var routines: [RoutineItem] { list.items.filter(\.isRoutine) }
    /// What he has not dealt with: for the menu.
    var waiting: Int { list.items.filter { $0.up > 0 || ($0.answer.map { $0.state != "read" } ?? false) }.count }

    func load() { send(nil) { _ in } }

    /// Asks the service for something and shows how things are then. A refusal comes back as its sentence, "" when it went well.
    func act(_ body: [String: Any], _ done: @escaping (String) -> Void = { _ in }) { send(body, done) }
    func act(_ what: String, _ r: RoutineItem) { act(["do": what, "id": r.id]) { self.error = $0 } }

    private func send(_ body: [String: Any]?, _ done: @escaping (String) -> Void) {
        var req = URLRequest(url: AGENT.appendingPathComponent("routines"))
        req.timeoutInterval = 15
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONDecoder().decode(RoutineList.self, from: $0) }
            let said = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }?["error"] as? String
            DispatchQueue.main.async {
                self.loaded = true
                if let got {
                    self.list = got
                    // nothing comes up then, and only the window would say so
                    if !got.error.isEmpty, !self.told { self.told = true; Main.delegate.notify("Reminders are not working", got.error) }
                }
                done(said ?? (got == nil ? "The assistant service is not answering. Nothing was changed." : ""))
            }
        }.resume()
    }

    func open(_ r: RoutineItem) {
        guard onOpen(r) else { error = "Righthand is busy with something. Open the answer when it is done."; return }
        error = ""
        if r.answer?.state != "read" { act("read", r) }
    }
}

extension AssistantModel {
    /// The answer of a routine as a conversation he can go on with. What it looked at, and what did not work, shows as always.
    func show(_ r: RoutineItem) {
        guard let a = r.answer else { return }
        resume(Conversation(at: Date(timeIntervalSince1970: a.at), turns: [.init(role: "user", content: a.ask), .init(role: "assistant", content: a.text)]))
        steps = a.looked.map { StepChip(tool: $0) }
        failures = a.failed
    }
}

// MARK: - Making and changing one

struct RoutineDraft: Identifiable {
    let id = UUID()
    var item: RoutineItem?          // nil: a new one
    var kind = "reminder", text = "", name = "", model = "usual"
    var how = "once"                // once | days | month
    var time = Calendar.current.nextDate(after: Date(), matching: DateComponents(minute: 0), matchingPolicy: .nextTime) ?? Date()
    var days: Set<Int> = [0, 1, 2, 3, 4]
    var monthday = 1

    private static func format(_ f: String) -> DateFormatter { let d = DateFormatter(); d.locale = Locale(identifier: "en_US_POSIX"); d.dateFormat = f; return d }

    init(kind: String, workdays: [Int]?) { self.kind = kind; days = Set(workdays ?? [0, 1, 2, 3, 4]); if kind == "routine" { how = "days" } }
    init(_ r: RoutineItem) {
        item = r; kind = r.kind; text = r.text; name = r.name; model = r.model
        how = !r.days.isEmpty ? "days" : r.monthday > 0 ? "month" : "once"
        if !r.days.isEmpty { days = Set(r.days) }
        if r.monthday > 0 { monthday = r.monthday }
        let day = r.date.isEmpty ? Self.format("yyyy-MM-dd").string(from: Date()) : r.date
        time = Self.format("yyyy-MM-dd HH:mm").date(from: "\(day) \(r.at)") ?? time
    }

    private var times: [String: Any] {
        let at = Self.format("HH:mm").string(from: time)
        switch how {
        case "days": return ["at": at, "repeat": days.sorted().map { ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][$0] }.joined(separator: ",")]
        case "month": return ["at": at, "repeat": "monthly on \(monthday)"]
        default: return ["at": at, "date": Self.format("yyyy-MM-dd").string(from: time), "repeat": "once"]
        }
    }

    /// What the service is asked for. Times that were not touched are not sent: one that is past would be refused.
    var request: [String: Any] {
        var out: [String: Any] = ["do": item == nil ? "add" : "change", "kind": kind, "text": text, "name": name, "model": model]
        if let item { out["id"] = item.id }
        if item == nil || RoutineDraft(item!).times as NSDictionary != times as NSDictionary { out.merge(times) { $1 } }
        return out
    }
    var ready: Bool { !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && (how != "days" || !days.isEmpty) }
}

struct RoutineEditor: View {
    @ObservedObject var m: RoutinesModel
    @State var draft: RoutineDraft
    @State private var error = ""
    @State private var busy = false
    @FocusState private var writing: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(draft.item == nil ? (draft.kind == "routine" ? "New Routine" : "New Reminder") : (draft.kind == "routine" ? "Change Routine" : "Change Reminder")).font(.headline)
            VStack(alignment: .leading, spacing: 5) {
                Text(draft.kind == "routine" ? "What should Righthand look up and write?" : "What should it remind you of?").font(.callout).foregroundStyle(.secondary)
                TextField(draft.kind == "routine" ? "Brief me on my day" : "Call the bank", text: $draft.text, axis: .vertical)
                    .textFieldStyle(.roundedBorder).lineLimit(draft.kind == "routine" ? 3...6 : 1...3).focused($writing)
            }
            if draft.kind == "routine" {
                HStack { Text("Name").frame(width: 60, alignment: .leading); TextField("Morning brief", text: $draft.name).textFieldStyle(.roundedBorder) }
            }
            HStack {
                Text("When").frame(width: 60, alignment: .leading)
                Picker("", selection: $draft.how) { Text("Once").tag("once"); Text("Every Week").tag("days"); Text("Every Month").tag("month") }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
            }
            HStack {
                Text("").frame(width: 60)
                when
            }
            if draft.kind == "routine" { model }
            if !error.isEmpty { Label(error, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true) }
            HStack {
                Spacer()
                Button("Cancel") { m.editing = nil }.keyboardShortcut(.cancelAction)
                Button(draft.item == nil ? "Add" : "Save") { save() }.keyboardShortcut(.defaultAction).disabled(!draft.ready || busy)
            }
        }
        .padding(20).frame(width: 460)
        .onAppear { writing = true }
    }

    @ViewBuilder private var when: some View {
        switch draft.how {
        case "days":
            HStack(spacing: 5) { ForEach(Self.week, id: \.self) { d in dayButton(d) } }
            Spacer(minLength: 8)
            Text("at"); time
        case "month":
            Picker("", selection: $draft.monthday) {
                ForEach(1...30, id: \.self) { Text("Day \($0)").tag($0) }
                Text("The last day").tag(31)
            }.labelsHidden().fixedSize()
            Text("at"); time; Spacer()
        default:
            DatePicker("", selection: $draft.time, displayedComponents: [.date, .hourAndMinute]).labelsHidden(); Spacer()
        }
    }

    private var time: some View { DatePicker("", selection: $draft.time, displayedComponents: .hourAndMinute).labelsHidden().fixedSize() }

    /// The days of the week as this Mac's calendar begins it, counted from Monday as the service does.
    static var week: [Int] { (0..<7).map { (Calendar.current.firstWeekday + 5 + $0) % 7 } }

    private func dayButton(_ d: Int) -> some View {
        let on = draft.days.contains(d), names = Calendar.current.standaloneWeekdaySymbols, short = Calendar.current.shortStandaloneWeekdaySymbols
        return Button { if on { draft.days.remove(d) } else { draft.days.insert(d) } } label: {
            Text(String(short[(d + 1) % 7].prefix(2))).font(.system(size: 11, weight: .semibold)).frame(width: 26, height: 26)
                .foregroundStyle(on ? Color.white : Color.primary)
                .background(on ? AnyShapeStyle(Color.accentColor) : AnyShapeStyle(.quaternary), in: Circle())
        }
        .buttonStyle(.plain).help(names[(d + 1) % 7]).accessibilityLabel(names[(d + 1) % 7]).accessibilityAddTraits(on ? .isSelected : [])
    }

    private var model: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("Runs on").frame(width: 60, alignment: .leading)
                if m.list.models.count > 1 {
                    Picker("", selection: $draft.model) { ForEach(m.list.models) { Text($0.name + ($0.paid ? " (paid)" : " (free)")).tag($0.id) } }.labelsHidden().fixedSize()
                } else { Text(m.list.models.first?.name ?? "The model Righthand uses") }
            }
            if let c = m.list.models.first(where: { $0.id == draft.model }) ?? m.list.models.first {
                Label(c.cost, systemImage: c.paid ? "dollarsign.circle" : "checkmark.circle").foregroundStyle(c.paid ? Color.orange : Color.secondary)
            }
            Label("Nobody watches it run, so it can only look things up (calendar, notes, meetings, GitHub, the web) and write. It cannot click, open or send.", systemImage: "lock")
                .foregroundStyle(.secondary)
        }
        .font(.callout).fixedSize(horizontal: false, vertical: true)
    }

    private func save() {
        busy = true; error = ""
        m.act(draft.request) { said in busy = false; error = said; if said.isEmpty { m.editing = nil } }
    }
}

// MARK: - The window

struct RoutinesView: View {
    @ObservedObject var m: RoutinesModel
    @AppStorage("reminderSound") private var sound = true
    @State private var removing: RoutineItem?

    private var problem: String { m.error.isEmpty ? m.list.error : m.error }

    var body: some View {
        VStack(spacing: 0) {
            if !problem.isEmpty {
                Label(problem, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                Divider()
            }
            if m.list.items.isEmpty {
                ContentUnavailableView {
                    Label(m.loaded ? "Nothing Set" : "Looking", systemImage: "bell")
                } description: {
                    if m.loaded, problem.isEmpty { Text("Ask Righthand: “remind me in 20 minutes to call the bank”, or “every weekday at 9 brief me”. You can also add one here.") }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 20) {
                        section("Reminders", m.reminders)
                        section("Routines", m.routines)
                    }.padding(16)
                }
            }
            Divider()
            footer
        }
        .frame(minWidth: 480, minHeight: 360)
        .sheet(item: $m.editing) { RoutineEditor(m: m, draft: $0) }
        .confirmationDialog("Remove “\(removing?.name ?? "")”?", isPresented: .init(get: { removing != nil }, set: { if !$0 { removing = nil } }), presenting: removing) { r in
            Button("Remove", role: .destructive) { m.act("remove", r) }
        }
    }

    @ViewBuilder private func section(_ title: String, _ items: [RoutineItem]) -> some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.headline).padding(.bottom, 2)
                ForEach(items) { RoutineRow(m: m, r: $0) { removing = $0 } }
            }
        }
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Button { m.editing = RoutineDraft(kind: "reminder", workdays: m.list.workdays) } label: { Label("Reminder", systemImage: "plus") }
                Button { m.editing = RoutineDraft(kind: "routine", workdays: m.list.workdays) } label: { Label("Routine", systemImage: "plus") }
                Spacer()
                Toggle("Play a sound for reminders", isOn: $sound).toggleStyle(.checkbox)
            }
            if !m.routines.isEmpty {
                HStack(spacing: 5) {
                    Text("Routines run at most")
                    Picker("", selection: .init(get: { m.list.limit }, set: { n in m.act(["do": "limit", "limit": n]) { m.error = $0 } })) {
                        ForEach(m.list.limits, id: \.self) { Text("\($0)").tag($0) }
                    }.labelsHidden().fixedSize().controlSize(.small)
                    Text("times a day, all together. Today: \(m.list.ran).")
                }.font(.callout).foregroundStyle(.secondary)
            }
        }
        .padding(12)
    }
}

struct RoutineRow: View {
    @ObservedObject var m: RoutinesModel
    let r: RoutineItem
    let onRemove: (RoutineItem) -> Void

    private var choice: RoutineList.Choice? { m.list.models.first { $0.id == r.model } }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: r.paused ? "pause.circle" : r.isRoutine ? "sparkle" : r.up > 0 ? "bell.fill" : "bell")
                .foregroundStyle(r.up > 0 || r.running ? Color.accentColor : Color.secondary).frame(width: 18).padding(.top, 1)
            VStack(alignment: .leading, spacing: 3) {
                Text(r.name).fontWeight(.medium).foregroundStyle(r.paused ? .secondary : .primary).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                Text(r.up > 0 ? "Due \(r.due)" : r.next.isEmpty ? r.when : "\(r.when) · \(r.next)")
                    .font(.callout).foregroundStyle(r.up > 0 ? Color.orange : Color.secondary)
                if r.isRoutine {
                    if let c = choice { Text("\(c.name) · \(c.short)").font(.caption).foregroundStyle(.secondary).help(c.cost) }
                    if let a = r.answer { answer(a) }
                }
            }
            Spacer(minLength: 6)
            if r.up > 0 { Button("Done") { m.act("done", r) }.controlSize(.small) }
            if r.running { ProgressView().controlSize(.small) }
            Menu { actions } label: { Image(systemName: "ellipsis.circle") }
                .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize().foregroundStyle(.secondary).accessibilityLabel("What to do with \(r.name)")
        }
        .padding(.vertical, 7).padding(.horizontal, 10)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
        .contentShape(Rectangle())
        .contextMenu { actions }
    }

    @ViewBuilder private func answer(_ a: RoutineItem.Answer) -> some View {
        if a.error.isEmpty {
            Button { m.open(r) } label: {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    if a.state != "read" { Circle().fill(Color.accentColor).frame(width: 7, height: 7).accessibilityLabel("Not read yet") }
                    (Text(a.when.prefix(1).uppercased() + a.when.dropFirst() + ": ").fontWeight(.medium) + Text(a.firstLine)).lineLimit(2).multilineTextAlignment(.leading)
                    Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain).font(.callout).padding(.top, 2).help("Open the answer and go on from it")
        } else {
            Label("\(a.when.prefix(1).uppercased() + a.when.dropFirst()): \(a.error)", systemImage: "exclamationmark.triangle")
                .font(.callout).foregroundStyle(.orange).padding(.top, 2).fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder private var actions: some View {
        Button("Change…") { m.editing = RoutineDraft(r) }
        if r.isRoutine { Button("Run Now") { m.act("run", r) }.disabled(r.running) }
        Button(r.paused ? "Resume" : "Pause") { m.act(r.paused ? "resume" : "pause", r) }
        Divider()
        Button("Remove…") { onRemove(r) }
    }
}

// MARK: - All of it, as the app holds it

final class Routines {
    let model = RoutinesModel()
    private var window: NSWindow?
    private var card: RoutineCard?
    private var timer: Timer?

    /// The service says when something has changed. That can go missing, so it is looked at now and then too.
    func start(island: NotchIsland) {
        model.onOpen = { [weak island] r in
            guard let island, !island.assistant.busy else { return false }
            island.openAssistant(); island.assistant.show(r)
            return true
        }
        let c = RoutineCard(model: model, island: island)
        c.onWindow = { [weak self] in self?.show() }
        card = c
        let dnc = DistributedNotificationCenter.default()
        dnc.addObserver(forName: .init("app.righthand.routines"), object: nil, queue: .main) { [weak self] _ in self?.model.load() }
        dnc.addObserver(forName: .init("app.righthand.openRoutines"), object: nil, queue: .main) { [weak self] _ in self?.show() }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in self?.model.load() }
        timer = Timer.scheduledTimer(withTimeInterval: 20, repeats: true) { [weak self] _ in self?.model.load() }
        model.load()
    }

    var menuTitle: String { model.waiting > 0 ? "Reminders and Routines (\(model.waiting))…" : "Reminders and Routines…" }

    func show() {
        if window == nil {
            let w = NSWindow(contentViewController: NSHostingController(rootView: RoutinesView(m: model)))
            w.title = "Reminders and Routines"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            w.isReleasedWhenClosed = false
            w.setContentSize(NSSize(width: 560, height: 520))
            w.center()
            w.setFrameAutosaveName("RighthandRoutines")
            window = w
        }
        model.error = ""
        model.load()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }
}
