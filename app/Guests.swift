import AppKit
import SwiftUI

// Other agents at the wheel. Claude Code, Cursor or any program that speaks MCP can see and work this Mac through
// Righthand (agent/computer_mcp.py -> agent/guests.py -> here). Whether one may is decided here and nowhere else:
//
// - Nobody looks or acts before he has said yes, on a card that names who asks. A yes holds while the agent is at work
//   and for ten minutes after; "Always" holds until he takes it back in Settings.
// - While one is at work a label under the notch says so. Esc, anywhere, stops it, and it has to ask again.
// - What sends, pays or deletes shows its own card each time, also for those he always allows.
// - His mouse and keyboard come first (Hands.yieldToUser), as with Righthand's own assistant, and only one is at work
//   at a time.
//
// The name is what the agent says of itself, and a program of his own account could do harm without Righthand too. This
// is for agents that mean well and may be mistaken or talked into something by a page they read.

final class Guests: ObservableObject {
    static let shared = Guests()
    enum Level: Int { case see = 1, work = 2 }

    struct Card: Identifiable {
        let id = UUID()
        let name: String, from: String, level: Level
        var step = "", why = ""            // of a review: what it is about to do, and why he is shown it
        let answer: (Answer) -> Void
    }
    enum Answer { case yes, always, no, nobody }

    private struct Session { let id: String, name: String; var may: Level?; var at = Date() }
    private var session: Session?
    @Published private(set) var card: Card?
    @Published private(set) var atWork = ""  // the name on the label; "" when nobody is at work
    private var stopped: [String: Date] = [:], askAgain = Set<String>()  // names he stopped: "Always" does not count until he says yes again
    private var hide: DispatchWorkItem?, giveUp: DispatchWorkItem?
    private var panel: GuestPanel?, esc: [Any] = []
    var onRest: () -> Void = {}
    private static let lock = NSLock()
    nonisolated(unsafe) private static var welcome = ""  // the agent that may act this moment, for the thread that moves the mouse
    static func isWelcome(_ id: String) -> Bool { lock.withLock { welcome == id } }

    /// Righthand's own assistant is at work: then nobody else is.
    var ownAssistantBusy: () -> Bool = { false }
    var active: Bool { !atWork.isEmpty }

    static var allowed: Bool { get { Pref.d.object(forKey: "guests") as? Bool ?? true } set { Pref.d.set(newValue, forKey: "guests") } }
    /// Taken back in Settings: at once, also from one that is at work.
    func forget(_ name: String?) {
        if let name { Self.always[name] = nil }
        if name == nil || session?.name == name { stop() }
    }
    static var always: [String: Int] { get { Pref.d.dictionary(forKey: "guestsAlways") as? [String: Int] ?? [:] } set { Pref.d.set(newValue, forKey: "guestsAlways") } }

    // MARK: what the agent service asks (Hands, POST /guest). The answer may take as long as he does.

    func handle(_ a: [String: Any], reply: @escaping ([String: Any]) -> Void) {
        DispatchQueue.main.async {
            let id = a["id"] as? String ?? "", name = Self.clean(a["name"] as? String), from = Self.clean(a["from"] as? String, "")
            let yes: [String: Any] = ["ok": true]
            func no(_ why: String) { reply(["ok": false, "why": why]) }
            guard !id.isEmpty else { return no("no id") }
            switch a["do"] as? String {
            case "begin":
                guard let level = Level(rawValue: a["level"] as? Int ?? 0) else { return no("no level") }
                guard Self.allowed else { return no("Other agents are switched off in Righthand's settings (Connections).") }
                if self.ownAssistantBusy() { return no("Righthand itself is working on the Mac just now. Try again in a moment.") }
                if let s = self.session, s.id != id, self.active { return no("\(s.name) is working on the Mac just now. Only one agent can.") }
                if let at = self.stopped[id], Date().timeIntervalSince(at) < 10 {
                    return no("The person at the Mac has just stopped you. Do not go on by yourself: tell them where you are and ask.")
                }
                if self.session?.id != id || Date().timeIntervalSince(self.session!.at) > 600 { self.session = Session(id: id, name: name) }
                let may = max(self.session?.may?.rawValue ?? 0, self.askAgain.contains(name) ? 0 : Self.always[name] ?? 0)
                if may >= level.rawValue { self.begin(level); return reply(yes) }
                guard self.card == nil else { return no("Righthand is already asking the person at the Mac something.") }
                self.show(Card(name: name, from: from, level: level, why: Self.clean(a["why"] as? String, "", 200)) { answer in
                    switch answer {
                    case .yes, .always:
                        self.askAgain.remove(name)
                        if answer == .always { Self.always[name] = level.rawValue }
                        guard self.session?.id == id else { return no("Another agent has come first.") }
                        self.begin(level); reply(yes)
                    case .no: no("The person at the Mac said no. Do not ask again unless they tell you to.")
                    case .nobody: no("Nobody answered the question on the Mac's screen. Ask the person to look at it, then try again.")
                    }
                })
            case "check":
                if self.ownAssistantBusy() { return no("Righthand itself has begun to work on the Mac. Nothing more was done. Try again in a moment.") }
                if self.session?.id == id, self.session?.may != nil { self.session?.at = Date(); self.begin(nil); reply(yes) }
                else { no("The person at the Mac stopped you with Esc. Nothing more was done. Tell them where you are and ask how to go on.") }
            case "review":
                guard self.session?.id == id, self.session?.may == .work else { return no("You are not allowed to work on this Mac now.") }
                guard self.card == nil else { return no("Righthand is already asking the person at the Mac something.") }
                self.hide?.cancel()  // the label and Esc stay for as long as it asks
                self.show(Card(name: name, from: from, level: .work, step: Self.clean(a["step"] as? String, "", 20_000), why: Self.clean(a["why"] as? String, "", 200)) { answer in
                    if answer == .yes, self.session?.id == id { self.begin(nil); reply(yes) }
                    else { no(answer == .nobody ? "Nobody answered the question on the Mac's screen, so this was not done." : "The person at the Mac did not allow this step, so it was not done.") }
                })
            case "end":
                if self.session?.id == id { if let c = self.card { self.done(c, .no) }; self.rest() }
                reply(yes)
            default: no("unknown request")
            }
        }
    }

