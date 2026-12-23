// What a call sounds like, on its way to the disk: the microphone (which dictation uses too) and everything the Mac plays.
// Both go on when headphones are put in, taken out or run empty, when their sample rate changes, and after sleep.

import AVFoundation
import AudioToolbox
import CoreAudio

// MARK: - The clock of a track

/// How much silence belongs before a piece of sound, so that both tracks of a call keep to the same time. Sound stops
/// coming while a device is changed, and what the Mac plays only begins with the first program that plays something.
/// Without this everything after such a gap would stand too early in the notes, with the wrong names beside it.
struct SoundClock {
    static let rate = 32_000.0           // bytes in a second: 16 kHz, 16 bits, one channel
    static let slack = 0.5, most = 6 * 3600.0
    let began: Double
    private(set) var bytes = 0

    /// `start`: when this piece began to sound, in seconds on a clock that stands still while the Mac sleeps.
    mutating func take(_ count: Int, start: Double) -> Int {
        let missing = start - began - Double(bytes) / Self.rate
        var silence = 0
        if missing > Self.slack, missing < Self.most { silence = Int(missing * Self.rate / 2) * 2 }
        bytes += silence + count
        return silence
    }
}

/// One track in the meeting's folder.
final class SoundFile {
    private let file: FileHandle, fills: Bool
    private var clock: SoundClock
    private(set) var pieces = 0, filled = 0.0
    var seconds: Double { Double(clock.bytes) / SoundClock.rate }

    /// fills: gaps are filled with silence. Not for subtitles, which are of what is heard now.
    init(_ file: FileHandle, now: Double = SoundFile.now, fills: Bool = true) { self.file = file; self.fills = fills; clock = SoundClock(began: now) }

    static var now: Double { AVAudioTime.seconds(forHostTime: mach_absolute_time()) }

    func write(_ d: Data, start: Double) {
        var silence = clock.take(d.count, start: fills ? start : -.infinity)
        filled += Double(silence) / SoundClock.rate
        while silence > 0 {
            let n = min(silence, 1 << 20)
            try? file.write(contentsOf: Data(count: n))
            silence -= n
        }
        try? file.write(contentsOf: d)
        pieces += 1
    }

    func close() { try? file.close() }
}

/// When to try again after something did not work: soon at first, then less and less often.
struct Patience {
    private var tries = 0, notBefore = 0.0
    mutating func failed(at now: Double) { tries += 1; notBefore = now + min(pow(2, Double(tries)), 30) }
    mutating func worked() { tries = 0; notBefore = 0 }
    func ready(at now: Double) -> Bool { now >= notBefore }
    /// How long a device may take until its first sound comes: longer with every try.
    var grace: Double { min(4 * pow(2, Double(tries)), 30) }
}

/// Tells when the Mac's chosen microphone or loudspeaker is another one.
final class DeviceWatch {
    private let selectors: [AudioObjectPropertySelector], block: AudioObjectPropertyListenerBlock
    init(_ selectors: [AudioObjectPropertySelector], _ changed: @escaping () -> Void) {
        self.selectors = selectors
        block = { _, _ in changed() }
        for s in selectors {
            var a = Self.address(s)
            AudioObjectAddPropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &a, .main, block)
        }
    }
    deinit {
        for s in selectors {
            var a = Self.address(s)
            AudioObjectRemovePropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &a, .main, block)
        }
    }
    static func address(_ s: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: s, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    }
}

// MARK: - Audio conversion

/// Converts any PCM buffer to 16 kHz mono Int16 and hands the bytes to a sink.
final class Downsampler {
    let out = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
    private var converter: AVAudioConverter?
    private var inFormat: AVAudioFormat?

