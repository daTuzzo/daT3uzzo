// Native capture for the recorder on macOS, built on ScreenCaptureKit.
// The helper compiles this file once with the Xcode command line tools (mac_capture.py).
//
//   capture windows [--icons]  JSON list of app windows on screen, optionally with 32 px PNG icons
//   capture shot <window id>   one JPEG still of a window, at most 640 x 360
//   capture video <window id>  the line "<width> <height>", then raw BGRA frames at 12 per second
//   capture audio              system audio as 16 kHz mono signed 16-bit PCM
//
// Frames and samples go to stdout. Errors go to stderr. A closed stdout ends the process.

import AppKit
import CoreMedia
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

let frameRate = 12
let maxWidth = 1600
let maxHeight = 1000
let audioRate = 16000

signal(SIGPIPE, SIG_IGN)
// Connects to the window server, which capture needs, without a Dock icon.
NSApplication.shared.setActivationPolicy(.prohibited)

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

func describe(_ error: Error) -> String {
    let ns = error as NSError
    if ns.domain == SCStreamErrorDomain && ns.code == SCStreamError.userDeclined.rawValue {
        return "screen recording permission denied"
    }
    return "capture failed: \(ns.domain) \(ns.code)"
}

/// Write everything or exit: the reader closed the pipe when the recording ended.
func writeAll(_ bytes: UnsafeRawBufferPointer) {
    guard var p = bytes.baseAddress else { return }
    var left = bytes.count
    while left > 0 {
        let n = write(1, p, left)
        if n < 0 && errno == EINTR { continue }
        if n <= 0 { exit(0) }
        p += n
        left -= n
    }
}

func even(_ value: Double) -> Int { max(2, Int(value) & ~1) }

/// Scale (width, height) down to fit the box, keeping the aspect ratio and even sizes.
func fit(_ width: Double, _ height: Double, _ boxWidth: Double, _ boxHeight: Double) -> (Int, Int) {
    let scale = min(1, boxWidth / max(width, 1), boxHeight / max(height, 1))
    return (even(width * scale), even(height * scale))
}

func appWindows(_ content: SCShareableContent) -> [SCWindow] {
    let me = ProcessInfo.processInfo.processIdentifier
    return content.windows.filter { window in
        guard window.windowLayer == 0, window.frame.width >= 64, window.frame.height >= 64,
              let app = window.owningApplication, app.processID != me else { return false }
        return !(window.title ?? "").isEmpty || !app.applicationName.isEmpty
    }
}

func findWindow(_ id: String) async throws -> SCWindow {
    guard let wanted = CGWindowID(id) else { fail("bad window id") }
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let window = appWindows(content).first(where: { $0.windowID == wanted }) else {
        fail("window unavailable")
    }
    return window
}

func iconPNG(_ pid: pid_t) -> String? {
    guard let icon = NSRunningApplication(processIdentifier: pid)?.icon,
          let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 32, pixelsHigh: 32,
                                     bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                     colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0),
          let context = NSGraphicsContext(bitmapImageRep: rep) else { return nil }
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    icon.draw(in: NSRect(x: 0, y: 0, width: 32, height: 32))
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])?.base64EncodedString()
}

func listWindows(icons: Bool) async throws {
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    var cache: [pid_t: String] = [:]
    var items: [[String: Any]] = []
    for window in appWindows(content) {
        guard let app = window.owningApplication else { continue }
        var item: [String: Any] = [
            "id": Int(window.windowID), "pid": Int(app.processID), "app": app.applicationName,
            "title": window.title ?? "",
        ]
        if icons {
            if cache[app.processID] == nil { cache[app.processID] = iconPNG(app.processID) ?? "" }
            if let png = cache[app.processID], !png.isEmpty { item["icon"] = png }
        }
        items.append(item)
    }
    let data = try JSONSerialization.data(withJSONObject: items)
    data.withUnsafeBytes(writeAll)
    exit(0)
}

func shot(_ id: String) async throws {
    guard #available(macOS 14.0, *) else { fail("window stills need macOS 14") }
    let window = try await findWindow(id)
    let config = SCStreamConfiguration()
    (config.width, config.height) = fit(window.frame.width * 2, window.frame.height * 2, 640, 360)
    config.showsCursor = false
    let image = try await SCScreenshotManager.captureImage(
        contentFilter: SCContentFilter(desktopIndependentWindow: window), configuration: config)
    let data = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else {
        fail("jpeg unavailable")
    }
    CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: 0.78] as CFDictionary)
    guard CGImageDestinationFinalize(dest) else { fail("jpeg failed") }
    UnsafeRawBufferPointer(start: data.bytes, count: data.length).withMemoryRebound(to: UInt8.self) {
        writeAll(UnsafeRawBufferPointer($0))
    }
    exit(0)
}

final class Ending: NSObject, SCStreamDelegate {
    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fail("source closed: " + describe(error))
    }
}

/// Keeps the newest frame and writes it at a steady rate, so a still window still advances time.
final class Frames: NSObject, SCStreamOutput {
    let width: Int
    let height: Int
    private let lock = NSLock()
    private var latest: Data?
    private var timer: DispatchSourceTimer?