    private func begin(_ level: Level?) {
        if let level, (session?.may?.rawValue ?? 0) < level.rawValue { session?.may = level }
        session?.at = Date()
        let id = session?.may == .work ? session?.id ?? "" : ""
        Self.lock.withLock { Self.welcome = id }
        if atWork != session?.name ?? "" { atWork = session?.name ?? "" }
        if esc.isEmpty {
            let his: (NSEvent) -> Bool = { $0.keyCode == 53 && $0.cgEvent?.getIntegerValueField(.eventSourceUserData) != SYNTH_TAG }  // not the agent's own Esc
            // everywhere, and in Righthand's own windows, which the first does not see
            esc = [NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] e in if his(e) { self?.stop() } } as Any,
                   NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in if his(e) { self?.stop() }; return e } as Any]
        }
        place()
        hide?.cancel()
        let w = DispatchWorkItem { [weak self] in self?.rest() }  // an agent that thinks for long, or is done and did not say so
        hide = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 45, execute: w)
    }

    /// Not at work any more. What he allowed still holds for a while.
    private func rest() {
        hide?.cancel(); hide = nil
        Self.lock.withLock { Self.welcome = "" }
        esc.forEach(NSEvent.removeMonitor)
        esc = []
        onRest()
        atWork = ""
        place()
    }

    /// He pressed Esc (or Stop): whatever it was allowed is over, and a question on screen is answered with no.
    func stop() {
        Self.lock.withLock { Self.welcome = "" }
        if let s = session { stopped[s.id] = Date(); askAgain.insert(s.name); log("guests: \(s.name) stopped by him") }
        session = nil
        if let c = card { done(c, .no) }
        rest()
    }

    // MARK: on screen

    private func show(_ c: Card) {
        card = c
        place()
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: c.step.isEmpty ? "\(c.name) asks to use your Mac" : "\(c.name) asks before a step", .priority: NSAccessibilityPriorityLevel.high.rawValue])
        let w = DispatchWorkItem { [weak self] in self?.done(c, .nobody) }  // agents wait a minute for an answer, not longer
        giveUp = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 50, execute: w)
    }

    func done(_ c: Card, _ answer: Answer) {
        guard card?.id == c.id else { return }
        giveUp?.cancel(); giveUp = nil
        card = nil
        c.answer(answer)
        place()
    }

    private func place() {
        guard card != nil || active else { panel?.orderOut(nil); return }
        if panel == nil { panel = GuestPanel(self) }
        DispatchQueue.main.async { if self.card != nil || self.active { self.panel?.fit() } }
    }

    private static func clean(_ s: String?, _ otherwise: String = "An agent", _ most: Int = 40) -> String {
        let t = String((s ?? "").unicodeScalars.map { CharacterSet.controlCharacters.contains($0) || $0.properties.generalCategory == .format ? " " : Character($0) })
            .split(separator: " ").joined(separator: " ")
        return t.isEmpty ? otherwise : t.count > most ? String(t.prefix(most)) + "…" : t
    }
}

/// Above everything, never in the way of the keyboard, and deaf to clicks that Righthand's own hands make: an agent must
/// not be able to press "Allow" for itself.
private final class GuestPanel: NSPanel {
    init(_ g: Guests) {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 400, height: 60), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false; backgroundColor = .clear; hasShadow = true; isFloatingPanel = true
        level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 3)
        hidesOnDeactivate = false; isReleasedWhenClosed = false
        sharingType = SHOW_IN_CAPTURE ? .readOnly : .none
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        appearance = NSAppearance(named: .darkAqua)
        contentView = NSHostingView(rootView: GuestView(g: g))
    }
    override var canBecomeKey: Bool { false }
    override func sendEvent(_ e: NSEvent) {
        if e.cgEvent?.getIntegerValueField(.eventSourceUserData) == SYNTH_TAG { return }
        super.sendEvent(e)
    }
    func fit() {
        guard let size = contentView?.fittingSize, let f = NSScreen.main?.visibleFrame else { return }
        setFrame(NSRect(x: f.midX - size.width / 2, y: f.maxY - size.height - 8, width: size.width, height: size.height), display: true)
        orderFrontRegardless()
    }
}

