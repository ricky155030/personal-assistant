import SwiftUI
import UIKit

struct AssistantSettingsView: View {
    @Environment(\.dismiss) private var dismiss
    @ObservedObject var coordinator: VoiceSessionCoordinator
    @FocusState private var focusedField: ConnectionField?

    private enum ConnectionField: Hashable {
        case serverURL
        case apiKey
    }

    @State private var serverURL: String = MacMiniAPIClient.shared.baseURL
    @State private var apiKey: String = MacMiniAPIClient.shared.apiKey
    @State private var testConnectionResult: String? = nil
    @State private var isTestingConnection: Bool = false
    @State private var selectedEdgeVoice: String = UserDefaults.standard.string(forKey: "macmini_edge_tts_voice") ?? "zh-TW-HsiaoChenNeural"
    @AppStorage("chatBaseFontSize") private var chatBaseFontSize: Double = 15.0
    @State private var sharePrompts: [SharePromptPreset] = AppGroupStore.shared.sharePrompts
    @State private var isTriggeringReload: Bool = false
    @State private var reloadFeedback: String? = nil
    @State private var cacheFeedback: String? = nil
    @State private var diagnosticCopied: Bool = false
    @State private var availableUpdate: MacMiniAPIClient.AppUpdateInfo? = nil
    @State private var isCheckingUpdate: Bool = false
    @State private var updateStatusMessage: String? = nil
    @State private var showArtifactsDrawer: Bool = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        NavigationStack {
            Form {
                Section("Mac mini 連線設定") {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("伺服器 URL (Tailscale)")
                            .font(.caption)
                            .foregroundColor(.secondary)
                        TextField("http://your-tailscale-device.ts.net:8899", text: $serverURL)
                            .autocapitalization(.none)
                            .disableAutocorrection(true)
                            .keyboardType(.URL)
                            .focused($focusedField, equals: .serverURL)
                            .onSubmit { persistConnectionSettings() }
                    }

                    VStack(alignment: .leading, spacing: 4) {
                        Text("API Key (X-Agent-Key)")
                            .font(.caption)
                            .foregroundColor(.secondary)
                        SecureField("your-api-key", text: $apiKey)
                            .autocapitalization(.none)
                            .disableAutocorrection(true)
                            .focused($focusedField, equals: .apiKey)
                            .onSubmit { persistConnectionSettings() }
                    }

                    Button(action: {
                        testConnection()
                    }) {
                        HStack {
                            if isTestingConnection {
                                ProgressView()
                                    .scaleEffect(0.8)
                            }
                            Text(isTestingConnection ? "正在測試連線..." : "測試與儲存 Mac mini 連線")
                        }
                    }
                    .disabled(isTestingConnection)

                    if let result = testConnectionResult {
                        Text(result)
                            .font(.caption)
                            .foregroundColor(result.contains("成功") ? .green : .red)
                    }
                }

                Section("介面與快捷指令") {
                    Picker("對話文字大小", selection: $chatBaseFontSize) {
                        Text("偏小").tag(13.5)
                        Text("適中").tag(15.0)
                        Text("較大").tag(16.5)
                        Text("特大").tag(18.5)
                    }
                    .pickerStyle(.segmented)

                    Text("預覽：目前對話字體大小（不受系統字體設定影響）。")
                        .font(.system(size: chatBaseFontSize))
                        .foregroundColor(.secondary)
                        .padding(.vertical, 2)

                    NavigationLink {
                        SharePromptsManagerView(sharePrompts: $sharePrompts)
                    } label: {
                        HStack {
                            Label("系統分享快捷指令", systemImage: "square.and.arrow.up.on.square")
                            Spacer()
                            Text("\(sharePrompts.count) 組")
                                .font(.caption)
                                .foregroundColor(.secondary)
                        }
                    }

                    Button(action: {
                        showArtifactsDrawer = true
                    }) {
                        HStack {
                            Label("交付產物櫃", systemImage: "shippingbox.fill")
                                .foregroundColor(.primary)
                            Spacer()
                            Image(systemName: "chevron.right")
                                .font(.caption.weight(.semibold))
                                .foregroundColor(.secondary)
                        }
                    }
                }

                Section("語音合成與辨識") {
                    ForEach(EdgeTTSVoice.allCases) { voice in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(voice.title)
                                    .font(.body)
                                Text(voice == .systemLocal ? "iPhone 離線合成" : "Mac mini 真人 MP3 串流")
                                    .font(.caption2)
                                    .foregroundColor(.secondary)
                            }
                            Spacer()
                            if selectedEdgeVoice == voice.rawValue {
                                Image(systemName: "checkmark.circle.fill")
                                    .foregroundColor(.blue)
                            }
                        }
                        .contentShape(Rectangle())
                        .onTapGesture {
                            selectedEdgeVoice = voice.rawValue
                            UserDefaults.standard.set(voice.rawValue, forKey: "macmini_edge_tts_voice")
                        }
                    }

