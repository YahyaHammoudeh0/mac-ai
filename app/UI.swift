// Native-looking UI for Righthand: copilot panel, dictation HUD, main menu. (Settings are in Settings.swift.)
// System materials, colors and SF Symbols only, so everything follows light/dark mode and the accent color.

import AppKit
import AVFoundation
import SwiftUI

// MARK: - Shared window helpers

/// Vibrant window background (like Control Center / Spotlight) hosting a SwiftUI view.
func vibrantHost<V: View>(_ view: V, material: NSVisualEffectView.Material) -> NSView {
    let fx = NSVisualEffectView()
    fx.material = material
    fx.blendingMode = .behindWindow
    fx.state = .active
    let host = NSHostingView(rootView: view)
    host.translatesAutoresizingMaskIntoConstraints = false
    fx.addSubview(host)
    NSLayoutConstraint.activate([
        host.leadingAnchor.constraint(equalTo: fx.leadingAnchor), host.trailingAnchor.constraint(equalTo: fx.trailingAnchor),
        host.topAnchor.constraint(equalTo: fx.topAnchor), host.bottomAnchor.constraint(equalTo: fx.bottomAnchor),
    ])
    return fx
}

/// Bold, italics and code as such, in text that is complete. Text with a link in it is left as it was written: a link
/// must show where it leads.
func inlineMarkdown(_ s: String) -> AttributedString {
    if s.contains("](") { return AttributedString(s) }
    return (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(s)
}

/// Set RIGHTHAND_SHOW_IN_CAPTURE=1 to let screenshots see the copilot (for testing); normally it is hidden from sharing.
let SHOW_IN_CAPTURE = ProcessInfo.processInfo.environment["RIGHTHAND_SHOW_IN_CAPTURE"] == "1"

// MARK: - Copilot panel

struct SuggestionStyle { let label: String; let symbol: String; let tint: Color }

func suggestionStyle(_ kind: String) -> SuggestionStyle {
    switch kind {
    case "answer": return .init(label: "Say", symbol: "text.bubble.fill", tint: .blue)
    case "ask": return .init(label: "Ask", symbol: "questionmark.bubble.fill", tint: .purple)
    case "point": return .init(label: "Raise", symbol: "lightbulb.fill", tint: .yellow)
    case "risk": return .init(label: "Check", symbol: "exclamationmark.triangle.fill", tint: .orange)
    case "ref": return .init(label: "GitHub", symbol: "arrow.triangle.pull", tint: .green)
    default: return .init(label: "Note", symbol: "note.text", tint: .secondary)
    }
}

struct SuggestionRow: View {
    let s: Suggestion
    @State private var hover = false

    var body: some View {
        let st = suggestionStyle(s.kind)
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: st.symbol).foregroundStyle(st.tint).font(.system(size: 15)).frame(width: 18).padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                Text(st.label).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                Text(s.text).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
            Button {
                NSPasteboard.general.clearContents(); NSPasteboard.general.setString(s.text, forType: .string)
            } label: { Image(systemName: "doc.on.doc") }
                .buttonStyle(.borderless).foregroundStyle(.secondary).help("Copy").opacity(hover ? 1 : 0)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .onHover { hover = $0 }
    }
}

/// "Your GitHub" brief fetched when the meeting starts: collapsed by default, one line per PR or issue.
struct BriefView: View {
    let text: String
    @AppStorage("briefExpanded") private var expanded = false

    struct Item: Identifiable { let title: String; var status = ""; var id: String { title } }
    struct Group: Identifiable { let title: String; var items: [Item] = []; var id: String { title } }
    /// The brief is plain text: "Group:" lines, "- item" lines, and indented status lines under an item.
    var groups: [Group] {
        var out: [Group] = []
        for line in text.split(separator: "\n").map(String.init) {
            if line.hasPrefix("- ") {
                guard !out.isEmpty, line != "- none" else { continue }
                out[out.count - 1].items.append(Item(title: short(String(line.dropFirst(2)))))
            } else if line.hasPrefix("  ") {
                guard let g = out.indices.last, let i = out[g].items.indices.last, out[g].items[i].status.isEmpty else { continue }
                out[g].items[i].status = line.trimmingCharacters(in: .whitespaces)
                    .replacingOccurrences(of: "pull request, ", with: "").replacingOccurrences(of: "issue, ", with: "")
                    .replacingOccurrences(of: "mergeable mergeable", with: "mergeable")
            } else {
                out.append(Group(title: line.components(separatedBy: " (").first!.replacingOccurrences(of: ":", with: "")))
            }
        }
        return out
    }