struct GuestView: View {
    @ObservedObject var g: Guests

    var body: some View {
        if let c = g.card { question(c) } else { label }
    }

    private var label: some View {
        HStack(spacing: 8) {
            Circle().fill(.yellow).frame(width: 7, height: 7)
            Text("\(g.atWork) is using your Mac").lineLimit(1)
            Text("esc to stop").foregroundStyle(.secondary)
        }
        .font(.system(size: 12.5, weight: .medium))
        .padding(.horizontal, 14).padding(.vertical, 7)
        .background(.black.opacity(0.88), in: Capsule())
        .contentShape(Capsule()).onTapGesture { g.stop() }.help("Click to stop it")
        .fixedSize()
        .accessibilityElement(children: .combine).accessibilityAddTraits(.isButton).accessibilityHint("Stops it")
    }

    private func question(_ c: Guests.Card) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(c.step.isEmpty ? (c.level == .see ? "Let \(c.name) see your screen?" : "Let \(c.name) use your Mac?") : "\(c.name) wants to do this:")
                    .font(.system(size: 14, weight: .semibold))
                if c.step.isEmpty {
                    Text(c.level == .see ? "It reads what is on the screen in front, and its model gets to see that. It cannot click or type."
                                         : "It sees your screen, moves the mouse and types. Before it sends, pays or deletes anything, you are asked. Esc stops it.")
                        .font(.system(size: 12)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    if !c.why.isEmpty { Text("“\(c.why)”").font(.system(size: 12)).fixedSize(horizontal: false, vertical: true).padding(.top, 2) }
                    if !c.from.isEmpty { Text("Asked from \(c.from)").font(.system(size: 11)).foregroundStyle(.secondary) }
                } else {
                    // all of it, or he would allow what he has not read
                    let words = Text(c.step).font(.system(size: 13, design: .monospaced)).fixedSize(horizontal: false, vertical: true)
                        .padding(8).frame(maxWidth: .infinity, alignment: .leading)
                    Group { if c.step.count > 260 { ScrollView { words }.frame(height: 170).scrollIndicators(.visible) } else { words } }
                        .background(.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 7))
                    if c.step.count > 260 { Text("\(c.step.count) letters. Scroll to read all of it.").font(.system(size: 12)).foregroundStyle(.yellow) }
                    if !c.why.isEmpty { Text(c.why).font(.system(size: 12)).foregroundStyle(.secondary) }
                }
            }
            HStack(spacing: 8) {
                Button("Don't Allow") { g.done(c, .no) }
                Spacer(minLength: 12)
                if c.step.isEmpty { Button("Always") { g.done(c, .always) }.help("Until you take it back in Settings > Connections") }
                Button("Allow") { g.done(c, .yes) }.buttonStyle(.borderedProminent)
            }
            .controlSize(.regular)
        }
        .padding(16).frame(width: 380)
        .background(.black.opacity(0.92), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(.white.opacity(0.12)))
    }
}

/// Settings > Connections.
struct GuestSettings: View {
    @AppStorage("guests") private var allowed = true
    @State private var always = Guests.always
    @State private var copied = false
    private let command = "claude mcp add --scope user righthand -- ~/.local/bin/righthand-mcp"

    var body: some View {
        Section("Other Agents") {
            Toggle(isOn: $allowed) {
                Text("Let other agents use this Mac")
                Text("Claude Code, Cursor and others can see your screen and work your apps through Righthand. Each has to ask you first, and Esc stops it.")
            }
            if allowed {
                LabeledContent {
                    Button(copied ? "Copied" : "Copy Command") {
                        NSPasteboard.general.clearContents(); NSPasteboard.general.setString(command, forType: .string)
                        copied = true
                        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { copied = false }
                    }
                } label: {
                    Text("Connect Claude Code")
                    Text("Paste it in Terminal once. For other apps, the command of the MCP server is \(NSHomeDirectory())/.local/bin/righthand-mcp.").textSelection(.enabled)
                }
                ForEach(always.keys.sorted(), id: \.self) { name in
                    LabeledContent {
                        Button("Ask Again") { Guests.shared.forget(name); always = Guests.always }
                    } label: {
                        Text(name)
                        Text(always[name] == Guests.Level.see.rawValue ? "May always see your screen" : "May always use your Mac")
                    }
                }
            }
        }
        .onAppear { always = Guests.always }
        .onChange(of: allowed) { _, now in if !now { Guests.shared.forget(nil) } }
    }
}
