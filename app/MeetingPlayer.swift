// Plays the sound of a meeting. The microphone and the other side of the call are two files of up to 130 MB each: they
// are read a second at a time, off the main thread, and put together before they are played. So both sides are always
// at the same moment, and nothing is ever read whole.

import AVFoundation

/// One side of a call on disk: mic.pcm or system.pcm (16 kHz, mono, 16-bit samples and nothing else), or a .wav.
private final class SoundTrack {
    let frames: Int                      // at MeetingPlayer.rate
    private var raw: FileHandle?
    private var wav: ExtAudioFileRef?
    private var wavRate = 0.0, wavNext = -1

    init?(_ folder: URL, _ name: String) {
        func size(_ u: URL) -> Int { (try? u.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0 }
        let pcm = folder.appendingPathComponent(name + ".pcm"), other = folder.appendingPathComponent(name + ".wav")
        // under a tenth of a second is an empty recording: the speech service leaves it out too
        if size(pcm) > 3200, let h = try? FileHandle(forReadingFrom: pcm) { frames = size(pcm) / 2; raw = h; return }
        var file: ExtAudioFileRef?
        guard size(other) > 3200, ExtAudioFileOpenURL(other as CFURL, &file) == noErr, let file else { return nil }
        var kind = AudioStreamBasicDescription(), n = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        var wanted = MeetingPlayer.format.streamDescription.pointee
        var length: Int64 = 0, m = UInt32(MemoryLayout<Int64>.size)
        guard ExtAudioFileGetProperty(file, kExtAudioFileProperty_FileDataFormat, &n, &kind) == noErr, kind.mSampleRate > 0,
              ExtAudioFileSetProperty(file, kExtAudioFileProperty_ClientDataFormat, n, &wanted) == noErr,
              ExtAudioFileGetProperty(file, kExtAudioFileProperty_FileLengthFrames, &m, &length) == noErr, length > 0
        else { ExtAudioFileDispose(file); return nil }
        frames = Int(Double(length) * Double(MeetingPlayer.rate) / kind.mSampleRate)
        wavRate = kind.mSampleRate; wav = file
    }

    deinit { if let wav { ExtAudioFileDispose(wav) }; try? raw?.close() }

    /// Adds its sound from there on to what is in `out` already. Past its end it adds nothing.
    func add(from: Int, count: Int, to out: UnsafeMutablePointer<Float>) {
        guard from < frames else { return }
        if let raw {
            guard (try? raw.seek(toOffset: UInt64(from * 2))) != nil, let data = try? raw.read(upToCount: count * 2) else { return }
            data.withUnsafeBytes { p in
                for (i, s) in p.bindMemory(to: Int16.self).enumerated() { out[i] += Float(Int16(littleEndian: s)) / 32768 }
            }
        } else if let wav {
            if from != wavNext { ExtAudioFileSeek(wav, Int64(Double(from) * wavRate / Double(MeetingPlayer.rate))) }
            guard let part = AVAudioPCMBuffer(pcmFormat: MeetingPlayer.format, frameCapacity: AVAudioFrameCount(count)) else { return }
            var done = 0
            while done < count {  // it may hand over less than asked for
                part.frameLength = AVAudioFrameCount(count - done)
                var got = UInt32(count - done)
                guard ExtAudioFileRead(wav, &got, part.mutableAudioBufferList) == noErr, got > 0, let p = part.floatChannelData?[0] else { break }
                for i in 0..<Int(got) { out[done + i] += p[i] }
                done += Int(got)
            }
            wavNext = from + done
        }
    }
}

final class MeetingPlayer: ObservableObject {
    static let rate = 16000
    static let format = AVAudioFormat(standardFormatWithSampleRate: Double(rate), channels: 1)!
    private static let ahead = 5         // seconds kept ready, so that a slow disk is not heard

    @Published private(set) var duration = 0.0   // seconds; 0 when there is no sound
    @Published private(set) var position = 0.0
    @Published private(set) var playing = false
    @Published private(set) var error = ""
    @Published var speed = 1.0 { didSet { let s = Float(speed); q.async { self.pitch.rate = s } } }
    var onMove: (Double) -> Void = { _ in }      // ten times a second while it plays, and at every jump
    private var timer: Timer?
    private var turn = 0                 // goes up with every order, so that an answer to the one before is not taken

    // The rest is only ever touched on q. (engine is not private so that tests can have it write to memory instead.)
    let engine = AVAudioEngine()
    private let node = AVAudioPlayerNode(), pitch = AVAudioUnitTimePitch()  // changes the speed, not the voice
    private let q = DispatchQueue(label: "righthand.meeting-player", qos: .userInitiated)
    private var tracks: [SoundTrack] = []
    private var frames = 0               // the longer of the two
    private var start = 0, next = 0      // where playing began, and the first frame not handed over yet
    private var waiting = 0              // pieces handed over and not played yet
    private var run = 0                  // which start of playing they belong to
    private var on = false
    private var last = 0.0
    private var changed: NSObjectProtocol?

