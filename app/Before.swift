// Before a call: a small card in the notch, a few minutes before a meeting in the calendar and when a call starts being
// recorded. Who it is with, when they last spoke and what was decided then, and what each still owes the other.
// The calendar is read here, under this app's permission; what goes on the card is found in the meeting notes by the
// assistant service (agent/before.py), without a model. When it is not sure which meeting is meant, no card comes.
//
// The card never takes the keyboard and never lies over the meeting copilot: during a call it stands beside it.

import AppKit
import Combine
import EventKit
import SwiftUI

extension Pref {
    /// nil until he has decided, or has asked for something that reads the calendar ("brief me"): that is his yes too.
    static var beforeCalls: Bool? { get { d.object(forKey: "beforeCalls") as? Bool } set { d.set(newValue, forKey: "beforeCalls") } }
}

// MARK: - The calendar

/// His calendars, through EventKit. (Scripting the Calendar app opens it, and shows a repeating meeting only on the day
/// it was first held.) macOS asks for this once, and only `ask` and `answer(ask: true)` can bring that question up.
final class Diary {
    struct Entry: Equatable {
        let id: String, title: String, start: Date, end: Date, allDay: Bool, people: [String], calendar: String
    }
    enum Access { case allowed, notAsked, refused }
    static let shared = Diary()
    private let q = DispatchQueue(label: "righthand.diary", qos: .utility)
    private var store: EKEventStore?   // on `q` only, and made once he has said yes: one from before that stays empty

    static var access: Access {
        // Without its words for the question macOS refuses by itself; a test program has none, and must never ask.
        guard Bundle.main.object(forInfoDictionaryKey: "NSCalendarsFullAccessUsageDescription") != nil else { return .refused }
        switch EKEventStore.authorizationStatus(for: .event) {
        case .fullAccess: return .allowed
        case .notDetermined: return .notAsked
        default: return .refused
        }
    }

    func ask(_ done: @escaping (Bool) -> Void) {
        guard Self.access == .notAsked else { return done(Self.access == .allowed) }
        let asking = EKEventStore()
        asking.requestFullAccessToEvents { ok, error in
            log("calendar access: \(ok)\(error.map { " (\($0.localizedDescription))" } ?? "")")
            DispatchQueue.main.async { withExtendedLifetime(asking) { done(ok) } }
        }
    }

    /// What lies between two times, on the main queue; nothing while the calendar is not allowed.
    func read(from: Date, to: Date, _ done: @escaping ([Entry]) -> Void) {
        guard Self.access == .allowed else { return done([]) }
        q.async {
            let store = self.store ?? EKEventStore()
            self.store = store
            let found = store.events(matching: store.predicateForEvents(withStart: from, end: to, calendars: nil))
            var out: [Entry] = []
            for e in found where e.status != .canceled {
                let all = e.attendees ?? []
                if all.contains(where: { $0.isCurrentUser && $0.participantStatus == .declined }) { continue }
                let people = ([e.organizer].compactMap { $0 } + all)
                    .filter { !$0.isCurrentUser && $0.participantStatus != .declined && $0.participantType != .room && $0.participantType != .resource }
                    .map { p in (p.name ?? "").isEmpty ? p.url.absoluteString.replacingOccurrences(of: "mailto:", with: "") : p.name! }
                let title = e.title ?? ""
                if let i = out.firstIndex(where: { $0.title == title && $0.start == e.startDate }), out[i].people.count >= people.count { continue }  // in two calendars
                out.removeAll { $0.title == title && $0.start == e.startDate }
                out.append(Entry(id: "\(e.calendarItemIdentifier) \(e.startDate.timeIntervalSince1970)", title: title, start: e.startDate, end: e.endDate,
                                 allDay: e.isAllDay, people: people.reduce(into: []) { if !$0.contains($1) { $0.append($1) } }, calendar: e.calendar?.title ?? ""))
            }
            DispatchQueue.main.async { done(out.sorted { $0.start < $1.start }) }
        }
    }

