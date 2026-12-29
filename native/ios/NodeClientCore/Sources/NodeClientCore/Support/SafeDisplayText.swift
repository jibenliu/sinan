import Foundation

/// Bounded, control-character-safe display helpers shared by the approval
/// workspace preview and active-turn steer UI/CLI.
///
/// SwiftUI `Text` renders plain strings (it does not interpret HTML/script), so
/// the main risks are unbounded data and control characters. These helpers cap
/// output, normalize line endings, replace dangerous control characters, and
/// are never used to construct markup, shell commands or URLs.
public enum SafeDisplayText {
    public static func scalarCount(_ value: String) -> Int {
        value.unicodeScalars.count
    }

    public static func prefix(_ value: String, maxScalars: Int) -> String {
        guard maxScalars > 0 else { return "" }
        if value.unicodeScalars.count <= maxScalars { return value }
        let view = value.unicodeScalars.prefix(maxScalars)
        return String(String.UnicodeScalarView(view))
    }

    /// Sanitize and bound a string for display.
    ///
    /// - when `allowNewlines` is false, CR/LF/TAB become spaces (single-line
    ///   fields such as paths, reasons and receipt text);
    /// - when true, CRLF/CR normalize to LF and LF/TAB are preserved;
    /// - NUL, other C0 controls, DEL and Unicode line/paragraph separators are
    ///   replaced with U+FFFD;
    /// - if the sanitized text exceeds `maxCharacters` Unicode scalars it is
    ///   truncated and (by default) suffixed with `…`.
    public static func sanitize(
        _ value: String,
        maxCharacters: Int,
        allowNewlines: Bool = false,
        appendEllipsis: Bool = true
    ) -> (text: String, truncated: Bool, originalLength: Int) {
        let originalLength = value.unicodeScalars.count
        var working = value
        if allowNewlines {
            working = working
                .replacingOccurrences(of: "\r\n", with: "\n")
                .replacingOccurrences(of: "\r", with: "\n")
        }
        var output = String.UnicodeScalarView()
        output.reserveCapacity(min(working.unicodeScalars.count, 4096))
        for scalar in working.unicodeScalars {
            if allowNewlines && (scalar == "\n" || scalar == "\t") {
                output.append(scalar)
                continue
            }
            if scalar == "\n" || scalar == "\r" || scalar == "\t" {
                output.append(" ")
                continue
            }
            if scalar.value < 0x20 || scalar.value == 0x7F || scalar.value == 0x2028 || scalar.value == 0x2029 {
                output.append("\u{FFFD}")
                continue
            }
            output.append(scalar)
        }
        let cleaned = String(output)
        let cleanedLength = cleaned.unicodeScalars.count
        guard maxCharacters >= 0, cleanedLength > maxCharacters else {
            return (cleaned, false, originalLength)
        }
        if maxCharacters == 0 {
            return ("", true, originalLength)
        }
        let cut: String
        if appendEllipsis {
            cut = prefix(cleaned, maxScalars: maxCharacters - 1) + "…"
        } else {
            cut = prefix(cleaned, maxScalars: maxCharacters)
        }
        return (cut, true, originalLength)
    }
}
