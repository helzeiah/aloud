// Apple's on-device voices, measured the same way bench/engines.py measures
// the MLX models: time to the first audio buffer, total synthesis time, audio
// duration. Writes the paragraph's audio for bench/score.py.
//
//   swift bench/apple_tts.swift <voice-identifier|system> <out.wav> <runs> <text>
//
// "system" uses whatever voice, rate and pitch Spoken Content is set to, i.e.
// exactly what macOS's own Speak Selection (⌥Esc) would say.
//
// Prints one JSON line. AVSpeechSynthesizer.write delivers PCM buffers as
// they're synthesized, which is the closest analogue to a streamed model.
import AVFoundation
import Foundation

let args = CommandLine.arguments
// Siri's natural voices are listed by speechVoices() but not found by
// AVSpeechSynthesisVoice(identifier:), so look them up in the list.
let useSystem = args.count >= 2 && args[1] == "system"
let voice: AVSpeechSynthesisVoice? = useSystem ? nil
    : AVSpeechSynthesisVoice.speechVoices().first(where: { $0.identifier == args[1] })
        ?? AVSpeechSynthesisVoice(identifier: args[1])
guard args.count >= 5, useSystem || voice != nil else {
    print("{\"error\": \"usage or unknown voice\"}")
    exit(1)
}
let outURL = URL(fileURLWithPath: args[2])
let runs = Int(args[3]) ?? 3
let text = args[4...].joined(separator: " ")

let synth = AVSpeechSynthesizer()
var results: [(ttfa: Double, total: Double, audio: Double)] = []

func runOnce(save: Bool, done: @escaping () -> Void) {
    let utterance = AVSpeechUtterance(string: text)
    if useSystem { utterance.prefersAssistiveTechnologySettings = true } else { utterance.voice = voice }
    var first: Double? = nil
    var frames: AVAudioFrameCount = 0
    var rate: Double = 22050
    var file: AVAudioFile? = nil
    let t0 = DispatchTime.now().uptimeNanoseconds
    var finished = false
    var last = 0.0
    // macOS doesn't always deliver the documented zero-length final buffer,
    // so a run also ends after 1.5 s without a new buffer (`last` marks the
    // real end: the idle wait isn't counted).
    func finish() {
        guard !finished else { return }
        finished = true
        results.append((first ?? last, last, Double(frames) / rate))
        done()
    }
    func watchdog() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
            if finished { return }
            let now = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e9
            if first != nil && now - last > 1.5 { finish() } else { watchdog() }
        }
    }
    watchdog()
    synth.write(utterance) { buffer in
        guard let pcm = buffer as? AVAudioPCMBuffer else { return }
        let now = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e9
        if pcm.frameLength == 0 { DispatchQueue.main.async { finish() }; return }
        last = now
        if first == nil { first = now }
        rate = pcm.format.sampleRate
        frames += pcm.frameLength
        if save {
            if file == nil {
                file = try? AVAudioFile(forWriting: outURL, settings: pcm.format.settings,
                                        commonFormat: pcm.format.commonFormat,
                                        interleaved: pcm.format.isInterleaved)
            }
            try? file?.write(from: pcm)
        }
    }
}

// Warm-up run first (voice assets load on first use), then the measured runs.
func step(_ i: Int) {
    if i > runs {
        let measured = Array(results.dropFirst())
        func median(_ xs: [Double]) -> Double { let s = xs.sorted(); return s[s.count / 2] }
        let ttfa = median(measured.map { $0.ttfa }) * 1000
        let total = median(measured.map { $0.total })
        let audio = median(measured.map { $0.audio })
        print(String(format: "{\"warmup_s\": %.3f, \"ttfa_ms\": %.1f, \"total_s\": %.3f, \"audio_s\": %.3f, \"rtf\": %.4f, \"voice\": \"%@\", \"quality\": %d}",
                     results[0].total, ttfa, total, audio, total / audio, voice?.name ?? "system", voice?.quality.rawValue ?? -1))
        exit(0)
    }
    runOnce(save: i == runs) { DispatchQueue.main.async { step(i + 1) } }
}
step(0)
RunLoop.main.run()