    init(width: Int, height: Int) {
        self.width = width
        self.height = height
    }

    func start() {
        let timer = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "dat3uzzo.frames.write"))
        timer.schedule(deadline: .now(), repeating: .nanoseconds(1_000_000_000 / frameRate))
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            self.lock.lock()
            let frame = self.latest
            self.lock.unlock()
            frame?.withUnsafeBytes(writeAll)
        }
        timer.resume()
        self.timer = timer
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sample.isValid,
              let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let raw = info.first?[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete,
              let pixels = sample.imageBuffer else { return }
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(pixels) else { return }
        let rowBytes = CVPixelBufferGetBytesPerRow(pixels)
        let rows = min(height, CVPixelBufferGetHeight(pixels))
        let copy = min(width, CVPixelBufferGetWidth(pixels)) * 4
        var frame = Data(count: width * height * 4)
        frame.withUnsafeMutableBytes { dest in
            for row in 0..<rows {
                memcpy(dest.baseAddress! + row * width * 4, base + row * rowBytes, copy)
            }
        }
        lock.lock()
        latest = frame
        lock.unlock()
    }
}

final class Sound: NSObject, SCStreamOutput {
    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sample.isValid,
              let format = sample.formatDescription?.audioStreamBasicDescription else { return }
        guard Int(format.mSampleRate) == audioRate, format.mBitsPerChannel == 32,
              format.mFormatFlags & kAudioFormatFlagIsFloat != 0 else {
            fail("unexpected audio format \(format.mSampleRate) Hz, \(format.mBitsPerChannel) bit")
        }
        try? sample.withAudioBufferList { list, _ in
            guard let buffer = list.first, let data = buffer.mData else { return }
            let input = data.assumingMemoryBound(to: Float.self)
            let channels = max(1, Int(buffer.mNumberChannels))
            let count = Int(buffer.mDataByteSize) / 4 / channels
            var output = [Int16](repeating: 0, count: count)
            for i in 0..<count {
                output[i] = Int16(max(-1, min(1, input[i * channels])) * 32767)
            }
            output.withUnsafeBytes(writeAll)
        }
    }
}

final class Ignore: NSObject, SCStreamOutput {
    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {}
}

var running: [AnyObject] = []

func video(_ id: String) async throws {
    let window = try await findWindow(id)
    let filter = SCContentFilter(desktopIndependentWindow: window)
    var scale = 2.0
    if #available(macOS 14.0, *) { scale = Double(filter.pointPixelScale) }
    let (width, height) = fit(window.frame.width * scale, window.frame.height * scale,
                              Double(maxWidth), Double(maxHeight))
    let config = SCStreamConfiguration()
    config.width = width
    config.height = height
    config.pixelFormat = kCVPixelFormatType_32BGRA
    config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(frameRate))
    config.showsCursor = true
    config.queueDepth = 5
    if #available(macOS 14.0, *) {
        config.scalesToFit = true
        config.preservesAspectRatio = true
    }
    let frames = Frames(width: width, height: height)
    let ending = Ending()
    let stream = SCStream(filter: filter, configuration: config, delegate: ending)
    try stream.addStreamOutput(frames, type: .screen, sampleHandlerQueue: DispatchQueue(label: "dat3uzzo.frames"))
    try await stream.startCapture()
    Data("\(width) \(height)\n".utf8).withUnsafeBytes(writeAll)
    frames.start()
    running += [stream, frames, ending]
}

func audio() async throws {
    guard #available(macOS 13.0, *) else { fail("system audio needs macOS 13") }
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let display = content.displays.first else { fail("no display") }
    let config = SCStreamConfiguration()
    config.capturesAudio = true
    config.sampleRate = audioRate
    config.channelCount = 1
    config.excludesCurrentProcessAudio = true
    // Audio rides on a display stream. Keep its video as small and rare as possible.
    config.width = 2
    config.height = 2
    config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
    let sound = Sound()
    let ignore = Ignore()
    let ending = Ending()
    let stream = SCStream(filter: SCContentFilter(display: display, excludingWindows: []),
                          configuration: config, delegate: ending)
    try stream.addStreamOutput(sound, type: .audio, sampleHandlerQueue: DispatchQueue(label: "dat3uzzo.audio"))
    try stream.addStreamOutput(ignore, type: .screen, sampleHandlerQueue: DispatchQueue(label: "dat3uzzo.idle"))
    try await stream.startCapture()
    running += [stream, sound, ignore, ending]
}

let args = Array(CommandLine.arguments.dropFirst())
Task {
    do {
        switch (args.first, args.count) {
        case ("windows", 1): try await listWindows(icons: false)
        case ("windows", 2) where args[1] == "--icons": try await listWindows(icons: true)
        case ("shot", 2): try await shot(args[1])
        case ("video", 2): try await video(args[1])
        case ("audio", 1): try await audio()
        default: fail("usage: capture windows [--icons] | shot <id> | video <id> | audio")
        }
    } catch {
        fail(describe(error))
    }
}
dispatchMain()
