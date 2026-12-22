import Foundation

/// Which of the rated clips go into the scenepack. The same rules as `select_clips` in scenepack_analysis.py.
public struct ClipSelectionRules: Codable, Equatable, Sendable {
    public enum Limit: String, Codable, CaseIterable, Sendable {
        case all, clips, minutes
    }

    public enum Company: String, Codable, CaseIterable, Sendable {
        case any, solo, together
    }

    public var limit: Limit = .all
    public var bestClips: Int = 100
    public var bestMinutes: Double = 10
    public var company: Company = .any
    public var skipRepeats: Bool = false
    public var skipText: Bool = false

    public init() {}

    public var keepsEverything: Bool {
        limit == .all && company == .any && !skipRepeats && !skipText
    }

    /// Filters go first, then the best scored of the rest until the wanted number or length is reached.
    public func apply(to clips: [ClipInterval]) -> [Bool] {
        var ranked = clips.indices.filter { index in
            let clip = clips[index]
            let fits = company == .any || (company == .solo && clip.company == "solo") || (company == .together && clip.together)
            return fits && !(skipRepeats && clip.repeatOf != nil) && !(skipText && clip.hasText)
        }
        ranked.sort { (clips[$0].score ?? 0, $1) > (clips[$1].score ?? 0, $0) }
        if limit == .clips {
            ranked = Array(ranked.prefix(max(1, bestClips)))
        } else if limit == .minutes {
            var seconds = 0.0
            ranked = ranked.filter { index in
                guard seconds == 0 || seconds + clips[index].duration <= bestMinutes * 60 else { return false }
                seconds += clips[index].duration
                return true
            }
        }
        let kept = Set(ranked)
        return clips.indices.map(kept.contains)
    }
}
