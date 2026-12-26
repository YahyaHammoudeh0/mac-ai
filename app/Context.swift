// What is on screen when the assistant is summoned: the app, its window, selected text, the field being typed in,
// the browser page, and some visible text. Read through the Accessibility API (no screenshots), so it works with
// the text-only local model and never leaves the Mac.

import AppKit
import ApplicationServices

struct ScreenContext {
    var app = ""
    var bundle = ""
    var pid: pid_t = 0
    var window = ""
    var selected = ""
    var field = ""          // contents of the focused text field (what he is writing)
    var fieldRole = ""
    var url = ""
    var pageTitle = ""
    var visible = ""        // text visible in the focused window, trimmed

    var isEmpty: Bool { app.isEmpty }

    /// Short label for the context chip in the island.
    var chip: String {
        var s = app
        let w = pageTitle.isEmpty ? window : pageTitle
        if !w.isEmpty, w != app { s += " · " + (w.count > 38 ? String(w.prefix(36)) + "…" : w) }
        return s
    }

    /// The block sent to the model ahead of the question.
    var prompt: String { text(brief: false) }
    /// Only what the agent cannot see for itself (the selection, the field being typed in, the page address): it
    /// already describes the app and window, and every extra word is read by the model before it can act.
    var promptBrief: String {
        selected.isEmpty && field.isEmpty && url.isEmpty ? "" : text(brief: true)
    }

    private func text(brief: Bool) -> String {
        guard !isEmpty else { return "" }
        var lines = ["[On screen]"]
        if !brief { lines.append("App: \(app)") }
        if !window.isEmpty, !brief { lines.append("Window: \(window)") }
        if !url.isEmpty { lines.append("Page: \(pageTitle.isEmpty ? "" : pageTitle + " — ")\(url)") }
        if !selected.isEmpty { lines.append("Selected text:\n\"\"\"\n\(selected)\n\"\"\"") }
        if !field.isEmpty, field != selected { lines.append("Text in the field he is typing in:\n\"\"\"\n\(field)\n\"\"\"") }
        // The agent describes the window's controls itself and can read all its text (gui_read): only a taste here,
        // because every extra character is read by the model before it can answer.
        if !visible.isEmpty, selected.isEmpty, !brief {
            lines.append("Start of the window's text:\n\"\"\"\n\(visible.prefix(500))\n\"\"\"")
        }
        lines.append("[End of screen]")
        return lines.joined(separator: "\n")
    }
}

private func ax(_ el: AXUIElement, _ attr: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(el, attr as CFString, &v) == .success ? v : nil
}

