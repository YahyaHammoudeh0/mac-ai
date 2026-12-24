// Tests of the clock of a recording's tracks, of what counts as the right Option key, of the names of calls in a browser
// and of which display a window is on. Nothing is recorded, typed or shown.
//
//   swiftc -O -swift-version 5 -parse-as-library app/Sound.swift app/Rules.swift tests/test_sound.swift -o /tmp/sound && /tmp/sound

import AVFoundation
import Foundation

func log(_ s: String) {}

@main struct SoundTests {
    static var failed = 0
    static func check(_ ok: Bool, _ what: String) { if !ok { failed += 1; print("FAILED: \(what)") } }

    static func main() {
        let piece = 2730.0 / 16000, bytes = 5460
        // an hour without a gap: nothing is put in, also when pieces are told of a little early or late
        var c = SoundClock(began: 100), put = 0, at = 100.05
        for i in 0..<Int(3600 / piece) { put += c.take(bytes, start: at + (i % 3 == 0 ? 0.03 : -0.02)); at += piece }
        check(put == 0, "silence in a track without gaps: \(put)")

        // AirPods taken out: 4.2 s are missing, and what follows stands where it was said
        at += 4.2
        put = c.take(bytes, start: at)
        check(abs(Double(put) / SoundClock.rate - 4.25) < 0.1, "a gap of 4.2 s was filled with \(Double(put) / SoundClock.rate) s")
        check(put % 2 == 0, "half a sample")
        check(abs(Double(c.bytes - bytes) / SoundClock.rate - (at - 100)) < 0.01, "after the gap the track is off by \(Double(c.bytes - bytes) / SoundClock.rate - (at - 100)) s")
        put = 0
        for _ in 0..<100 { at += piece; put += c.take(bytes, start: at) }
        check(put == 0, "silence after the gap: \(put)")

        // many short gaps, none long enough by itself: they do not add up
        for _ in 0..<50 { at += piece + 0.2; put += c.take(bytes, start: at) }
        check(abs(Double(c.bytes - bytes) / SoundClock.rate - (at - 100)) < 0.6, "short gaps added up")

        // the other track only begins with the first program that plays something, 40 s into the call
        var s = SoundClock(began: 100)
        check(abs(Double(s.take(bytes, start: 140)) / SoundClock.rate - 40) < 0.01, "a late beginning")
        // a time that makes no sense is not turned into gigabytes of silence
        var odd = SoundClock(began: 100)
        check(odd.take(bytes, start: 1e9) == 0 && odd.take(bytes, start: -5) == 0 && odd.take(bytes, start: .nan) == 0 && odd.take(bytes, start: -.infinity) == 0, "a senseless time")

        // through a file: all of it arrives, silence and sound in their places
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("righthand-sound-\(getpid())")
        FileManager.default.createFile(atPath: url.path, contents: nil)
        let f = SoundFile(try! FileHandle(forWritingTo: url), now: 0)
        let one = Data(repeating: 1, count: 3200)
        f.write(one, start: 0); f.write(one, start: 0.1); f.write(one, start: 70.2)
        f.close()
        let got = try! Data(contentsOf: url)
        try? FileManager.default.removeItem(at: url)
        check(got.count == Int(70.3 * 32000) && got[6399] == 1 && got[6400] == 0 && got[got.count - 3201] == 0 && got[got.count - 3200] == 1, "the file: \(got.count) bytes")
        check(abs(f.filled - 70) < 0.01 && f.pieces == 3, "what is said of it")

        // subtitles want only what is heard
        FileManager.default.createFile(atPath: url.path, contents: nil)
        let now = SoundFile(try! FileHandle(forWritingTo: url), now: 0, fills: false)
        now.write(one, start: 50); now.close()
        check((try! Data(contentsOf: url)).count == 3200, "subtitles got silence")
        try? FileManager.default.removeItem(at: url)

        // patience: 2, 4, 8 ... 30 s, and at once again when it has worked
        var p = Patience()
        check(p.ready(at: 0), "not ready at first")
        check(p.grace == 4, "a device's first sound")
        p.failed(at: 10); check(p.grace == 8 && !p.ready(at: 11.9) && p.ready(at: 12), "after one failure")
        for _ in 0..<9 { p.failed(at: 100) }
        check(!p.ready(at: 129) && p.ready(at: 130), "after many")
        p.worked(); check(p.ready(at: 100), "after it has worked")

        // the keys: raw flags as macOS sends them (0x80000 any Option, 0x20 the left one, 0x40 the right one)
        check(isRightOptionDown(0x80140) && isRightOptionDown(0x80160), "right Option down, alone and with the left one")
        check(!isRightOptionDown(0x80120), "the right one came up while the left one is held")
        check(!isRightOptionDown(0x100) && isRightOptionDown(0x80000), "all up; and a key sent by a program")

        for (title, name) in [("Meet - abc-defg-hij", "Google Meet"), ("Meet: Weekly planning - Brave", "Google Meet"), ("Planning | Microsoft Teams", "Teams"),
                              ("Zoom Meeting", "Zoom"), ("Launch Meeting - Zoom", nil), ("Meeting notes - Google Docs", nil), ("Meet the team | Acme", nil),
                              ("Our teams at work", nil), ("Inbox (3) - Gmail", nil), ("", nil)] as [(String, String?)] {
            check(serviceNamed(in: title) == name, "\(title) was taken for \(serviceNamed(in: title) ?? "nothing")")
        }

        let two: [(id: CGDirectDisplayID, bounds: CGRect)] = [(1, CGRect(x: 0, y: 0, width: 1728, height: 1117)), (7, CGRect(x: -1920, y: -300, width: 1920, height: 1080))]
        check(displayHolding(CGRect(x: 100, y: 100, width: 800, height: 600), among: two) == 1, "a window on the first display")
        check(displayHolding(CGRect(x: -1500, y: -200, width: 800, height: 600), among: two) == 7, "a window on the second display")
        check(displayHolding(CGRect(x: -700, y: 100, width: 800, height: 600), among: two) == 7, "a window mostly on the second display")
        check(displayHolding(CGRect(x: 5000, y: 5000, width: 800, height: 600), among: two) == nil, "a window on neither")

        let env = "# mine\nA=1\nRIGHTHAND_ASSISTANT_MODEL=claude-opus-5-5\nB='two words'\n"
        check(settingLine(env, "RIGHTHAND_ASSISTANT_MODEL", "opus") == "# mine\nA=1\nRIGHTHAND_ASSISTANT_MODEL=\"opus\"\nB='two words'\n", "a line in the place of the old one")
        check(settingLine(env, "RIGHTHAND_ASSISTANT_MODEL", "") == "# mine\nA=1\nB='two words'\n", "a line taken out")
        check(settingLine("A=1", "C", "x") == "A=1\nC=\"x\"\n" && settingLine("C=1\nC=2\n", "C", "x") == "C=\"x\"\n", "a new line; and one that was there twice")
        check(settingLine("RIGHTHAND_ASSISTANT_MODEL_OLD=1\n", "RIGHTHAND_ASSISTANT_MODEL", "") == "RIGHTHAND_ASSISTANT_MODEL_OLD=1\n", "a line that only begins like it")

        print(failed == 0 ? "OK" : "\(failed) failed")
        exit(failed == 0 ? 0 : 1)
    }
}
