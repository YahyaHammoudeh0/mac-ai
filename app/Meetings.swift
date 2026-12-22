// The Meetings window: every meeting note in a list to search, and the chosen one with its summary, its to-dos, and a
// transcript that plays from the line you click. The Markdown files in ~/Documents/Meetings are the only store: they are
// read here, and ticking a to-do goes through the assistant service, which changes one character of the note.

import AppKit
import SwiftUI

// MARK: - A note, read from its file

struct MeetingNote: Identifiable, Equatable {
    struct Line: Identifiable {
        enum Kind { case text, bullet, box(String) }  // box: "- [ ]", with what is in it
        let id: Int              // which line of the file it is, from 0: the assistant service names to-dos by it too
        let kind: Kind, text: String, raw: String
    }
    struct Part: Identifiable { let id: Int; let title: String; var lines: [Line] = [] }
    /// Something said: "**[12:05] Tom:** ..." with who as "Me", "Others", "Speaker 1" or a name.
    struct Spoken: Identifiable {
        let id: Int; let at: Double?; let stamp: String, who: String, text: String; let rtl: Bool
        var named = true         // someone else spoke before, so the name is shown
    }
    private struct Place { let id: Int; let label: String, text: String, folded: String }  // where a search can find something

    static let top = -1          // the id of the title, among the lines

    let url: URL, version: String   // version: other than before when the file has changed
    var id: String { url.lastPathComponent }
    private(set) var title = "", app = "", session = ""   // session: the folder of its sound, in .audio
    private(set) var at = Date.distantPast, timed = false  // timed: the hour is known too
    private(set) var minutes: Int?
    private(set) var parts: [Part] = []
    private(set) var spoken: [Spoken] = []
    private(set) var voices: [String: Int] = [:]           // who speaks in it, and which colour is theirs
    private var places: [Place] = [], everything = ""

    static func == (a: MeetingNote, b: MeetingNote) -> Bool { a.url == b.url && a.version == b.version }

    /// Takes any Markdown file. A note written by hand may miss every part of this: what is there is shown.
    init(_ url: URL, version: String, changed: Date) {
        self.url = url; self.version = version
        let stem = url.deletingPathExtension().lastPathComponent
        var body = String(decoding: (try? Data(contentsOf: url)) ?? Data(), as: UTF8.self).utf8.split(separator: 10, omittingEmptySubsequences: false)
            .map { String(Substring($0)).trimmingCharacters(in: .whitespacesAndNewlines) }[...]
        if body.first == "---", let end = body.dropFirst().firstIndex(of: "---") { body = body[(end + 1)...] }  // properties, as Obsidian writes them

        var talking = false, headed = false, written: Date?
        for n in body.indices {
            let s = body[n]
            if s.isEmpty { continue }
            let bare = s.drop { $0 == "#" }
            if bare.count < s.count, bare.first == " " {
                let name = bare.trimmingCharacters(in: .whitespaces)
                if title.isEmpty, parts.isEmpty, s.hasPrefix("# ") { title = name; continue }
                talking = name.lowercased().hasPrefix("transcript")
                if !talking { parts.append(Part(id: n, title: name)) }
            } else if let said = Self.said(n, s, loose: talking) {
                spoken.append(said)
            } else if !headed, parts.isEmpty, spoken.isEmpty, let head = Self.head(s) {
                headed = true; written = head.at; app = head.app; minutes = head.minutes; session = head.session
            } else if ["---", "***", "___"].contains(s) {
                continue
            } else if talking {
                spoken.append(Spoken(id: n, at: nil, stamp: "", who: "", text: s, rtl: readsRightToLeft(s)))
            } else {
                if parts.isEmpty { parts.append(Part(id: n, title: "")) }
                parts[parts.count - 1].lines.append(Self.line(n, s))
            }
        }
        let named = Self.named(stem)
        at = named.at ?? written ?? changed
        timed = named.at != nil ? named.timed : written != nil
        if title.isEmpty { title = named.title }
        if app.isEmpty { app = named.app }
        for i in spoken.indices.dropFirst() where spoken[i].who == spoken[i - 1].who { spoken[i].named = false }
        for s in spoken where !s.who.isEmpty && voices[s.who] == nil { voices[s.who] = Self.colour(s.who, taken: Set(voices.values)) }

        places = [Place(id: Self.top, label: "", text: title, folded: Self.fold("\(title) \(app)"))]
        for p in parts {
            places += p.lines.map { l in
                let words = String(inlineMarkdown(l.text).characters)
                return Place(id: l.id, label: p.title.isEmpty ? "Note" : p.title, text: words, folded: Self.fold(words))
            }
        }
        places += spoken.map { Place(id: $0.id, label: $0.stamp.isEmpty ? "Transcript" : "Transcript, \($0.stamp)", text: $0.text, folded: Self.fold("\($0.who): \($0.text)")) }
        everything = places.map(\.folded).joined(separator: "\n")
    }

    // MARK: its pieces

    /// "2026-12-18 1000 Zoom - Planning", the name the speech service gives a note.
    private static func named(_ stem: String) -> (at: Date?, timed: Bool, app: String, title: String) {
        guard let m = stem.wholeMatch(of: #/(\d{4})-(\d\d)-(\d\d)(?: (\d\d)(\d\d))?(?: (.+?) - (.+)| (.+))?/#) else { return (nil, false, "", stem) }
        let o = m.output
        let day = DateComponents(year: Int(o.1), month: Int(o.2), day: Int(o.3), hour: o.4.flatMap { Int($0) }, minute: o.5.flatMap { Int($0) })
        return (Calendar.current.date(from: day), o.4 != nil, String(o.6 ?? ""), String(o.7 ?? o.8 ?? Substring(stem)))
    }

    private static let written: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "EEEE d MMMM yyyy, HH:mm"; return f }()