    /// "owner/repo#12 Title · updated 2026-12-05" -> "repo#12 Title"
    func short(_ item: String) -> String {
        let line = item.components(separatedBy: " · updated").first ?? item
        guard let hash = line.firstIndex(of: "#"), let slash = line[..<hash].lastIndex(of: "/") else { return line }
        return String(line[line.index(after: slash)...])
    }

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(groups) { g in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(g.title).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        if g.items.isEmpty { Text("None").font(.callout).foregroundStyle(.tertiary) }
                        ForEach(g.items) { item in
                            VStack(alignment: .leading, spacing: 0) {
                                Text(item.title).font(.callout).lineLimit(2).textSelection(.enabled)
                                if !item.status.isEmpty {
                                    Text(item.status).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                }
                            }
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 6)
        } label: {
            Label("Your GitHub", systemImage: "arrow.triangle.pull").font(.subheadline.weight(.semibold))
        }
        .padding(10)
        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

struct CopilotView: View {
    @ObservedObject var model: LiveModel

    var active: Bool { model.state?.active == true }
    var suggestions: [Suggestion] { model.state?.suggestions ?? [] }
    var captions: [Caption] { Array((model.state?.captions ?? []).suffix(5)) }
    func clock(_ s: Int) -> String { String(format: "%d:%02d", s / 60, s % 60) }

    var body: some View {
        VStack(spacing: 0) {
            header.padding(.horizontal, 14).padding(.bottom, 10)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    if let brief = model.state?.brief, !brief.isEmpty { BriefView(text: brief) }
                    if suggestions.isEmpty {
                        ContentUnavailableView {
                            Label(active ? "Listening" : "No Meeting", systemImage: active ? "waveform" : "moon.zzz")
                        } description: {
                            Text(active ? "Suggestions appear as the conversation develops." : "The copilot starts when a call begins.")
                        }
                        .padding(.top, 20)
                    }
                    ForEach(suggestions) { SuggestionRow(s: $0) }
                }
                .padding(12)
            }
            .frame(maxHeight: .infinity)
            if model.asking || model.answer != nil { answer }
            Divider()
            askBar.padding(12)
            if !captions.isEmpty {
                Divider()
                transcript.padding(.horizontal, 14).padding(.vertical, 10)
            }
        }
        .frame(minWidth: 320, minHeight: 380)
    }

    var header: some View {
        HStack(spacing: 10) {
            Image(systemName: active ? "record.circle.fill" : "record.circle")
                .font(.title2).foregroundStyle(active ? Color.red : Color.secondary)
                .symbolEffect(.pulse, isActive: active)
            VStack(alignment: .leading, spacing: 1) {
                Text(active ? (model.state?.app ?? "Meeting") : "Not Recording").font(.headline)
                Text(active ? "Recording · \(clock(model.state?.elapsed ?? 0))" : "Copilot")
                    .font(.subheadline).foregroundStyle(.secondary).monospacedDigit()
            }
            Spacer()
            if model.state?.thinking == true {
                if let status = model.state?.status, !status.isEmpty {
                    Text(status).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                }
                ProgressView().controlSize(.small)
            }
            Button(action: model.refresh) { Image(systemName: "arrow.clockwise") }
                .buttonStyle(.borderless).help("Refresh suggestions").disabled(!active)
        }
    }

    var answer: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label("Answer", systemImage: "sparkles").font(.subheadline.weight(.semibold)).foregroundStyle(.secondary)
                Spacer()
                if !model.asking {
                    Button { model.answer = nil } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.borderless).foregroundStyle(.secondary).help("Dismiss")
                }
            }
            if model.asking {
                // The answer streams in: show what has been written so far.
                let partial = model.state?.answer?.partial == true ? (model.state?.answer?.a ?? "") : ""
                if partial.isEmpty {
                    HStack(spacing: 6) { ProgressView().controlSize(.small); Text("Thinking…").foregroundStyle(.secondary) }
                } else {
                    ScrollView {
                        Text(partial).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 150)
                }
            } else {
                ScrollView {
                    Text(model.answer ?? "").textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 150)
            }
        }
        .padding(10)
        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .padding(.horizontal, 12).padding(.bottom, 10)
    }

    var askBar: some View {
        HStack(spacing: 8) {
            TextField("Ask about this meeting", text: $model.question)
                .textFieldStyle(.roundedBorder).controlSize(.large)
                .onSubmit(model.ask).disabled(model.asking)
            Button(action: model.ask) { Image(systemName: "arrow.up.circle.fill").font(.title2) }
                .buttonStyle(.borderless)
                .disabled(model.asking || model.question.trimmingCharacters(in: .whitespaces).isEmpty)
                .help("Ask")
        }
    }

    var transcript: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Live Transcript").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            ForEach(captions) { c in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(c.who == "Me" ? "You" : c.who == "Others" ? "Them" : String(c.who.prefix { $0 != " " })).font(.caption.weight(.semibold))
                        .foregroundStyle(c.who == "Me" ? Color.accentColor : Color.secondary).lineLimit(1)
                        .frame(minWidth: 34, maxWidth: 80, alignment: .leading).fixedSize()
                    Text(c.text).font(.callout).lineLimit(2)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

