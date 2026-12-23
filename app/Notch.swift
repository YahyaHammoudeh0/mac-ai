// Righthand's island: a black, notch-shaped panel that grows out of the camera notch (or, in floating style, a dark
// bar under the menu bar). It hosts the meeting copilot (compact status in the notch's "ears", the full copilot
// on hover or when a new suggestion arrives) and the ask-anything assistant.
//
// Vorssaint also draws an island at the notch (window level statusBar+1) and cannot be hidden from outside while
// it runs, so ours sits one level higher and fully covers it while open; when ours closes, Vorssaint's shows again.

import AppKit
import Combine
import SwiftUI

/// Notch silhouette: flush with the top edge, small concave "ears" where it meets the menu bar, rounded bottom.
struct NotchShape: Shape {
    var top: CGFloat
    var bottom: CGFloat
    var animatableData: AnimatablePair<CGFloat, CGFloat> {
        get { .init(top, bottom) }
        set { top = newValue.first; bottom = newValue.second }
    }
    func path(in r: CGRect) -> Path {
        let w = r.width, h = r.height, t = min(top, w / 4), b = min(bottom, (h - t) / 2, (w - 2 * t) / 2)
        var p = Path()
        p.move(to: CGPoint(x: r.minX, y: r.minY))
        p.addQuadCurve(to: CGPoint(x: r.minX + t, y: r.minY + t), control: CGPoint(x: r.minX + t, y: r.minY))
        p.addLine(to: CGPoint(x: r.minX + t, y: r.minY + h - b))
        p.addQuadCurve(to: CGPoint(x: r.minX + t + b, y: r.minY + h), control: CGPoint(x: r.minX + t, y: r.minY + h))
        p.addLine(to: CGPoint(x: r.minX + w - t - b, y: r.minY + h))
        p.addQuadCurve(to: CGPoint(x: r.minX + w - t, y: r.minY + h - b), control: CGPoint(x: r.minX + w - t, y: r.minY + h))
        p.addLine(to: CGPoint(x: r.minX + w - t, y: r.minY + t))
        p.addQuadCurve(to: CGPoint(x: r.minX + w, y: r.minY), control: CGPoint(x: r.minX + w - t, y: r.minY))
        p.closeSubpath()
        return p
    }
}

final class IslandModel: ObservableObject {
    enum Mode { case hidden, meeting, assistant }
    @Published var mode = Mode.hidden
    @Published var expanded = false        // meeting: showing the full copilot (hover or a new suggestion)
    @Published var attached = true         // grows out of the notch; false = floating bar under the menu bar
    @Published var notch = CGSize(width: 185, height: 32)
    @Published var hovering = false
}

private let EAR: CGFloat = 8            // concave top corners
private let SIDE: CGFloat = 86          // width of each "ear" beside the notch in compact meeting mode

struct IslandView: View {
    @ObservedObject var m: IslandModel
    @ObservedObject var live: LiveModel
    @ObservedObject var assistant: AssistantModel
    let onDetails: () -> Void
    let onHideMeeting: () -> Void
    let onFocus: () -> Void

    private var active: Bool { live.state?.active == true }
    private var newest: Suggestion? {
        let all = live.state?.suggestions ?? []
        return all.max { $0.at < $1.at }
    }
    private func clock(_ s: Int) -> String { String(format: "%d:%02d", s / 60, s % 60) }

    private var wide: CGFloat { 640 }
    private var compactWidth: CGFloat { m.notch.width + 2 * SIDE }
    /// Small form: the meeting status in the notch's ears, or the strip shown while the assistant is acting.
    private var compact: Bool {
        m.mode == .meeting ? !m.expanded : m.mode == .assistant && assistant.acting && assistant.pending == nil
    }
    private var innerWidth: CGFloat { compact ? max(compactWidth, 330) : wide }