    /// "Friday 18 December 2026, 10:00 · Zoom · 20 min · audio: `/…/.audio/20261218-100000`", or as much of it as is left.
    private static func head(_ s: String) -> (at: Date?, app: String, minutes: Int?, session: String)? {
        var at: Date?, minutes: Int?, session: String?, rest: [String] = []
        for b in s.components(separatedBy: " · ").map({ $0.trimmingCharacters(in: .whitespaces) }) {
            if b.lowercased().hasPrefix("audio:") {
                let path = b.dropFirst(6).trimmingCharacters(in: CharacterSet(charactersIn: " `"))
                // Only the folder's name is used, and looked for among the meetings' own recordings: what this line
                // says is played, and moved to the Trash, so it must not be able to point anywhere else.
                let name = (path as NSString).lastPathComponent
                session = name.hasPrefix(".") || name.contains("/") ? "" : name
            } else if b.hasSuffix(" min"), let n = Int(b.dropLast(4)) { minutes = n }
            else if let d = written.date(from: b) { at = d }
            else { rest.append(b) }
        }
        return at == nil && minutes == nil && session == nil ? nil : (at, rest.first ?? "", minutes, session ?? "")
    }

    /// "**[12:05] Tom:** Good morning". loose: in the transcript itself the stars may be missing.
    private static func said(_ n: Int, _ s: String, loose: Bool) -> Spoken? {
        guard s.hasPrefix("**[") || loose && s.hasPrefix("["), let a = s.firstIndex(of: "["), let b = s.firstIndex(of: "]") else { return nil }
        let stamp = String(s[s.index(after: a)..<b]), clock = stamp.split(separator: ":", omittingEmptySubsequences: false).map { Int($0) }
        guard (2...3).contains(clock.count), !clock.contains(nil) else { return nil }
        var who = "", text = s[s.index(after: b)...]
        if let colon = text.firstIndex(of: ":"), text.distance(from: text.startIndex, to: colon) < 60 {
            who = text[..<colon].trimmingCharacters(in: CharacterSet(charactersIn: " *"))
            text = text[text.index(after: colon)...]
        }
        if text.hasPrefix("**") { text = text.dropFirst(2) }
        let words = text.trimmingCharacters(in: .whitespaces)
        return Spoken(id: n, at: Double(clock.reduce(0) { $0 * 60 + $1! }), stamp: stamp, who: who, text: words, rtl: readsRightToLeft(words))
    }

    private static func line(_ n: Int, _ s: String) -> Line {
        guard s.hasPrefix("- ") || s.hasPrefix("* ") else { return Line(id: n, kind: .text, text: s, raw: s) }
        let t = s.dropFirst(2).drop { $0 == " " }
        if t.first == "[", t.dropFirst(2).first == "]" {
            return Line(id: n, kind: .box(String(t.dropFirst().prefix(1))), text: t.dropFirst(3).trimmingCharacters(in: .whitespaces), raw: s)
        }
        return Line(id: n, kind: .bullet, text: String(t), raw: s)
    }

    /// A voice keeps its colour from one meeting to the next. Only when two people in one meeting would share one does
    /// the second get another.
    static let colours: [Color] = [.orange, .purple, .green, .pink, .teal, .brown, .red, .yellow]
    private static func colour(_ who: String, taken: Set<Int>) -> Int {
        if who == "Me" { return -1 }     // blue, which no one else gets, nor anything close to it
        var i = who == "Others" ? 0 : who.utf8.reduce(5381) { ($0 &* 33 &+ Int($1)) & 0xFFFFFF } % colours.count
        if who.hasPrefix("Speaker "), let n = Int(who.dropFirst(8)), n > 0 { i = (n - 1) % colours.count }
        while taken.contains(i), taken.filter({ $0 >= 0 }).count < colours.count { i = (i + 1) % colours.count }
        return i
    }
    func colour(_ who: String) -> Color { voices[who].map { $0 < 0 ? .blue : Self.colours[$0] } ?? .secondary }

    // MARK: said in words

    var day: String { Self.day.string(from: at) }
    private static let day: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"; return f }()
    var time: String { timed ? at.formatted(date: .omitted, time: .shortened) : "" }
    var length: String {
        guard let m = minutes else { return "" }
        return m < 1 ? "under a minute" : m < 60 ? "\(m) min" : m % 60 == 0 ? "\(m / 60) h" : "\(m / 60) h \(m % 60) min"
    }
    var date: String { at.formatted(.dateTime.weekday(.wide).day().month(.wide).year()) }

    /// Everything above the transcript, to paste somewhere: without the line that says where the sound is.
    var summary: String {
        var out = ["# \(title)", [date, time, app, length].filter { !$0.isEmpty }.joined(separator: " · ")]
        for p in parts { out.append(([p.title.isEmpty ? "" : "## \(p.title)"] + p.lines.map(\.raw)).filter { !$0.isEmpty }.joined(separator: "\n")) }
        return out.joined(separator: "\n\n") + "\n"
    }

    // MARK: search

    struct Found { let hits: [Int]; let label: String, text: String }  // the lines it is in, and the first: where, and its words