    func convert(_ buf: AVAudioPCMBuffer) -> Data? {
        if converter == nil || inFormat != buf.format {
            converter = AVAudioConverter(from: buf.format, to: out)
            converter?.downmix = true
            inFormat = buf.format
        }
        guard let converter, buf.frameLength > 0 else { return nil }
        let cap = AVAudioFrameCount(Double(buf.frameLength) * 16000 / buf.format.sampleRate) + 64
        guard let o = AVAudioPCMBuffer(pcmFormat: out, frameCapacity: cap) else { return nil }
        var fed = false
        var err: NSError?
        converter.convert(to: o, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true; status.pointee = .haveData; return buf
        }
        if err != nil || o.frameLength == 0 { return nil }
        return Data(bytes: o.int16ChannelData![0], count: Int(o.frameLength) * 2)
    }
}

func wavData(_ pcm: Data, rate: Int = 16000) -> Data {
    var d = Data()
    func u32(_ v: UInt32) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 4)) }
    func u16(_ v: UInt16) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 2)) }
    d.append("RIFF".data(using: .ascii)!); u32(UInt32(36 + pcm.count)); d.append("WAVE".data(using: .ascii)!)
    d.append("fmt ".data(using: .ascii)!); u32(16); u16(1); u16(1); u32(UInt32(rate)); u32(UInt32(rate * 2)); u16(2); u16(16)
    d.append("data".data(using: .ascii)!); u32(UInt32(pcm.count)); d.append(pcm)
    return d
}

// MARK: - Microphone (shared by dictation and meetings)

/// Used from the main queue; the sound itself is handled on `q`.
final class Mic {
    private var engine = AVAudioEngine()
    private let q = DispatchQueue(label: "righthand.mic")
    private let dictDown = Downsampler()
    private let meetDown = Downsampler()
    private var running = false, stale = false      // stale: the engine was made for another microphone than there is now
    private var patience = Patience(), since = 0.0  // since when it runs
    private var watch: DeviceWatch?, changed: NSObjectProtocol?, soon: DispatchWorkItem?
    private(set) var dictating = false
    private var dictBuf = Data()                    // these three: on q
    private var meeting: SoundFile?
    private var heard = 0.0                         // when the last piece came

    init() {
        // The engine stops by itself when its device changes, and says so once.
        changed = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: nil, queue: .main) { [weak self] n in
            guard let self, (n.object as? AVAudioEngine) === self.engine, !self.engine.isRunning else { return }
            self.another()
        }
        watch = DeviceWatch([kAudioHardwarePropertyDefaultInputDevice]) { [weak self] in self?.another() }
    }

    private var wanted: Bool { q.sync { dictating || meeting != nil } }

    /// Another microphone, or the same in another form (AirPods whose own microphone is switched on). Several of these
    /// come at once, so it waits for the last of them.
    func another() {
        stale = true
        soon?.cancel()
        let w = DispatchWorkItem { [weak self] in
            guard let self, self.stale, self.wanted else { return }
            log("microphone: another device, going on with it")
            self.patience.worked()
            if self.running { self.halt() }
            self.ensure()
        }
        soon = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3, execute: w)
    }

    /// Every two seconds: is what is wanted still coming? For whatever nobody tells of (sleep, a device that hangs).
    func check() {
        guard wanted else { return }
        let now = SoundFile.now, last = q.sync { heard }
        if running, last > since { patience.worked() }
        if running, !engine.isRunning || now - max(since, last) > patience.grace {
            log("microphone: silent, starting it again")
            stale = true; halt(); patience.failed(at: now)
        }
        ensure()
    }

    private func halt() {
        engine.inputNode.removeTap(onBus: 0); engine.stop(); running = false
    }

    private func ensure() {
        guard !running, patience.ready(at: SoundFile.now) else { return }
        if stale { engine = AVAudioEngine(); stale = false }
        let input = engine.inputNode, fmt = input.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0, fmt.channelCount > 0 else {  // a Mac without a microphone, or between two of them
            log("microphone: there is none"); stale = true; patience.failed(at: SoundFile.now); return
        }
        input.removeTap(onBus: 0)  // two would end the app
        input.installTap(onBus: 0, bufferSize: 4096, format: nil) { [weak self] buf, at in
            guard let self else { return }
            let start = at.isHostTimeValid ? AVAudioTime.seconds(forHostTime: at.hostTime) : SoundFile.now - Double(buf.frameLength) / buf.format.sampleRate
            self.q.async {
                self.heard = SoundFile.now
                if self.dictating, !self.injecting, let d = self.dictDown.convert(buf) { self.dictBuf.append(d) }
                if let file = self.meeting, let d = self.meetDown.convert(buf) { file.write(d, start: start) }
            }
        }
        do { try engine.start(); running = true; since = SoundFile.now }
        catch {
            log("mic start failed: \(error)")
            input.removeTap(onBus: 0); stale = true; patience.failed(at: SoundFile.now)
        }
    }

    private func stopIfIdle() {
        q.async {
            guard !self.dictating, self.meeting == nil else { return }
            DispatchQueue.main.async {
                guard self.running, !self.wanted else { return }
                self.halt()
            }
        }
    }

    func startDictation() { q.sync { dictBuf = Data(); dictating = true }; patience.worked(); ensure() }
    /// Self-test: play a 16 kHz mono 16-bit recording into the current dictation in real time, in place of the
    /// microphone, so dictation can be tested without making a sound (`bin/righthand-post app.righthand.injectDictation <file>`).
    private var injecting = false
    func inject(_ pcm: Data) {
        q.sync { injecting = true; dictBuf = Data() }
        DispatchQueue.global().async {
            var at = 0
            while at < pcm.count, self.q.sync(execute: { self.dictating }) {
                let end = min(at + 3200, pcm.count)  // 0.1 s
                self.q.sync { self.dictBuf.append(pcm.subdata(in: at..<end)) }
                at = end
                usleep(100_000)
            }
            self.q.sync { self.injecting = false }
        }
    }

    /// Everything recorded so far in the current dictation (the key is still held).
    func dictationSnapshot() -> Data { q.sync { dictBuf } }
    func stopDictation() -> Data { let d = q.sync { () -> Data in dictating = false; return dictBuf }; stopIfIdle(); return d }
    func startMeeting(_ f: SoundFile) { q.sync { meeting = f }; patience.worked(); ensure() }
    func stopMeeting() { q.sync { meeting?.close(); meeting = nil }; stopIfIdle() }
}

