import NodeConsoleCore
import SwiftUI
import UniformTypeIdentifiers

struct ConfigurationView: View {
    @ObservedObject var model: ConsoleModel

    @State private var importingRepositoryRoot = false
    @State private var importingSourceRepository = false
    @State private var importingAssertionPacks = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header
            if let notice = model.notice {
                NoticeBanner(text: notice, isError: model.noticeIsError, onDismiss: { model.dismissNotice() })
            }
            if !model.allIssues.isEmpty {
                issuesBanner
            } else if model.resolvedConfiguration != nil {
                HStack(spacing: 6) {
                    Image(systemName: "checkmark.circle.fill")
                        .foregroundStyle(.green)
                    Text("Configuration valid · command ready")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            coordinatorSection
            nodeSection
            sourceSection
            advancedSection
            tokenSection
        }
        .fileImporter(isPresented: $importingRepositoryRoot, allowedContentTypes: [.folder]) { result in
            if case .success(let url) = result {
                model.configuration.repositoryRoot = url.path
            }
        }
        .fileImporter(isPresented: $importingSourceRepository, allowedContentTypes: [.folder]) { result in
            if case .success(let url) = result {
                model.configuration.sourceRepository = url.path
            }
        }
        .fileImporter(
            isPresented: $importingAssertionPacks,
            allowedContentTypes: [.json, .data],
            allowsMultipleSelection: true
        ) { result in
            if case .success(let urls) = result {
                model.addAssertionPacks(urls.map(\.path))
            }
        }
    }

    // MARK: - Header and banners

    private var header: some View {
        HStack(spacing: 8) {
            Label("Configuration", systemImage: "slider.horizontal.3")
                .font(.headline)
            Spacer()
            Button("Save Settings") {
                model.saveSettings()
            }
            .controlSize(.small)
            .help("Persist non-secret settings to UserDefaults. The node token is never saved.")
            Button("Reset") {
                model.resetToDefaults()
            }
            .controlSize(.small)
            .help("Reset to local demo defaults. The Keychain token, if any, is preserved.")
        }
    }

