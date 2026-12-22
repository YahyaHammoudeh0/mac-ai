// The copilot bar: a wide strip under the camera that shows what to say next in large text.
// No scrolling and no pile of cards: only the newest suggestions are shown, the best one big, the others beside it.
// Like the details panel it is hidden from screen sharing.

import AppKit
import Combine
import SwiftUI

private struct HeightKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

struct BarView: View {
    @ObservedObject var model: LiveModel
    let width: CGFloat
    var onHeight: (CGFloat) -> Void
    var onDetails: () -> Void
    var onHide: () -> Void
    var onFocusAsk: () -> Void

    @AppStorage("barTextSize") private var textSize = 21.0
    @State private var chosen: String?      // id of a suggestion the user tapped to enlarge
    @State private var askOpen = false
    @State private var flash = false
    @State private var hover = false
    @FocusState private var askFocused: Bool

    private var active: Bool { model.state?.active == true }
    /// Only the newest round of suggestions; older rounds live in the details panel.
    private var batch: [Suggestion] {
        let all = model.state?.suggestions ?? []
        guard let newest = all.map(\.at).max() else { return [] }
        return all.filter { newest - $0.at < 4 }
    }
    private var primary: Suggestion? {
        batch.first { $0.id == chosen } ?? batch.first { $0.kind == "answer" } ?? batch.first
    }
    private var others: [Suggestion] { Array(batch.filter { $0.id != primary?.id }.prefix(2)) }
    private var lastHeard: Caption? { (model.state?.captions ?? []).last { $0.who != "Me" } }
    private var answerText: String? {
        if model.asking {
            let partial = model.state?.answer?.partial == true ? (model.state?.answer?.a ?? "") : ""
            return partial.isEmpty ? "Thinking…" : partial
        }
        return model.answer
    }
    private func clock(_ s: Int) -> String { String(format: "%d:%02d", s / 60, s % 60) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            if askOpen { askField }
            if let answer = answerText {
                block(label: "Answer", tint: .accentColor, text: answer, size: textSize, lines: 9)
            } else if let p = primary {
                let st = suggestionStyle(p.kind)
                block(label: st.label, tint: st.tint, text: p.text, size: textSize, lines: 7)
                    .id(p.id).transition(.opacity)
                if !others.isEmpty {
                    HStack(alignment: .top, spacing: 14) {
                        ForEach(others) { s in
                            let ss = suggestionStyle(s.kind)
                            block(label: ss.label, tint: ss.tint, text: s.text, size: (textSize * 0.72).rounded(), lines: 3)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .contentShape(Rectangle())
                                .onTapGesture { withAnimation(.easeInOut(duration: 0.2)) { chosen = s.id } }
                                .help("Click to enlarge")
                        }
                    }
                    .padding(.top, 2)
                }
            } else {
                Text(active ? "Listening. What to say next will appear here." : "No meeting in progress.")
                    .font(.system(size: 15)).foregroundStyle(.secondary)
            }
            if let c = lastHeard, answerText == nil {
                (Text(c.who == "Others" ? "They said  " : "\(c.who):  ").fontWeight(.semibold) + Text(c.text))
                    .font(.system(size: 12.5)).foregroundStyle(.secondary).lineLimit(1).truncationMode(.head)
            }
        }
        .padding(.horizontal, 20).padding(.top, 10).padding(.bottom, 12)
        .frame(width: width, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .background(Color.black.opacity(0.5))  // keeps white text readable over bright windows
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous)
            .strokeBorder(Color.accentColor.opacity(flash ? 0.9 : 0), lineWidth: 2))
        .background(GeometryReader { g in Color.clear.preference(key: HeightKey.self, value: g.size.height) })
        .onPreferenceChange(HeightKey.self) { onHeight($0) }
        .onHover { hover = $0 }
        .onChange(of: batch.first?.id) { _, _ in
            chosen = nil
            flash = true
            withAnimation(.easeOut(duration: 1.2)) { flash = false }
        }
        .animation(.easeInOut(duration: 0.25), value: primary?.id)
        .environment(\.colorScheme, .dark)
    }

    private func block(label: String, tint: Color, text: String, size: Double, lines: Int) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(label.uppercased())
                .font(.system(size: max(10, size * 0.5), weight: .bold)).foregroundStyle(tint).brightness(0.25)
                .frame(minWidth: size * 2.2, alignment: .leading)
            Text(text)
                .font(.system(size: size, weight: size >= 18 ? .medium : .regular))
                .lineSpacing(size * 0.16).lineLimit(lines).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var header: some View {
        HStack(spacing: 8) {
            Circle().fill(active ? Color.red : Color.secondary).frame(width: 8, height: 8)
            Text(active ? "\(model.state?.app ?? "Meeting") · \(clock(model.state?.elapsed ?? 0))" : "Copilot")
                .font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary).monospacedDigit()
            if model.state?.thinking == true {
                ProgressView().controlSize(.mini)
                Text((model.state?.status ?? "").isEmpty ? "Thinking" : model.state?.status ?? "")
                    .font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
            Group {
                if answerText != nil && !model.asking {
                    button("xmark.circle", "Back to suggestions") { model.answer = nil }
                }
                button("text.bubble", "Ask about this meeting") {
                    askOpen.toggle()
                    if askOpen { onFocusAsk(); DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { askFocused = true } }
                }
                button("arrow.clockwise", "New suggestions", action: model.refresh)
                button("list.bullet.rectangle", "Everything so far, and your GitHub list", action: onDetails)
                button("chevron.up", "Hide the bar", action: onHide)
            }
            .opacity(hover || askOpen ? 1 : 0.35)
        }
    }

    private func button(_ symbol: String, _ help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Image(systemName: symbol).font(.system(size: 13)) }
            .buttonStyle(.borderless).foregroundStyle(.secondary).help(help)
    }

    private var askField: some View {
        HStack(spacing: 8) {
            TextField("Ask about this meeting, e.g. “what did they say about pricing?”", text: $model.question)
                .textFieldStyle(.plain).font(.system(size: 16)).focused($askFocused)
                .onSubmit { model.ask(); askOpen = false }
            Button { model.ask(); askOpen = false } label: { Image(systemName: "arrow.up.circle.fill").font(.system(size: 20)) }
                .buttonStyle(.borderless)
                .disabled(model.asking || model.question.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

private final class BarPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}

final class CopilotBar: NSObject {
    private let panel: BarPanel
    private let width: CGFloat
    private var height: CGFloat = 60
    private var moving = false
    var isVisible: Bool { panel.isVisible }

    init(model: LiveModel, onDetails: @escaping () -> Void, onHide: @escaping () -> Void) {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        width = min(max(screen.width * 0.52, 700), 980)
        panel = BarPanel(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                         styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        super.init()
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = true
        panel.isReleasedWhenClosed = false
        panel.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none  // invisible to screen sharing and screenshots
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.appearance = NSAppearance(named: .darkAqua)

        let view = BarView(model: model, width: width, onHeight: { [weak self] h in self?.fit(h) },
                           onDetails: onDetails, onHide: onHide, onFocusAsk: { [weak self] in self?.panel.makeKey() })
        let fx = vibrantHost(view, material: .hudWindow) as! NSVisualEffectView
        let r: CGFloat = 18
        fx.maskImage = NSImage(size: NSSize(width: r * 2 + 1, height: r * 2 + 1), flipped: false) { rect in
            NSBezierPath(roundedRect: rect, xRadius: r, yRadius: r).fill(); return true
        }
        fx.maskImage?.capInsets = NSEdgeInsets(top: r, left: r, bottom: r, right: r)
        fx.maskImage?.resizingMode = .stretch
        panel.contentView = fx
        NotificationCenter.default.addObserver(self, selector: #selector(moved), name: NSWindow.didMoveNotification, object: panel)
    }

    /// Top edge and horizontal centre: just under the camera by default, or wherever the user dragged it.
    private var anchor: NSPoint {
        let d = UserDefaults.standard
        if d.object(forKey: "barMidX") != nil, d.object(forKey: "barTop") != nil {
            let p = NSPoint(x: d.double(forKey: "barMidX"), y: d.double(forKey: "barTop"))
            if NSScreen.screens.contains(where: { $0.frame.insetBy(dx: -20, dy: -20).contains(p) }) { return p }
        }
        let f = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        return NSPoint(x: f.midX, y: f.maxY - 6)
    }

    private func place() {
        let a = anchor
        moving = true
        panel.setFrame(NSRect(x: a.x - width / 2, y: a.y - height, width: width, height: height), display: true, animate: false)
        moving = false
    }

    private func fit(_ h: CGFloat) {
        guard h > 20, abs(h - height) > 0.5 else { return }
        height = h
        place()
    }

    @objc private func moved() {
        guard !moving else { return }  // only remember moves the user made
        UserDefaults.standard.set(Double(panel.frame.midX), forKey: "barMidX")
        UserDefaults.standard.set(Double(panel.frame.maxY), forKey: "barTop")
    }

    func show() { place(); panel.orderFrontRegardless() }
    func hide() { panel.orderOut(nil) }
    func resetPosition() {
        UserDefaults.standard.removeObject(forKey: "barMidX"); UserDefaults.standard.removeObject(forKey: "barTop"); place()
    }
}
