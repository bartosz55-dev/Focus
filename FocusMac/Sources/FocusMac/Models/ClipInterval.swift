import Foundation

public struct ClipInterval: Identifiable, Hashable, Codable, Sendable {
    public let id: Int
    public let source: String
    public var start: Double
    public var end: Double
    public let avgX: Double
    public let thumbPath: String
    public var isSelected: Bool

    // Filled in when the scan rated its clips
    public var score: Int?
    public var company: String = "unknown"
    public var together: Bool = false
    public var hasText: Bool = false
    public var hasLogo: Bool = false
    /// Position of the better clip that shows the same shots.
    public var repeatOf: Int?

    public var duration: Double { max(0, end - start) }

    enum CodingKeys: String, CodingKey {
        case id
        case source
        case start
        case end
        case avgX = "avg_x"
        case thumbPath = "thumb_path"
        case isSelected = "selected"
        case score
        case company
        case together
        case hasText = "text"
        case hasLogo = "logo"
        case repeatOf = "repeat_of"
    }

    public init(id: Int, source: String = "", start: Double, end: Double, avgX: Double = 0.5, thumbPath: String = "", isSelected: Bool = true) {
        self.id = id
        self.source = source
        self.start = start
        self.end = end
        self.avgX = avgX
        self.thumbPath = thumbPath
        self.isSelected = isSelected
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            id: (try? container.decode(Int.self, forKey: .id)) ?? 0,
            source: (try? container.decode(String.self, forKey: .source)) ?? "",
            start: try container.decode(Double.self, forKey: .start),
            end: try container.decode(Double.self, forKey: .end),
            avgX: (try? container.decode(Double.self, forKey: .avgX)) ?? 0.5,
            thumbPath: (try? container.decode(String.self, forKey: .thumbPath)) ?? "",
            isSelected: (try? container.decode(Bool.self, forKey: .isSelected)) ?? true
        )
        score = try? container.decode(Int.self, forKey: .score)
        company = (try? container.decode(String.self, forKey: .company)) ?? "unknown"
        together = (try? container.decode(Bool.self, forKey: .together)) ?? false
        hasText = (try? container.decode(Bool.self, forKey: .hasText)) ?? false
        hasLogo = (try? container.decode(Bool.self, forKey: .hasLogo)) ?? false
        repeatOf = try? container.decode(Int.self, forKey: .repeatOf)
    }

    /// The same clip at another place in the list.
    public func numbered(_ id: Int) -> ClipInterval {
        var copy = ClipInterval(id: id, source: source, start: start, end: end, avgX: avgX, thumbPath: thumbPath, isSelected: isSelected)
        copy.score = score
        copy.company = company
        copy.together = together
        copy.hasText = hasText
        copy.hasLogo = hasLogo
        copy.repeatOf = repeatOf
        return copy
    }
}