    private var issuesBanner: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(.orange)
                Text("Configuration needs attention")
                    .font(.caption.weight(.semibold))
            }
            ForEach(model.allIssues) { issue in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(issue.field.displayName)
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text(issue.message)
                        .font(.caption)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.orange.opacity(0.10))
        )
    }

    // MARK: - Sections

    private var coordinatorSection: some View {
        SectionCard {
            CardHeader(title: "Coordinator", systemImage: "network")
            FieldRow("Coordinator URL") {
                TextField("http://127.0.0.1:8080", text: $model.configuration.coordinatorURL)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
            }
            FieldRow("Web client URL") {
                TextField("http://127.0.0.1:8081", text: $model.configuration.webClientURL)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
            }
            InlineCaption(
                text: "Health and node-directory probes connect directly and ignore ambient HTTP/SOCKS/PAC proxies. The node token is never sent to these endpoints.",
                systemImage: "lock.shield"
            )
            if let coordinator = model.coordinatorBaseURL {
                HStack(spacing: 6) {
                    Badge(
                        text: coordinator.isLoopback ? "Loopback" : "Remote",
                        color: coordinator.isLoopback ? .green : .blue
                    )
                    Text(coordinator.absoluteString)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
            }
        }
    }

    private var nodeSection: some View {
        SectionCard {
            CardHeader(title: "Node Identity", systemImage: "desktopcomputer")
            FieldRow("Node id") {
                TextField("N3", text: $model.configuration.nodeID)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
            }
            FieldRow("Project id") {
                TextField("P9", text: $model.configuration.projectID)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
            }
            FieldRow("Capability ref") {
                TextField("K1", text: $model.configuration.capabilityRef)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
            }
            FieldRow("Harness") {
                Picker("Harness", selection: $model.configuration.harness) {
                    Text("Select harness…").tag(Harness?.none)
                    ForEach(Harness.allCases) { harness in
                        Text(harness.displayName).tag(Optional(harness))
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
            }
            InlineCaption(
                text: "Select Codex or Claude explicitly — no harness is chosen by default, and the runner will not start until one is selected. Managed-write defaults: Codex uses workspace-write + approval never; Claude uses acceptEdits.",
                systemImage: "hammer"
            )
        }
    }

    private var sourceSection: some View {
        SectionCard {
            CardHeader(title: "Source & Acceptance", systemImage: "folder")
            FieldRow("Repository root") {
                HStack(spacing: 6) {
                    TextField(NodeConsoleDisplay.checkoutLabel, text: $model.configuration.repositoryRoot)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(.caption, design: .monospaced))
                    Button("Browse…") {
                        importingRepositoryRoot = true
                    }
                    .controlSize(.small)
                }
            }
            FieldRow("Source repo") {
                HStack(spacing: 6) {
                    TextField("examples/demo/repo", text: $model.configuration.sourceRepository)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(.caption, design: .monospaced))
                    Button("Browse…") {
                        importingSourceRepository = true
                    }
                    .controlSize(.small)
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Text("Assertion packs")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("Add Pack…") {
                        importingAssertionPacks = true
                    }
                    .controlSize(.small)
                    Button {
                        model.appendEmptyAssertionPack()
                    } label: {
                        Image(systemName: "plus")
                    }
                    .controlSize(.small)
                    .help("Add an empty row to type a relative pack path")
                    .accessibilityLabel("Add empty assertion pack row")
                }
                if model.configuration.assertionPacks.isEmpty {
                    Text("No assertion packs configured. The runner requires at least one.")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
                ForEach(Array(model.configuration.assertionPacks.enumerated()), id: \.offset) { index, _ in
                    HStack(spacing: 6) {
                        TextField(
                            "examples/demo/ac01.json",
                            text: Binding(
                                get: {
                                    model.configuration.assertionPacks.indices.contains(index)
                                        ? model.configuration.assertionPacks[index]
                                        : ""
                                },
                                set: { model.updateAssertionPack(at: index, to: $0) }
                            )
                        )
                        .textFieldStyle(.roundedBorder)
                        .font(.system(.caption, design: .monospaced))
                        Button(role: .destructive) {
                            model.removeAssertionPack(at: index)
                        } label: {
                            Image(systemName: "minus.circle")
                        }
                        .buttonStyle(.plain)
                        .help("Remove assertion pack")
                        .accessibilityLabel("Remove assertion pack \(index + 1)")
                    }
                }
                InlineCaption(
                    text: "Relative paths resolve against the repository root. Each pack is passed as a separate --assertion-pack flag.",
                    systemImage: "info.circle"
                )
            }
        }
    }

    private var advancedSection: some View {
        SectionCard {
            DisclosureGroup {
                VStack(alignment: .leading, spacing: 8) {
                    FieldRow("Workspace root") {
                        TextField(".agentconsistency/workspaces", text: $model.configuration.workspaceRoot)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(.caption, design: .monospaced))
                    }
                    FieldRow("Node store") {
                        TextField(".agentconsistency/node.sqlite3", text: $model.configuration.nodeStorePath)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(.caption, design: .monospaced))
                    }
                    FieldRow("Poll seconds") {
                        HStack(spacing: 8) {
                            Stepper(value: $model.configuration.pollSeconds, in: 0...20) {
                                Text("\(model.configuration.pollSeconds)s")
                                    .monospacedDigit()
                                    .frame(width: 32, alignment: .leading)
                            }
                            Text("status refresh + runner --poll-seconds")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    FieldRow("uv executable") {
                        TextField("auto-detect", text: $model.configuration.uvExecutable)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(.caption, design: .monospaced))
                    }
                    InlineCaption(
                        text: "The node store accepts :memory: for ephemeral state. Leave uv empty to auto-detect it in PATH, ~/.local/bin, ~/.cargo/bin, /opt/homebrew/bin, /usr/local/bin, /usr/bin or /bin.",
                        systemImage: "gearshape"
                    )
                }
                .padding(.top, 8)
            } label: {
                Label("Advanced runner paths", systemImage: "gearshape")
                    .font(.subheadline.weight(.medium))
            }
        }
    }

    private var tokenSection: some View {
        SectionCard {
            CardHeader(title: "Node Token", systemImage: "key")
            FieldRow("Source") {
                Picker("Token source", selection: $model.configuration.tokenSource) {
                    ForEach(TokenSource.allCases) { source in
                        Text(source.displayName).tag(source)
                    }
                }
                .labelsHidden()
            }
            FieldRow("Secure field") {
                HStack(spacing: 6) {
                    SecureField("Node token (memory only)", text: $model.sessionToken)
                        .textFieldStyle(.roundedBorder)
                    if !model.sessionToken.isEmpty {
                        Button {
                            model.clearSessionToken()
                        } label: {
                            Image(systemName: "xmark.circle")
                        }
                        .buttonStyle(.plain)
                        .help("Clear the secure field")
                        .accessibilityLabel("Clear secure field token")
                    }
                }
            }
            HStack(spacing: 8) {
                Button {
                    model.saveTokenToKeychain()
                } label: {
                    Label("Save to Keychain", systemImage: "key.fill")
                }
                .controlSize(.small)
                .disabled(model.sessionToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .help("Store the secure-field token in the login Keychain (service com.agentconsistency.nodeconsole, account node-token).")

                Button(role: .destructive) {
                    model.removeTokenFromKeychain()
                } label: {
                    Label("Remove from Keychain", systemImage: "key.slash")
                }
                .controlSize(.small)
                .disabled(!model.keychainTokenPresent)
                .help("Remove the stored node token from the login Keychain.")
            }
            HStack(spacing: 6) {
                Image(systemName: model.keychainTokenPresent ? "checkmark.seal.fill" : "seal")
                    .foregroundStyle(model.keychainTokenPresent ? Color.green : Color.secondary)
                Text(model.keychainStatusText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if model.tokenResolution.issues.isEmpty {
                Text(model.tokenResolution.summary)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                ForEach(model.tokenResolution.issues, id: \.self) { issue in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.caption2)
                            .foregroundStyle(.orange)
                        Text(issue)
                            .font(.caption)
                            .foregroundStyle(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            InlineCaption(
                text: "Automatic precedence: AC_NODE_TOKEN → Keychain → secure field → token-less dev mode. The token reaches the runner only through the AC_NODE_TOKEN child environment variable (never argv, settings, project files or logs). The log buffer redacts it defensively. Saving to / reading from the Keychain may prompt macOS for access.",
                systemImage: "lock"
            )
        }
    }
}