    static func fold(_ s: String) -> String { s.folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive], locale: nil) }
    static func words(_ query: String) -> [String] { fold(query).split(whereSeparator: \.isWhitespace).map(String.init) }

    /// Found when every word is in it somewhere. What is shown are the lines that hold all of them, else those with any.
    func find(_ words: [String]) -> Found? {
        func has(_ s: String, _ w: String) -> Bool { s.range(of: w, options: .literal) != nil }
        guard !words.isEmpty, words.allSatisfy({ has(everything, $0) }) else { return nil }
        let all = places.filter { p in words.allSatisfy { has(p.folded, $0) } }
        let hits = (all.isEmpty ? places.filter { p in words.contains { has(p.folded, $0) } } : all)
        let inside = hits.filter { $0.id != Self.top }
        guard let first = inside.first else { return Found(hits: [], label: words.allSatisfy { has(Self.fold(title), $0) } ? "In the title" : "By its app", text: "") }
        return Found(hits: inside.map(\.id), label: first.label, text: first.text)
    }

    // MARK: the folder

    /// The notes in a folder, the newest first. Those in `known` that have not changed are not read again.
    static func all(in folder: URL, known: [String: MeetingNote]) -> [MeetingNote] {
        let keys: [URLResourceKey] = [.contentModificationDateKey, .fileSizeKey]
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: keys, options: .skipsHiddenFiles)) ?? []
        return files.filter { $0.pathExtension.lowercased() == "md" }.map { f in
            let v = try? f.resourceValues(forKeys: Set(keys)), changed = v?.contentModificationDate ?? .distantPast
            let version = "\(changed.timeIntervalSince1970) \(v?.fileSize ?? 0)"
            if let k = known[f.lastPathComponent], k.version == version { return k }
            return MeetingNote(f, version: version, changed: changed)
        }
        .sorted { ($0.at, $0.id) > ($1.at, $1.id) }
    }
}

// MARK: - Text in either direction

/// Whether a paragraph runs from right to left: when it begins that way, or is mostly that. A sentence in Arabic that
/// opens with an English word is still Arabic.
func readsRightToLeft(_ s: String) -> Bool {
    var right = 0, left = 0, first = false
    for u in s.unicodeScalars {
        switch u.value {
        case 0x0590...0x08FF, 0xFB1D...0xFDFF, 0xFE70...0xFEFC:
            if !u.properties.isAlphabetic { continue }  // digits and marks go either way
            if left == 0 { first = true }
            right += 1
        case 0x41...0x5A, 0x61...0x7A, 0xC0...0x058F: left += 1
        default: continue
        }
    }
    return first || right > left
}

extension View {
    /// Lays out one paragraph, and what belongs to it, in the direction it reads in.
    func reads(rightToLeft: Bool) -> some View {
        multilineTextAlignment(.leading).frame(maxWidth: .infinity, alignment: .leading)
            .environment(\.layoutDirection, rightToLeft ? .rightToLeft : .leftToRight)
    }
}

/// How the searched words stand out: in bold in the list, on yellow in the note, and brighter in the place that is shown.
private enum Mark { case bold, yellow, bright }

/// Text ready to show: in its own direction, with the searched words standing out.
private func marked(_ a: AttributedString, _ words: [String] = [], _ how: Mark = .bold) -> AttributedString {
    var out = a
    for w in words {
        var from = out.startIndex
        while from < out.endIndex, let r = out[from...].range(of: w, options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive]) {
            switch how {
            case .bold: out[r].inlinePresentationIntent = .stronglyEmphasized
            case .yellow: out[r].backgroundColor = Color(nsColor: .findHighlightColor).opacity(0.4)
            case .bright: out[r].backgroundColor = Color(nsColor: .findHighlightColor); out[r].foregroundColor = .black
            }
            from = r.upperBound
        }
    }
    // Macs go by the first letter: "Release notes جاهزة." would be set as English. An invisible mark in front settles it.
    return readsRightToLeft(String(a.characters)) ? AttributedString("\u{200F}") + out : out
}

private func clock(_ s: Double) -> String {
    let t = Int(s)
    return t >= 3600 ? String(format: "%d:%02d:%02d", t / 3600, t / 60 % 60, t % 60) : String(format: "%d:%02d", t / 60, t % 60)
}

// MARK: - The window's state

final class MeetingsModel: ObservableObject {
    struct Naming: Equatable { let who: String; let note: String }  // the note as well: another may be opened meanwhile
    struct Jump: Equatable { let line: Int; let n: Int; let spoken: Bool }
    struct Trash { let note: MeetingNote; let sound: URL?; let bytes: Int64; let shared: Bool }  // shared: with another note

    @Published private(set) var notes: [MeetingNote] = []
    @Published private(set) var loaded = false
    @Published var picked: String? { didSet { if picked != oldValue { opened() } } }
    @Published var query = "" { didSet { if query != oldValue { look() } } }
    @Published private(set) var found: [String: MeetingNote.Found]?  // by note; nil when nothing is searched for
    @Published private(set) var words: [String] = []                 // the words `found` is for
    @Published private(set) var hit = 0          // which of the open note's hits is shown
    @Published private(set) var jump: Jump?      // where the open note should be scrolled to
    @Published private(set) var speaking: Int?   // the line being heard
    @Published private(set) var spot: Spot?      // the line he was brought to from the ask field (Find.swift)
    @Published private(set) var sound: Bool?     // whether the open note has any; nil until that is known
    @Published var following = true              // keeps the line being heard in view, until he scrolls away
    @Published var trash: Trash?                 // asks first
    @Published var naming: Naming?               // the voice he is asked to name
    @Published var error = ""
    let folder: URL
    let player = MeetingPlayer()
    let todos = TodosModel()
    let people = PeopleModel()                   // the sidebar's other half: People.swift
    let after = AfterModel()                     // writing up again, and follow-ups: After.swift
    var throwAway: (URL) throws -> Void = { try FileManager.default.trashItem(at: $0, resultingItemURL: nil) }