    /// For the assistant service (POST /calendar in Hands.swift): today and tomorrow. ask: he has just asked for something
    /// that needs the calendar, so macOS may put its question. Once that has worked, the cards before calls come too.
    func answer(ask: Bool, _ reply: @escaping (Int, [String: Any]) -> Void) {
        func give() {
            let from = Calendar.current.startOfDay(for: Date())
            read(from: from, to: Calendar.current.date(byAdding: .day, value: 2, to: from)!) { all in
                if ask, Pref.beforeCalls == nil { Pref.beforeCalls = true }
                reply(200, ["events": all.map { ["title": $0.title, "start": $0.start.timeIntervalSince1970, "end": $0.end.timeIntervalSince1970,
                                                 "all_day": $0.allDay, "people": $0.people, "calendar": $0.calendar] as [String: Any] }])
            }
        }
        let no = "Righthand may not see your calendars. Allow it in System Settings > Privacy & Security > Calendars."
        switch Self.access {
        case .allowed: give()
        case .refused: reply(409, ["error": no])
        case .notAsked where !ask: reply(409, ["error": "Righthand has not been allowed to see your calendars yet. Say “brief me” to it, or switch on the card before calls in Settings > Meetings."])
        case .notAsked:
            var waiting = true    // on the main queue only
            self.ask { ok in if waiting { waiting = false; if ok { give() } else { reply(409, ["error": no]) } } }
            DispatchQueue.main.asyncAfter(deadline: .now() + 8) {
                if waiting { waiting = false; reply(409, ["error": "macOS is asking whether Righthand may see your calendars. Allow it there, then ask again."]) }
            }
        }
    }
}

// MARK: - The card

struct BeforeCard: Decodable, Equatable {
    struct Last: Decodable, Equatable { let note: String, title: String, day: String }
    let who: String, title: String, how: String, summary: String   // how: "Last spoke", "Last time", "Last came up"
    let people: [String], decided: [String], mine: [String], theirs: [String]
    let last: Last?
    var name: String { who.isEmpty ? title : who }
}

final class BeforeModel: ObservableObject {
    @Published var card: BeforeCard?
    @Published var start: Date?          // when the meeting begins, if the calendar said so
    @Published var shown = false
    @Published var attached = true       // grows out of the notch; false: a card of its own
    @Published var notch = CGSize(width: 185, height: 32)
    @Published var hovering = false
}

struct BeforeView: View {
    @ObservedObject var m: BeforeModel
    var onOpen: () -> Void = {}
    var onClose: () -> Void = {}
    static let wide: CGFloat = 440, narrow: CGFloat = 320
    private let ear: CGFloat = 8

