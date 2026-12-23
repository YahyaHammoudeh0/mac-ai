// How a dictation is written: the style of the app in front, spoken commands, and what is offered when a word was put
// right by hand. The rules themselves are in asr/dictation.py; this side asks for them and works the keys.

import AppKit

enum WritingStyle: String, CaseIterable, Identifiable {
    case spoken, tidy, plain
    var id: String { rawValue }
    var title: String { self == .spoken ? "As spoken" : self == .tidy ? "Tidied" : "Plain" }

    static let terminals = ["com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "net.kovidgoyal.kitty", "dev.warp.Warp",
                            "org.alacritty", "io.alacritty", "com.github.wez.wezterm", "co.zeit.hyper", "org.tabby"]
    static let editors = ["com.microsoft.VSCode", "com.vscodium", "com.todesktop.230313mzl4w4u92", "com.exafunction.windsurf", "dev.zed.Zed",
                          "com.apple.dt.Xcode", "com.sublimetext", "com.jetbrains.", "com.google.android.studio", "com.panic.Nova",
                          "com.barebones.bbedit", "org.vim.MacVim"]

    /// The group an app belongs to by itself: everything that is not for code is "most".
    static func group(_ bundle: String) -> String {
        terminals.contains { bundle.hasPrefix($0) } ? "terminals" : editors.contains { bundle.hasPrefix($0) } ? "editors" : "most"
    }
    static func usual(_ group: String) -> WritingStyle { group == "most" ? .tidy : .plain }

    /// What was chosen in Settings, by group and by app. Anything not in it is as usual.
    static var chosen: [String: String] {
        get { Pref.d.dictionary(forKey: "dictationStyles") as? [String: String] ?? [:] }
        set { Pref.d.set(newValue, forKey: "dictationStyles") }
    }
    static func of(group: String) -> WritingStyle { chosen[group].flatMap(WritingStyle.init) ?? usual(group) }
    static func of(app bundle: String) -> WritingStyle { chosen[bundle].flatMap(WritingStyle.init) ?? of(group: group(bundle)) }
}

extension Pref {
    static var spokenCommands: Bool { d.object(forKey: "spokenCommands") as? Bool ?? true }
    static var offerCorrections: Bool { d.object(forKey: "offerCorrections") as? Bool ?? true }
    /// What was offered before, so that nothing is offered twice.
    static var offered: [String] { get { d.stringArray(forKey: "offeredCorrections") ?? [] } set { d.set(Array(newValue.suffix(200)), forKey: "offeredCorrections") } }
}

final class DictationWriter {
    private let hud: DictationHUD, typist: DispatchQueue
    private(set) var query = ""        // what the speech service is asked for, on top of the words
    private var bundle = "", terminal = false, lineLost = false
    private var taken = 0, done = 0    // how often "scratch that" took something back: in the newest answer, in the app
    private(set) var everything: String?   // all that was said, when some of it was taken back: for the menu
    var refused = false                // the last words were not typed, because the app had changed the ones before them
    private var session = 0            // which press of the key it is
    private var watching = 0           // which dictation is looked after for a correction by hand

    init(hud: DictationHUD, typist: DispatchQueue) { self.hud = hud; self.typist = typist }

    /// The key went down.
    func begin(_ app: NSRunningApplication?) {
        bundle = app?.bundleIdentifier ?? ""
        terminal = WritingStyle.group(bundle) == "terminals"
        query = "&style=\(WritingStyle.of(app: bundle).rawValue)&edits=\(Pref.spokenCommands ? 1 : 0)"
        taken = 0; done = 0; everything = nil; lineLost = false; refused = false; session += 1
        typist.async { self.typed = ""; self.shown = false; self.asked = 0; self.home = nil }
    }

    /// The text of an answer of the speech service, as this app can take it.
    func read(_ answer: [String: Any]?) -> String? {
        guard var text = answer?["text"] as? String else { return nil }
        watching += 1   // he is dictating again, not only typing with Right Option: the last one is left alone from here
        taken = answer?["taken"] as? Int ?? 0; done = min(done, taken); everything = answer?["heard"] as? String
        if terminal, text.contains("\n") {   // Return would run what is there, so a line break is only a space
            lineLost = true
            text = text.split(separator: "\n").joined(separator: " ")
        }
        return text
    }

    /// While he speaks text is only added, or a short end of it mended; more goes only when he took it back.
    func allows(delete: Int, adds: Bool, whole: Bool) -> Bool {
        if taken > done, waiting > 0 { return false }   // one taking back at a time: it may have to ask the app for its text first
        return adds ? delete <= 40 || taken > done : whole && taken > done
    }

