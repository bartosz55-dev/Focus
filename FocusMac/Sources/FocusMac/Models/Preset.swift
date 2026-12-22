import Foundation

public struct CustomPreset: Identifiable, Codable, Sendable {
    public var id: String { name }
    public let name: String
    public var settings: ScanSettings

    public init(name: String, settings: ScanSettings) {
        self.name = name
        self.settings = settings
    }
}

public enum PresetManager {
    public static var presetsFileURL: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".focus_presets.json")
    }

    public static func loadPresets() -> [String: [String: Any]] {
        let url = presetsFileURL
        guard FileManager.default.fileExists(atPath: url.path) else { return [:] }
        do {
            let data = try Data(contentsOf: url)
            if let json = try JSONSerialization.jsonObject(with: data) as? [String: [String: Any]] {
                return json
            }
        } catch {
            print("Failed to load presets: \(error)")
        }
        return [:]
    }

    @discardableResult
    public static func savePreset(name: String, settings: ScanSettings) -> Bool {
        var presets = loadPresets()
        let dict: [String: Any] = [
            "pad_before": settings.padBefore,
            "pad_after": settings.padAfter,
            "max_gap": settings.maxGap,
            "min_scene": settings.minScene,
            "frame_skip": settings.frameSkip,
            "aspect": settings.aspect.rawValue,
            "quality": settings.quality.rawValue,
            "video_codec": settings.videoCodec.rawValue,
            "container_format": settings.containerFormat.rawValue,
            "vad_enabled": settings.vadEnabled,
            "vad_buffer": settings.vadBuffer,
            "vad_speaker": settings.vadSpeakerEnabled,
            "vad_threshold": Int((settings.vadSpeakerThreshold * 100).rounded()),
            "skip_intro": settings.skipIntro,
            "skip_outro": settings.skipOutro,
            "intro_mode": settings.introMode,
            "intro_dur": settings.introDuration,
            "auto_render": settings.autoRender,
            "export_clips_folder": settings.exportClipsFolder,
            "auto_crop": settings.autoCrop,
            "export_xml": settings.exportXml,
            "snap_cuts": settings.snapCuts,
            "audio_normalize": settings.audioNormalize,
            "deinterlace": settings.deinterlace,
            "rate_clips": settings.rateClips,
            "keep": settings.selection.limit.rawValue,
            "best_clips": settings.selection.bestClips,
            "best_minutes": settings.selection.bestMinutes,
            "company": settings.selection.company.rawValue,
            "skip_repeats": settings.selection.skipRepeats,
            "skip_text": settings.selection.skipText,
            "max_size_gb": settings.maxSizeGB
        ]
        presets[name] = dict
        do {
            let data = try JSONSerialization.data(withJSONObject: presets, options: [.prettyPrinted, .sortedKeys])
            try data.write(to: presetsFileURL, options: .atomic)
            return true
        } catch {
            print("Failed to save preset: \(error)")
            return false
        }
    }

    public static func deletePreset(name: String) {
        var presets = loadPresets()
        presets.removeValue(forKey: name)
        do {
            let data = try JSONSerialization.data(withJSONObject: presets, options: [.prettyPrinted, .sortedKeys])
            try data.write(to: presetsFileURL, options: .atomic)
        } catch {
            print("Failed to delete preset: \(error)")
        }
    }
}
