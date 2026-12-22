import Foundation
import ImageIO
import UniformTypeIdentifiers

/// The engine reads PNG, JPEG, WebP and BMP. Everything else macOS can open, above all HEIC photos
/// from an iPhone, is converted to a temporary PNG.
public enum ReferenceImageImporter {
    private static let supported: Set<String> = ["png", "jpg", "jpeg", "webp", "bmp"]

    public static func usableURL(for url: URL) -> URL? {
        if supported.contains(url.pathExtension.lowercased()) { return url }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("focus_reference_\(UUID().uuidString)")
        let target = folder.appendingPathComponent(url.deletingPathExtension().lastPathComponent).appendingPathExtension("png")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return writePNG(of: url, to: target) ? target : nil
    }

    /// Writes an upright PNG copy; a photo's rotation tag would otherwise be lost.
    public static func writePNG(of url: URL, to target: URL, maxPixels: Int = 2400) -> Bool {
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixels
        ]
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              let destination = CGImageDestinationCreateWithURL(target as CFURL, UTType.png.identifier as CFString, 1, nil) else { return false }
        CGImageDestinationAddImage(destination, image, nil)
        return CGImageDestinationFinalize(destination)
    }
}
