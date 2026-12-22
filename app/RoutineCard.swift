// What comes up at its time: a card that grows out of the notch, like the island. A reminder stays until he says Done or
// Later. The answer of a routine is quieter: no sound, and it goes by itself after a while (while he is at the Mac; the
// window keeps it). The card never takes the keyboard, so it cannot swallow what he is typing.

import AppKit
import Combine
import SwiftUI

final class CardModel: ObservableObject {
    @Published var rows: [RoutineItem] = []
    @Published var open = false
    @Published var attached = true              // grows out of the notch; false: a card of its own under the menu bar
    @Published var notch = CGSize(width: 185, height: 32)
    @Published var width: CGFloat = 440
    @Published var hovering = false
    @Published var later = ""                   // the reminder whose Later was pressed: it offers until when
    var act: (_ what: [String: Any]) -> Void = { _ in }
    var read: (RoutineItem) -> Void = { _ in }
    var window: () -> Void = {}
}

struct RoutineCardView: View {
    @ObservedObject var m: CardModel
    static let most = 3

    var body: some View {
        VStack(spacing: 0) {
            if m.open, !m.rows.isEmpty { card }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .animation(.spring(response: 0.38, dampingFraction: 0.84), value: m.open)
        .animation(.spring(response: 0.38, dampingFraction: 0.84), value: m.rows)
        .animation(.easeOut(duration: 0.15), value: m.later)
        .environment(\.colorScheme, .dark)
    }

    private var card: some View {
        let shape = m.attached ? AnyShape(NotchShape(top: 8, bottom: 24)) : AnyShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
        return VStack(alignment: .leading, spacing: 0) {
            if m.attached { Color.clear.frame(height: m.notch.height) }
            VStack(alignment: .leading, spacing: 0) {
                ForEach(m.rows.prefix(Self.most)) { r in
                    if r.id != m.rows.first?.id { Divider().overlay(.white.opacity(0.08)) }
                    CardRow(m: m, r: r)
                }
                if m.rows.count > Self.most {
                    Button { m.window() } label: { Text("\(m.rows.count - Self.most) more").font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary).padding(.vertical, 8) }
                        .buttonStyle(.plain).frame(maxWidth: .infinity)
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 4)
        }
        .frame(width: m.width, alignment: .leading)
        .padding(.horizontal, m.attached ? 8 : 0)
        .background(shape.fill(Color.black)).clipShape(shape)
        .overlay { if !m.attached { RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(.white.opacity(0.12)) } }
        .shadow(color: .black.opacity(0.35), radius: 16, y: 7)
        .contentShape(shape)
        .onHover { m.hovering = $0 }
        .padding(.top, m.attached ? 0 : 8)
        .transition(.asymmetric(insertion: .scale(scale: 0.6, anchor: .top).combined(with: .opacity), removal: .scale(scale: 0.6, anchor: .top).combined(with: .opacity)))
    }
}

private struct CardRow: View {
    @ObservedObject var m: CardModel
    let r: RoutineItem
    @State private var hover = false

    var body: some View {
        VStack(alignment: .trailing, spacing: 8) {
            line
            if m.later == r.id {
                HStack(spacing: 7) { until("In 10 minutes", 10); until("In an hour", 60); until("Tomorrow at 09:00", "tomorrow") }
            }
        }
        .padding(.vertical, 10).contentShape(Rectangle())
        .onHover { hover = $0 }
        .onTapGesture { if r.isRoutine { failed ? m.window() : m.read(r) } }
    }

