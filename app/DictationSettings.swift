// Settings > Dictation, below its switches: spoken commands, how it writes in which app, and his own words.

import AppKit
import SwiftUI

struct Term: Decodable, Identifiable, Equatable {
    let word: String, heard: [String]
    var id: String { word.lowercased() }
}

final class TermsModel: ObservableObject {
    @Published var terms: [Term] = []
    @Published var loaded = false
    @Published var error = ""

    private struct Answer: Decodable { let words: [Term]?; let error: String? }

    func load() {
        URLSession.shared.dataTask(with: SPEECH.appendingPathComponent("words")) { data, _, _ in self.take(data, "Your words cannot be shown: the speech service is not answering.") }.resume()
    }

    private func take(_ data: Data?, _ silence: String, done: ((Bool) -> Void)? = nil) {
        let got = data.flatMap { try? JSONDecoder().decode(Answer.self, from: $0) }
        DispatchQueue.main.async {
            if let words = got?.words { self.terms = words.reversed(); self.loaded = true }   // the newest first
            self.error = got?.words == nil ? silence : got?.error ?? ""
            done?(self.error.isEmpty)
        }
    }

    /// heard: what it is often heard as, with commas. only: that is all of it, not one more.
    func learn(_ word: String, heard: String, only: Bool = false, done: ((Bool) -> Void)? = nil) {
        postJSON("words", ["learn": word, "heard": heard, "only": only]) { self.take($0, "Nothing was changed: the speech service is not answering.", done: done) }
    }
    func forget(_ word: String) {
        postJSON("words", ["forget": word]) { self.take($0, "Nothing was changed: the speech service is not answering.") }
    }
}

struct DictationSections: View {
    @StateObject private var m = TermsModel()
    @AppStorage("spokenCommands") private var spokenCommands = true
    @AppStorage("offerCorrections") private var offerCorrections = true
    @State private var chosen = WritingStyle.chosen
    @State private var word = ""
    @State private var heard = ""
    @State private var all = false
    var preview: [Term]?   // for pictures of the window

    var body: some View {
        Section {
            Toggle(isOn: $spokenCommands) {
                Text("Spoken commands")
                Text("Say “new line”, “new paragraph”, “open quote” and “close quote”. “Scratch that” takes back the last phrase of what you are dictating, never anything older.")
                Text("بالعربي: سطر جديد، فقرة جديدة، افتح تنصيص، سكر تنصيص، امسح آخر جملة")
            }
        }
        Section {
            style("Most apps", "most")
            style("Code editors", "editors")
            style("Terminals", "terminals")
            ForEach(chosen.keys.filter { $0.contains(".") }.sorted { appDisplayName($0) < appDisplayName($1) }, id: \.self) { b in
                HStack {
                    style(appDisplayName(b), b)
                    Button { set(b, nil) } label: { Image(systemName: "minus.circle") }
                        .buttonStyle(.borderless).help("Write there as in other apps").accessibilityLabel("Remove \(appDisplayName(b))")
                }
            }
            Menu {
                ForEach(open, id: \.self) { b in Button(appDisplayName(b)) { set(b, WritingStyle.of(app: b).rawValue) } }
                Divider()
                Button("Choose…") { choose() }
            } label: { Text("Add an App") }
            .menuStyle(.button).buttonStyle(.bordered).fixedSize()
        } header: { Text("How It Writes") } footer: {
            Text("Tidied leaves out “um” and “uh”. Plain does too, and starts without a capital and ends without a full stop, for code and commands.")
        }
        Section {
            HStack(spacing: 10) {
                TextField("", text: $word, prompt: Text("A name or a term")).labelsHidden().onSubmit(add)
                TextField("", text: $heard, prompt: Text("Often heard as (optional)")).labelsHidden().onSubmit(add)
                Button("Add", action: add).frame(width: 48, alignment: .trailing).disabled(word.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if !m.error.isEmpty { Text(m.error).font(.footnote).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true) }
            ForEach(all ? m.terms : Array(m.terms.prefix(8))) { TermRow(m: m, t: $0).id($0.id + $0.heard.joined()) }
            if !all, m.terms.count > 8 { Button("Show All \(m.terms.count)") { all = true }.buttonStyle(.link) }
            Toggle(isOn: $offerCorrections) {
                Text("Offer to learn what I correct")
                Text("When you put a name right by hand within a minute of dictating it. Only the place it was typed in is looked at, on this Mac, and nothing is learned until you click.")
            }
        } header: { Text("Your Words") } footer: {
            Text("Dictation expects these, and writes them for what they are often heard as. Live captions expect them too. Or tell Righthand: “learn the word…”. They are kept in ~/.config/righthand/hotwords.txt.")
        }
        .onAppear { if let preview { m.terms = preview; m.loaded = true } else { m.load() } }
    }

    private func style(_ title: String, _ key: String) -> some View {
        Picker(title, selection: Binding(get: { chosen[key] ?? WritingStyle.usual(key).rawValue }, set: { set(key, $0) })) {
            ForEach(WritingStyle.allCases) { Text($0.title).tag($0.rawValue) }
        }
    }

    private func set(_ key: String, _ to: String?) { chosen[key] = to; WritingStyle.chosen = chosen }

    /// The apps that are open now and not in the list yet.
    private var open: [String] {
        let bundles = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }.compactMap(\.bundleIdentifier)
        return Set(bundles).filter { chosen[$0] == nil && $0 != Bundle.main.bundleIdentifier }.sorted { appDisplayName($0) < appDisplayName($1) }
    }

    private func choose() {
        let p = NSOpenPanel()
        p.directoryURL = URL(fileURLWithPath: "/Applications"); p.allowedContentTypes = [.application]
        guard p.runModal() == .OK, let b = p.url.flatMap({ Bundle(url: $0)?.bundleIdentifier }) else { return }
        set(b, WritingStyle.of(app: b).rawValue)
    }

    private func add() {
        guard !word.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        m.learn(word, heard: heard) { if $0 { word = ""; heard = "" } }
    }
}

/// One word, and what it is often heard as, which can be typed over.
private struct TermRow: View {
    @ObservedObject var m: TermsModel
    let t: Term
    @State private var heard: String
    @FocusState private var typing: Bool

    init(m: TermsModel, t: Term) { self.m = m; self.t = t; _heard = State(initialValue: t.heard.joined(separator: ", ")) }

    var body: some View {
        HStack(spacing: 10) {
            Text(t.word).lineLimit(1).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            TextField("", text: $heard, prompt: Text("Often heard as")).labelsHidden().focused($typing)
                .foregroundStyle(.secondary).frame(maxWidth: .infinity)
                .onSubmit(save).onChange(of: typing) { _, on in if !on { save() } }
                .accessibilityLabel("\(t.word) is often heard as")
            Button { m.forget(t.word) } label: { Image(systemName: "minus.circle") }
                .buttonStyle(.borderless).help("Take it out").accessibilityLabel("Take out \(t.word)").frame(width: 48, alignment: .trailing)
        }
    }

    private func save() { if heard != t.heard.joined(separator: ", ") { m.learn(t.word, heard: heard, only: true) } }
}
