// A spoken question is written down in the pause before he lets go of the key, and its answer got ready.
//
// He stops talking a few tenths of a second before he lets go. Writing down what he said takes 0.2 s and the first word of an
// answer up to a second, and both used to begin only then. Now, once he has been quiet for a moment, what he has said so far is
// written down; if the key then comes up with nothing more said, that is the question. The model may begin on it as well
// (AssistantModel.prepare), but it is held at the first thing it would do: until the key is up and the question is the same, no
// step is taken and nothing is shown. If he goes on talking, all of it is thrown away.

import Foundation

/// Where he has spoken in a recording that is still growing (16 kHz, 16 bit, mono).
struct Pauses {
    static let bytesPerSecond = 32_000
    private static let frame = 640  // 20 ms
    private var at = 0               // bytes looked at
    private var levels: [Double] = []  // of the frames so far, in dB below full scale
    private(set) var voiceEnd = 0    // bytes up to the end of the last frame with a voice in it
    private(set) var heard = false
    private var run = 0              // frames with a voice, one after the other

    /// What the room sounds like when nobody speaks: the quiet end of what there has been.
    private var floor: Double {
        guard !levels.isEmpty else { return -60 }
        let s = levels.sorted()
        return min(max(s[s.count / 10], -75), -38)
    }

    mutating func look(at pcm: Data) {
        guard pcm.count - at >= Self.frame else { return }
        let fresh = pcm.subdata(in: (pcm.startIndex + at)..<pcm.endIndex)
        fresh.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self), n = Self.frame / 2
            var i = 0
            while (i + 1) * n <= s.count {
                var sum = 0.0
                for k in (i * n)..<((i + 1) * n) { let v = Double(s[k]) / 32768; sum += v * v }
                levels.append(10 * log10(max(sum / Double(n), 1e-9)))
                i += 1
                // Clearly louder than the room: a voice, also a low one at the end of a sentence. One frame alone is a click.
                run = levels[levels.count - 1] > max(floor + 9, -52) ? run + 1 : 0
                if run >= 2 { voiceEnd = at + i * Self.frame }
                if run >= 5 { heard = true }
            }
            at += i * Self.frame
        }
    }

    /// Seconds without a voice at the end of what has been looked at.
    var quiet: Double { Double(at - voiceEnd) / Double(Self.bytesPerSecond) }
}

/// The question as far as it has been written down while he still held the key.
final class EarlyEar {
    static let pause = 0.18  // of quiet, before what he has said is written down
    static let atMost = 1.2  // seconds of quiet after that which are still taken for quiet
    private var pauses = Pauses()
    private var upTo = 0              // the recording that is being, or has been, written down ended here
    private var text: String?         // what it said
    private var waiting: ((String?) -> Void)?
    private var ended = false
    private let write: (Data, @escaping (String?) -> Void) -> Void
    var onText: ((String) -> Void)?   // he is quiet, and has said this so far

    init(write: @escaping (Data, @escaping (String?) -> Void) -> Void) { self.write = write }

    /// Called again and again while the key is down, with all that was recorded (main queue).
    func hear(_ pcm: Data) {
        guard !ended else { return }
        pauses.look(at: pcm)
        guard pauses.heard, pauses.quiet >= Self.pause, pauses.voiceEnd > upTo else { return }
        let end = pcm.count
        upTo = end; text = nil
        write(pcm) { said in  // (keeps this alive until it is written down: the island may be waiting for it)
            guard self.upTo == end else { return }  // he went on talking: this is only its beginning
            self.text = said ?? ""
            if let w = self.waiting { self.waiting = nil; w(said) }
            else if let said, !said.isEmpty, !self.ended, self.pauses.voiceEnd <= end { self.onText?(said) }
        }
    }

    /// The key is up. `then` gets the question if it has been written down whole (or is just now), else nil: write it down anew.
    func end(_ pcm: Data, then: @escaping (String?) -> Void) {
        pauses.look(at: pcm); ended = true
        // Much more after it, though it sounded like nothing: words said too low to stand out from the room would be lost.
        let after = Double(pcm.count - upTo) / Double(Pauses.bytesPerSecond)
        guard upTo > 0, pauses.voiceEnd <= upTo, after < Self.atMost else { upTo = -1; return then(nil) }
        if let text { then(text.isEmpty ? nil : text) } else { waiting = then }
    }
}