// MARK: - System audio (Core Audio process tap)

/// Whether macOS lets Righthand hear what the Mac plays. It is a permission of its own ("System Audio Recording Only"):
/// seeing the screen does not include it, and nothing public tells whether it was given. A tap made without it brings up
/// macOS's question, and whoever makes it waits until that is answered.
enum HearsMac {
    enum May { case yes, no, unasked }
    private static let service = "kTCCServiceAudioCapture" as CFString
    private static let tcc = dlopen("/System/Library/PrivateFrameworks/TCC.framework/TCC", RTLD_NOW)

    static var may: May {
        typealias Look = @convention(c) (CFString, CFDictionary?) -> Int32
        guard let tcc, let f = dlsym(tcc, "TCCAccessPreflight") else { return .yes }  // cannot be looked up: found out by doing
        switch unsafeBitCast(f, to: Look.self)(service, nil) { case 0: return .yes; case 1: return .no; default: return .unasked }
    }

    /// Brings up macOS's question, where it was not answered yet. Nothing waits for it.
    static func ask(_ done: @escaping (Bool) -> Void = { _ in }) {
        typealias Ask = @convention(c) (CFString, CFDictionary?, @escaping @convention(block) (Bool) -> Void) -> Void
        guard let tcc, let f = dlsym(tcc, "TCCAccessRequest") else { return done(true) }
        unsafeBitCast(f, to: Ask.self)(service, nil) { done($0) }
    }
}

/// Used from the main queue, which never waits for it: making a tap can take as long as the Mac's sound service likes, or
/// until he has answered a question of macOS's. The sound itself is handled on `q`.
final class SystemAudio {
    private let work = DispatchQueue(label: "righthand.tap.work", qos: .userInitiated)
    private var tapID = AudioObjectID(kAudioObjectUnknown)      // these, down to formatWatch: on `work`
    private var aggID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private var on = false, up = false, patience = Patience()
    private var said: Bool?, tell: (Bool) -> Void = { _ in }    // what was told last, and who is told
    private var format: AVAudioFormat?, formatWatch: AudioObjectPropertyListenerBlock?
    private let down = Downsampler()
    private let q = DispatchQueue(label: "righthand.tap", qos: .userInitiated)
    private var file: SoundFile?                    // these two: on q
    private var heard = 0.0                         // when the last piece came since the tap was made; 0: none yet
    private var watch: DeviceWatch?, soon: DispatchWorkItem?, looking = false  // on the main queue