    var body: some View {
        VStack(spacing: 0) {
            island
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .animation(.spring(response: 0.38, dampingFraction: 0.84), value: m.mode)
        .animation(.spring(response: 0.38, dampingFraction: 0.84), value: m.expanded)
        .animation(.spring(response: 0.38, dampingFraction: 0.84), value: compact)
    }

    @ViewBuilder private var island: some View {
        if m.mode != .hidden {
            let shape = m.attached
                ? AnyShape(NotchShape(top: EAR, bottom: compact ? 12 : 26))
                : AnyShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
            VStack(alignment: .leading, spacing: 0) {
                if m.attached { ears.frame(height: m.notch.height) }
                content
            }
            .frame(width: innerWidth, alignment: .leading)
            .padding(.horizontal, m.attached ? EAR : 0)
            .padding(.top, m.attached ? 0 : 6)
            .background(shape.fill(Color.black))
            .clipShape(shape)
            .overlay { if !m.attached { RoundedRectangle(cornerRadius: 24, style: .continuous).strokeBorder(.white.opacity(0.1)) } }
            .shadow(color: .black.opacity(compact ? 0 : 0.35), radius: 18, y: 8)
            .contentShape(shape)
            .onHover { h in m.hovering = h }
            .padding(.top, m.attached ? 0 : 8)
            .transition(.asymmetric(insertion: .scale(scale: 0.6, anchor: .top).combined(with: .opacity),
                                    removal: .scale(scale: 0.6, anchor: .top).combined(with: .opacity)))
        }
    }

    /// The strip beside the camera: status on the left, the newest suggestion type on the right.
    private var ears: some View {
        HStack(spacing: 0) {
            HStack(spacing: 6) {
                if m.mode == .assistant {
                    Image(systemName: "sparkle")
                        .symbolEffect(.pulse, isActive: assistant.busy)
                        .foregroundStyle(Color.accentColor)
                    Text("Righthand").lineLimit(1).fixedSize().foregroundStyle(.white.opacity(0.85))
                } else {
                    Circle().fill(active ? Color.red : Color.gray).frame(width: 7, height: 7)
                    Text(active ? clock(live.state?.elapsed ?? 0) : "Copilot").monospacedDigit().foregroundStyle(.white.opacity(0.85))
                }
            }
            .frame(width: SIDE - 6, alignment: .leading).padding(.leading, 8)
            Spacer(minLength: m.notch.width - 4)
            HStack(spacing: 5) {
                if m.mode == .assistant {
                    if assistant.phase == .listening { Image(systemName: "waveform").symbolEffect(.variableColor.iterative).foregroundStyle(Color.accentColor) }
                    else if assistant.busy { ProgressView().controlSize(.mini) }
                } else if live.state?.thinking == true {
                    ProgressView().controlSize(.mini)
                } else if let s = newest {
                    let st = suggestionStyle(s.kind)
                    Text(st.label.uppercased()).foregroundStyle(st.tint).brightness(0.25)
                } else {
                    Image(systemName: "waveform").foregroundStyle(.white.opacity(0.6))
                }
            }
            .frame(width: SIDE - 6, alignment: .trailing).padding(.trailing, 8)
        }
        .font(.system(size: 12, weight: .semibold))
    }

    @ViewBuilder private var content: some View {
        switch m.mode {
        case .assistant where compact:
            ActingView(m: assistant, width: innerWidth)
                .transition(.opacity)
        case .assistant:
            AssistantView(m: assistant, width: wide)
                .transition(.opacity)
        case .meeting where m.expanded:
            BarView(model: live, width: wide, onHeight: { _ in }, onDetails: onDetails, onHide: onHideMeeting, onFocusAsk: onFocus)
                .transition(.opacity)
        case .meeting:
            Color.clear.frame(width: innerWidth, height: m.attached ? 0 : 30)
        case .hidden:
            EmptyView()
        }
    }
}

private final class IslandPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    /// Esc, before any view has it (the text field would only give up the keyboard, and it took a second Esc to
    /// close). Returns whether it was used.
    var onEsc: () -> Bool = { false }
    override func sendEvent(_ e: NSEvent) {
        if e.type == .keyDown, e.keyCode == 53, onEsc() { return }
        super.sendEvent(e)
    }
}

final class NotchIsland: NSObject {
    let model = IslandModel()
    private let panel: IslandPanel
    private let live: LiveModel
    let assistant: AssistantModel
    private var meetingOn = false
    private var subs = Set<AnyCancellable>()
    private var collapse: DispatchWorkItem?
    private let size = NSSize(width: 760, height: 680)