    private let work = DispatchQueue(label: "righthand.meetings", qos: .userInitiated)
    private var known: [String: MeetingNote] = [:]   // on `work` only
    private var looking: DispatchWorkItem?
    private var timer: Timer?
    private var wanted: String?                      // the note to open once the folder has been read
    private var wantedSpot: Spot?                    // and the line in it

    init(folder: URL = MEETINGS_DIR) {
        self.folder = folder
        todos.all = true
        player.onMove = { [weak self] s in self?.moved(to: s) }
        after.changed = { [weak self] in self?.load() }
    }

    var note: MeetingNote? { notes.first { $0.id == picked } }
    var listed: [MeetingNote] { found.map { f in notes.filter { f[$0.id] != nil } } ?? notes }
    /// One group for each day, the newest first.
    var days: [(day: String, notes: [MeetingNote])] {
        var out: [(day: String, notes: [MeetingNote])] = []
        for n in listed { if out.last?.day == n.day { out[out.count - 1].notes.append(n) } else { out.append((n.day, [n])) } }
        return out
    }
    var hits: [Int] { picked.flatMap { found?[$0]?.hits } ?? [] }

    // MARK: reading

    /// The window is open: a note that is written or changed meanwhile shows up by itself.
    /// name: the note to open, by its name, its path or part of its name; without one, the last one looked at.
    func watch(_ name: String? = nil, at spot: Spot? = nil) {
        wantedSpot = spot
        wanted = name.map { ($0 as NSString).lastPathComponent }.flatMap { $0.isEmpty ? nil : $0 }
        error = ""
        people.opened(for: wanted)
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.load() }
        load()
    }
    func rest() { timer?.invalidate(); timer = nil; player.pause() }

    func load() {
        after.load()
        work.async {
            let now = MeetingNote.all(in: self.folder, known: self.known)
            self.known = Dictionary(uniqueKeysWithValues: now.map { ($0.id, $0) })
            DispatchQueue.main.async { self.take(now) }
        }
    }

    private func take(_ now: [MeetingNote]) {
        let before = note, place = listed.firstIndex { $0.id == picked } ?? 0
        if now != notes || !loaded {
            notes = now; loaded = true
            if found != nil { look() }
        }
        if people.on, people.away { people.load() }
        if let w = wanted {
            wanted = nil
            let bare = w.lowercased().hasSuffix(".md") ? String(w.dropLast(3)) : w
            let hit = notes.first { $0.id == bare + ".md" } ?? notes.first { $0.id.localizedCaseInsensitiveContains(bare) }
            query = hit == nil ? bare : ""   // no such note: the words are looked for instead
            if let hit { picked = hit.id }
            if hit != nil, let s = wantedSpot { spot = s; go(to: s.line) }
            wantedSpot = nil
        }
        if note == nil { picked = listed.indices.contains(place) ? listed[place].id : listed.last?.id }  // gone: the one that took its place
        else if let before, before.id == picked, before != note || !todos.error.isEmpty { todos.load() }  // changed, or the service was away
    }

    private func opened() {
        speaking = nil; following = true; hit = 0; jump = nil; sound = nil; spot = nil
        guard let note else { player.open(nil); return }
        player.open(soundFolder(note)) { [weak self] ok in if self?.picked == note.id { self?.sound = ok } }
        todos.load()
        toHit(0)
    }

    /// Where its sound is. Only ever a folder of .audio next to the notes, whatever the note says.
    func soundFolder(_ n: MeetingNote) -> URL? {
        let d = folder.appendingPathComponent(".audio").appendingPathComponent(n.session)
        var isFolder: ObjCBool = false
        return !n.session.isEmpty && FileManager.default.fileExists(atPath: d.path, isDirectory: &isFolder) && isFolder.boolValue ? d : nil
    }

    /// The to-do of the assistant service that a "- [ ]" line is. nil while it has not answered.
    func todo(_ line: MeetingNote.Line, in n: MeetingNote) -> Todo? {
        todos.todos.first { $0.line == line.id && ($0.note as NSString).lastPathComponent == n.id }
    }

    // MARK: searching

    private func look() {
        looking?.cancel()
        let w = MeetingNote.words(query), notes = notes
        if w.isEmpty { found = nil; words = []; return }
        let job = DispatchWorkItem { [weak self] in
            let got = Dictionary(uniqueKeysWithValues: notes.compactMap { n in n.find(w).map { (n.id, $0) } })
            DispatchQueue.main.async {
                guard let self, MeetingNote.words(self.query) == w else { return }
                let same = self.words == w
                self.found = got; self.words = w
                self.hit = max(0, min(self.hit, self.hits.count - 1))  // the note may have changed under it
                if got[self.picked ?? ""] == nil { self.picked = self.listed.first?.id } else if !same { self.toHit(0) }
            }
        }
        looking = job
        work.async(execute: job)
    }

    /// Scrolls to one of the places the searched words are in; after the last comes the first.
    func toHit(_ i: Int) {
        let h = hits
        guard !h.isEmpty else { return }
        hit = (i + h.count) % h.count
        following = false
        go(to: h[hit])
    }

    private func go(to line: Int, spoken: Bool = false) { jump = Jump(line: line, n: (jump?.n ?? 0) + 1, spoken: spoken) }

    /// A meeting, and the line of it that is meant: from the page of a person.
    func show(_ name: String, line: Int?) { query = ""; picked = name; if let line { go(to: line) } }

    // MARK: listening

    /// The sound of an old meeting would be recorded into the one going on.
    private var free: Bool {
        error = Health.shared.recording() ? "A call is being recorded, and this would be heard in it. Listen after the call." : ""
        return error.isEmpty
    }

    func hear(_ s: MeetingNote.Spoken) {
        guard sound == true, let at = s.at, free else { return }
        speaking = s.id; following = true
        player.play(from: at)
    }

    func playOrPause() -> Bool {
        guard sound == true else { return false }
        if player.playing { player.pause() } else if free { following = true; player.play() }
        return true
    }

    func follow() { following = true; if let speaking { go(to: speaking, spoken: true) } }

    private func moved(to s: Double) {
        guard let lines = note?.spoken, let last = lines.last(where: { ($0.at ?? .infinity) <= s }) else { speaking = nil; return }
        // Two lines can begin in the same second. The one he clicked stays the one that is lit.
        if let speaking, lines.first(where: { $0.id == speaking })?.at == last.at { return }
        speaking = lines.first { $0.at == last.at }?.id
        if following, let speaking { go(to: speaking, spoken: true) }
    }

    // MARK: doing something with a note

    /// "Speaker 2 is Priya": the assistant service puts the name in the note, which is read again.
    func name(_ v: Naming, _ name: String) {
        var req = URLRequest(url: AGENT.appendingPathComponent("speaker"))
        req.httpMethod = "POST"; req.timeoutInterval = 15
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["note": v.note, "from": v.who, "to": name])
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                self.error = got?["changed"] != nil ? "" : got?["error"] as? String ?? "The assistant service is not answering, so the name could not be written."
                self.load()
            }
        }.resume()
    }

    func copySummary(_ n: MeetingNote) { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(n.summary, forType: .string) }

    func openFile(_ n: MeetingNote) { NSWorkspace.shared.open(n.url) }
    func showInFinder(_ n: MeetingNote) { NSWorkspace.shared.activateFileViewerSelecting([n.url]) }

    func askToTrash(_ n: MeetingNote) {
        // written up twice, two notes share one recording: then it stays for the other
        let shared = !n.session.isEmpty && notes.contains { $0.id != n.id && $0.session == n.session }
        let sound = shared ? nil : soundFolder(n)
        let files = sound.flatMap { try? FileManager.default.contentsOfDirectory(at: $0, includingPropertiesForKeys: [.fileSizeKey]) } ?? []
        let bytes = files.filter { ["pcm", "wav"].contains($0.pathExtension) }.reduce(Int64(0)) { $0 + Int64((try? $1.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0) }
        trash = Trash(note: n, sound: sound, bytes: bytes, shared: shared)
    }

    func moveToTrash(_ t: Trash) {
        error = ""
        if t.note.id == picked { player.open(nil) }
        work.async {
            var said = ""
            do {
                try self.throwAway(t.note.url)
                do { if let s = t.sound { try self.throwAway(s) } }
                catch { said = "The note is in the Trash, but its sound could not be moved there: \(error.localizedDescription)" }
            } catch { said = "Not moved to the Trash: \(error.localizedDescription)" }
            DispatchQueue.main.async { self.error = said; self.load() }
        }
    }
}

