import Foundation

/// Small filesystem/path helpers shared by configuration resolution.
enum PathUtilities {
    static func expandTilde(_ path: String, homeDirectory: String) -> String {
        if path == "~" {
            return homeDirectory
        }
        if path.hasPrefix("~/") {
            return homeDirectory + String(path.dropFirst())
        }
        return path
    }

    /// Resolve a user-entered path against a base directory.
    ///
    /// `~` is expanded with the console's home directory. Absolute paths are
    /// standardized as-is; relative paths are resolved against `base`.
    static func resolve(_ path: String, relativeTo base: URL, homeDirectory: String) -> URL {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        let expanded = expandTilde(trimmed, homeDirectory: homeDirectory)
        if expanded.hasPrefix("/") {
            return URL(fileURLWithPath: expanded, isDirectory: false).standardizedFileURL
        }
        return base.appendingPathComponent(expanded, isDirectory: false).standardizedFileURL
    }

    static func isDirectory(_ url: URL) -> Bool {
        var isDir: ObjCBool = false
        let exists = FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir)
        return exists && isDir.boolValue
    }

    static func isRegularFile(_ url: URL) -> Bool {
        var isDir: ObjCBool = false
        let exists = FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir)
        return exists && !isDir.boolValue
    }

    static func isExecutableFile(_ url: URL) -> Bool {
        isRegularFile(url) && FileManager.default.isExecutableFile(atPath: url.path)
    }

    static func containsControlCharacters(_ value: String) -> Bool {
        value.unicodeScalars.contains { scalar in
            scalar.value < 0x20 || scalar.value == 0x7F
        }
    }
}
