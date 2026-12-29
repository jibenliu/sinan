import Foundation

#if os(iOS)
import UIKit

enum Platform {
    @MainActor
    static func openURL(_ url: URL) {
        UIApplication.shared.open(url)
    }
}
#elseif os(macOS)
import AppKit

enum Platform {
    @MainActor
    static func openURL(_ url: URL) {
        NSWorkspace.shared.open(url)
    }
}
#endif
