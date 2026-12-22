import Foundation

public struct SavedCharacter: Identifiable, Hashable, Sendable {
    public let name: String
    public let mode: String
    public let image: URL

    public var id: URL { image }
}

/// Characters saved for later episodes. The Qt app and the command line use the same folders:
/// portrait.png, character.json and, for characters from the gallery, portrait.npz with the found features.
public enum CharacterLibrary {
    private static var folder: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Focus/characters")
    }

    private struct Description: Codable {
        let name: String
        let mode: String?
    }

    public static func load() -> [SavedCharacter] {
        let entries = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        return entries.compactMap { entry -> SavedCharacter? in
            let image = entry.appendingPathComponent("portrait.png")
            guard let data = try? Data(contentsOf: entry.appendingPathComponent("character.json")),
                  let description = try? JSONDecoder().decode(Description.self, from: data),
                  FileManager.default.fileExists(atPath: image.path) else { return nil }
            return SavedCharacter(name: description.name, mode: description.mode ?? "", image: image)
        }
        .sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    /// Stores a copy of the image under this name, replacing an older character of the same name.
    public static func save(name: String, image: URL, mode: String) throws {
        let existing = load().first { $0.name.caseInsensitiveCompare(name) == .orderedSame }
        let entry = existing?.image.deletingLastPathComponent() ?? folder.appendingPathComponent(UUID().uuidString.lowercased())
        let target = entry.appendingPathComponent("portrait.png")
        guard target.standardizedFileURL != image.standardizedFileURL else { return }
        try FileManager.default.createDirectory(at: entry, withIntermediateDirectories: true)
        guard ReferenceImageImporter.writePNG(of: image, to: target, maxPixels: 1600) else {
            if existing == nil { try? FileManager.default.removeItem(at: entry) }
            throw CocoaError(.fileReadCorruptFile)
        }
        let features = entry.appendingPathComponent("portrait.npz")
        try? FileManager.default.removeItem(at: features)
        let found = image.deletingPathExtension().appendingPathExtension("npz")
        if FileManager.default.fileExists(atPath: found.path) {
            try FileManager.default.copyItem(at: found, to: features)
        }
        try JSONEncoder().encode(Description(name: name, mode: mode)).write(to: entry.appendingPathComponent("character.json"), options: .atomic)
    }

    public static func delete(_ character: SavedCharacter) {
        try? FileManager.default.removeItem(at: character.image.deletingLastPathComponent())
    }
}