extension MeetingsModel.Trash {
    /// Exactly what goes, for the question before it does.
    var says: String {
        let open = note.parts.flatMap(\.lines).filter { if case .box(" ") = $0.kind { return true } else { return false } }.count
        let size = ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
        return (bytes > 0 ? "Its note, with the summary and the transcript, and its sound (\(size)) go to the Trash." : "Its note, with the summary and the transcript, goes to the Trash.")
            + (shared ? " Its sound stays, because another note was written from it." : "")
            + (open > 0 ? " \(open == 1 ? "Its open to-do goes" : "Its \(open) open to-dos go") with it." : "")
            + " Nothing is deleted for good until you empty the Trash."
    }
}

// MARK: - The window

struct MeetingsView: View {
    @ObservedObject var m: MeetingsModel
    @ObservedObject var people: PeopleModel
    @State private var searching = false
    @State private var name = ""

    init(m: MeetingsModel) { self.m = m; people = m.people }

    var body: some View {
        NavigationSplitView {
            PeopleSidebar(p: people, m: m) { list }.navigationSplitViewColumnWidth(min: 210, ideal: 270, max: 380)
        } detail: {
            Group {
                if people.on { PersonDetail(p: people, m: m, todos: m.todos) }
                else if let n = m.note { MeetingDetail(m: m, todos: m.todos, note: n) }
                else if m.loaded, m.notes.isEmpty { empty }
                else { Color.clear }
            }
            .navigationSplitViewColumnWidth(min: 380, ideal: 640)
        }
        .searchable(text: people.on ? $people.query : $m.query, isPresented: $searching, placement: .sidebar, prompt: "Search")
        .background { Button("Search") { searching = true }.keyboardShortcut("f").hidden() }
        .navigationTitle("Meetings")
        .toolbar { if people.on { WhoIsWho(p: people) } else { actions } }
        .frame(minWidth: 600, minHeight: 380)
        .alert("Move “\(m.trash?.note.title ?? "")” to the Trash?", isPresented: Binding(get: { m.trash != nil }, set: { if !$0 { m.trash = nil } }), presenting: m.trash) { t in
            Button("Move to Trash", role: .destructive) { m.moveToTrash(t) }
            Button("Cancel", role: .cancel) {}
        } message: { Text($0.says) }
        .alert("Who is \(m.naming?.who ?? "")?", isPresented: Binding(get: { m.naming != nil }, set: { if !$0 { m.naming = nil } }), presenting: m.naming) { who in
            TextField("Name", text: $name)
            Button("Save") { m.name(who, name) }.disabled(name.trimmingCharacters(in: .whitespaces).isEmpty)
            Button("Cancel", role: .cancel) {}
        } message: { _ in Text("The name goes into this note: its transcript, its summary and its action items.") }
        .modifier(AfterSheets(m: m, a: m.after))
        .onChange(of: m.naming) { _, now in name = (now?.who).map { $0.hasPrefix("Speaker ") || $0 == "Others" ? "" : $0 } ?? "" }
    }