    /// `then`, on the main queue: whether it hears; told again whenever that changes. It goes on trying either way.
    func start(_ f: SoundFile, then: @escaping (Bool) -> Void = { _ in }) {
        q.sync { file = f }
        // The tap keeps time by the device it was made for, so it goes with that one.
        watch = DeviceWatch([kAudioHardwarePropertyDefaultSystemOutputDevice, kAudioHardwarePropertyDefaultOutputDevice]) { [weak self] in self?.another() }
        work.async {
            self.on = true; self.tell = then
            self.again()
        }
    }

    func another() {
        soon?.cancel()
        let w = DispatchWorkItem { [weak self] in
            self?.work.async {
                guard let self, self.on else { return }
                log("system sound: another device, going on with it")
                self.patience.worked(); self.again()
            }
        }
        soon = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5, execute: w)
    }

    /// Every two seconds. Once sound has come it comes without a break; one that breaks off for longer has lost its device.
    func check() {
        guard !looking else { return }  // still busy with the last look
        looking = true
        work.async {
            defer { DispatchQueue.main.async { self.looking = false } }
            guard self.on else { return }
            let now = SoundFile.now, last = self.q.sync { self.heard }
            if !self.up { if self.patience.ready(at: now) { self.again() } }
            else if last > 0, now - last > 5 { log("system sound: silent, starting it again"); self.again() }
        }
    }

    /// Ends it and closes the file. A tap that is still being made is taken down once it is there.
    func stop() {
        watch = nil; soon?.cancel()
        let done = DispatchSemaphore(value: 0)
        work.async {
            self.on = false; self.tell = { _ in }
            self.teardown()
            done.signal()
        }
        _ = done.wait(timeout: .now() + 0.5)
        q.sync { file?.close(); file = nil }
    }

    // on `work`

    private func again() {
        teardown()
        // (After a No to macOS's question a tap can be made all the same, and only gives silence.)
        if HearsMac.may != .no, build(), HearsMac.may != .no { patience.worked() } else { teardown(); patience.failed(at: SoundFile.now) }
        let ok = up, tell = tell
        if said != ok { said = ok; DispatchQueue.main.async { tell(ok) } }
    }

    private func build() -> Bool {
        let desc = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
        desc.uuid = UUID(); desc.isPrivate = true; desc.muteBehavior = .unmuted; desc.name = "Righthand meeting tap"
        var st = AudioHardwareCreateProcessTap(desc, &tapID)
        guard st == noErr else { log("tap create failed: \(st)"); return false }

        guard let outUID = defaultOutputUID() else { log("no output device"); return false }
        let agg: [String: Any] = [
            kAudioAggregateDeviceNameKey: "Righthand-Tap",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey: outUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outUID]],
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true, kAudioSubTapUIDKey: desc.uuid.uuidString]],
        ]
        st = AudioHardwareCreateAggregateDevice(agg as CFDictionary, &aggID)
        guard st == noErr else { log("aggregate create failed: \(st)"); return false }

        guard let fmt = tapFormat() else { log("tap format failed"); return false }
        format = fmt
        // AirPods play in another rate once their microphone is on: what comes then must not be read in the old one.
        let block: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            self?.work.async {
                guard let self, self.up, let now = self.tapFormat(), now != self.format else { return }
                DispatchQueue.main.async { self.another() }
            }
        }
        var a = DeviceWatch.address(kAudioTapPropertyFormat)
        if AudioObjectAddPropertyListenerBlock(tapID, &a, .main, block) == noErr { formatWatch = block }

        q.sync { heard = 0 }
        st = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, q) { [weak self] _, inData, inTime, _, _ in
            guard let self, let file = self.file,
                  let buf = AVAudioPCMBuffer(pcmFormat: fmt, bufferListNoCopy: inData, deallocator: nil) else { return }
            self.heard = SoundFile.now
            guard let d = self.down.convert(buf) else { return }
            let t = inTime.pointee
            file.write(d, start: t.mFlags.contains(.hostTimeValid) ? AVAudioTime.seconds(forHostTime: t.mHostTime)
                                                                    : SoundFile.now - Double(buf.frameLength) / fmt.sampleRate)
        }
        guard st == noErr, let procID else { log("ioproc failed: \(st)"); return false }
        st = AudioDeviceStart(aggID, procID)
        guard st == noErr else { log("tap start failed: \(st)"); return false }
        up = true
        return true
    }

    private func tapFormat() -> AVAudioFormat? {
        var asbd = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        var addr = DeviceWatch.address(kAudioTapPropertyFormat)
        guard AudioObjectGetPropertyData(tapID, &addr, 0, nil, &size, &asbd) == noErr else { return nil }
        return AVAudioFormat(streamDescription: &asbd)
    }

    private func teardown() {
        up = false
        if let formatWatch, tapID != kAudioObjectUnknown {
            var a = DeviceWatch.address(kAudioTapPropertyFormat)
            AudioObjectRemovePropertyListenerBlock(tapID, &a, .main, formatWatch)
        }
        formatWatch = nil
        if aggID != kAudioObjectUnknown {
            if let procID { AudioDeviceStop(aggID, procID); AudioDeviceDestroyIOProcID(aggID, procID) }
            AudioHardwareDestroyAggregateDevice(aggID)
        }
        if tapID != kAudioObjectUnknown { AudioHardwareDestroyProcessTap(tapID) }
        procID = nil; aggID = AudioObjectID(kAudioObjectUnknown); tapID = AudioObjectID(kAudioObjectUnknown)
    }

    private func defaultOutputUID() -> String? {
        var dev = AudioObjectID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        var addr = DeviceWatch.address(kAudioHardwarePropertyDefaultSystemOutputDevice)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &dev) == noErr else { return nil }
        var uid: Unmanaged<CFString>?
        size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        addr.mSelector = kAudioDevicePropertyDeviceUID
        guard AudioObjectGetPropertyData(dev, &addr, 0, nil, &size, &uid) == noErr, let uid else { return nil }
        return uid.takeRetainedValue() as String
    }
}

