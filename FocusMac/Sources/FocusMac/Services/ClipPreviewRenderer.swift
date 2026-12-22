import Foundation

/// AVPlayer cannot open Matroska and several other sources, so their previews are cut with FFmpeg first.
public final class ClipPreviewRenderer: @unchecked Sendable {
    private let process = Process()
    private let output = FileManager.default.temporaryDirectory.appendingPathComponent("focus_preview_\(UUID().uuidString).mp4")

    public init() {}

    public func render(source: URL, start: Double, duration: Double, audioTrack: Int) async -> URL? {
        guard let ffmpeg = ProcessBridge.resolveFFmpegExecutable() else { return nil }
        process.executableURL = URL(fileURLWithPath: ffmpeg)
        process.arguments = [
            "-v", "error", "-y",
            "-ss", String(max(0, start)), "-t", String(min(120, max(0.2, duration))), "-i", source.path,
            "-map", "0:V:0", "-map", "0:a:\(max(0, audioTrack))?",
            "-vf", "scale=-2:'min(720,ih)',format=yuv420p", "-c:v", "h264_videotoolbox", "-b:v", "5M",
            // The source's chapters would stretch the timeline to the length of the episode
            "-map_chapters", "-1", "-dn",
            "-c:a", "aac", "-ac", "2", "-movflags", "+faststart", output.path
        ]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let succeeded = await withCheckedContinuation { (continuation: CheckedContinuation<Bool, Never>) in
            process.terminationHandler = { continuation.resume(returning: $0.terminationStatus == 0) }
            do {
                try process.run()
            } catch {
                process.terminationHandler = nil
                continuation.resume(returning: false)
            }
        }
        return succeeded ? output : nil
    }

    /// Stops a render still in progress and deletes the temporary clip.
    public func discard() {
        if process.isRunning { process.terminate() }
        try? FileManager.default.removeItem(at: output)
    }
}