    init(live: LiveModel, assistant: AssistantModel, onDetails: @escaping () -> Void, onHideMeeting: @escaping () -> Void) {
        self.live = live; self.assistant = assistant
        panel = IslandPanel(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        super.init()
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.isFloatingPanel = true
        panel.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)  // above Vorssaint's island
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.becomesKeyOnlyIfNeeded = false
        panel.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none  // never in screen sharing or screenshots
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.appearance = NSAppearance(named: .darkAqua)
        let view = IslandView(m: model, live: live, assistant: assistant, onDetails: onDetails, onHideMeeting: onHideMeeting,
                              onFocus: { [weak self] in self?.panel.makeKey() })
        let host = NSHostingView(rootView: view)
        host.frame = NSRect(origin: .zero, size: size)
        host.autoresizingMask = [.width, .height]
        panel.contentView = host

        panel.onEsc = { [weak self] in
            guard let self, self.model.mode == .assistant, self.assistant.pending == nil else { return false }  // on an Allow card, Esc is its No
            if self.assistant.busy { self.assistant.stop() } else { self.closeAssistant() }
            return true
        }

        // Meeting: peek open when a new suggestion arrives, stay open while hovered.
        live.$state.map { $0?.suggestions?.map(\.at).max() }.removeDuplicates().dropFirst()
            .receive(on: DispatchQueue.main)
            .sink { [weak self] at in if at != nil { self?.peek() } }.store(in: &subs)
        model.$hovering.removeDuplicates().receive(on: DispatchQueue.main).sink { [weak self] h in
            guard let self, self.model.mode == .meeting else { return }
            if h { self.collapse?.cancel(); self.model.expanded = true } else { self.scheduleCollapse(after: 0.6) }
        }.store(in: &subs)
        NotificationCenter.default.addObserver(forName: NSWindow.didResignKeyNotification, object: panel, queue: .main) { [weak self] _ in
            guard let self, self.model.mode == .assistant else { return }
            let a = self.assistant
            if a.asked.isEmpty, !a.busy, a.question.isEmpty { self.closeAssistant() }  // clicked away before asking
        }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            if self?.model.mode != .hidden { self?.place(meeting: self?.model.mode == .meeting) }
        }
    }

    var isVisible: Bool { panel.isVisible && model.mode != .hidden }
    var meetingVisible: Bool { meetingOn }
    var assistantOpen: Bool { model.mode == .assistant }
    var assistantKey: Bool { model.mode == .assistant && panel.isKeyWindow }

    /// The notch screen for the meeting copilot; the screen under the pointer for the assistant.
    private func screen(meeting: Bool) -> NSScreen? {
        if meeting { return NSScreen.screens.first { $0.safeAreaInsets.top > 0 } ?? NSScreen.main }
        return NSScreen.screens.first { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) } ?? NSScreen.main
    }

    private func place(meeting: Bool) {
        guard let s = screen(meeting: meeting) else { return }
        let style = meeting ? Pref.copilotStyle : Pref.assistantStyle
        let menuBar = max(s.frame.maxY - s.visibleFrame.maxY, 24)
        if s.safeAreaInsets.top > 0, let l = s.auxiliaryTopLeftArea, let r = s.auxiliaryTopRightArea {
            model.notch = CGSize(width: s.frame.width - l.width - r.width, height: s.safeAreaInsets.top)
        } else {
            model.notch = CGSize(width: 0, height: menuBar)
        }
        model.attached = style == "notch"
        let top = model.attached ? s.frame.maxY : s.frame.maxY - menuBar
        panel.setFrame(NSRect(x: s.frame.midX - size.width / 2, y: top - size.height, width: size.width, height: size.height), display: true)
    }

    // MARK: meeting copilot

    func showMeeting() {
        meetingOn = true
        guard model.mode != .assistant else { return }
        place(meeting: true)
        panel.orderFrontRegardless()
        model.mode = .meeting
        peek()
    }

    func hideMeeting() {
        meetingOn = false
        guard model.mode == .meeting else { return }
        hideAll()
    }

    private func peek() {
        guard model.mode == .meeting else { return }
        model.expanded = true
        scheduleCollapse(after: 9)
    }

    private func scheduleCollapse(after s: Double) {
        collapse?.cancel()
        let w = DispatchWorkItem { [weak self] in
            guard let self, !self.model.hovering, !self.panel.isKeyWindow else { return }
            self.model.expanded = false
        }
        collapse = w
        DispatchQueue.main.asyncAfter(deadline: .now() + s, execute: w)
    }

    // MARK: assistant

    func openAssistant(listening: Bool = false) {
        if model.mode != .assistant {
            assistant.begin()
            place(meeting: false)
            panel.orderFrontRegardless()
            model.mode = .assistant
        }
        if listening { assistant.interrupt(); assistant.phase = .listening }
        assistant.acting = false  // summoned while it works: the text box comes back, to say what to do differently
        panel.makeKey()
    }

    /// A question for him comes up while he is typing elsewhere: shown, without taking the keyboard from him.
    func showCard() {
        guard model.mode == .assistant else { return openAssistant() }
        assistant.acting = false
        panel.orderFrontRegardless()
    }

    var onClose: (() -> Void)?

    func closeAssistant() {
        guard model.mode == .assistant else { return }
        onClose?()
        assistant.stop()
        if meetingOn {
            place(meeting: true)
            model.mode = .meeting
            model.expanded = false
            panel.orderOut(nil); panel.orderFrontRegardless()  // give the keyboard back to his app
        } else {
            hideAll()
        }
    }

    /// Hand the keyboard back to his apps (before an action types or clicks), keeping the island on screen.
    @discardableResult func yieldKey() -> Bool {
        guard panel.isKeyWindow else { return false }
        panel.orderOut(nil); panel.orderFrontRegardless()
        return true
    }

    /// The summon gesture. While it is working, summoning brings the text box back (to steer it) instead of closing.
    func toggleAssistant() {
        if model.mode == .assistant, !(assistant.phase == .working && assistant.acting) { closeAssistant() } else { openAssistant() }
    }

    private func hideAll() {
        yieldKey()  // at once: what he types while the island shrinks away belongs in his app
        model.mode = .hidden
        model.expanded = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [weak self] in
            if self?.model.mode == .hidden { self?.panel.orderOut(nil) }
        }
    }

    /// Paste the answer into the app he summoned the assistant from.
    func insert(_ text: String, paste: @escaping (String) -> Void) {
        let target = assistant.target
        closeAssistant()
        if let target, NSWorkspace.shared.frontmostApplication != target { target.activate() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) { paste(text) }
    }
}