// MARK: - Trying it out

/// `bin/righthand-post app.righthand.soundCheck`: opens both for some seconds, pretends that the devices change in the
/// middle, and logs how many seconds came of each. Nothing is kept: the sound goes to /dev/null.
final class SoundCheck {
    private let mic: Mic, sys = SystemAudio()
    private var files: [SoundFile] = []

    init?(mic: Mic) {
        self.mic = mic
        guard let a = FileHandle(forWritingAtPath: "/dev/null"), let b = FileHandle(forWritingAtPath: "/dev/null") else { return nil }
        files = [SoundFile(a), SoundFile(b)]
        // It must not be what brings up macOS's question: where that is still open, only the microphone is tried.
        let may = HearsMac.may
        log("sound check: microphone\(may == .yes ? " and system sound" : " only (system sound: \(may == .no ? "not allowed" : "macOS has not asked yet"))") for 8 s, nothing is kept")
        mic.startMeeting(files[0])
        if may == .yes { sys.start(files[1]) }
    }

    func run(then: @escaping () -> Void) {
        func said() -> String { files.enumerated().map { "\($0 == 0 ? "microphone" : "system sound") \(String(format: "%.1f", $1.seconds)) s in \($1.pieces) pieces, \(String(format: "%.1f", $1.filled)) s of it filled in" }.joined(separator: "; ") }
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) {
            log("sound check, before: \(said())")
            self.mic.another(); self.sys.another()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) {
            self.mic.stopMeeting(); self.sys.stop()
            log("sound check, after: \(said())")
            then()
        }
    }
}