final class CopilotPanel: NSPanel {
    override var canBecomeKey: Bool { true }

    static func make(model: LiveModel) -> CopilotPanel {
        let p = CopilotPanel(contentRect: NSRect(x: 0, y: 0, width: 360, height: 540),
                             styleMask: [.titled, .closable, .resizable, .nonactivatingPanel, .fullSizeContentView],
                             backing: .buffered, defer: false)
        p.title = "Copilot"
        p.titleVisibility = .hidden
        p.titlebarAppearsTransparent = true
        p.isMovableByWindowBackground = true
        p.isFloatingPanel = true
        p.level = .floating
        p.hidesOnDeactivate = false
        p.isReleasedWhenClosed = false
        p.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none  // invisible to screen sharing and screenshots
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.standardWindowButton(.miniaturizeButton)?.isHidden = true
        p.standardWindowButton(.zoomButton)?.isHidden = true
        p.contentView = vibrantHost(CopilotView(model: model), material: .sidebar)
        if let screen = NSScreen.main?.visibleFrame {
            p.setFrameOrigin(NSPoint(x: screen.maxX - 376, y: screen.maxY - 556))
        }
        p.setFrameAutosaveName("RighthandCopilot")
        return p
    }
}

// MARK: - Dictation HUD

final class HUDModel: ObservableObject {
    enum Phase: Equatable {
        case listening, transcribing
        case blocked        // it heard you but macOS will not let it type
        case kept           // you went elsewhere while speaking: the words are kept, one click copies them
        case offer(String)  // the same for something else: a click does what it says
        case said(String)   // a few words that go by themselves
    }
    @Published var phase = Phase.listening
    var onClick: () -> Void = {}
}

struct HUDView: View {
    @ObservedObject var m: HUDModel
    var body: some View {
        if m.phase == .blocked {
            Button { openPrivacyPane("Privacy_Accessibility") } label: {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill").font(.system(size: 14, weight: .semibold)).foregroundStyle(.orange)
                    Text("Righthand needs Accessibility to type. Your words are copied: click here to allow it, then paste.")
                        .font(.system(size: 12.5, weight: .medium)).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 16).frame(maxWidth: .infinity, maxHeight: .infinity).contentShape(Rectangle())
            }.buttonStyle(.plain)
        } else if m.phase == .kept {
            Button { m.onClick() } label: {
                HStack(spacing: 8) {
                    Image(systemName: "text.quote").font(.system(size: 14, weight: .semibold)).foregroundStyle(Color.accentColor)
                    Text("You moved on, so the rest was not typed. Click to copy all of it.").font(.system(size: 12.5, weight: .medium))
                }
                .padding(.horizontal, 16).frame(maxWidth: .infinity, maxHeight: .infinity).contentShape(Rectangle())
            }.buttonStyle(.plain)
        } else if case .offer(let words) = m.phase {
            Button { m.onClick() } label: {
                HStack(spacing: 8) {
                    Image(systemName: "character.cursor.ibeam").font(.system(size: 14, weight: .semibold)).foregroundStyle(Color.accentColor)
                    Text(words).font(.system(size: 12.5, weight: .medium)).lineLimit(1).truncationMode(.middle)
                }
                .padding(.horizontal, 16).frame(maxWidth: .infinity, maxHeight: .infinity).contentShape(Rectangle())
            }.buttonStyle(.plain)
        } else if case .said(let words) = m.phase {
            Text(words).font(.system(size: 13, weight: .medium)).padding(.horizontal, 16).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else { status }
    }