    init() {
        // Headphones put in or taken out: macOS stops the sound, so it is started again from where it was.
        changed = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { [weak self] _ in
            self?.q.async { if let self, self.on { self.begin(self.last) } }
        }
    }

    deinit { if let changed { NotificationCenter.default.removeObserver(changed) }; timer?.invalidate() }

    // MARK: orders (main thread)

    /// Gets a session's sound ready without playing it. nil, or a folder without sound: there is nothing to play.
    func open(_ folder: URL?, then: @escaping (Bool) -> Void = { _ in }) {
        rest(); position = 0; duration = 0; error = ""
        q.async {
            self.halt()
            self.tracks = folder.map { f in ["mic", "system"].compactMap { SoundTrack(f, $0) } } ?? []
            self.frames = self.tracks.map(\.frames).max() ?? 0
            let seconds = Double(self.frames) / Double(Self.rate)
            DispatchQueue.main.async { self.duration = seconds; then(seconds > 0) }
        }
    }

    func play(from s: Double? = nil) {
        guard duration > 0 else { return }
        let at = max(0, min(s ?? (position >= duration - 0.2 ? 0 : position), duration))
        turn += 1; position = at; playing = true; error = ""
        q.async { self.begin(at) }
        if timer == nil {
            let t = Timer(timeInterval: 0.1, repeats: true) { [weak self] _ in self?.look() }
            RunLoop.main.add(t, forMode: .common)  // goes on while he scrolls or holds the slider
            timer = t
        }
        onMove(at)
    }

    func pause() {
        guard playing else { return }
        rest()
        let this = turn
        q.async {
            let at = self.now()
            self.halt()
            DispatchQueue.main.async { if self.turn == this { self.position = at } }
        }
    }

    func seek(to s: Double) {
        if playing { play(from: s) } else { turn += 1; position = max(0, min(s, duration)); onMove(position) }
    }

    /// Where it is now, and whether that is the end.
    func look() {
        let this = turn
        q.async {
            let at = self.now()
            DispatchQueue.main.async {
                guard self.turn == this, self.playing else { return }
                self.position = at
                self.onMove(at)
                if at >= self.duration { self.rest(); self.q.async { self.halt() } }
            }
        }
    }

    private func rest() { turn += 1; playing = false; timer?.invalidate(); timer = nil }

    // MARK: sound (on q)

    private func begin(_ s: Double) {
        run += 1; on = true; last = s
        if node.engine == nil {
            engine.attach(node); engine.attach(pitch)
            engine.connect(node, to: pitch, format: Self.format)
            engine.connect(pitch, to: engine.mainMixerNode, format: Self.format)
        } else {
            node.stop()
            // The engine is started afresh too. Left running, it begins the player's clock at its own time and not at
            // what has been played: after two seconds at 1.5x, the line lit next would be one second ahead.
            engine.stop()
        }
        start = max(0, min(Int(s * Double(Self.rate)), frames)); next = start; waiting = 0
        for _ in 0..<Self.ahead { feed() }
        do {
            engine.prepare(); try engine.start()
            guard engine.isRunning else { throw CocoaError(.featureUnsupported) }  // play() without it ends the app
            node.play()
        } catch {
            halt()
            DispatchQueue.main.async { self.rest(); self.error = "The sound could not be played: \(error.localizedDescription)" }
        }
    }

    /// Hands over the next second.
    private func feed() {
        let count = min(Self.rate, frames - next)
        guard count > 0, let b = AVAudioPCMBuffer(pcmFormat: Self.format, frameCapacity: AVAudioFrameCount(count)), let p = b.floatChannelData?[0] else { return }
        b.frameLength = AVAudioFrameCount(count)
        p.update(repeating: 0, count: count)
        for t in tracks { t.add(from: next, count: count, to: p) }
        for i in 0..<count { p[i] = max(-1, min(1, p[i])) }  // both at once can be louder than there is room for
        next += count; waiting += 1
        let this = run
        node.scheduleBuffer(b, completionCallbackType: .dataConsumed) { [weak self] _ in
            self?.q.async {
                guard let self, self.run == this else { return }
                self.waiting -= 1
                // Ran dry (the disk was too slow): the clock went on without sound, so begin again where it stopped.
                if self.waiting == 0, self.next < self.frames { self.begin(Double(self.next) / Double(Self.rate)) } else { self.feed() }
            }
        }
    }

    private func now() -> Double {
        // Before the first sound is out there is a time that is not valid yet, and asking about it ends the app.
        guard on, let t = node.lastRenderTime, t.isSampleTimeValid, let p = node.playerTime(forNodeTime: t), p.isSampleTimeValid else { return last }
        // What is heard is a little behind what has been read: the change of speed holds some back.
        let heard = Double(p.sampleTime) / p.sampleRate - pitch.latency * Double(pitch.rate)
        last = min(Double(start) / Double(Self.rate) + max(0, heard), Double(frames) / Double(Self.rate))
        return last
    }

    private func halt() {
        guard on else { return }
        run += 1; on = false
        node.stop(); engine.stop()       // lets go of the loudspeaker
    }
}
