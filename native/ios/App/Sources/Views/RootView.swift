import NodeClientCore
import SwiftUI

struct RootView: View {
    @ObservedObject var model: AppModel
    @Environment(\.scenePhase) private var scenePhase
    @State private var showSettings = false
    @State private var showCreate = false

    var body: some View {
        NavigationStack(path: $model.navigationPath) {
            TaskListView(model: model, showSettings: $showSettings, showCreate: $showCreate)
                .navigationDestination(for: String.self) { taskID in
                    TaskDetailView(model: model, taskID: taskID)
                }
        }
        .task {
            await model.start()
        }
        .onChange(of: scenePhase) { _, phase in
            model.setForeground(phase == .active)
        }
        .sheet(isPresented: $showSettings) {
            SettingsView(model: model)
        }
        .sheet(isPresented: $showCreate) {
            CreateTaskView(model: model)
        }
        .sheet(isPresented: $model.loginSheetPresented) {
            LoginSheet(model: model)
        }
    }
}