    var body: some View {
        VStack(spacing: 0) {
            if m.shown, let c = m.card { card(c).transition(.scale(scale: 0.7, anchor: .top).combined(with: .opacity)) }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .animation(.spring(response: 0.38, dampingFraction: 0.84), value: m.shown)
        .environment(\.colorScheme, .dark)
    }

    /// How tall a card gets, in the notch and beside something.
    static func heights(_ c: BeforeCard, notch: CGSize) -> (notch: CGFloat, side: CGFloat) {
        func height(_ attached: Bool) -> CGFloat {
            let m = BeforeModel(); m.card = c; m.attached = attached; m.notch = notch
            return NSHostingView(rootView: BeforeView(m: m).card(c).environment(\.colorScheme, .dark)).fittingSize.height.rounded(.up)
        }
        return (height(true), height(false))
    }

    private func card(_ c: BeforeCard) -> some View {
        let shape = m.attached ? AnyShape(NotchShape(top: ear, bottom: 24)) : AnyShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        return Button(action: onOpen) {
            VStack(alignment: .leading, spacing: 0) {
                top.frame(height: m.attached ? m.notch.height : 34)
                VStack(alignment: .leading, spacing: 10) {
                    head(c)
                    if !c.decided.isEmpty { list("Decided then", c.decided, most: 2) }
                    else if !c.summary.isEmpty { list("It was about", [c.summary], most: 1, lines: 3, bullet: false) }
                    if !c.mine.isEmpty { list("You promised", c.mine, most: 3, tint: .yellow) }
                    if !c.theirs.isEmpty { list(c.people.count == 1 ? "\(first(c.who)) promised" : "They promised", c.theirs, most: 2) }
                }
                .padding(.horizontal, 18).padding(.top, m.attached ? 6 : 0).padding(.bottom, 16)
            }
            .frame(width: m.attached ? Self.wide : Self.narrow, alignment: .leading)
            .padding(.horizontal, m.attached ? ear : 0)
            .background(shape.fill(Color.black))
            .overlay { if !m.attached { RoundedRectangle(cornerRadius: 20, style: .continuous).strokeBorder(.white.opacity(0.14)) } }
            .contentShape(shape)
        }
        .buttonStyle(.plain).allowsHitTesting(c.last != nil)
        .help(c.last == nil ? "" : "Open the notes of that call")
        .overlay(alignment: .topTrailing) {
            Button(action: onClose) { Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(.white.opacity(0.6)).frame(width: 22, height: 22).contentShape(Rectangle()) }
                .buttonStyle(.plain).help("Close (Esc)").accessibilityLabel("Close")
                .frame(height: m.attached ? m.notch.height : 34).padding(.trailing, m.attached ? 12 + ear : 10)
        }
        .shadow(color: .black.opacity(0.35), radius: 14, y: 6)
        .onHover { m.hovering = $0 }
    }

    /// In how many minutes, and at what time: on both sides of the camera, or along the top of the card.
    private var top: some View {
        HStack(spacing: 0) {
            TimelineView(.periodic(from: .now, by: 5)) { t in
                Label(soon(t.date), systemImage: "person.wave.2.fill").labelStyle(.titleAndIcon).lineLimit(1).fixedSize()
            }
            Spacer(minLength: m.attached ? m.notch.width : 8)
            if let s = m.start { Text(s.formatted(date: .omitted, time: .shortened)).foregroundStyle(.white.opacity(0.6)).lineLimit(1).fixedSize() }
        }
        .font(.system(size: 12, weight: .semibold)).foregroundStyle(.white.opacity(0.85))
        .padding(.leading, 18).padding(.trailing, 36)
    }
    private func soon(_ now: Date) -> String {
        guard let s = m.start else { return "This call" }
        let minutes = Int((s.timeIntervalSince(now) / 60).rounded(.up))
        return minutes > 0 ? "In \(minutes) min" : "Now"
    }

    private func head(_ c: BeforeCard) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(c.name).font(.system(size: 17, weight: .semibold)).lineLimit(2)
            if !c.who.isEmpty, !c.title.isEmpty, c.title != c.who { Text(c.title).font(.system(size: 13)).foregroundStyle(.white.opacity(0.7)).lineLimit(1) }
            if let l = c.last {
                HStack(spacing: 5) {
                    (Text("\(c.how) \(day(l.day))") + Text(" · \(l.title)").foregroundColor(.white.opacity(0.9))).lineLimit(m.attached ? 1 : 2)
                    Image(systemName: "chevron.right").font(.system(size: 9, weight: .bold))
                }
                .font(.system(size: 12.5)).foregroundStyle(.white.opacity(m.hovering ? 0.95 : 0.6)).padding(.top, 1)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
    private func day(_ s: String) -> String {
        let d = TodosModel.dayName(s)
        return ["Today", "Yesterday"].contains(d) ? d.lowercased() : d
    }
    private func first(_ name: String) -> String { String(name.prefix { $0 != " " }) }

    private func list(_ title: String, _ all: [String], most: Int, lines: Int = 2, bullet: Bool = true, tint: Color = .white) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title + (all.count > most ? " (\(all.count))" : "")).font(.system(size: 11, weight: .semibold)).foregroundStyle(tint.opacity(tint == .white ? 0.5 : 0.9))
            ForEach(Array(all.prefix(most).enumerated()), id: \.offset) { _, line in
                HStack(alignment: .firstTextBaseline, spacing: 7) {
                    if bullet { Circle().fill(.white.opacity(0.45)).frame(width: 4, height: 4).offset(y: -3) }
                    Text(line).font(.system(size: 13)).lineLimit(lines).fixedSize(horizontal: false, vertical: true)
                }
                .reads(rightToLeft: readsRightToLeft(line))
            }
        }
    }
}