    var status: some View {
        HStack(spacing: 8) {
            Image(systemName: m.phase == .listening ? "waveform" : "text.bubble")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(m.phase == .listening ? Color.accentColor : Color.secondary)
                .symbolEffect(.variableColor.iterative, isActive: m.phase == .listening)
            Text(m.phase == .listening ? "Listening" : "Transcribing").font(.system(size: 13, weight: .medium))
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

final class DictationHUD {
    let model = HUDModel()
    private lazy var panel: NSPanel = {
        let size = NSSize(width: 150, height: 38)
        let p = NSPanel(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = true
        p.level = .statusBar
        p.sharingType = SHOW_IN_CAPTURE ? .readOnly : .none  // it shows words he has dictated
        p.ignoresMouseEvents = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let fx = vibrantHost(HUDView(m: model), material: .hudWindow) as! NSVisualEffectView
        let r = size.height / 2
        fx.maskImage = NSImage(size: NSSize(width: r * 2 + 1, height: r * 2), flipped: false) { rect in
            NSBezierPath(roundedRect: rect, xRadius: r, yRadius: r).fill(); return true
        }
        fx.maskImage?.capInsets = NSEdgeInsets(top: r, left: r, bottom: r, right: r)
        fx.maskImage?.resizingMode = .stretch
        p.contentView = fx
        return p
    }()

    private var shown = 0

    func show(_ phase: HUDModel.Phase, onClick: @escaping () -> Void = {}) {
        model.phase = phase; model.onClick = onClick
        shown += 1
        let size: NSSize, seconds: Double?, clickable: Bool
        switch phase {
        case .blocked: (size, seconds, clickable) = (NSSize(width: 400, height: 52), 10, true)
        case .kept: (size, seconds, clickable) = (NSSize(width: 470, height: 38), 10, true)
        case .offer(let words): (size, seconds, clickable) = (NSSize(width: min(620, 64 + 7.0 * Double(words.count)), height: 38), 10, true)
        case .said(let words): (size, seconds, clickable) = (NSSize(width: max(150, 40 + 7.4 * Double(words.count)), height: 38), 2.5, false)
        default: (size, seconds, clickable) = (NSSize(width: 150, height: 38), nil, false)
        }
        panel.setContentSize(size)
        panel.ignoresMouseEvents = !clickable
        if let seconds {  // stays long enough to read, and goes by itself
            let this = shown
            DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { [weak self] in if self?.shown == this { self?.hide() } }
        }
        let screen = NSScreen.screens.first { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) } ?? NSScreen.main
        if let f = screen?.visibleFrame {
            panel.setFrameOrigin(NSPoint(x: f.midX - panel.frame.width / 2, y: f.minY + 72))
        }
        panel.orderFrontRegardless()
    }

    func hide() { shown += 1; panel.orderOut(nil) }
}

// MARK: - Main menu (gives text fields Cut/Copy/Paste/Undo and ⌘W, as in any Mac app)

func installMainMenu(settingsTarget: AnyObject, settingsAction: Selector) {
    let main = NSMenu()

    let appItem = NSMenuItem(); main.addItem(appItem)
    let app = NSMenu()
    app.addItem(withTitle: "About Righthand", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
    app.addItem(.separator())
    let s = app.addItem(withTitle: "Settings…", action: settingsAction, keyEquivalent: ","); s.target = settingsTarget
    app.addItem(.separator())
    app.addItem(withTitle: "Hide Righthand", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
    app.addItem(withTitle: "Quit Righthand", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    appItem.submenu = app

    let editItem = NSMenuItem(); main.addItem(editItem)
    let edit = NSMenu(title: "Edit")
    edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
    let redo = edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z"); redo.keyEquivalentModifierMask = [.command, .shift]
    edit.addItem(.separator())
    edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = edit

    let winItem = NSMenuItem(); main.addItem(winItem)
    let win = NSMenu(title: "Window")
    win.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
    winItem.submenu = win

    NSApp.mainMenu = main
}
