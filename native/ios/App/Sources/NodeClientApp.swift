import NodeClientCore
import SwiftUI

@main
struct NodeClientApp: App {
    @StateObject private var model = AppModel()

    var body: some Scene {
        #if os(macOS)
        WindowGroup(NodeClientDisplay.windowTitle) {
            RootView(model: model)
                .frame(minWidth: 900, minHeight: 620)
        }
        .defaultSize(width: 1040, height: 780)
        #else
        WindowGroup {
            RootView(model: model)
        }
        #endif
    }
}
