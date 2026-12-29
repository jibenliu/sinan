import AppKit
import NodeConsoleCore
import SwiftUI

struct LogsView: View {
    @ObservedObject var model: ConsoleModel

    var body: some View {
        SectionCard {
            HStack(spacing: 8) {
                CardHeader(title: "Runner Logs", systemImage: "text.alignleft")
                Badge(text: "\(model.logs.count) lines")
                Spacer()
                Toggle("Follow", isOn: $model.followLogs)
                    .toggleStyle(.checkbox)
                    .controlSize(.small)
                    .help("Automatically scroll to the newest log line")
                Button {
                    copyLogs()
                } label: {
                    Label("Copy", systemImage: "doc.on.doc")
                }
                .controlSize(.small)
                .disabled(model.logs.isEmpty)
                .help("Copy the redacted log lines to the pasteboard")

                Button {
                    model.clearLogs()
                } label: {
                    Label("Clear", systemImage: "trash")
                }
                .controlSize(.small)
                .disabled(model.logs.isEmpty)
                .help("Clear the log view (the buffer keeps at most 1000 lines)")
            }

            if model.logs.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("No log output yet.")
                        .font(.callout)
                    Text("Start the node runner to stream its stdout and stderr here. The token is redacted before lines are stored.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
                .padding(24)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 2) {
                            ForEach(model.logs) { line in
                                LogRowView(line: line)
                                    .id(line.id)
                            }
                        }
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color(nsColor: .textBackgroundColor).opacity(0.65))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .strokeBorder(Color(nsColor: .separatorColor).opacity(0.5), lineWidth: 1)
                    )
                    .onChange(of: model.logs.last?.id) { _, newID in
                        guard model.followLogs, let newID else { return }
                        withAnimation(.easeOut(duration: 0.12)) {
                            proxy.scrollTo(newID, anchor: .bottom)
                        }
                    }
                    .onChange(of: model.followLogs) { _, follow in
                        guard follow, let lastID = model.logs.last?.id else { return }
                        proxy.scrollTo(lastID, anchor: .bottom)
                    }
                }
                .frame(minHeight: 180, maxHeight: .infinity)
            }
        }
        .frame(maxHeight: .infinity)
    }

    private func copyLogs() {
        let text = model.logsForClipboard()
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(text, forType: .string)
        model.showNotice("Copied \(model.logs.count) redacted log lines to the pasteboard.")
    }
}

private struct LogRowView: View {
    let line: LogLine

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Text(line.timestamp.formatted(.dateTime.hour().minute().second()))
                .font(.system(.caption2, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(width: 58, alignment: .leading)
            Text(line.stream.label)
                .font(.system(.caption2, design: .monospaced).weight(.semibold))
                .foregroundStyle(streamColor)
                .frame(width: 26, alignment: .leading)
            Text(line.text.isEmpty ? " " : line.text)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(textColor)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.vertical, 1)
    }

    private var streamColor: Color {
        switch line.stream {
        case .stdout: return .blue
        case .stderr: return .orange
        case .system: return .secondary
        }
    }

    private var textColor: Color {
        switch line.stream {
        case .stdout: return .primary
        case .stderr: return .primary
        case .system: return .secondary
        }
    }
}