    /// Turns what this dictation typed so far into `new`. `refused`: the field no longer holds what was typed, so nothing
    /// was changed; it is told what this dictation did type. `still`: he has not typed, clicked or gone elsewhere since.
    func change(into new: String, in pid: pid_t?, last: Bool, still: @escaping () -> Bool, refused: @escaping (String) -> Void) {
        waiting += 1
        let now = taken, this = session, back = taken > done && !terminal   // a terminal does not change what is typed into it
        typist.async {
            if self.write(new, pid, back, still) {
                DispatchQueue.main.async {   // until it has worked, every further change is one that takes something back
                    self.waiting -= 1
                    if this == self.session { self.done = now }
                }
                return
            }
            let typed = self.typed
            log("dictation: \(back ? "nothing taken back" : "left alone"), the text in the app is not seen to be what was typed")
            DispatchQueue.main.async {
                self.waiting -= 1
                guard this == self.session else { return }
                refused(typed)
                if last, new.isEmpty { self.hud.show(.said("Not taken back: this app does not show what is typed into it")) }
            }
        }
    }

    private var waiting = 0  // changes on their way into the app
    var idle: Bool { waiting == 0 }

    // only the typist's:
    private var typed = ""   // what this dictation has put into the app and not taken back
    private var shown = false, asked = 0   // whether the field has been seen to show it, and how often it was asked
    private var home: AXUIElement?         // the field it began in

    /// back: something was taken back. Then the text to go must be seen to stand there; what the recogniser corrects by
    /// itself, a word or two, may be deleted by count where an app does not say, as it always was.
    private func write(_ new: String, _ pid: pid_t?, _ back: Bool, _ still: @escaping () -> Bool) -> Bool {
        let a = Array(typed), b = Array(new), same = TypedText.shared(a, b)
        var gone = a.count - same, add = String(b[same...]), now = new
        if home == nil, typed.isEmpty, !terminal, let pid { home = TypedText.Field.focused(in: pid)?.el }
        if gone == 0, !shown, !terminal, asked < 3, typed.count > 8, let pid {   // does this app show what is typed into it?
            asked += 1
            if case .ours = TypedText.look(for: String(typed.suffix(3)), of: typed, before: TypedText.Field.focused(in: pid)?.before(60)) { shown = true }
        }
        if gone > 0 {
            let end = String(a[same...])
            // A terminal shows its whole screen, or the line as it is wrapped: nothing to compare with.
            let seen = terminal ? .unknown : back ? TypedText.lookHard(for: end, of: typed, in: pid) : TypedText.look(for: end, of: typed, in: pid, sure: shown)
            switch seen {
            case .ours(let n): gone = n; shown = true
            case .changed: return false
            case .other, .unknown:
                // Another field by now, or this one shows text and none of it is ours any more: counting would take his.
                if back || shown && seen == .other || elsewhere(pid) { return false }
                if end.contains("\n") {
                    guard let only = TypedText.lastLine(typed, new) else { return false }
                    gone = only.gone; add = only.add
                    now = String(typed.dropLast(gone)) + add
                }
            }
            // Looking may have taken a moment: the keys go to whatever is in front now.
            if !DispatchQueue.main.sync(execute: still) { return false }
        }
        pressBackspace(gone)
        if add.contains("\n") { pasteLines(add) } else { typeText(add) }
        typed = now
        return true
    }

    private func elsewhere(_ pid: pid_t?) -> Bool {
        guard !terminal, let home, let pid, let now = TypedText.Field.focused(in: pid)?.el else { return false }
        return !CFEqual(home, now)
    }

    // MARK: line breaks

    private var held: [NSPasteboardItem]?, pastes = 0

    /// A line break is pasted, never typed: the Return key sends a message in one app and runs a command in another.
    private func pasteLines(_ s: String) { DispatchQueue.main.sync { paste(s) } }

    /// Puts text into the app in front by way of the clipboard, and what he had copied back: whatever it is, and with the
    /// mark that a password manager gives its entries. On the main queue.
    func paste(_ s: String) {
        do {
            let pb = NSPasteboard.general
            if held == nil {   // what he had copied, whatever kind it is; not our own from a moment ago
                held = (pb.pasteboardItems ?? []).map { old in
                    let copy = NSPasteboardItem()
                    for t in old.types { if let d = old.data(forType: t) { copy.setData(d, forType: t) } }
                    return copy
                }
            }
            let item = NSPasteboardItem()
            item.setString(s, forType: .string)
            item.setString("", forType: .init("org.nspasteboard.TransientType"))   // clipboard histories pass over it
            pb.clearContents(); pb.writeObjects([item])
            let ours = pb.changeCount, src = CGEventSource(stateID: .privateState)
            for down in [true, false] {
                let e = CGEvent(keyboardEventSource: src, virtualKey: 9, keyDown: down)
                e?.flags = .maskCommand
                e?.setIntegerValueField(.eventSourceUserData, value: SYNTH_TAG)
                e?.post(tap: .cghidEventTap)
            }
            pastes += 1
            let this = pastes
            arrived(s) { [weak self] in
                guard let self, this == self.pastes, let was = self.held else { return }
                self.held = nil
                if pb.changeCount == ours { pb.clearContents(); if !was.isEmpty { pb.writeObjects(was) } }   // else he copied something himself
            }
        }
    }

