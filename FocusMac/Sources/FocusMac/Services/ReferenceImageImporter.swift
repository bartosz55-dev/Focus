import Foundation
import ImageIO
import UniformTypeIdentifiers

/// The engine reads PNG, JPEG, WebP and BMP. Everything else macOS can open, above all HEIC photos
/// from an iPhone, is converted to a temporary PNG.
public enum ReferenceImageImporter {
    private static let supported: Set<String> = ["png", "jpg", "jpeg", "webp", "bmp"]

    public static func usableURL(for url: URL) -> URL? {
        if supported.contains(url.pathExtension.lowercased()) { return url }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 2400
        ]
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("focus_reference_\(UUID().uuidString)")
        let target = folder.appendingPathComponent(url.deletingPathExtension().lastPathComponent).appendingPathExtension("png")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        guard let destination = CGImageDestinationCreateWithURL(target as CFURL, UTType.png.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(destination, image, nil)
        return CGImageDestinationFinalize(destination) ? target : nil
    }
}