    private var line: some View {
        HStack(alignment: .center, spacing: 11) {
            Image(systemName: symbol).font(.system(size: 15, weight: .medium)).foregroundStyle(failed ? Color.orange : Color.accentColor).frame(width: 20)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 14.5, weight: .semibold)).lineLimit(r.isRoutine ? 1 : 4).foregroundStyle(.white)
                Text(detail).font(.system(size: 12.5)).foregroundStyle(.white.opacity(0.62)).lineLimit(2)
            }
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 6)
            if r.isRoutine {
                Image(systemName: "chevron.right").font(.system(size: 11, weight: .semibold)).foregroundStyle(.white.opacity(0.4))
                Button { m.act(["do": failed ? "read" : "shown", "id": r.id]) } label: { Image(systemName: "xmark").font(.system(size: 11, weight: .semibold)).padding(5).contentShape(Rectangle()) }
                    .buttonStyle(.plain).foregroundStyle(.white.opacity(hover ? 0.8 : 0.4)).help("Close. The answer stays in the Reminders and Routines window.").accessibilityLabel("Close")
            } else {
                pill("Later", strong: false) { m.later = m.later == r.id ? "" : r.id }
                pill("Done", strong: true) { m.act(["do": "done", "id": r.id]) }
            }
        }
    }

    private var failed: Bool { r.isRoutine && r.answer?.error.isEmpty == false }
    private var symbol: String { failed ? "exclamationmark.triangle.fill" : r.isRoutine ? "sparkle" : "bell.fill" }
    private var title: String { failed ? "\(r.name) did not run" : r.name }
    private var detail: String {
        if r.isRoutine { return r.answer?.firstLine ?? "" }
        return r.late ? "Was due \(r.due)" : r.due.prefix(1).uppercased() + r.due.dropFirst()
    }

    private func until(_ label: String, _ when: Any) -> some View {
        pill(label, strong: false) { m.later = ""; m.act(["do": "later", "id": r.id, "later": when]) }
    }

    /// Drawn here: the system's own buttons go grey in a window that does not have the keyboard, and this one never does.
    private func pill(_ label: String, strong: Bool, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label).font(.system(size: 12.5, weight: .semibold)).lineLimit(1).fixedSize().foregroundStyle(.white)
                .padding(.horizontal, 12).padding(.vertical, 6)
                .background(strong ? Color.accentColor : Color.white.opacity(0.14), in: Capsule()).contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}

/// The first click counts, though the window is not the one in use.
private final class CardHost: NSHostingView<RoutineCardView> {
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
}

