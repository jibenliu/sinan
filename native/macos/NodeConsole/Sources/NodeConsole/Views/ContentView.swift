import AppKit
import SwiftUI

struct ContentView: View {
    @ObservedObject var model: ConsoleModel

    var body: some View {
        VStack(spacing: 0) {
            StatusHeaderView(model: model)
            Divider()
            HSplitView {
                ScrollView {
                    ConfigurationView(model: model)
                        .padding(14)
                }
                .frame(minWidth: 390, idealWidth: 410, maxWidth: 480)

                VStack(spacing: 12) {
                    RunnerView(model: model)
                    NodesView(model: model)
                    LogsView(model: model)
                }
                .padding(14)
                .frame(minWidth: 580, maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .frame(minWidth: 1040, minHeight: 720)
    }
}
