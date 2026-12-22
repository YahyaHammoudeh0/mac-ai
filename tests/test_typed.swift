// Tries app/TypedText.swift, which decides how much of an app's text a dictation may delete again: only what is seen
// to be its own words. No window, no permission.
//
//     swiftc -O -parse-as-library app/TypedText.swift tests/test_typed.swift -o /tmp/typed && /tmp/typed
import Foundation

@main struct T {
    static func main() {
        var bad = 0
        func check(_ got: TypedText.Seen, _ want: TypedText.Seen, _ what: String) { if got != want { bad += 1; print("BAD ", what, got) } }
        let typed = "Send the address to Tom. It is ready."
        func see(_ gone: String, _ before: String?, _ all: String = typed) -> TypedText.Seen { TypedText.look(for: gone, of: all, before: before) }

        check(see(" It is ready.", "own words. " + typed), .ours(13), "what was typed stands there")
        check(see(" It is ready.", typed), .ours(13), "and nothing before it")
        check(see("It’s \"so\"...", "own. It\u{2019}s \u{201C}so\u{201D}\u{2026}", "It's \"so\"..."), .ours(10), "quotes and dots the app has made nicer: two characters fewer to delete")
        check(see("\nBuy eggs", "Buy milk\u{2028}Buy eggs", "Buy milk\nBuy eggs"), .ours(9), "another kind of line end")
        check(see(" سطر", "كلام قديم. اول سطر", "اول سطر"), .ours(4), "Arabic")
        check(see(" It is ready.", "own words. Send the address to Tom. It was read"), .changed, "a word was changed")
        check(see(" to Tom. It is ready.", "own words. Send the address to Thomas. It is ready."), .changed, "one further back")
        check(see(" It is ready.", "own words. Send the address"), .changed, "the app has swallowed the end of it")
        check(see(" It is ready.", "Something else altogether, in another place."), .other, "the app speaks of something else")
        check(see(" is", "Nobody knows where Leo is", "The export is"), .other, "his own text that happens to end alike")
        check(see(".", "Shopping for the weekend.", "The export is ready."), .other, "many a text ends in a full stop")
        check(see(" is", "own words. The export is", "The export is"), .ours(3), "and ours does too")
        check(see(" It is ready.", "ready."), .other, "an editor that shows the last word only")
        check(see(" It is ready.", ""), .other, "an empty field: it was sent, or cleared")
        check(see(" It is ready.", nil), .unknown, "an app that says nothing")

        // Whatever stands there, what may be deleted is never more than the dictated words themselves.
        var seed: UInt64 = 42
        func roll(_ n: Int) -> Int { seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17; return Int(seed % UInt64(n)) }
        let bits = ["Tom", " ", "it", "...", "\u{2026}", "\"", "\u{201C}", "\n", "سطر", ".", "ready", "'", "\u{2019}", "\u{A0}"]
        for _ in 0..<20_000 {
            let own = (0..<roll(6)).map { _ in bits[roll(bits.count)] }.joined() + "|", said = (0..<1 + roll(8)).map { _ in bits[roll(bits.count)] }.joined()
            if case .ours(let n) = see(said, own + said, said), TypedText.plain(String((own + said).suffix(n))) != TypedText.plain(said) || (own + said).suffix(n).contains("|") {
                bad += 1; print("BAD  reaches into his own text:", (own + said).debugDescription, n)
            }
        }

        // An app that does not show its text: finished lines are left as they are.
        func line(_ a: String, _ b: String, _ gone: Int?, _ add: String = "") {
            let r = TypedText.lastLine(a, b)
            if r?.gone != gone || (r != nil && r!.add != add) { bad += 1; print("BAD  last line", a.debugDescription, b.debugDescription, r as Any) }
        }
        line("One\nTwo thr", "One.\nTwo three", 0, "ee")
        line("One\nTwo", "One\nTen\nThree", 2, "en\nThree")
        line("One\nTwo", "One", nil)
        line("One\n", "One\nTwo", 0, "Two")

        print(bad == 0 ? "all right" : "\(bad) BAD"); exit(bad == 0 ? 0 : 1)
    }
}