final class RoutineCard {
    let card = CardModel()
    var onWindow: () -> Void = {}
    private let model: RoutinesModel
    private let island: NotchIsland
    lazy var taken: () -> [NSRect] = { [unowned self] in Self.others(but: panel) }   // a test says itself what is there
    private let panel: NSPanel
    private var subs = Set<AnyCancellable>()
    private var timer: Timer?
    private var seen = 0.0                      // seconds a quiet card has been up while he was here
    private var rung: Set<String> = []
    private var on: NSScreen?
    var quietFor = 25.0
    var here: () -> Bool = { CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!) < 60 }
    private let size = NSSize(width: 480, height: 460)

    init(model: RoutinesModel, island: NotchIsland) {
        self.model = model; self.island = island
        panel = NSPanel(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false; panel.backgroundColor = .clear; panel.hasShadow = false
        panel.isFloatingPanel = true
        panel.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)   // as the island
        panel.hidesOnDeactivate = false; panel.isReleasedWhenClosed = false
        panel.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none                          // what he is reminded of is his own business
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.appearance = NSAppearance(named: .darkAqua)
        let host = CardHost(rootView: RoutineCardView(m: card))
        host.frame = NSRect(origin: .zero, size: size); host.autoresizingMask = [.width, .height]
        panel.contentView = host
        card.act = { [weak model] in model?.act($0) { said in if !said.isEmpty { log("card: \(said)") } } }
        card.read = { [weak model] in model?.open($0) }
        card.window = { [weak self] in self?.onWindow() }
        model.$list.receive(on: DispatchQueue.main).sink { [weak self] _ in self?.look() }.store(in: &subs)
        island.model.$mode.removeDuplicates().receive(on: DispatchQueue.main).sink { [weak self] _ in self?.look() }.store(in: &subs)
        island.assistant.$phase.removeDuplicates().receive(on: DispatchQueue.main).sink { [weak self] _ in self?.look() }.store(in: &subs)
    }

    /// What there is to show now. An answer waits while a call is recorded or the island is at work; a reminder does not.
    static func rows(_ items: [RoutineItem], quiet: Bool) -> [RoutineItem] {
        items.filter { $0.up > 0 }.sorted { $0.up > $1.up } + (quiet ? [] : items.filter { $0.answer?.isNew == true })
    }

    private func look() {
        let calling = Health.shared.recording() || model.list.call == true  // also one on the laptop
        let rows = Self.rows(model.list.items, quiet: calling || island.assistant.busy)
        guard !rows.isEmpty else { return hide() }
        let calls = Set(rows.filter { $0.up > 0 }.map { "\($0.id) \($0.up)" })
        if !calls.subtracting(rung).isEmpty, Pref.reminderSound, !calling { NSSound(named: "Glass")?.play() }  // never into a call
        rung = calls
        if rows.map(\.id) != card.rows.map(\.id) { seen = 0 }
        if !rows.contains(where: { $0.id == card.later }) { card.later = "" }
        card.rows = rows
        place()
        if !card.open { panel.orderFrontRegardless(); card.open = true }
        if timer == nil { timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.second() } }
    }

    private func hide() {
        timer?.invalidate(); timer = nil; seen = 0; rung = []
        guard card.open else { return }
        card.open = false; card.hovering = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            guard let self, !self.card.open else { return }
            self.panel.orderOut(nil); self.card.rows = []
        }
    }

    /// Quiet ones go after a while, counted only while he is at the Mac: what came while he was away is there when he is back.
    private func second() {
        place()
        let quiet = card.rows.filter { $0.isRoutine }
        guard !quiet.isEmpty, !card.hovering, here() else { return }
        seen += 1
        if seen >= quietFor { seen = 0; quiet.forEach { model.act("shown", $0) } }
    }

    /// Under the camera like the island; while something else of Righthand's hangs there, in a corner below the menu bar.
    private func place() {
        // on the screen he is at when it comes up, and there it stays: it does not run after the pointer
        if !card.open || !NSScreen.screens.contains(where: { $0 == on }) { on = NSScreen.screens.first { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) } ?? NSScreen.main }
        guard let s = on else { return }
        let menuBar = max(s.frame.maxY - s.visibleFrame.maxY, 24)
        var notch = CGSize(width: 0, height: menuBar)
        if s.safeAreaInsets.top > 0, let l = s.auxiliaryTopLeftArea, let r = s.auxiliaryTopRightArea {
            notch = CGSize(width: s.frame.width - l.width - r.width, height: s.safeAreaInsets.top)
        }
        let spot = Self.spot(s.frame, menuBar: menuBar, notch: Pref.assistantStyle == "notch", taken: taken())
        if card.notch != notch { card.notch = notch }
        if card.attached != spot.attached { card.attached = spot.attached }
        if card.width != spot.at.width { card.width = spot.at.width }
        let to = NSRect(x: spot.at.midX - size.width / 2, y: spot.at.maxY - size.height, width: size.width, height: size.height)
        if panel.frame != to { panel.setFrame(to, display: true) }
    }

    static func spot(_ f: NSRect, menuBar: CGFloat, notch: Bool, taken: [NSRect]) -> (at: NSRect, attached: Bool) {
        let tall: CGFloat = 240, top = f.maxY - menuBar
        let middle = NSRect(x: f.midX - 220, y: (notch ? f.maxY : top) - tall, width: 440, height: tall)
        let right = NSRect(x: f.maxX - 12 - 392, y: top - tall, width: 392, height: tall), left = NSRect(x: f.minX + 12, y: top - tall, width: 392, height: tall)
        let free = [middle, right, left].first { r in !taken.contains { $0.intersects(r) } } ?? right
        return (free, notch && free == middle)
    }

    /// Where other things of Righthand's are: the island, the copilot's bar, whatever else floats. Not its icon in the menu bar.
    static func others(but mine: NSWindow) -> [NSRect] {
        NSApp.windows.filter { $0 !== mine && $0.isVisible && !$0.ignoresMouseEvents && $0.frame.height > 40
            && (NSWindow.Level.floating.rawValue...NSWindow.Level.statusBar.rawValue + 2).contains($0.level.rawValue) }
            // the island's window is wider than what shows of it (app/Notch.swift)
            .map { $0 is NSPanel && $0.frame.size == NSSize(width: 760, height: 680) ? $0.frame.insetBy(dx: ($0.frame.width - 656) / 2, dy: 0) : $0.frame }
    }
}