    /// Calls back once the field shows the end of what was pasted. An app that is busy reads the clipboard late, and
    /// would paste what he had copied before; one that does not show its text gets three seconds.
    private func arrived(_ s: String, then: @escaping () -> Void) {
        let end = String(s.suffix(24)), pid = NSWorkspace.shared.frontmostApplication?.processIdentifier, began = Date()
        func look() {
            watcher.asyncAfter(deadline: .now() + 0.2) {
                let late = Date().timeIntervalSince(began) > 3
                var seen = false
                if !late, let pid, let f = TypedText.Field.focused(in: pid), case .ours = TypedText.look(for: end, of: end, before: f.before(end.utf16.count + 8)) { seen = true }
                if seen || late { DispatchQueue.main.asyncAfter(deadline: .now() + 0.3, execute: then) } else { look() }
            }
        }
        look()
    }

    // MARK: a word put right by hand

    /// The final text is in the app.
    func finished(_ text: String) {
        if lineLost {
            switch hud.model.phase {
            case .kept, .offer, .blocked: break   // there is something to click there
            default: hud.show(.said("Line breaks are left out in a terminal: they would run it"))
            }
        }
        guard Pref.offerCorrections, text.count > 2, let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier else { return }
        watching += 1
        let this = watching
        watcher.asyncAfter(deadline: .now() + 1) { [weak self] in   // the keys, or the paste, have arrived by then
            guard let self, let w = Watched(text, in: pid) else { return }
            self.look(w, this, left: 60)
        }
    }

    private let watcher = DispatchQueue(label: "righthand.corrections", qos: .utility)

    /// Once a second for a minute: has he changed what was just dictated? Asks the speech service whether it is a word
    /// worth learning, and offers it once. Nothing is learned without a click.
    private func look(_ w: Watched, _ this: Int, left: Int) {
        guard left > 0, DispatchQueue.main.sync(execute: { this == self.watching }) else { return }
        let next = { [weak self] in self?.watcher.asyncAfter(deadline: .now() + 1) { self?.look(w, this, left: left - 1) } }
        switch w.changed() {
        case .gone: return
        case .same: next()
        case .into(let now):
            postJSON("words/correction", ["said": w.text, "now": now], timeout: 5) { [weak self] data in
                let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: String] } ?? [:]
                guard let self, let word = got["word"], let heard = got["heard"] else { next(); return }
                DispatchQueue.main.async { if this == self.watching { self.offer(word, heard) } }
            }
        }
    }

    func offer(_ word: String, _ heard: String) {
        let key = "\(heard.lowercased()) > \(word)"
        guard !Pref.offered.contains(key) else { return }
        Pref.offered.append(key)
        let ask = heard.isEmpty ? "Learn the word “\(word)”? Click to add it." : "Always write “\(word)” for “\(heard)”? Click to learn it."
        hud.show(.offer(ask)) { [weak self] in
            postJSON("words", ["learn": word, "heard": heard]) { data in
                let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
                let said = got?["said"] as? String != nil ? "Learned “\(word)”" : got?["error"] as? String ?? "The word could not be added."
                DispatchQueue.main.async { self?.hud.show(.said(said)) }
            }
        }
    }
}

/// The place in a field where a dictation was typed. It reads that place and nothing around it: the dictated text, and
/// up to 16 characters more once that text itself has been changed.
final class Watched {
    enum Look { case same, gone, into(String) }
    let text: String
    private let field: TypedText.Field, start: Int, count: Int, total: Int, first: String
    private var last = "", asked = ""

    init?(_ text: String, in pid: pid_t) {
        guard let f = TypedText.Field.focused(in: pid), let caret = f.caret, let all = f.length else { return nil }
        let n = text.utf16.count
        guard caret >= n, let there = f.text(from: caret - n, count: n), TypedText.plain(there) == TypedText.plain(text) else { return nil }
        self.text = text; field = f; start = caret - n; count = n; total = all; first = there
    }

    func changed() -> Look {
        guard let all = field.length else { return .gone }
        let more = all - total
        guard more > -40, count + min(more, 0) > 0, var whole = field.text(from: start, count: count + min(more, 0)) else { return .gone }
        if more >= 0, whole == first { last = ""; return .same }
        // A correction may be longer than the word was, and he may have written on behind it: a little more is read,
        // until the dictated text has ended.
        let end = String(first.suffix(8))
        for extra in stride(from: 0, through: min(more, 16), by: 2) where more > 0 {
            guard let longer = field.text(from: start, count: count + extra) else { break }
            whole = longer
            if let r = longer.range(of: end, options: .backwards) { whole = String(longer[..<r.upperBound]); break }
        }
        defer { last = whole }
        guard whole == last, whole != asked else { return .same }   // still typing, or looked at already
        asked = whole
        return .into(whole)
    }
}