                    Picker("助理朗讀語速", selection: $coordinator.ttsSpeed) {
                        ForEach(TTSSpeedOption.allCases) { spd in
                            Text(spd.title).tag(spd)
                        }
                    }

                    ForEach(STTRecognitionMode.allCases) { mode in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Image(systemName: mode.icon)
                                        .foregroundColor(.blue)
                                        .font(.system(size: 14))
                                    Text(mode.title)
                                        .font(.body)
                                }
                                Text(mode.subtitle)
                                    .font(.caption2)
                                    .foregroundColor(.secondary)
                            }
                            Spacer()
                            if coordinator.sttMode == mode {
                                Image(systemName: "checkmark.circle.fill")
                                    .foregroundColor(.blue)
                            }
                        }
                        .contentShape(Rectangle())
                        .onTapGesture {
                            coordinator.sttMode = mode
                        }
                    }
                }

                Section("免持通話與打斷控制") {
                    Stepper(value: $coordinator.pauseSeconds, in: 1...10, step: 1) {
                        HStack {
                            Text("說話停頓斷句秒數")
                            Spacer()
                            Text("\(coordinator.pauseSeconds) 秒")
                                .bold()
                                .foregroundColor(.blue)
                        }
                    }

                    Picker("Live 無操作自動掛斷", selection: $coordinator.liveIdleTimeoutMinutes) {
                        Text("1 分鐘").tag(1)
                        Text("2 分鐘").tag(2)
                        Text("3 分鐘").tag(3)
                        Text("5 分鐘").tag(5)
                        Text("10 分鐘").tag(10)
                    }

                    Toggle("允許語音打斷助理朗讀 (Barge-in)", isOn: $coordinator.bargeInEnabled)
                    Text("開啟後，助理朗讀時說出「等一下」可立即打斷插話；在嘈雜環境或口袋誤觸時建議關閉。")
                        .font(.footnote)
                        .foregroundColor(.secondary)

                    Toggle("口袋盲操微提示音", isOn: $coordinator.earconSoundEnabled)
                    Toggle("語音播報工具執行進度", isOn: $coordinator.speakToolStatusEnabled)
                }

                Section("記憶自動壓縮 (Context Guard)") {
                    Toggle("對話結束後自動壓縮記憶", isOn: $coordinator.autoCompactEnabled)
                    if coordinator.autoCompactEnabled {
                        Stepper(value: $coordinator.autoCompactThresholdPct, in: 10...80, step: 5) {
                            HStack {
                                Text("自動壓縮觸發門檻")
                                Spacer()
                                Text("\(Int(coordinator.autoCompactThresholdPct))%")
                                    .bold()
                                    .foregroundColor(.purple)
                            }
                        }
                    }
                    Text("當一輪對話回覆完全結束且 Context 佔用達到門檻（預設 20%）時，系統將自動執行無損壓縮並於對話流顯示狀態氣泡。")
                        .font(.footnote)
                        .foregroundColor(.secondary)
                }
                Section("維護與診斷") {
                    Toggle("顯示連線與收音診斷 HUD", isOn: $coordinator.showDebugHUD)

                    Button(action: {
                        guard !isTriggeringReload else { return }
                        isTriggeringReload = true
                        reloadFeedback = nil
                        Task {
                            let (_, msg) = await coordinator.apiClient.triggerSafeReload()
                            await MainActor.run {
                                isTriggeringReload = false
                                reloadFeedback = msg
                            }
                        }
                    }) {
                        HStack(spacing: 10) {
                            if isTriggeringReload {
                                ProgressView()
                                    .scaleEffect(0.85)
                            } else {
                                Image(systemName: "arrow.clockwise.circle.fill")
                                    .foregroundColor(.orange)
                            }
                            Text("安全重載 Mac mini 後端服務")
                                .foregroundColor(.primary)
                        }
                    }
                    .disabled(isTriggeringReload)

                    if let fb = reloadFeedback {
                        Text(fb)
                            .font(.footnote)
                            .foregroundColor(.green)
                    }

                    Button(action: {
                        Task {
                            await coordinator.rebuildTimelineFromServer()
                        }
                        dismiss()
                    }) {
                        Label("從 Mac mini 重建對話紀錄", systemImage: "arrow.triangle.2.circlepath")
                            .foregroundColor(.primary)
                    }

                    Button(action: {
                        let count = coordinator.clearLocalCaches()
                        cacheFeedback = "已清理 \(count) 個暫存檔與本地圖片快取"
                    }) {
                        Label("清除本地圖片與產物暫存", systemImage: "trash")
                            .foregroundColor(.primary)
                    }

                    if let cacheMsg = cacheFeedback {
                        Text(cacheMsg)
                            .font(.footnote)
                            .foregroundColor(.green)
                    }

                    Button(action: {
                        UIPasteboard.general.string = coordinator.buildDiagnosticReport()
                        diagnosticCopied = true
                    }) {
                        HStack {
                            Label("複製連線與錯誤診斷碼", systemImage: "doc.on.doc")
                                .foregroundColor(.primary)
                            Spacer()
                            if diagnosticCopied {
                                Text("已複製")
                                    .font(.caption)
                                    .foregroundColor(.green)
                            }
                        }
                    }
                }

                Section("關於本 App") {
                    HStack {
                        Text("版本")
                        Spacer()
                        let ver = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0.0"
                        let build = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "1"
                        Text("v\(ver) (Build \(build))")
                            .foregroundColor(.secondary)
                    }

                    if let update = availableUpdate {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Image(systemName: "arrow.down.circle.fill")
                                    .foregroundColor(.orange)
                                Text("發現新版本 v\(update.version) (Build \(update.buildVersion))")
                                    .font(.subheadline.weight(.medium))
                                Spacer()
                                Button("前往 SideStore") {
                                    if let url = URL(string: "sidestore://") {
                                        openURL(url)
                                    }
                                }
                                .buttonStyle(.borderedProminent)
                                .controlSize(.small)
                            }
                            if !update.releaseNotes.isEmpty {
                                Text(update.releaseNotes)
                                    .font(.caption)
                                    .foregroundColor(.secondary)
                                    .lineLimit(2)
                            }
                        }
                        .padding(.vertical, 2)
                    } else {
                        Button(action: {
                            Task {
                                isCheckingUpdate = true
                                updateStatusMessage = nil
                                let found = await MacMiniAPIClient.shared.checkForAppUpdate()
                                await MainActor.run {
                                    isCheckingUpdate = false
                                    availableUpdate = found
                                    if found == nil {
                                        updateStatusMessage = "目前已是最新版本"
                                    }
                                }
                            }
                        }) {
                            HStack {
                                if isCheckingUpdate {
                                    ProgressView()
                                        .scaleEffect(0.8)
                                }
                                Text(isCheckingUpdate ? "正在檢查 GitHub 版本..." : "檢查 App 更新")
                                Spacer()
                                if let msg = updateStatusMessage {
                                    Text(msg)
                                        .font(.caption)
                                        .foregroundColor(.green)
                                }
                            }
                        }
                        .disabled(isCheckingUpdate)
                    }
                }
            }
            .onChange(of: focusedField) { oldField, newField in
                if oldField != nil && newField != oldField {
                    persistConnectionSettings()
                }
            }
            .onDisappear {
                persistConnectionSettings()
            }
            .task {
                if availableUpdate == nil {
                    availableUpdate = await MacMiniAPIClient.shared.checkForAppUpdate()
                }
            }
            .navigationTitle("助理設定")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") {
                        persistConnectionSettings()
                        dismiss()
                    }
                }
            }
            .sheet(isPresented: $showArtifactsDrawer) {
                ArtifactsDrawerView { artifact in
                    dismiss()
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        coordinator.sendQuickReply("請參考產物「\(artifact.title)」：\(artifact.url)")
                    }
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
        }
    }

    private func persistConnectionSettings() {
        let trimmedURL = serverURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        let changed = (trimmedURL != MacMiniAPIClient.shared.baseURL) || (trimmedKey != MacMiniAPIClient.shared.apiKey)
        if !trimmedURL.isEmpty {
            MacMiniAPIClient.shared.baseURL = trimmedURL
        }
        MacMiniAPIClient.shared.apiKey = trimmedKey
        if changed {
            coordinator.checkServerHealth()
        }
    }

    private func testConnection() {
        isTestingConnection = true
        testConnectionResult = nil
        persistConnectionSettings()
        Task {
            let (ok, ms, detail) = await MacMiniAPIClient.shared.checkHealth()
            isTestingConnection = false
            if ok {
                testConnectionResult = "連線成功並已儲存，延遲 \(ms) ms"
            } else {
                testConnectionResult = "連線失敗: \(detail)"
            }
        }
    }
}