    private var list: some View {
        VStack(spacing: 0) {
            List(selection: $m.picked) {
                ForEach(m.days, id: \.day) { d in
                    Section(TodosModel.dayName(d.day)) {
                        ForEach(d.notes) { n in MeetingRow(note: n, found: m.found?[n.id], words: m.words).tag(n.id).contextMenu { menu(n) } }
                    }
                }
            }
            .onKeyPress(.space) { m.playOrPause() ? .handled : .ignored }  // here only: further out, the search field would lose its spaces
            .overlay {
                if m.loaded, m.found != nil, m.listed.isEmpty { ContentUnavailableView.search(text: m.query) }
                else if !m.loaded { ProgressView().controlSize(.small) }
            }
            AfterBar(m: m, a: m.after)
            Divider()
            Button { NSWorkspace.shared.open(m.folder) } label: { Label("Open Meetings Folder", systemImage: "folder") }
                .buttonStyle(.plain).foregroundStyle(.secondary).font(.callout)
                .padding(.horizontal, 16).padding(.vertical, 9).frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var empty: some View {
        ContentUnavailableView {
            Label("No Meetings Yet", systemImage: "person.2.wave.2")
        } description: { Text("When a call ends, its notes and its transcript show up here.") }
    }

    @ToolbarContentBuilder private var actions: some ToolbarContent {
        ToolbarItemGroup(placement: .primaryAction) {
            Group {
                Button { m.note.map(m.copySummary) } label: { Label("Copy Summary", systemImage: "doc.on.doc") }
                    .help("Copy the summary, decisions, action items and open questions")
                AfterButtons(m: m, a: m.after)
                Button { m.note.map(m.openFile) } label: { Label("Open in Default App", systemImage: "arrow.up.forward.app") }
                    .help("Open the note in your app for Markdown files")
                Button { m.note.map(m.showInFinder) } label: { Label("Show in Finder", systemImage: "folder") }.help("Show the note in Finder")
                Button { m.note.map(m.askToTrash) } label: { Label("Move to Trash…", systemImage: "trash") }.help("Move this meeting to the Trash")
            }
            .disabled(m.note == nil)
        }
    }

    @ViewBuilder private func menu(_ n: MeetingNote) -> some View {
        Button("Copy Summary") { m.copySummary(n) }
        AfterMenu(a: m.after, note: n)
        Button("Open in Default App") { m.openFile(n) }
        Button("Show in Finder") { m.showInFinder(n) }
        Divider()
        Button("Move to Trash…") { m.askToTrash(n) }
    }
}

private struct MeetingRow: View {
    let note: MeetingNote, found: MeetingNote.Found?, words: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(marked(AttributedString(note.title), words)).lineLimit(1).reads(rightToLeft: readsRightToLeft(note.title))
            let facts = [note.time, note.app, note.length].filter { !$0.isEmpty }.joined(separator: " · ")
            if !facts.isEmpty { Text(facts).font(.subheadline).foregroundStyle(.secondary).lineLimit(1) }
            if let found {
                let more = found.hits.count - 1
                Text(found.label + (more > 0 ? ", and \(more) more" : "")).font(.caption.weight(.medium)).foregroundStyle(.secondary).lineLimit(1).padding(.top, 2)
                if !found.hits.isEmpty {
                    Text(marked(AttributedString(around(found.text)), words)).font(.caption).foregroundStyle(.secondary)
                        .lineLimit(2).reads(rightToLeft: readsRightToLeft(found.text))
                }
            }
        }
        .padding(.vertical, 3)
    }

    /// The words, and a little of what is before them: a turn in a transcript can be many lines long.
    private func around(_ s: String) -> String {
        let hits = words.compactMap { s.range(of: $0, options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive])?.lowerBound }
        guard let first = hits.min(), s.distance(from: s.startIndex, to: first) > 32 else { return s }
        let cut = s[s.index(first, offsetBy: -28)...]
        return "…" + (cut.firstIndex(of: " ").map { cut[cut.index(after: $0)...] } ?? cut)
    }
}

private struct MeetingDetail: View {
    @ObservedObject var m: MeetingsModel
    @ObservedObject var todos: TodosModel
    let note: MeetingNote

