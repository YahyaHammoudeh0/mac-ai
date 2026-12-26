// Tests of app/Early.swift: the pause at the end of a spoken question is found, a pause in the middle of one is not taken for
// its end, and words after it are never lost. Made-up sound; give it recordings (16 kHz mono WAV) to try them with room noise.
//   swiftc -O -swift-version 5 -parse-as-library app/Early.swift tests/test_early.swift -o /tmp/early && /tmp/early [a.wav ...]
import Foundation

var bad = 0
func check(_ ok: Bool, _ what: String) { if !ok { bad += 1; print("FAIL", what) } }
var seed: UInt64 = 7
func rnd() -> Double { seed = seed &* 6364136223846793005 &+ 1442695040888963407; return Double(seed >> 33) / Double(1 << 31) * 2 - 1 }

/// A room (noise at `room` dB) with a voice (`dB`) in the given spans, in seconds.
func sound(_ seconds: Double, _ voice: [(Double, Double, Double)], room: Double = -62) -> Data {
    var out = [Int16](), n = Int(seconds * 16000)
    let r = pow(10, room / 20) * 1.7
    out.reserveCapacity(n)
    for i in 0..<n {
        let t = Double(i) / 16000
        var v = rnd() * r
        for (a, b, dB) in voice where t >= a && t < b { v += pow(10, dB / 20) * 1.4 * sin(2 * .pi * 180 * t) * (0.75 + 0.25 * sin(2 * .pi * 4 * t)) }
        out.append(Int16(max(-1, min(1, v)) * 32767))
    }
    n = 0
    return out.withUnsafeBufferPointer { Data(buffer: $0) }
}

/// He speaks into `pcm` in real time (40 ms steps) and lets go at its end. Writing down takes `takes` seconds.
func speak(_ pcm: Data, takes: Double = 0.2) -> (early: [Double], end: Data?, offered: Int) {
    var began: [Double] = [], due: [(Double, Data, (String?) -> Void)] = [], now = 0.0, offered = 0
    let ear = EarlyEar { d, done in began.append(now); due.append((now + takes, d, done)) }
    ear.onText = { _ in offered += 1 }
    var last: Data?
    func settle() { while let i = due.firstIndex(where: { $0.0 <= now }) { let (_, d, done) = due.remove(at: i); last = d; done("\(d.count)") } }
    while now < Double(pcm.count) / 32000 {
        ear.hear(pcm.prefix(Int(now * 16000) * 2)); settle()
        now += 0.04
    }
    var got: String??
    ear.end(pcm) { got = .some($0) }
    now += 1; settle()
    guard let answer = got else { check(false, "no answer at all"); return (began, nil, offered) }
    return (began, answer.flatMap { Int($0) }.map { pcm.prefix($0) }, offered)
}

func wav(_ path: String) -> Data? {
    guard let d = FileManager.default.contents(atPath: path), let r = d.range(of: Data("data".utf8)) else { return nil }
    return d.subdata(in: (r.upperBound + 4)..<d.count)
}
func mixed(_ pcm: Data, room: Double, tail: Double) -> Data {
    var a = pcm.withUnsafeBytes { Array($0.bindMemory(to: Int16.self)) }
    a = [Int16](repeating: 0, count: 4000) + a + [Int16](repeating: 0, count: Int(tail * 16000))
    let r = pow(10, room / 20) * 1.7
    return a.map { Int16(max(-32767, min(32767, Double($0) + rnd() * r * 32767))) }.withUnsafeBufferPointer { Data(buffer: $0) }
}

@main struct Main {
    static func main() {
        // said, then a moment of quiet, then the key comes up: written down before that
        var r = speak(sound(2.0, [(0.3, 1.5, -22)]))
        check(r.end != nil && r.early.count == 1 && r.early[0] < 1.8, "the pause at the end: \(r.early)")
        check(r.offered == 1, "offered to the model once: \(r.offered)")
        // the key comes up while it is still being written down
        r = speak(sound(1.75, [(0.3, 1.5, -22)]))
        check(r.end != nil && r.offered == 0, "still being written down")
        // no pause at all
        r = speak(sound(1.5, [(0.3, 1.5, -22)]))
        check(r.end == nil && r.early.isEmpty, "no pause")
        // a pause in the middle, then more: the first writing is thrown away
        r = speak(sound(4.0, [(0.3, 1.2, -22), (1.9, 3.5, -22)]))
        check(r.early.count == 2 && (r.end?.count ?? 0) > Int(3.5 * 32000), "a pause in the middle: \(r.early), \(r.end?.count ?? 0)")
        // a pause, more words, and up with the key at once: everything is written down anew
        r = speak(sound(2.6, [(0.3, 1.2, -22), (1.9, 2.6, -22)]))
        check(r.end == nil, "words after the pause are not lost")
        // the last word is said lower than the rest
        r = speak(sound(2.5, [(0.3, 1.2, -20), (1.6, 2.3, -40)]))
        check(r.end == nil || r.end!.count >= Int(2.3 * 32000), "a low last word: \(r.end?.count ?? 0)")
        // more words, too low to stand out from a loud room: everything is written down anew rather than cut short
        r = speak(sound(4.0, [(0.3, 1.2, -28), (1.8, 3.8, -45)], room: -42))
        check(r.end == nil || r.end!.count >= Int(3.8 * 32000), "low words in a loud room: \(r.end?.count ?? 0)")
        // it is there also when nobody keeps it: the island waits for its answer
        var late: ((String?) -> Void)?, answer: String?? = nil
        do { let e = EarlyEar { _, done in late = done }; let d = sound(1.8, [(0.3, 1.5, -22)]); e.hear(d); e.end(d) { answer = .some($0) } }
        late?("so"); check(answer == .some("so"), "the island is left waiting")
        // a fan; silence; a click of the key
        r = speak(sound(2.2, [(0.3, 1.5, -22)], room: -45))
        check(r.end != nil, "with a fan: \(r.early)")
        r = speak(sound(2.0, []))
        check(r.end == nil && r.early.isEmpty, "nothing said")
        r = speak(sound(2.0, [(0.5, 0.52, -15)]))
        check(r.end == nil && r.early.isEmpty, "a click is not a word")
        // loud room: rather nothing early than something cut off
        r = speak(sound(2.6, [(0.3, 1.2, -30), (1.9, 2.5, -30)], room: -36))
        check(r.end == nil || r.end!.count >= Int(2.5 * 32000), "a loud room")
        // the writing down fails
        let ear = EarlyEar { _, done in done(nil) }
        var got: String?? = nil
        ear.hear(sound(2.0, [(0.3, 1.5, -22)])); ear.end(sound(2.0, [(0.3, 1.5, -22)])) { got = .some($0) }
        check(got != nil && got! == nil, "what could not be written down is asked for again")

        for path in CommandLine.arguments.dropFirst() {
            guard let pcm = wav(path) else { continue }
            for room in [-65.0, -50, -42] {
                let whole = mixed(pcm, room: room, tail: 0.45), r = speak(whole)
                let voice = Double(pcm.count) / 32000 + 0.25
                print("\((path as NSString).lastPathComponent) room \(Int(room)) dB: \(r.end != nil ? "early" : "anew "), begun \(r.early.map { String(format: "%.2f", $0) }) of \(String(format: "%.2f", voice)) s")
                if let e = r.end { check(Double(e.count) / 32000 > voice - 0.25, "\(path) cut off") }
            }
        }
        print(bad == 0 ? "early: all right" : "early: \(bad) wrong"); exit(bad == 0 ? 0 : 1)
    }
}