private struct SharePromptsManagerView: View {
    @Binding var sharePrompts: [SharePromptPreset]
    @State private var isAddingSharePrompt: Bool = false
    @State private var newPromptTitle: String = ""
    @State private var newPromptBody: String = ""
    @State private var newPromptIcon: String = "sparkles"

    var body: some View {
        List {
            Section {
                ForEach(sharePrompts) { preset in
                    HStack(spacing: 10) {
                        Image(systemName: preset.icon)
                            .foregroundColor(.cyan)
                            .frame(width: 22)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(preset.title)
                                .font(.body)
                            Text(preset.prompt)
                                .font(.caption)
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                        }
                    }
                }
                .onDelete { indexSet in
                    sharePrompts.remove(atOffsets: indexSet)
                    AppGroupStore.shared.sharePrompts = sharePrompts
                }
            }

            Section {
                Button(action: {
                    newPromptTitle = ""
                    newPromptBody = ""
                    newPromptIcon = "sparkles"
                    isAddingSharePrompt = true
                }) {
                    Label("新增分享快捷 Prompt", systemImage: "plus.circle.fill")
                }

                Button(action: {
                    sharePrompts = SharePromptPreset.defaultPresets
                    AppGroupStore.shared.sharePrompts = sharePrompts
                }) {
                    Text("恢復預設快捷指令")
                        .foregroundColor(.secondary)
                }
            }
        }
        .navigationTitle("系統分享快捷指令")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $isAddingSharePrompt) {
            AddSharePromptSheet(
                title: $newPromptTitle,
                prompt: $newPromptBody,
                icon: $newPromptIcon,
                onSave: {
                    let t = newPromptTitle.trimmingCharacters(in: .whitespacesAndNewlines)
                    let p = newPromptBody.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !t.isEmpty, !p.isEmpty else { return }
                    sharePrompts.append(SharePromptPreset(title: t, prompt: p, icon: newPromptIcon))
                    AppGroupStore.shared.sharePrompts = sharePrompts
                    isAddingSharePrompt = false
                }
            )
        }
    }
}

private struct AddSharePromptSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Binding var title: String
    @Binding var prompt: String
    @Binding var icon: String
    let onSave: () -> Void

    private let iconOptions = [
        "sparkles", "doc.text.magnifyingglass", "tag.fill",
        "checklist", "character.bubble", "bookmark.fill",
        "cart.fill", "paperplane.fill"
    ]

    var body: some View {
        NavigationStack {
            Form {
                Section("按鈕名稱") {
                    TextField("例如：整理成筆記", text: $title)
                }
                Section("給助理的 Prompt 指令") {
                    TextEditor(text: $prompt)
                        .frame(minHeight: 90)
                }
                Section("選擇圖示") {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 14) {
                            ForEach(iconOptions, id: \.self) { sym in
                                Button(action: { icon = sym }) {
                                    Image(systemName: sym)
                                        .font(.system(size: 18))
                                        .foregroundColor(icon == sym ? .white : .secondary)
                                        .frame(width: 40, height: 40)
                                        .background(icon == sym ? Color.blue : Color.secondary.opacity(0.15))
                                        .clipShape(Circle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.vertical, 4)
                    }
                }
            }
            .navigationTitle("新增分享快捷指令")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("新增") { onSave() }
                        .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
                                  prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }
}