private final class BeforePanel: NSPanel {
    override var canBecomeKey: Bool { false }    // what he types stays where he types it
    override var canBecomeMain: Bool { false }
}
/// A panel that never has the keyboard would keep the first click to itself.
private final class FirstClickHost<V: View>: NSHostingView<V> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

// MARK: - When it comes and goes

final class BeforeCall {
    static let lead = 5.0 * 60          // this long before the meeting
    static let stays = 45.0             // and this long on screen, unless the pointer is on it
    let model = BeforeModel()

    // What it needs to know of the rest of the app; a test puts its own in place.
    var diary: (Date, Date, @escaping ([Diary.Entry]) -> Void) -> Void = { Diary.shared.read(from: $0, to: $1, $2) }
    var find: (String, [String], @escaping (Bool, BeforeCard?) -> Void) -> Void = BeforeCall.askService
    var taken: () -> [NSRect] = { [] }         // where the copilot and Righthand's other cards are, with room to grow
    var busy: () -> Bool = { false }           // Ask Righthand is open in the notch
    var inCall: () -> Bool = { false }
    var open: (String) -> Void = { _ in }
    var idle: () -> Double = { CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!) }

    private var seen: Set<String> = []         // meetings whose card has come (or that have none)
    private var refused: Set<String> = []      // put away with Esc or its cross: not shown again when the call starts
    private var putAway: (who: String, at: Date)?   // the same card is not brought back by the names of the call either
    private var entry: Diary.Entry?, until = Date.distantPast, goes = Date.distantPast, came = Date.distantPast, ofCall = false
    private var heights: (notch: CGFloat, side: CGFloat) = (0, 0)   // of the card that is shown, or about to be
    private var timer: Timer?, watch: Timer?, monitors: [Any] = []
    private var call: Date?, talking: Set<String> = [], listening: AnyCancellable?, offered = 0

    lazy var panel: NSPanel = {
        let p = BeforePanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isOpaque = false; p.backgroundColor = .clear; p.hasShadow = false
        p.isFloatingPanel = true
        p.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)   // as the island, which comes in front when it opens
        p.hidesOnDeactivate = false; p.isReleasedWhenClosed = false
        p.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none                         // names and promises stay out of screen sharing
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        p.contentView = FirstClickHost(rootView: BeforeView(m: model, onOpen: { [weak self] in self?.openNote() }, onClose: { [weak self] in self?.close(refuse: true) }))
        return p
    }()

    func start(_ app: AppDelegate) {
        busy = { [weak app] in app?.island.assistantOpen == true }
        inCall = { [weak app] in app?.meeting != nil }
        open = { [weak app] in app?.meetings.show(note: $0) }
        taken = { [weak app, weak self] in app.map { BeforeCall.others($0, but: self?.panel) } ?? [] }
        timer = Timer.scheduledTimer(withTimeInterval: 20, repeats: true) { [weak self] _ in self?.look() }
        // For scripts and tests: bin/righthand-post app.righthand.prepare "Tom Berg"
        DistributedNotificationCenter.default().addObserver(forName: .init("app.righthand.prepare"), object: nil, queue: .main) { [weak self] n in
            guard let name = n.object as? String else { return }
            self?.find("", [name]) { _, card in if let card { self?.offer(card, nil, until: Date(), replace: true) } }
        }
    }

    /// What of Righthand's floats on screen: the copilot's bar and its details, a reminder that has come up. Whatever hangs
    /// at the top may grow downwards, as the bar does with every suggestion.
    private static func others(_ app: AppDelegate, but mine: NSPanel?) -> [NSRect] {
        let island = NSSize(width: 760, height: 680)     // its window is much larger than what shows of it (app/Notch.swift)
        var out = NSApp.windows.filter { w in
            w !== mine && w.isVisible && !w.ignoresMouseEvents && w.frame.height > 40 && w.frame.size != island
                && (NSWindow.Level.floating.rawValue...NSWindow.Level.statusBar.rawValue + 2).contains(w.level.rawValue)
        }.map { w in NSRect(x: w.frame.minX, y: min(w.frame.minY, w.frame.maxY - 320), width: w.frame.width, height: max(w.frame.height, 320)) }
        if app.island.meetingVisible, let s = NSScreen.screens.first(where: { $0.safeAreaInsets.top > 0 }) ?? NSScreen.main {
            out.append(NSRect(x: s.frame.midX - 332, y: s.frame.maxY - 380, width: 664, height: 380))
        }
        return out
    }

    // MARK: a meeting in the calendar

    func look(now: Date = Date()) {
        guard Pref.beforeCalls == true else { return }
        diary(now.addingTimeInterval(-60), now.addingTimeInterval(Self.lead)) { [weak self] all in
            guard let self else { return }
            // Not what is long under way: only what begins now.
            for e in all where !e.allDay && e.start > now.addingTimeInterval(-60) && e.start <= now.addingTimeInterval(Self.lead) && !self.seen.contains(e.id) {
                self.find(e.title, e.people) { answered, card in
                    guard answered, self.seen.insert(e.id).inserted, let card else { return }   // no answer: tried again in a moment
                    self.offer(card, e, until: e.start.addingTimeInterval(60), replace: false)
                }
            }
        }
    }

    // MARK: a call that starts

    /// began: when the recording did. Who it is with comes from the calendar if one meeting there is surely this one, and
    /// else, or if they turn out to be somebody else, from the names that the call's own window shows.
    func callStarted(_ live: LiveModel, began: Date) {
        settle()                                 // the copilot has just come up: out of its way at once
        guard Pref.beforeCalls == true else { return }
        call = began; talking = []; ofCall = false
        let now = Date()
        diary(now.addingTimeInterval(-60), now.addingTimeInterval(600)) { [weak self] all in
            guard let self, self.call == began, let e = Self.current(all, now), !self.refused.contains(e.id) else { return }
            self.seen.insert(e.id)
            self.find(e.title, e.people) { _, card in
                if let card, self.call == began { self.ofCall = true; self.offer(card, e, until: Date().addingTimeInterval(120), replace: true) }
            }
        }
        listening = live.$state.dropFirst().receive(on: DispatchQueue.main).sink { [weak self] s in
            guard let self, self.call == began, self.inCall(), Date().timeIntervalSince(began) < 900 else { self?.listening = nil; return }
            // What was last heard may still be of the call before this one.
            guard let s, s.active, abs(Double(s.elapsed ?? 0) - Date().timeIntervalSince(began)) < 10 else { return }
            let names = (s.captions ?? []).map(\.who).filter { !["Me", "Others"].contains($0) && !$0.hasPrefix("Speaker ") }
            if self.talking.isEmpty, !names.isEmpty {   // others may say something in a moment
                DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in if self?.call == began { self?.byNames(began) } }
            }
            self.talking.formUnion(names)
        }
    }

    /// The one meeting that is on now: the one that begins about now, else the only one under way. Two are none.
    static func current(_ all: [Diary.Entry], _ now: Date) -> Diary.Entry? {
        let on = all.filter { !$0.allDay && $0.end > now && $0.end.timeIntervalSince($0.start) < 8 * 3600 }
        let near = on.filter { abs($0.start.timeIntervalSince(now)) <= 600 }
        return near.count == 1 ? near[0] : nil     // one that is long under way says nothing about a call that begins now
    }

    private func byNames(_ began: Date) {
        listening = nil
        func first(_ s: String) -> String { s.lowercased().split(separator: " ").first.map(String.init) ?? "" }
        let firsts = Set(talking.map(first))
        if ofCall, let c = model.card, c.people.isEmpty || c.people.contains(where: { firsts.contains(first($0)) }) { return }
        find("", talking.sorted()) { [weak self] _, card in
            guard let self, self.call == began, self.inCall() else { return }
            guard let card else {     // somebody the notes do not know: then what is shown, or in the menu, is of the wrong meeting
                if self.ofCall { self.close(refuse: false); self.model.card = nil }
                return
            }
            if let p = self.putAway, p.who == card.name, Date().timeIntervalSince(p.at) < 3600 { return }
            self.ofCall = true
            self.offer(card, nil, until: Date().addingTimeInterval(120), replace: true)
        }
    }

    // MARK: on screen

    /// Shows a card now, or as soon as there is room for it before `until`.
    private func offer(_ c: BeforeCard, _ e: Diary.Entry?, until: Date, replace: Bool) {
        offered += replace ? 1 : 0
        let this = offered
        guard !busy(), replace || !model.shown, let spot = spot(for: c) else {
            guard Date() < until else { return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in if self?.offered == this { self?.offer(c, e, until: until, replace: false) } }
            return
        }
        show(c, e, at: spot)
    }

    private func show(_ c: BeforeCard, _ e: Diary.Entry?, at spot: (frame: NSRect, attached: Bool)) {
        model.card = c; model.start = e?.start; entry = e
        put(spot)
        came = Date(); goes = came.addingTimeInterval(Self.stays)
        until = e.map { $0.start.addingTimeInterval(60) } ?? came
        panel.orderFrontRegardless()
        DispatchQueue.main.async { self.model.shown = true }   // after the panel is there, so that it grows out of the notch
        guard watch == nil else { return }
        watch = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in self?.settle() }
        RunLoop.main.add(watch!, forMode: .common)
        monitors = [NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .keyDown]) { [weak self] e in self?.elsewhere(e) },
                    NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .keyDown]) { [weak self] e in
                        if e.window !== self?.panel || e.type == .keyDown { self?.elsewhere(e) }
                        return e
                    }].compactMap { $0 }
    }

    /// A click elsewhere or Esc puts it away; not one that he was making while it came up, before he can have seen it.
    func elsewhere(_ e: NSEvent) {
        guard Date().timeIntervalSince(came) > 0.8 else { return }
        if e.type != .keyDown { close(refuse: false) } else if e.keyCode == 53, e.cgEvent?.getIntegerValueField(.eventSourceUserData) != SYNTH_TAG { close(refuse: true) }
    }

    /// Looked at while it is on screen: is it still out of the way, and has it been there long enough?
    func settle() {
        guard model.shown else { return }
        if busy() { return close(refuse: false) }          // he summoned Righthand
        // It moves only when something needs its place: not back again while he is reading.
        let here = NSRect(x: panel.frame.minX + 20, y: panel.frame.minY + 24, width: panel.frame.width - 40, height: panel.frame.height - 24)
        if taken().contains(where: { $0.intersects(here) }) {
            guard let s = spot() else { return close(refuse: false) }
            put(s)
        }
        let now = Date()
        if model.hovering { goes = max(goes, now.addingTimeInterval(4)) }
        // Nobody at the Mac: it waits for him, until the meeting has begun. (In a call nobody touches the Mac either.)
        if now >= goes, now >= until || inCall() || idle() < 30 { close(refuse: false) }
    }

    func close(refuse: Bool) {
        guard model.shown else { return }
        if refuse, let e = entry { refused.insert(e.id) }
        if refuse, let c = model.card { putAway = (c.name, Date()) }
        model.shown = false; model.hovering = false
        watch?.invalidate(); watch = nil
        monitors.forEach(NSEvent.removeMonitor); monitors = []
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [weak self] in if self?.model.shown == false { self?.panel.orderOut(nil) } }
    }

    private func openNote() {
        guard let note = model.card?.last?.note else { return }
        close(refuse: true)     // he has seen it
        open(note)
    }

    // MARK: in the menu, for as long as its meeting lasts

    var menuTitle: String? {
        guard let c = model.card, (entry?.end ?? came.addingTimeInterval(3600)) > Date() else { return nil }
        return c.who.isEmpty ? "Before “\(c.title)”…" : "Before the Call with \(c.who)…"
    }
    func again() { if let c = model.card { offer(c, entry, until: Date(), replace: true) } }

    // MARK: where

    private func put(_ s: (frame: NSRect, attached: Bool)) {
        model.attached = s.attached
        panel.setFrame(s.frame, display: true)
    }

    private func spot(for new: BeforeCard? = nil) -> (frame: NSRect, attached: Bool)? {
        // It stays on the screen it came on; it comes on the one he is at.
        let on = model.shown ? NSScreen.screens.first { $0.frame.intersects(panel.frame) } : nil
        guard let s = on ?? NSScreen.screens.first(where: { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) }) ?? NSScreen.main else { return nil }
        if s.safeAreaInsets.top > 0, let l = s.auxiliaryTopLeftArea, let r = s.auxiliaryTopRightArea {
            model.notch = CGSize(width: s.frame.width - l.width - r.width, height: s.safeAreaInsets.top)
        } else { model.notch = CGSize(width: 0, height: max(s.frame.maxY - s.visibleFrame.maxY, 24)) }
        if let new { heights = BeforeView.heights(new, notch: model.notch) }
        return Self.spot(screen: s.frame, visible: s.visibleFrame, notch: Pref.assistantStyle == "notch", heights: heights, taken: taken())
    }

    /// The notch, or under the menu bar where he has the island there; with the copilot in the way a corner that is free.
    static func spot(screen f: NSRect, visible v: NSRect, notch: Bool, heights: (notch: CGFloat, side: CGFloat), taken: [NSRect]) -> (frame: NSRect, attached: Bool)? {
        let w = BeforeView.wide + 16, n = BeforeView.narrow, h = heights.side
        let top = v.maxY - 8 - h, low = v.minY + 12, left = v.minX + 12, right = v.maxX - 12 - n
        let first = notch ? NSRect(x: f.midX - w / 2, y: f.maxY - heights.notch, width: w, height: heights.notch) : NSRect(x: v.midX - n / 2, y: top, width: n, height: h)
        let corners = [(left, top), (right, top), (left, low), (right, low)].map { NSRect(x: $0, y: $1, width: n, height: h) }
        guard let r = ([first] + corners).first(where: { r in !taken.contains { $0.insetBy(dx: -8, dy: -8).intersects(r) } }) else { return nil }
        // Room for the shadow around it, but for the top: the card is drawn from the panel's upper edge.
        return (NSRect(x: r.minX - 20, y: r.minY - 24, width: r.width + 40, height: r.height + 24), notch && r == first)
    }

    // MARK: the assistant service

    /// Whether it answered, and the card if there is one.
    private static func askService(_ title: String, _ people: [String], _ done: @escaping (Bool, BeforeCard?) -> Void) {
        struct Answer: Decodable { let card: BeforeCard? }
        var req = URLRequest(url: AGENT.appendingPathComponent("before"))
        req.httpMethod = "POST"; req.timeoutInterval = 10
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["title": title, "people": people])
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONDecoder().decode(Answer.self, from: $0) }
            DispatchQueue.main.async { done(got != nil, got?.card) }
        }.resume()
    }
}

// MARK: - Settings > Meetings

struct BeforeCallSettings: View {
    @AppStorage("beforeCalls") private var on = false
    @State private var access = Diary.access

    var body: some View {
        Section("Before a Call") {
            Toggle(isOn: Binding(get: { on }, set: { now in
                on = now
                if now { Diary.shared.ask { _ in access = Diary.access } }   // the one place besides his own question where macOS asks
            })) {
                Text("Show who it is with")
                Text("A small card, five minutes before a meeting in your calendar and when a call starts: when you last spoke, what was decided, and what you promised each other. It comes from your meeting notes and nothing is sent.")
            }
            if on, access != .allowed {
                LabeledContent {
                    Button("Allow…") {
                        if access == .notAsked { Diary.shared.ask { _ in access = Diary.access } } else { openPrivacyPane("Privacy_Calendars") }
                    }
                } label: {
                    Text("Righthand may not see your calendars").foregroundStyle(.orange)
                    Text("Until then the card comes only when a call has started and its window shows who is talking.")
                }
            }
        }
        .task { while !Task.isCancelled { access = Diary.access; try? await Task.sleep(nanoseconds: 2_000_000_000) } }
    }
}
