import Foundation

/// A render that a crash, a full disk or closing the app interrupted. The engine writes the record and keeps the clips.
public struct UnfinishedRender: Equatable, Sendable {
    public let output: URL
    public let done: Int
    public let total: Int
    private let folder: URL

    private static var record: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Focus/unfinished_render.json")
    }

    private struct Record: Decodable {
        let output: String
        let folder: String
        let total: Int
    }

    public static func find() -> UnfinishedRender? {
        guard let data = try? Data(contentsOf: record), let job = try? JSONDecoder().decode(Record.self, from: data),
              let files = try? FileManager.default.contentsOfDirectory(atPath: job.folder) else { return nil }
        let done = files.filter { $0.hasPrefix("clip_") && $0.hasSuffix(".json") }.count
        guard done > 0 else { return nil }
        return UnfinishedRender(output: URL(fileURLWithPath: job.output), done: min(done, job.total), total: job.total, folder: URL(fileURLWithPath: job.folder))
    }

    public func discard() {
        if folder.lastPathComponent.hasPrefix("scenepack_tmp_") {
            try? FileManager.default.removeItem(at: folder)
        }
        try? FileManager.default.removeItem(at: Self.record)
    }
}