    var body: some View {
        ScrollViewReader { view in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    heading.id(MeetingNote.top)
                    ForEach(note.parts) { part($0) }
                    if !note.spoken.isEmpty { transcript }
                }
                .frame(maxWidth: 720).padding(.horizontal, 24).padding(.vertical, 20).frame(maxWidth: .infinity)
            }
            .id(note.id)                                   // another meeting starts at its top
            .modifier(OnOwnScroll { m.following = false })
            .onAppear { go(view) }
            .onChange(of: m.jump) { go(view) }
        }
        .safeAreaInset(edge: .top, spacing: 0) { if m.found != nil, !m.hits.isEmpty { hits } }
        .safeAreaInset(edge: .bottom, spacing: 0) { if m.sound == true { PlayerBar(m: m, p: m.player) } }
    }

    private func go(_ view: ScrollViewProxy) {
        guard let j = m.jump else { return }
        DispatchQueue.main.async {  // once what is to be shown is there
            withAnimation(j.spoken ? .easeInOut(duration: 0.3) : nil) { view.scrollTo(j.line, anchor: j.spoken ? UnitPoint(x: 0.5, y: 0.3) : .center) }
        }
    }

    private var heading: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(marked(AttributedString(note.title))).font(.title2.weight(.semibold)).textSelection(.enabled).reads(rightToLeft: readsRightToLeft(note.title))
            Text([note.date, note.time, note.app, note.length].filter { !$0.isEmpty }.joined(separator: " · ")).foregroundStyle(.secondary).textSelection(.enabled)
            if !m.error.isEmpty { Label(m.error, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange).padding(.top, 4) }
            AfterLine(a: m.after, note: note)
        }
        .padding(.bottom, 6)
    }

    @ViewBuilder private func part(_ p: MeetingNote.Part) -> some View {
        if !p.title.isEmpty { Text(p.title).font(.headline).padding(.top, 16).padding(.bottom, 6) }
        ForEach(p.lines) { l in
            switch l.kind {
            case .box(let c): box(l, c)
            case .bullet:
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("•").foregroundStyle(.secondary)
                    words(l)
                }
                .padding(.vertical, 3).reads(rightToLeft: readsRightToLeft(l.text))
            case .text:
                words(l).foregroundStyle(l.text.hasPrefix("None") && l.text.count < 20 ? .secondary : .primary)
                    .padding(.vertical, 3).reads(rightToLeft: readsRightToLeft(l.text))
            }
        }
        if !todos.error.isEmpty, p.lines.contains(where: { if case .box = $0.kind { return true } else { return false } }) {
            Text(todos.todos.isEmpty ? "The assistant service is not answering, so these cannot be ticked here right now." : todos.error)
                .font(.caption).foregroundStyle(.orange).padding(.top, 4)
        }
    }

    /// The searched words to mark in a line: none where they do not count as found, and brighter in the place shown now.
    private func marks(_ line: Int) -> (words: [String], how: Mark) {
        let h = m.hits
        if m.found == nil, let s = m.spot { return s.line == line ? (s.words, .bright) : ([], .yellow) }
        return h.contains(line) ? (m.words, h[min(m.hit, h.count - 1)] == line ? .bright : .yellow) : ([], .yellow)
    }

    private func words(_ l: MeetingNote.Line) -> some View {
        let k = marks(l.id)
        return Text(marked(inlineMarkdown(l.text), k.words, k.how)).lineSpacing(3).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
    }

    /// A to-do, as in the to-dos window. Until the assistant service has named it, it is only shown.
    @ViewBuilder private func box(_ l: MeetingNote.Line, _ inside: String) -> some View {
        if let t = m.todo(l, in: note) {
            let k = marks(l.id)
            TodoRow(m: todos, t: t)
                .background(k.words.isEmpty ? .clear : Color(nsColor: .findHighlightColor).opacity(k.how == .bright ? 0.4 : 0.2), in: RoundedRectangle(cornerRadius: 5))
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 9) {
                Image(systemName: inside == " " ? "circle" : inside == "-" ? "minus.circle" : "checkmark.circle.fill").foregroundStyle(.tertiary)
                words(l).strikethrough(inside != " ").foregroundStyle(inside == " " ? .primary : .secondary)
            }
            .padding(.vertical, 3).reads(rightToLeft: readsRightToLeft(l.text))
        }
    }

    @ViewBuilder private var transcript: some View {
        HStack(alignment: .firstTextBaseline) {
            Text("Transcript").font(.headline)
            Spacer()
            if m.sound == false { Text(note.session.isEmpty ? "The note does not say where its sound is." : "The sound of this meeting has been deleted.").font(.callout).foregroundStyle(.secondary) }
        }
        .padding(.top, 20).padding(.bottom, 6)
        ForEach(note.spoken) { s in
            SpokenRow(s: s, colour: note.colour(s.who), now: m.speaking == s.id, marks: marks(s.id),
                      hear: m.sound == true && s.at != nil ? { m.hear(s) } : nil,
                      name: s.who.isEmpty || s.who == "Me" ? nil : { m.naming = .init(who: s.who, note: note.id) })
        }
    }

    private var hits: some View {
        HStack(spacing: 10) {
            Text(m.hits.count == 1 ? "In one place" : "\(m.hit + 1) of \(m.hits.count) places").font(.callout).foregroundStyle(.secondary).monospacedDigit()
            Spacer()
            if m.hits.count > 1 {
                Button { m.toHit(m.hit - 1) } label: { Image(systemName: "chevron.up") }.help("The place before").accessibilityLabel("The place before")
                Button { m.toHit(m.hit + 1) } label: { Image(systemName: "chevron.down") }.help("The next place").accessibilityLabel("The next place")
            }
        }
        .buttonStyle(.borderless).padding(.horizontal, 24).padding(.vertical, 7).background(.bar)
        .overlay(alignment: .bottom) { Divider() }
    }
}