private func axString(_ el: AXUIElement, _ attr: String) -> String {
    (ax(el, attr) as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
}

private func clip(_ s: String, _ n: Int) -> String { s.count > n ? String(s.prefix(n)) + "…" : s }

let BROWSERS: [String: String] = ["com.brave.Browser": "Brave Browser", "com.google.Chrome": "Google Chrome",
                                  "com.apple.Safari": "Safari", "company.thebrowser.Browser": "Arc",
                                  "com.microsoft.edgemac": "Microsoft Edge"]

/// Apps that keep passwords. What is in them is never read, photographed or sent, whoever asks: their windows are left out
/// of every picture, and their text is not looked at. (A vault opened in a browser: agent/tools/gui.py.)
enum Vaults {
    private static let bundles = ["com.1password.", "com.agilebits.onepassword", "com.bitwarden.", "org.keepassxc.", "com.dashlane.", "com.lastpass.",
                                  "me.proton.pass", "com.apple.passwords", "com.apple.keychainaccess", "com.markmcguill.strongbox", "in.sinew.enpass",
                                  "com.keepersecurity.", "com.nordpass.", "com.nordsec.nordpass", "com.siber.roboform"]
    private static let names: Set<String> = ["1password", "bitwarden", "keepassxc", "keepass", "macpass", "dashlane", "lastpass", "proton pass", "passwords",
                                             "keychain access", "strongbox", "enpass", "nordpass", "roboform", "keeper password manager"]
    static func has(bundle: String?, name: String?) -> Bool {
        if let b = bundle?.lowercased(), bundles.contains(where: b.hasPrefix) { return true }
        return names.contains((name ?? "").lowercased())
    }
    static func has(_ app: NSRunningApplication?) -> Bool { app.map { has(bundle: $0.bundleIdentifier, name: $0.localizedName) } ?? false }
    static let note = "This is a password app: Righthand does not read or photograph it"

    private static let sites = try! NSRegularExpression(pattern: #"^https?://((vault|app)\.bitwarden\.(com|eu)|([\w-]+\.)?1password\.(com|eu|ca)|passwords\.google\.com|([\w-]+\.)?lastpass\.com|app\.dashlane\.com|pass\.proton\.me|keepersecurity\.(com|eu)|app\.nordpass\.com)([/:?#]|$)"#, options: .caseInsensitive)
    private static let titles = try! NSRegularExpression(pattern: #"Bitwarden Web|LastPass Vault|Google Password Manager|^(.* [|–—-] )?(1Password|Dashlane|Proton Pass|NordPass|Keeper)( Web Vault)?( [–—-] [\w ]+)?$"#, options: .caseInsensitive)
    static func isPage(url: String, title: String) -> Bool {
        func hit(_ r: NSRegularExpression, _ s: String) -> Bool { r.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)) != nil }
        return hit(sites, url) || hit(titles, title)
    }
    private static let browsers = ["org.mozilla.", "com.vivaldi.", "com.operasoftware.", "company.thebrowser.", "app.zen-browser."]

    /// Whether what is in front is one: such an app, or a browser with a vault open in it, as far as its window says.
    static func inFront(_ app: NSRunningApplication? = NSWorkspace.shared.frontmostApplication) -> Bool {
        guard let app else { return false }
        if has(app) { return true }
        guard let id = app.bundleIdentifier, BROWSERS[id] != nil || browsers.contains(where: id.hasPrefix) else { return false }
        let el = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(el, 0.25)
        guard let w = ax(el, kAXFocusedWindowAttribute) else { return false }
        return isPage(url: axString(w as! AXUIElement, kAXDocumentAttribute), title: axString(w as! AXUIElement, kAXTitleAttribute))
    }
}

/// Reads the frontmost app's context. Takes up to about half a second; call it off the main thread.
func captureContext(of app: NSRunningApplication? = NSWorkspace.shared.frontmostApplication) -> ScreenContext {
    var c = ScreenContext()
    guard let app, app.processIdentifier != getpid() else { return c }
    c.app = app.localizedName ?? ""
    c.bundle = app.bundleIdentifier ?? ""
    c.pid = app.processIdentifier
    if Vaults.inFront(app) { return c }  // its name, and nothing that is in it
    let el = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(el, 0.25)

    if let w = ax(el, kAXFocusedWindowAttribute) { c.window = clip(axString(w as! AXUIElement, kAXTitleAttribute), 160) }
    if let f = ax(el, kAXFocusedUIElementAttribute) {
        let focused = f as! AXUIElement
        c.selected = clip(axString(focused, kAXSelectedTextAttribute), 6000)
        c.fieldRole = axString(focused, kAXRoleAttribute)
        if ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"].contains(c.fieldRole) {
            c.field = clip(axString(focused, kAXValueAttribute), 4000)
        }
    }

    if let name = BROWSERS[c.bundle] {
        let src = name == "Safari"
            ? "tell application \"Safari\" to return (URL of front document) & linefeed & (name of front document)"
            : "tell application \"\(name)\" to return (URL of active tab of front window) & linefeed & (title of active tab of front window)"
        var err: NSDictionary?
        if let out = NSAppleScript(source: src)?.executeAndReturnError(&err).stringValue {
            let parts = out.split(separator: "\n", maxSplits: 1).map(String.init)
            c.url = parts.first ?? ""
            c.pageTitle = parts.count > 1 ? parts[1] : ""
            if Vaults.isPage(url: c.url, title: c.pageTitle) {
                var bare = ScreenContext()
                bare.app = c.app; bare.bundle = c.bundle; bare.pid = c.pid
                return bare
            }
        }
    }

    if let w = ax(el, kAXFocusedWindowAttribute) { c.visible = visibleText(w as! AXUIElement, budget: 3500) }
    return c
}

/// Breadth-first walk of a window's accessibility tree, collecting readable text, within a time and size budget.
private func visibleText(_ root: AXUIElement, budget: Int) -> String {
    let deadline = Date().addingTimeInterval(0.35)
    var queue = [root], out: [String] = [], seen = Set<String>(), total = 0, visited = 0
    let textRoles: Set<String> = ["AXStaticText", "AXTextArea", "AXTextField", "AXHeading", "AXLink", "AXButton", "AXCell"]
    while !queue.isEmpty, total < budget, visited < 2500, Date() < deadline {
        let el = queue.removeFirst(); visited += 1
        let role = axString(el, kAXRoleAttribute)
        if textRoles.contains(role) {
            var t = axString(el, kAXValueAttribute)
            if t.isEmpty { t = axString(el, kAXTitleAttribute) }
            if t.isEmpty, role != "AXButton" { t = axString(el, kAXDescriptionAttribute) }
            t = t.replacingOccurrences(of: "\n\n+", with: "\n", options: .regularExpression)
            if t.count > 1, !seen.contains(t) {
                seen.insert(t); out.append(clip(t, 1200)); total += min(t.count, 1200)
            }
        }
        if let kids = ax(el, kAXChildrenAttribute) as? [AXUIElement] { queue.append(contentsOf: kids.prefix(80)) }
    }
    return clip(out.joined(separator: "\n"), budget)
}