/// What was said in one turn. Clicking it plays the meeting from there.
private struct SpokenRow: View {
    let s: MeetingNote.Spoken, colour: Color, now: Bool, marks: (words: [String], how: Mark)
    let hear: (() -> Void)?
    let name: (() -> Void)?
    @State private var hover = false

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Capsule().fill(colour.opacity(s.who.isEmpty ? 0 : now ? 1 : 0.7)).frame(width: 3)
            VStack(alignment: .leading, spacing: 2) {
                if !(s.who + s.stamp).isEmpty {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        if s.named, !s.who.isEmpty { Text(marked(AttributedString(s.who), marks.words, marks.how)).fontWeight(.semibold) }
                        Text(s.stamp).foregroundStyle(.secondary).monospacedDigit()
                        if hover, s.named, let name, s.who.hasPrefix("Speaker ") {
                            Button("Who is this?", action: name).buttonStyle(.link).font(.caption)
                        }
                        if hear != nil { Image(systemName: now ? "speaker.wave.2.fill" : "play.fill").foregroundStyle(Color.accentColor).opacity(now || hover ? 1 : 0) }
                    }
                    .font(.callout)
                }
                text
            }
        }
        .padding(.vertical, 5).padding(.horizontal, 8)
        .reads(rightToLeft: s.rtl)
        .background(RoundedRectangle(cornerRadius: 6).fill(now ? Color.accentColor.opacity(0.13) : hover && hear != nil ? Color.primary.opacity(0.05) : .clear))
        .padding(.horizontal, -8)
        .contentShape(Rectangle())
        .onHover { hover = $0 }
        .onTapGesture { hear?() }
        .contextMenu {
            if let hear { Button("Play from Here", action: hear) }
            if let name { Button(s.who.hasPrefix("Speaker ") || s.who == "Others" ? "Say Who \(s.who) Is…" : "Change the Name \(s.who)…", action: name) }
            Button("Copy") { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(s.text, forType: .string) }
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(hear == nil ? [] : .isButton)
    }

    /// Without sound there is nothing to click for, so the words can be selected.
    @ViewBuilder private var text: some View {
        let t = Text(marked(AttributedString(s.text), marks.words, marks.how)).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
        if hear == nil { t.textSelection(.enabled) } else { t }
    }
}

private struct PlayerBar: View {
    @ObservedObject var m: MeetingsModel
    @ObservedObject var p: MeetingPlayer
    @State private var held: Double?     // where the slider is while he holds it

    var body: some View {
        VStack(spacing: 4) {
            HStack(spacing: 12) {
                Button { _ = m.playOrPause() } label: { Image(systemName: p.playing ? "pause.fill" : "play.fill").font(.title3).frame(width: 22, height: 22) }
                    .buttonStyle(.borderless).help(p.playing ? "Pause" : "Play").accessibilityLabel(p.playing ? "Pause" : "Play")
                Text(clock(held ?? p.position)).frame(minWidth: 36, alignment: .trailing)
                Slider(value: Binding(get: { held ?? p.position }, set: { held = $0 }), in: 0...max(p.duration, 1)) { holding in
                    if !holding, let to = held { m.following = true; p.seek(to: to); held = nil }
                }
                .controlSize(.small).accessibilityLabel("Position")
                Text(clock(p.duration)).foregroundStyle(.secondary)
                if p.playing, !m.following, m.speaking != nil {
                    Button { m.follow() } label: { Image(systemName: "text.line.first.and.arrowtriangle.forward") }.buttonStyle(.borderless)
                        .help("Go to what is being said").accessibilityLabel("Go to what is being said")
                }
                Picker("Speed", selection: $p.speed) { Text("1×").tag(1.0); Text("1.5×").tag(1.5); Text("2×").tag(2.0) }
                    .pickerStyle(.segmented).labelsHidden().fixedSize().controlSize(.small).help("Speed")
            }
            .font(.callout).monospacedDigit()
            if !p.error.isEmpty { Text(p.error).font(.caption).foregroundStyle(.orange).frame(maxWidth: .infinity, alignment: .leading) }
        }
        .padding(.horizontal, 20).padding(.vertical, 10).background(.bar)
        .overlay(alignment: .top) { Divider() }
    }
}

/// Tells when he scrolls himself, and not when it was scrolled for him. (macOS 14 cannot tell the two apart.)
private struct OnOwnScroll: ViewModifier {
    let action: () -> Void
    init(_ action: @escaping () -> Void) { self.action = action }
    func body(content: Content) -> some View {
        if #available(macOS 15, *) { content.onScrollPhaseChange { _, now in if now == .interacting { action() } } } else { content }
    }
}

final class MeetingsWindow: NSObject, NSWindowDelegate {
    private(set) lazy var model = MeetingsModel()
    private(set) lazy var window: NSWindow = {
        let w = NSWindow(contentViewController: NSHostingController(rootView: MeetingsView(m: model)))
        w.title = "Meetings"
        w.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        w.isReleasedWhenClosed = false
        w.delegate = self
        w.setContentSize(NSSize(width: 980, height: 680))
        w.center()
        w.setFrameAutosaveName("RighthandMeetings")
        return w
    }()

    private var opened = false

    func show(note: String? = nil, at spot: Spot? = nil) {
        opened = true
        model.watch(note, at: spot)
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ n: Notification) { model.rest() }

    func quiet() { if opened { model.player.pause() } }
}
