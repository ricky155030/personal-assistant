import SwiftUI
import PhotosUI
import UIKit
import AVKit
import ImageIO
import UniformTypeIdentifiers

// MARK: - Gemini 標誌性四色四角星芒 Shape
struct GeminiSparkleShape: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        let w = rect.width
        let h = rect.height
        let cx = rect.midX
        let cy = rect.midY

        let top = CGPoint(x: cx, y: 0)
        let right = CGPoint(x: w, y: cy)
        let bottom = CGPoint(x: cx, y: h)
        let left = CGPoint(x: 0, y: cy)

        // 控制點內縮程度（形成優雅的內凹弧線四角星）
        let curveInset: CGFloat = 0.14
        let cTopRight = CGPoint(x: cx + w * curveInset, y: cy - h * curveInset)
        let cBottomRight = CGPoint(x: cx + w * curveInset, y: cy + h * curveInset)
        let cBottomLeft = CGPoint(x: cx - w * curveInset, y: cy + h * curveInset)
        let cTopLeft = CGPoint(x: cx - w * curveInset, y: cy - h * curveInset)

        path.move(to: top)
        path.addQuadCurve(to: right, control: cTopRight)
        path.addQuadCurve(to: bottom, control: cBottomRight)
        path.addQuadCurve(to: left, control: cBottomLeft)
        path.addQuadCurve(to: top, control: cTopLeft)
        path.closeSubpath()
        return path
    }
}

struct GeminiSparkleIcon: View {
    var size: CGFloat = 44
    var isAnimating: Bool = false

    @State private var scale: CGFloat = 1.0

    var body: some View {
        Image("AssistantAvatar")
            .resizable()
            .scaledToFill()
            .frame(width: size, height: size)
            .clipShape(Circle())
            .overlay(
                Circle()
                    .stroke(
                        isAnimating ? Color.cyan.opacity(0.85) : Color.white.opacity(0.22),
                        lineWidth: isAnimating ? 1.5 : 0.8
                    )
            )
            .shadow(color: isAnimating ? Color.cyan.opacity(0.45) : Color.clear, radius: 5)
            .scaleEffect(isAnimating ? scale : 1.0)
            .onAppear {
                if isAnimating {
                    withAnimation(.easeInOut(duration: 1.4).repeatForever(autoreverses: true)) {
                        scale = 1.12
                    }
                }
            }
    }
}

enum ModelBrand {
    case gemini
    case claude
    case muse

    static func resolve(engineId: String, modelId: String) -> ModelBrand {
        let low = modelId.lowercased()
        if low.contains("claude") || low.contains("opus") || low.contains("sonnet") {
            return .claude
        }
        if low.contains("gemini") {
            return .gemini
        }
        if low.contains("muse") || engineId == "omp" {
            return .muse
        }
        return .gemini
    }
}

struct ModelBrandIcon: View {
    let brand: ModelBrand
    var size: CGFloat = 15

    var body: some View {
        switch brand {
        case .gemini:
            GeminiSparkleShape()
                .fill(
                    LinearGradient(
                        colors: [
                            Color(red: 0.26, green: 0.52, blue: 0.96),
                            Color(red: 0.61, green: 0.45, blue: 0.80),
                            Color(red: 0.85, green: 0.40, blue: 0.44)
                        ],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                )
                .frame(width: size, height: size)

        case .claude:
            Canvas { context, canvasSize in
                let center = CGPoint(x: canvasSize.width / 2, y: canvasSize.height / 2)
                let outerR = min(canvasSize.width, canvasSize.height) * 0.45
                let innerR = outerR * 0.34
                let color = Color(red: 0.85, green: 0.47, blue: 0.34)
                for i in 0..<8 {
                    let angle = Double(i) * (.pi / 4.0)
                    let p1 = CGPoint(x: center.x + CGFloat(cos(angle)) * innerR, y: center.y + CGFloat(sin(angle)) * innerR)
                    let p2 = CGPoint(x: center.x + CGFloat(cos(angle)) * outerR, y: center.y + CGFloat(sin(angle)) * outerR)
                    var path = Path()
                    path.move(to: p1)
                    path.addLine(to: p2)
                    context.stroke(path, with: .color(color), style: StrokeStyle(lineWidth: max(1.4, size * 0.12), lineCap: .round))
                }
                let dotR = max(1.6, size * 0.11)
                context.fill(
                    Path(ellipseIn: CGRect(x: center.x - dotR, y: center.y - dotR, width: dotR * 2, height: dotR * 2)),
                    with: .color(color)
                )
            }
            .frame(width: size, height: size)

        case .muse:
            ZStack {
                GeminiSparkleShape()
                    .fill(
                        LinearGradient(
                            colors: [
                                Color(red: 0.22, green: 0.74, blue: 0.97),
                                Color(red: 0.66, green: 0.33, blue: 0.97)
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .frame(width: size * 0.80, height: size * 0.80)
                    .offset(x: -size * 0.10, y: -size * 0.08)

                GeminiSparkleShape()
                    .fill(Color(red: 0.22, green: 0.74, blue: 0.97))
                    .frame(width: size * 0.40, height: size * 0.40)
                    .offset(x: size * 0.28, y: size * 0.26)
            }
            .frame(width: size, height: size)
        }
    }
}

// MARK: - 主畫面：Gemini 風格直接對話 + Live 即時語音對談
struct HandsFreeMainView: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    @Environment(\.scenePhase) private var scenePhase

    @State private var showQuotaSheet: Bool = false
    @State private var showQuickPromptDrawer: Bool = false
    @State private var showBacklogDrawer: Bool = false
    @State private var showBackgroundTasksSheet: Bool = false
    @State private var showConversationQueueSheet: Bool = false
    @State private var showBrowserOverviewSheet: Bool = false
    @State private var activeBrowserTakeoverSession: BrowserSessionInfo? = nil
    @State private var quickPrompts: [QuickPromptPreset] = QuickPromptStore.loadPresets()
    @State private var showSettings: Bool = false
    @State private var showSearchSheet: Bool = false
    @State private var scrollToMessageId: UUID? = nil
    @State private var showModelPopover: Bool = false
    @State private var isAtBottom: Bool = true
    @State private var userScrolledUp: Bool = false
    @State private var lastUserScrollUpGestureAt: Date = .distantPast
    @State private var hasUnseenUpdates: Bool = false
    @State private var lastFollowScrollAt: Date = .distantPast
    @State private var isDraggingBottom: Bool = false
    @State private var startedDragAtBottom: Bool = false
    @State private var bottomPullOffset: CGFloat = 0
    @State private var bottomPullHapticTriggered: Bool = false
    @State private var isRefreshingHistory: Bool = false
    @State private var showVisionCamera: Bool = false
    @State private var showCameraPicker: Bool = false
    @State private var showPhotoLibraryPicker: Bool = false
    @State private var showFileImporter: Bool = false
    @State private var showAttachmentSheet: Bool = false
    @State private var selectedPhotoItems: [PhotosPickerItem] = []
    @State private var quotedMessage: ChatMessage? = nil
    @State private var discussingBacklogItem: BacklogItem? = nil
    @State private var discussingActionItem: PendingActionItem? = nil
    @State private var discussingTaskItem: MacMiniAPIClient.TrackedTaskItem? = nil
    @State private var readingBacklogSpecItem: BacklogItem? = nil
    @State private var herdrProjects: [HerdrProjectInfo] = []
    @State private var showMentionPicker: Bool = false
    @State private var mentionQuery: String = ""
    @State private var isLoadingHerdrAgents: Bool = false
    @State private var pendingActions: [PendingActionItem] = []
    @State private var activeSubagents: [ActiveSubagentItem] = []
    @State private var herdrHistoryActions: [PendingActionItem] = []
    @State private var showPendingActionsSheet: Bool = false
    @State private var selectableTextItem: SelectableTextItem? = nil
    @State private var availableAppUpdate: MacMiniAPIClient.AppUpdateInfo? = nil
    @State private var isUpdateBannerDismissed: Bool = false
    @Environment(\.openURL) private var openURL
    @AppStorage("chatBaseFontSize") private var chatBaseFontSize: Double = 15.0
    @AppStorage("showQuickSkillBar") private var showQuickSkillBar: Bool = true
    @FocusState private var isInputFocused: Bool

    /// 單則訊息最多可附加的照片張數
    private static let maxAttachedImages = 5

    private let haptic = UIImpactFeedbackGenerator(style: .medium)

    var body: some View {
        ZStack {
            // 1. Gemini 純黑至深邃午夜藍漸層背景
            geminiBackground
                .onTapGesture {
                    isInputFocused = false
                }

            VStack(spacing: 0) {
                // 2. 頂部導覽列（連線狀態燈 + 模型膠囊 / 合併用量膠囊 / 設定）
                topHeaderBar
                    .padding(.horizontal, 16)
                    .padding(.top, 8)
                    .padding(.bottom, 8)

                // 離線提示橫幅（確認離線時自動滑出，恢復後自動收起）
                if isConfirmedOffline {
                    offlineBanner
                        .padding(.horizontal, 16)
                        .padding(.bottom, 8)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }

                // 新版 App 更新提醒橫幅（比對 GitHub SideStore 軟體源）
                if let update = availableAppUpdate, !isUpdateBannerDismissed {
                    appUpdateBanner(update)
                        .padding(.horizontal, 16)
                        .padding(.bottom, 8)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }


                // 一鍵壓縮 Context 狀態提示橫幅（執行中與完成結果即時浮現，3.5 秒後自動收起）
                if let compactMsg = coordinator.compactStatusMessage {
                    HStack(spacing: 8) {
                        if coordinator.isCompactingContext {
                            ProgressView()
                                .scaleEffect(0.75)
                                .tint(.purple)
                        } else {
                            Image(systemName: compactMsg.hasPrefix("✅") ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundColor(compactMsg.hasPrefix("✅") ? .cyan : .orange)
                        }
                        Text(compactMsg)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundColor(.white.opacity(0.92))
                            .lineLimit(2)
                        Spacer(minLength: 4)
                        if !coordinator.isCompactingContext {
                            Button(action: { coordinator.compactStatusMessage = nil }) {
                                Image(systemName: "xmark")
                                    .font(.system(size: 10.5, weight: .bold))
                                    .foregroundColor(Color(white: 0.55))
                                    .frame(width: 22, height: 22)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(Color(red: 0.13, green: 0.09, blue: 0.22).opacity(0.92))
                            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Color.purple.opacity(0.45), lineWidth: 1))
                    )
                    .padding(.horizontal, 16)
                    .padding(.bottom, 8)
                    .transition(.move(edge: .top).combined(with: .opacity))
                }
                // 除錯診斷 HUD（於設定頁開啟）
                if coordinator.showDebugHUD {
                    debugHUDView
                        .padding(.horizontal, 16)
                        .padding(.bottom, 8)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }

                // 3. 中央主區域：即時對話流
                conversationScrollSection

                // 4. 底部 Gemini 輸入膠囊與 Live 語音控制區
                bottomInputSection
                    .padding(.horizontal, 16)
                    .padding(.top, 8)
                    .padding(.bottom, 12)
            }
            .animation(.easeInOut(duration: 0.25), value: isConfirmedOffline)
        }
        .sheet(isPresented: $showQuotaSheet) {
            QuotaDetailSheetView(coordinator: coordinator)
                .presentationDetents([.height(435), .medium])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showQuickPromptDrawer) {
            QuickPromptDrawerView(presets: $quickPrompts) { prompt in
                haptic.impactOccurred()
                isInputFocused = false
                coordinator.sendQuickReply(prompt)
            }
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showBacklogDrawer) {
            BacklogDrawerView(
                onDispatchPrompt: { prompt, newCount in
                    haptic.impactOccurred()
                    isInputFocused = false
                    if var snap = coordinator.quotaSnapshot {
                        snap.pendingBacklogCount = newCount
                        coordinator.quotaSnapshot = snap
                    }
                    coordinator.sendQuickReply(prompt)
                },
                onDiscussItem: { item in
                    haptic.impactOccurred()
                    quotedMessage = nil
                    discussingBacklogItem = item
                    if coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        coordinator.textInput = "我們來討論這個 Backlog 提案的作法與細節："
                    }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        isInputFocused = true
                    }
                },
                onPendingCountChanged: { newCount in
                    if var snap = coordinator.quotaSnapshot {
                        snap.pendingBacklogCount = newCount
                        coordinator.quotaSnapshot = snap
                    }
                }
            )
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(item: $readingBacklogSpecItem) { specItem in
            BacklogSpecReaderSheet(item: specItem)
        }
        .sheet(isPresented: $showBackgroundTasksSheet) {
            BackgroundTasksSheetView(
                coordinator: coordinator,
                onDiscussTask: { taskItem in
                    haptic.impactOccurred()
                    quotedMessage = nil
                    discussingBacklogItem = nil
                    discussingActionItem = nil
                    discussingTaskItem = taskItem
                    showBackgroundTasksSheet = false
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        isInputFocused = true
                    }
                }
            )
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showBrowserOverviewSheet) {
            BrowserSessionsOverviewSheet(coordinator: coordinator) { selected in
                showBrowserOverviewSheet = false
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                    activeBrowserTakeoverSession = selected
                }
            }
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(item: $activeBrowserTakeoverSession) { session in
            BrowserRelayTakeoverSheetView(initialSession: session, coordinator: coordinator)
                .presentationDetents([.large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showConversationQueueSheet) {
            ConversationQueueSheetView(coordinator: coordinator)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showSettings) {
            AssistantSettingsView(coordinator: coordinator)
        }
        .sheet(isPresented: $showPendingActionsSheet) {
            PendingActionsSheetView(
                actions: $pendingActions,
                history: $herdrHistoryActions,
                subagents: $activeSubagents,
                onRefresh: {
                    async let payloadTask = MacMiniAPIClient.shared.fetchPendingActionsPayload()
                    async let subagentsTask = MacMiniAPIClient.shared.fetchActiveSubagents()
                    let (payload, subs) = await (payloadTask, subagentsTask)
                    await MainActor.run {
                        self.pendingActions = payload.actions
                        self.herdrHistoryActions = payload.history
                        self.activeSubagents = subs
                    }
                },
                onResolve: { item, answer, dismiss, actionMode in
                    let (ok, updated, updatedHistory, dispatchedTo) = await MacMiniAPIClient.shared.resolvePendingAction(
                        id: item.id,
                        answer: answer,
                        dismiss: dismiss,
                        action: actionMode
                    )
                    await MainActor.run {
                        if ok {
                            self.pendingActions = updated
                            self.herdrHistoryActions = updatedHistory
                            if !dismiss && actionMode != "abort" {
                                self.coordinator.recordAndSyncActionDecision(
                                    title: item.title,
                                    answer: answer,
                                    dispatchedTo: dispatchedTo
                                )
                            }
                        }
                    }
                    return ok
                },
                onDiscussAction: { item in
                    haptic.impactOccurred()
                    quotedMessage = nil
                    discussingBacklogItem = nil
                    discussingActionItem = item
                    showPendingActionsSheet = false
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        isInputFocused = true
                    }
                }
            )
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showSearchSheet) {
            HistorySearchSheetView(
                coordinator: coordinator,
                onJumpToMessage: { targetId in
                    showSearchSheet = false
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                        scrollToMessageId = targetId
                    }
                },
                onQuoteSnippet: { text in
                    showSearchSheet = false
                    coordinator.textInput = "針對先前這段紀錄追問：\n「\(text.prefix(180))」\n\n"
                }
            )
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(item: $selectableTextItem) { item in
            SelectableTextSheetView(title: item.title, text: item.text)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .fullScreenCover(isPresented: $showVisionCamera) {
            VisionCameraView(coordinator: coordinator)
        }
        .fullScreenCover(isPresented: $showCameraPicker) {
            CameraImagePicker { image in
                if let jpeg = Self.compressImage(image) {
                    appendPendingImages([jpeg])
                }
            }
            .ignoresSafeArea()
        }
        .photosPicker(
            isPresented: $showPhotoLibraryPicker,
            selection: $selectedPhotoItems,
            maxSelectionCount: max(1, Self.maxAttachedImages - coordinator.pendingImagesData.count),
            matching: .images
        )
        .onChange(of: selectedPhotoItems) { _, newItems in
            guard !newItems.isEmpty else { return }
            Task {
                var loaded: [Data] = []
                for item in newItems {
                    if let data = try? await item.loadTransferable(type: Data.self),
                       let uiImage = UIImage(data: data),
                       let jpeg = Self.compressImage(uiImage) {
                        loaded.append(jpeg)
                    }
                }
                await MainActor.run {
                    appendPendingImages(loaded)
                    selectedPhotoItems = []
                }
            }
        }
        .fileImporter(
            isPresented: $showFileImporter,
            allowedContentTypes: [.pdf, .plainText, .commaSeparatedText, .json, .xml, .data, .item],
            allowsMultipleSelection: true
        ) { result in
            switch result {
            case .success(let urls):
                Task.detached(priority: .userInitiated) {
                    var picked: [PendingUploadFile] = []
                    for url in urls.prefix(5) {
                        let scoped = url.startAccessingSecurityScopedResource()
                        defer {
                            if scoped { url.stopAccessingSecurityScopedResource() }
                        }
                        if let data = try? Data(contentsOf: url), data.count <= 15 * 1024 * 1024 {
                            picked.append(PendingUploadFile(filename: url.lastPathComponent, data: data))
                        }
                    }
                    let immutablePicked = picked
                    await MainActor.run {
                        let room = max(0, 5 - coordinator.pendingFiles.count)
                        coordinator.pendingFiles.append(contentsOf: immutablePicked.prefix(room))
                    }
                }
            case .failure(let err):
                coordinator.errorMessage = "檔案選取失敗：\(err.localizedDescription)"
            }
        }
        .onAppear {
            syncIdleTimer()
            Task {
                await MacMiniAPIClient.shared.reportAppState(active: scenePhase == .active)
                async let pendingTask = MacMiniAPIClient.shared.fetchPendingActionsPayload()
                async let subagentsTask = MacMiniAPIClient.shared.fetchActiveSubagents()
                async let updateTask = MacMiniAPIClient.shared.checkForAppUpdate()
                let (payload, subs, update) = await (pendingTask, subagentsTask, updateTask)
                await MainActor.run {
                    self.pendingActions = payload.actions
                    self.herdrHistoryActions = payload.history
                    self.activeSubagents = subs
                    self.availableAppUpdate = update
                }
            }
        }
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            while !Task.isCancelled {
                async let payloadTask = MacMiniAPIClient.shared.fetchPendingActionsPayload()
                async let subagentsTask = MacMiniAPIClient.shared.fetchActiveSubagents()
                let (payload, subs) = await (payloadTask, subagentsTask)
                await MainActor.run {
                    self.pendingActions = payload.actions
                    self.herdrHistoryActions = payload.history
                    self.activeSubagents = subs
                }
                try? await Task.sleep(nanoseconds: 4_000_000_000)
            }
        }
        .onDisappear { UIApplication.shared.isIdleTimerDisabled = false }
        .onChange(of: shouldKeepScreenAwake) { syncIdleTimer() }
        .onChange(of: scenePhase) { _, newPhase in
            syncIdleTimer()
            switch newPhase {
            case .active:
                Task {
                    await MacMiniAPIClient.shared.reportAppState(active: true)
                    async let payloadTask = MacMiniAPIClient.shared.fetchPendingActionsPayload()
                    async let subagentsTask = MacMiniAPIClient.shared.fetchActiveSubagents()
                    let (payload, subs) = await (payloadTask, subagentsTask)
                    await MainActor.run {
                        self.pendingActions = payload.actions
                        self.herdrHistoryActions = payload.history
                        self.activeSubagents = subs
                    }
                }
            case .background:
                // 切到背景時短暫申請背景任務確保狀態回報送達伺服器，方便後端決定是否補發唯一 HA 重要通知
                var bgTaskId: UIBackgroundTaskIdentifier = .invalid
                bgTaskId = UIApplication.shared.beginBackgroundTask(withName: "ReportAppBackground") {
                    if bgTaskId != .invalid {
                        UIApplication.shared.endBackgroundTask(bgTaskId)
                        bgTaskId = .invalid
                    }
                }
                Task {
                    await MacMiniAPIClient.shared.reportAppState(active: false)
                    if bgTaskId != .invalid {
                        UIApplication.shared.endBackgroundTask(bgTaskId)
                        bgTaskId = .invalid
                    }
                }
            default:
                break
            }
        }
    }

    /// 思考、串流、語音朗讀或開啟語音對話期間保持螢幕常亮，結束後自動恢復系統休眠
    private var shouldKeepScreenAwake: Bool {
        coordinator.isProcessingOrSpeaking || coordinator.isLiveMode || coordinator.voiceInputMode == .singleTurn
    }

    private func syncIdleTimer() {
        UIApplication.shared.isIdleTimerDisabled = (scenePhase == .active && shouldKeepScreenAwake)
    }

    /// 將新照片加入待送出佇列（相容舊的單張 pendingImageData，並限制最多張數）
    private func appendPendingImages(_ newImages: [Data]) {
        guard !newImages.isEmpty else { return }
        var merged = coordinator.pendingImagesData
        if let legacy = coordinator.pendingImageData {
            merged.insert(legacy, at: 0)
            coordinator.pendingImageData = nil
        }
        merged.append(contentsOf: newImages)
        coordinator.pendingImagesData = Array(merged.prefix(Self.maxAttachedImages))
    }

    // MARK: - 離線提示橫幅
    private var offlineBanner: some View {
        HStack(spacing: 10) {
            Image(systemName: "wifi.exclamationmark")
                .font(.system(size: 14, weight: .semibold))
                .foregroundColor(.orange)

            VStack(alignment: .leading, spacing: 1) {
                Text("與 Mac mini 連線中斷")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.white)
                Text("每 12 秒自動重試，恢復後會自動收起")
                    .font(.system(size: 11))
                    .foregroundColor(Color(white: 0.65))
            }

            Spacer()

            Button(action: {
                haptic.impactOccurred()
                coordinator.checkServerHealth()
            }) {
                Text("立即重試")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(.orange)
                    .padding(.horizontal, 12)
                    .frame(height: 30)
                    .background(Capsule().fill(Color.orange.opacity(0.16)))
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(red: 0.20, green: 0.13, blue: 0.05).opacity(0.9))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(Color.orange.opacity(0.35), lineWidth: 1)
                )
        )
    }

    private func appUpdateBanner(_ update: MacMiniAPIClient.AppUpdateInfo) -> some View {
        HStack(spacing: 10) {
            Image(systemName: "arrow.down.circle.fill")
                .font(.system(size: 16, weight: .semibold))
                .foregroundColor(.cyan)

            VStack(alignment: .leading, spacing: 1) {
                Text("發現新版 v\(update.version) (Build \(update.buildVersion))")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.white)
                Text("您尚未更新，請前往 SideStore 下載新版")
                    .font(.system(size: 11))
                    .foregroundColor(Color(white: 0.72))
            }

            Spacer()

            Button(action: {
                haptic.impactOccurred()
                if let url = URL(string: "sidestore://") {
                    openURL(url)
                }
            }) {
                Text("去更新")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(.cyan)
                    .padding(.horizontal, 12)
                    .frame(height: 30)
                    .background(Capsule().fill(Color.cyan.opacity(0.18)))
            }
            .buttonStyle(.plain)

            Button(action: {
                withAnimation(.easeInOut(duration: 0.2)) {
                    isUpdateBannerDismissed = true
                }
            }) {
                Image(systemName: "xmark")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundColor(Color(white: 0.55))
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(red: 0.06, green: 0.16, blue: 0.22).opacity(0.92))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(Color.cyan.opacity(0.35), lineWidth: 1)
                )
        )
    }

    // MARK: - 錯誤卡片（同步進度 / 帶回輸入框）
    private func errorCard(_ err: String) -> some View {
        let lastUserText = coordinator.messages.last(where: { $0.role == .user })?.content
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 14))
                    .foregroundColor(.red.opacity(0.9))
                    .padding(.top, 1)

                Text(err)
                    .font(.system(size: 13))
                    .foregroundColor(.white.opacity(0.88))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
            }

            HStack(spacing: 8) {
                Button(action: {
                    haptic.impactOccurred()
                    coordinator.errorMessage = nil
                    Task {
                        await coordinator.rebuildTimelineFromServer()
                    }
                }) {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.triangle.2.circlepath")
                            .font(.system(size: 11, weight: .bold))
                        Text("同步進度")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .foregroundColor(.white)
                    .padding(.horizontal, 12)
                    .frame(height: 30)
                    .background(Capsule().fill(Color.cyan.opacity(0.35)))
                }
                .buttonStyle(.plain)

                if !lastUserText.isEmpty && !coordinator.isProcessingOrSpeaking {
                    Button(action: {
                        haptic.impactOccurred()
                        coordinator.errorMessage = nil
                        if coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            coordinator.textInput = lastUserText
                        }
                        isInputFocused = true
                    }) {
                        HStack(spacing: 4) {
                            Image(systemName: "square.and.pencil")
                                .font(.system(size: 11, weight: .bold))
                            Text("帶回輸入框")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 12)
                        .frame(height: 30)
                        .background(Capsule().fill(Color.red.opacity(0.50)))
                    }
                    .buttonStyle(.plain)
                }

                Spacer()
            }
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color.red.opacity(0.12))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(Color.red.opacity(0.35), lineWidth: 1)
                )
        )
    }

    // MARK: - 1. 背景漸層 (深邃環境光暈 + Live 模式底部動態藍光，襯托液態玻璃折射)
    private var geminiBackground: some View {
        ZStack {
            Color(red: 0.03, green: 0.04, blue: 0.08).ignoresSafeArea()

            RadialGradient(
                colors: [Color(red: 0.14, green: 0.45, blue: 0.88).opacity(0.24), Color.clear],
                center: .topLeading,
                startRadius: 20,
                endRadius: 360
            )
            .ignoresSafeArea()

            RadialGradient(
                colors: [Color(red: 0.45, green: 0.24, blue: 0.85).opacity(0.18), Color.clear],
                center: UnitPoint(x: 0.88, y: 0.55),
                startRadius: 20,
                endRadius: 340
            )
            .ignoresSafeArea()

            VStack(spacing: 0) {
                Spacer()
                LinearGradient(
                    gradient: Gradient(colors: [
                        Color.clear,
                        Color(red: 0.04, green: 0.09, blue: 0.24).opacity(coordinator.isLiveMode ? 0.95 : 0.72),
                        Color(red: 0.07, green: 0.16, blue: 0.40).opacity(coordinator.isLiveMode ? 0.88 : 0.42),
                        Color(red: 0.02, green: 0.04, blue: 0.12).opacity(0.92)
                    ]),
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 360)
            }
            .ignoresSafeArea()
        }
    }

    // MARK: - 2. 頂部 Gemini 風格導覽列
    private var topHeaderBar: some View {
        HStack(spacing: 8) {
            // 模型選擇、思考層級、語音辨識與語音設定選單（改用自訂小字級 Popover 解決系統 Menu 字體過大換行問題）
            Button(action: {
                haptic.impactOccurred()
                isInputFocused = false
                showModelPopover = true
            }) {
                HStack(spacing: 8) {
                    // 連線狀態燈（綠：已連線 / 橘：檢查中 / 紅：離線）
                    Circle()
                        .fill(connectionDotColor)
                        .frame(width: 7, height: 7)
                        .shadow(color: connectionDotColor.opacity(0.7), radius: 3)

                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 4) {
                            let activeModelId = coordinator.selectedEngineId == "agy"
                                ? coordinator.selectedModelFamily.rawValue
                                : coordinator.selectedEngineModelId
                            ModelBrandIcon(
                                brand: ModelBrand.resolve(engineId: coordinator.selectedEngineId, modelId: activeModelId),
                                size: 13
                            )

                            Text("\(coordinator.currentEngineDisplayName) \(thinkingLevelShortCode)")
                                .font(.system(size: 14.5, weight: .bold))
                                .foregroundColor(.white)
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }

                        HStack(spacing: 3) {
                            Text(engineBadgeLabel)
                                .font(.system(size: 10, weight: .medium))
                                .foregroundColor(Color(white: 0.62))
                                .lineLimit(1)
                                .minimumScaleFactor(0.75)
                            if coordinator.currentEngineSupportsQuota {
                                let quota = dynamicQuotaInfo(for: coordinator.selectedModelFamily)
                                let hasValidOmpUsage = coordinator.selectedEngineId != "omp" || activeOmpGateway?.hasUsage == true
                                let isReady = coordinator.quotaSnapshot != nil && hasValidOmpUsage
                                let quotaText = isReady ? String(format: "%.0f%%", quota.pct) : "--%"
                                let compactReset = isReady ? formatCompactResetDuration(quota.resetIn) : "--"
                                Text("·")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundColor(Color(white: 0.45))
                                HStack(spacing: 2.5) {
                                    ZStack {
                                        Circle()
                                            .stroke(Color.white.opacity(0.14), lineWidth: 1.5)
                                        Circle()
                                            .trim(from: 0, to: CGFloat(max(0.03, min(1.0, quota.pct / 100.0))))
                                            .stroke(quota.tint, style: StrokeStyle(lineWidth: 1.5, lineCap: .round))
                                            .rotationEffect(.degrees(-90))
                                    }
                                    .frame(width: 8.5, height: 8.5)

                                    Text(quotaText)
                                        .font(.system(size: 10, weight: .semibold, design: .rounded))
                                        .foregroundColor(quota.tint)
                                        .monospacedDigit()
                                        .lineLimit(1)
                                        .minimumScaleFactor(0.75)
                                }
                                .layoutPriority(1)

                                Text("·")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundColor(Color(white: 0.45))

                                Text(compactReset)
                                    .font(.system(size: 10, weight: .medium, design: .rounded))
                                    .foregroundColor(Color(white: 0.62))
                                    .monospacedDigit()
                                    .lineLimit(1)
                                    .minimumScaleFactor(0.72)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.horizontal, 10)
                .frame(minWidth: 140, maxWidth: 235, minHeight: 42, maxHeight: 42, alignment: .leading)
                .clipShape(Capsule())
                .liquidGlass(in: Capsule())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("模型與語音設定，目前 \(coordinator.selectedModelFamily.displayName)")
            .popover(isPresented: $showModelPopover, attachmentAnchor: .rect(.bounds), arrowEdge: .top) {
                modelMenuPopoverContent
                    .presentationCompactAdaptation(.popover)
            }

            Spacer(minLength: 4)

            // 右側：合併式「用量」膠囊（Context 佔比 + 當前模型配額），點擊開啟完整系統狀態面板
            usageCapsuleButton

            // Herdr 派工督工抽屜 (Action Queue) 按鈕：
            // 🟠 待決策 -> 橘色數字徽章；🔵 完工待檢閱 -> 藍色數字徽章；🟢 執行中 -> 小綠點
            Button(action: {
                haptic.impactOccurred()
                isInputFocused = false
                showPendingActionsSheet = true
                Task {
                    async let payloadTask = MacMiniAPIClient.shared.fetchPendingActionsPayload()
                    async let subagentsTask = MacMiniAPIClient.shared.fetchActiveSubagents()
                    let (payload, subs) = await (payloadTask, subagentsTask)
                    await MainActor.run {
                        self.pendingActions = payload.actions
                        self.herdrHistoryActions = payload.history
                        self.activeSubagents = subs
                    }
                }
            }) {
                let waitingDecisionCount = pendingActions.filter { $0.isWaitingDecision }.count
                let completedReviewCount = pendingActions.filter { $0.isCompleted }.count
                let workingCount = pendingActions.filter { $0.isWorking }.count + activeSubagents.count
                let activeBadgeCount = waitingDecisionCount + completedReviewCount + workingCount
                let iconTint: Color = waitingDecisionCount > 0
                    ? .orange
                    : (completedReviewCount > 0 ? .cyan : (workingCount > 0 ? .green : .white.opacity(0.72)))

                ZStack(alignment: .topTrailing) {
                    Image(systemName: (pendingActions.isEmpty && activeSubagents.isEmpty) ? "tray" : "tray.full.fill")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundColor(iconTint)
                        .frame(width: 40, height: 40)
                        .liquidGlass(in: Circle())

                    if activeBadgeCount > 0 {
                        let badgeColor: Color = waitingDecisionCount > 0
                            ? .orange
                            : (completedReviewCount > 0 ? .cyan : .green)
                        Text("\(min(activeBadgeCount, 99))")
                            .font(.system(size: 10, weight: .bold, design: .rounded))
                            .foregroundColor(.white)
                            .padding(.horizontal, 5)
                            .frame(minWidth: 18, minHeight: 18)
                            .background(
                                Capsule()
                                    .fill(badgeColor)
                                    .overlay(Capsule().stroke(Color.black.opacity(0.65), lineWidth: 1.5))
                            )
                            .offset(x: 4, y: -4)
                    }
                }
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Workers 抽屜，目前 \(pendingActions.count) 項任務")

            // 設定按鈕
            Button(action: {
                haptic.impactOccurred()
                showSettings = true
            }) {
                Image(systemName: "gearshape.fill")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundColor(.white.opacity(0.88))
                    .frame(width: 42, height: 42)
                    .liquidGlass(in: Circle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("設定")
        }
    }

    private var connectionDotColor: Color {
        if coordinator.isServerReachable { return .green }
        return coordinator.serverStatusText.hasPrefix("離線") ? .red : .orange
    }

    /// 是否確定處於離線狀態（排除 App 剛啟動尚未完成首次健康檢查的情況）
    private var isConfirmedOffline: Bool {
        !coordinator.isServerReachable && coordinator.serverStatusText.hasPrefix("離線")
    }

    // MARK: - 用量膠囊（Context ◔ + 背景任務 ⚡）
    private var usageCapsuleButton: some View {
        let ctx = latestContextUsage

        return Button(action: {
            haptic.impactOccurred()
            isInputFocused = false
            coordinator.refreshQuotaStatus(force: false)
            showQuotaSheet = true
        }) {
            HStack(spacing: 9) {
                // Context 佔比（實心填充圓）
                HStack(spacing: 5) {
                    ZStack {
                        Circle().fill(Color.white.opacity(0.06))
                        ContextPieFillShape(progress: ctx.ratio)
                            .fill(ctx.tint.opacity(0.55))
                        Circle().stroke(ctx.tint.opacity(0.75), lineWidth: 1.2)
                    }
                    .frame(width: 16, height: 16)

                    Text(ctx.pctText)
                        .font(.system(size: 12, weight: .bold, design: .rounded))
                        .foregroundColor(.white)
                        .monospacedDigit()
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 12)
            .frame(height: 44)
            .liquidGlass(in: Capsule())
            .fixedSize(horizontal: true, vertical: false)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("用量：Context \(ctx.pctText)")
        .contextMenu {
            Button {
                haptic.impactOccurred()
                isInputFocused = false
                coordinator.compactBrainContext()
            } label: {
                Label("壓縮 Context 記憶", systemImage: "wand.and.stars")
            }
            .disabled(coordinator.isCompactingContext || coordinator.isRestartingBrain || coordinator.isProcessingOrSpeaking)
        }
    }

    // MARK: - Context 佔比圓形填充指示器 (與 ACP 統一大腦 Context 用量同步，點擊檢視明細 / 切換音訊)
    private var latestContextUsage: (ratio: Double, pctText: String, detailText: String, tint: Color) {
        guard let snap = coordinator.quotaSnapshot else {
            return (0.0, "--%", "尚無 ACP Context 統計", Color(white: 0.5))
        }
        let pct = snap.contextPercent
        let clampedRatio = min(1.0, max(0.0, pct / 100.0))
        let pctText = pct >= 10.0 ? String(format: "%.0f%%", pct) : String(format: "%.1f%%", pct)
        let tint: Color = pct >= 80.0 ? .red : (pct >= 50.0 ? .orange : .purple)
        let detail = "ACP Context：\(snap.contextTokens.formatted()) / \(snap.contextLimit.formatted()) tokens"
        return (clampedRatio, pctText, detail, tint)
    }

    // MARK: - 精緻小字級 Popover 選單內容
    private func popoverSectionHeader(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 11, weight: .semibold))
            .foregroundColor(Color(white: 0.55))
            .padding(.horizontal, 16)
            .padding(.top, 10)
            .padding(.bottom, 4)
    }

    private func popoverOptionRow(
        title: String,
        icon: String? = nil,
        brandIcon: ModelBrand? = nil,
        isSelected: Bool = false,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: {
            haptic.impactOccurred()
            action()
        }) {
            HStack(spacing: 9) {
                if let brandIcon = brandIcon {
                    ModelBrandIcon(brand: brandIcon, size: 15)
                        .frame(width: 16)
                } else if let icon = icon {
                    Image(systemName: icon)
                        .font(.system(size: 12.5))
                        .foregroundColor(isSelected ? .cyan : Color(white: 0.72))
                        .frame(width: 16)
                }
                Text(title)
                    .font(.system(size: 13, weight: isSelected ? .semibold : .regular))
                    .foregroundColor(.white)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                if isSelected {
                    Image(systemName: "checkmark")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundColor(.cyan)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(isSelected ? Color.cyan.opacity(0.12) : Color.clear)
            )
            .padding(.horizontal, 6)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var modelMenuPopoverContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 2) {
                // 連線狀態列
                HStack(spacing: 7) {
                    Circle()
                        .fill(connectionDotColor)
                        .frame(width: 7, height: 7)
                    Text(coordinator.serverStatusText)
                        .font(.system(size: 11.5, weight: .medium, design: .rounded))
                        .foregroundColor(Color(white: 0.75))
                        .lineLimit(1)
                }
                .padding(.horizontal, 16)
                .padding(.top, 4)
                .padding(.bottom, 4)

                Divider().opacity(0.22).padding(.horizontal, 12).padding(.vertical, 3)

                popoverSectionHeader("主腦引擎切換")
                let engineList = coordinator.brainCatalog?.engines ?? [
                    BrainEngineOption(id: "agy", label: "Antigravity (agy)", supportsQuota: true, selectedModel: "hydrogen", models: []),
                    BrainEngineOption(id: "omp", label: "Oh-My-Pi (omp)", supportsQuota: true, selectedModel: "Gemini-GW-1/gemini-4-hydrogen", models: [
                        BrainModelOption(id: "Gemini-GW-1/gemini-4-hydrogen", label: "Gemini 4 Hydrogen (GW-1)")
                    ])
                ]
                ForEach(engineList) { eng in
                    popoverOptionRow(
                        title: eng.label,
                        icon: eng.id == "agy" ? "sparkles" : "cpu",
                        isSelected: coordinator.selectedEngineId == eng.id
                    ) {
                        coordinator.selectBrainEngine(eng.id)
                    }
                }

                Divider().opacity(0.25).padding(.vertical, 3)

                popoverSectionHeader("AI 模型選擇")
                if coordinator.selectedEngineId == "agy" {
                    ForEach(ModelFamily.allCases) { fam in
                        popoverOptionRow(
                            title: fam.fullName,
                            brandIcon: ModelBrand.resolve(engineId: "agy", modelId: fam.rawValue),
                            isSelected: coordinator.selectedModelFamily == fam
                        ) {
                            coordinator.selectedModelFamily = fam
                            coordinator.selectBrainEngine("agy", modelId: fam.rawValue)
                            coordinator.clampThinkingLevelIfNeeded()
                            showModelPopover = false
                        }
                    }
                } else {
                    let curModels = engineList.first(where: { $0.id == coordinator.selectedEngineId })?.models ?? []
                    ForEach(curModels) { m in
                        popoverOptionRow(
                            title: m.label,
                            brandIcon: ModelBrand.resolve(engineId: coordinator.selectedEngineId, modelId: m.id),
                            isSelected: coordinator.selectedEngineModelId == m.id
                        ) {
                            coordinator.selectBrainEngine(coordinator.selectedEngineId, modelId: m.id)
                            coordinator.clampThinkingLevelIfNeeded()
                            showModelPopover = false
                        }
                    }
                }

                Divider().opacity(0.25).padding(.vertical, 3)
                popoverSectionHeader("思考深度")
                ForEach(coordinator.supportedThinkingLevels) { level in
                    popoverOptionRow(title: "\(level.headerTitle) — \(level.menuSubtitle)", isSelected: coordinator.thinkingLevel == level) {
                        coordinator.thinkingLevel = level
                        showModelPopover = false
                    }
                }

                Divider().opacity(0.25).padding(.vertical, 3)
                popoverSectionHeader("回覆長度")
                ForEach(ResponseLengthOption.allCases) { opt in
                    popoverOptionRow(title: opt.title, icon: opt.icon, isSelected: coordinator.responseLength == opt) {
                        coordinator.responseLength = opt
                        showModelPopover = false
                    }
                }

                Divider().opacity(0.25).padding(.vertical, 3)
                popoverSectionHeader("語音辨識模式")
                ForEach(STTRecognitionMode.allCases) { mode in
                    popoverOptionRow(title: mode.title, icon: mode.icon, isSelected: coordinator.sttMode == mode) {
                        coordinator.sttMode = mode
                        showModelPopover = false
                    }
                }

                Divider().opacity(0.25).padding(.vertical, 3)
                popoverSectionHeader("助理朗讀語速")
                ForEach(TTSSpeedOption.allCases) { spd in
                    popoverOptionRow(title: spd.title, isSelected: coordinator.ttsSpeed == spd) {
                        coordinator.ttsSpeed = spd
                        showModelPopover = false
                    }
                }
            }
            .padding(.vertical, 10)
        }
        .contentMargins(.vertical, 6, for: .scrollContent)
        .frame(width: 284)
        .frame(maxHeight: 470)
        .presentationBackground(Color(red: 0.12, green: 0.13, blue: 0.16))
        .preferredColorScheme(.dark)
    }

    private var activeOmpGateway: GatewayQuotaItem? {
        guard let gateways = coordinator.quotaSnapshot?.gateways, !gateways.isEmpty else { return nil }
        let providerId = coordinator.selectedEngineModelId.split(separator: "/").first.map(String.init) ?? ""
        if !providerId.isEmpty,
           let matched = gateways.first(where: { $0.id.caseInsensitiveCompare(providerId) == .orderedSame }) {
            return matched
        }
        return gateways.first(where: { $0.hasUsage }) ?? gateways.first
    }

    private func dynamicQuotaInfo(for family: ModelFamily) -> (pct: Double, resetIn: String, tint: Color, icon: String) {
        guard let snap = coordinator.quotaSnapshot else {
            return (100.0, "--", .green, "bolt.fill")
        }
        if coordinator.selectedEngineId == "omp" {
            if let gw = activeOmpGateway, gw.hasUsage {
                if let weeklyPct = gw.weeklyRemainingPct {
                    let tint: Color = weeklyPct >= 50 ? .cyan : (weeklyPct >= 20 ? .orange : .red)
                    return (weeklyPct, gw.weeklyRefreshesIn, tint, "server.rack")
                }
                if let rollingPct = gw.rolling5hRemainingPct {
                    let tint: Color = rollingPct >= 50 ? .cyan : (rollingPct >= 20 ? .orange : .red)
                    return (rollingPct, gw.rolling5hRefreshesIn, tint, "server.rack")
                }
            }
            return (100.0, "--", .secondary, "server.rack")
        }
        switch family {
        case .hydrogen:
            let pct = snap.weeklyRemainingPct
            let tint: Color = pct >= 50 ? .cyan : (pct >= 20 ? .orange : .red)
            return (pct, snap.weeklyRefreshesIn, tint, "flame.fill")
        case .neon:
            let pct = snap.weeklyRemainingPct
            let tint: Color = pct >= 50 ? .mint : (pct >= 20 ? .orange : .red)
            return (pct, snap.weeklyRefreshesIn, tint, "sparkles.rectangle.stack.fill")
        case .flash:
            let pct = snap.weeklyRemainingPct
            let tint: Color = pct >= 50 ? .green : (pct >= 20 ? .orange : .red)
            return (pct, snap.weeklyRefreshesIn, tint, "bolt.fill")
        case .argon:
            let pct = snap.weeklyRemainingPct
            let tint: Color = pct >= 50 ? Color(red: 0.45, green: 0.65, blue: 1.0) : (pct >= 20 ? .orange : .red)
            return (pct, snap.weeklyRefreshesIn, tint, "atom")
        case .claude, .opus:
            let pct = snap.thirdPartyRemainingPct
            let tint: Color = pct >= 50 ? .purple : (pct >= 20 ? .orange : .red)
            return (pct, snap.thirdPartyRefreshesIn, tint, family.icon)
        }
    }

    private var engineBadgeLabel: String {
        let raw = coordinator.selectedEngineId.trimmingCharacters(in: .whitespacesAndNewlines)
        return raw.isEmpty ? "AGY" : raw.uppercased()
    }

    private var thinkingLevelShortCode: String {
        switch coordinator.thinkingLevel {
        case .low: return "L"
        case .med: return "M"
        case .high: return "H"
        case .xhigh: return "XH"
        }
    }

    private func formatCompactResetDuration(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty || trimmed == "--" || trimmed == "即將重置" {
            return trimmed.isEmpty ? "--" : trimmed
        }
        let ns = trimmed as NSString
        let fullRange = NSRange(location: 0, length: ns.length)
        if let regex = try? NSRegularExpression(pattern: "(\\d+)\\s*(?:天|d|D)"),
           let dMatch = regex.firstMatch(in: trimmed, range: fullRange) {
            let days = ns.substring(with: dMatch.range(at: 1))
            if let hRegex = try? NSRegularExpression(pattern: "(\\d+)\\s*(?:小時|時|h|H)"),
               let hMatch = hRegex.firstMatch(in: trimmed, range: fullRange) {
                let hours = ns.substring(with: hMatch.range(at: 1))
                return "\(days)d\(hours)h"
            }
            return "\(days)d"
        }
        if let hRegex = try? NSRegularExpression(pattern: "(\\d+)\\s*(?:小時|時|h|H)"),
           let hMatch = hRegex.firstMatch(in: trimmed, range: fullRange) {
            let hours = ns.substring(with: hMatch.range(at: 1))
            if let mRegex = try? NSRegularExpression(pattern: "(\\d+)\\s*(?:分鐘|分|m|M)"),
               let mMatch = mRegex.firstMatch(in: trimmed, range: fullRange) {
                let mins = ns.substring(with: mMatch.range(at: 1))
                return "\(hours)h\(mins)m"
            }
            return "\(hours)h"
        }
        if let mRegex = try? NSRegularExpression(pattern: "(\\d+)\\s*(?:分鐘|分|m|M)"),
           let mMatch = mRegex.firstMatch(in: trimmed, range: fullRange) {
            let mins = ns.substring(with: mMatch.range(at: 1))
            return "\(mins)m"
        }
        return trimmed
    }

    // MARK: - 3B. 主畫面直接顯示即時對話列表
    private var conversationScrollSection: some View {
        ScrollViewReader { proxy in
            ZStack(alignment: .top) {
                ZStack(alignment: .bottomTrailing) {
                    ScrollView {
                        LazyVStack(spacing: 20) {
                            if coordinator.messages.isEmpty {
                                zeroStateDashboard
                                    .padding(.top, 12)
                            }
                            ForEach(Array(coordinator.messages.enumerated()), id: \.element.id) { idx, msg in
                            if coordinator.unreadCount > 0, msg.id == coordinator.firstUnreadMessageId {
                                unreadDividerRow(count: coordinator.unreadCount)
                                    .id("unread_divider")
                            }
                            if shouldShowTimestampSeparator(at: idx) {
                                Text(formatMessageTimestamp(msg.timestamp))
                                    .font(.caption2)
                                    .fontWeight(.medium)
                                    .foregroundColor(Color(white: 0.48))
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 3)
                                    .background(Capsule().fill(Color.white.opacity(0.06)))
                                    .frame(maxWidth: .infinity)
                            }

                            GeminiMessageRow(
                                message: msg,
                                isCurrentlySpeaking: isSpeakingMessage(msg),
                                onTapSpeak: {
                                    haptic.impactOccurred()
                                    coordinator.toggleSpeakMessage(msg)
                                },
                                onTapQuickReply: { chosen in
                                    haptic.impactOccurred()
                                    coordinator.sendQuickReply(chosen)
                                },
                                onTapSelectText: {
                                    haptic.impactOccurred()
                                    selectableTextItem = SelectableTextItem(
                                        title: msg.role == .user ? "選取提問文字" : "選取回覆文字",
                                        text: msg.content
                                    )
                                }
                                ,
                                onOpenBrowserTakeover: { session in
                                    activeBrowserTakeoverSession = session
                                }
                            )
                            .id(msg.id)
                            .contextMenu {
                                if !msg.content.isEmpty {
                                    Button {
                                        UIPasteboard.general.string = msg.content
                                    } label: {
                                        Label("複製文字", systemImage: "doc.on.doc")
                                    }

                                    Button {
                                        haptic.impactOccurred()
                                        selectableTextItem = SelectableTextItem(
                                            title: msg.role == .user ? "選取提問文字" : "選取回覆文字",
                                            text: msg.content
                                        )
                                    } label: {
                                        Label("選取文字", systemImage: "selection.pin.in.out")
                                    }

                                    Button {
                                        haptic.impactOccurred()
                                        if let tid = msg.turnId {
                                            let prefix = "[引用對話 #\(tid)] "
                                            if !coordinator.textInput.hasPrefix(prefix) {
                                                coordinator.textInput = prefix + coordinator.textInput
                                            }
                                            quotedMessage = msg
                                        } else {
                                            quotedMessage = msg
                                        }
                                        isInputFocused = true
                                    } label: {
                                        Label("引用追問", systemImage: "quote.bubble")
                                    }

                                    Button {
                                        haptic.impactOccurred()
                                        quotedMessage = nil
                                        discussingBacklogItem = nil
                                        coordinator.textInput = msg.content
                                        isInputFocused = true
                                    } label: {
                                        Label("帶入編輯", systemImage: "square.and.pencil")
                                    }

                                    Button {
                                        coordinator.toggleSpeakMessage(msg)
                                    } label: {
                                        Label(
                                            isSpeakingMessage(msg) ? "停止朗讀" : "朗讀此則訊息",
                                            systemImage: isSpeakingMessage(msg) ? "stop.circle" : "speaker.wave.2"
                                        )
                                    }

                                    Button {
                                        haptic.impactOccurred()
                                        shareMessageAsScreenshot(msg)
                                    } label: {
                                        Label("截圖分享", systemImage: "square.and.arrow.up")
                                    }

                                    if msg.role == .user {
                                        Button {
                                            coordinator.sendQuickReply(msg.content)
                                        } label: {
                                            Label("重新發送", systemImage: "arrow.clockwise")
                                        }
                                    }
                                }
                            }
                        }

                        // 當使用者在 Live 模式開口講話時，即時在右側顯示邊講邊跳字的預覽氣泡！
                        if coordinator.isLiveMode && !coordinator.liveTranscript.isEmpty {
                            liveTranscriptPreviewBubble
                                .id("live_transcript_preview")
                        }

                        if let err = coordinator.errorMessage {
                            errorCard(err)
                                .id("error_card")
                        }

                        // 底部繼續上拉重整提示（當滑到最底下繼續往上拉時顯示）
                        if bottomPullOffset > 15 || isRefreshingHistory {
                            HStack(spacing: 8) {
                                if isRefreshingHistory {
                                    ProgressView()
                                        .tint(.cyan)
                                        .scaleEffect(0.8)
                                    Text("正在清除快取並重抓最新紀錄...")
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundColor(.cyan)
                                } else {
                                    let ready = bottomPullOffset >= 65
                                    Image(systemName: ready ? "arrow.triangle.2.circlepath" : "arrow.up")
                                        .font(.system(size: 12, weight: .bold))
                                        .foregroundColor(ready ? .cyan : .secondary)
                                    Text(ready ? "放開以清除快取並重整對話" : "繼續上拉以重整對話")
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundColor(ready ? .cyan : .secondary)
                                }
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 8)
                            .transition(.opacity)
                        }

                        Color.clear
                            .frame(height: 8)
                            .id("bottom_anchor")
                            .onAppear {
                                isAtBottom = true
                                userScrolledUp = false
                                hasUnseenUpdates = false
                                if coordinator.unreadCount > 0 {
                                    coordinator.acknowledgeUnreadBannerAndMarkRead(clearVisualDivider: true)
                                }
                            }
                            .onDisappear {
                                // 只有當使用者近期確實有手勢上滑（含慣性滑動）時，才視為離開底部；
                                // 若只是新訊息或串流長高把 bottom_anchor 推到畫面外，不可誤判為手動上滑而中斷自動跟隨。
                                let recentlyDraggedUp = isDraggingBottom || Date().timeIntervalSince(lastUserScrollUpGestureAt) < 1.2
                                if recentlyDraggedUp || userScrolledUp {
                                    isAtBottom = false
                                    userScrolledUp = true
                                }
                            }
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 12)
                    .padding(.bottom, 8)
                }
                .scrollDismissesKeyboard(.interactively)
                .simultaneousGesture(
                    DragGesture(minimumDistance: 10)
                        .onChanged { value in
                            if !isDraggingBottom {
                                isDraggingBottom = true
                                startedDragAtBottom = isAtBottom
                                bottomPullHapticTriggered = false
                            }
                            // 手指往下拉（translation.height > 0）= 正在往上回看歷史訊息：
                            // 立即標記 userScrolledUp 並暫停自動置底，確保助理邊講話時使用者能安心回看舊訊息。
                            if value.translation.height > 18 {
                                lastUserScrollUpGestureAt = Date()
                            }
                            if value.translation.height > 28 {
                                userScrolledUp = true
                                isAtBottom = false
                            }
                            guard startedDragAtBottom && !isRefreshingHistory else { return }
                            let pullUp = -value.translation.height
                            if pullUp > 0 {
                                bottomPullOffset = pullUp
                                if pullUp >= 65 && !bottomPullHapticTriggered {
                                    bottomPullHapticTriggered = true
                                    haptic.impactOccurred()
                                } else if pullUp < 65 {
                                    bottomPullHapticTriggered = false
                                }
                            } else {
                                bottomPullOffset = 0
                            }
                        }
                        .onEnded { value in
                            let pullUp = -value.translation.height
                            let shouldRefresh = startedDragAtBottom && pullUp >= 65 && !isRefreshingHistory
                            isDraggingBottom = false
                            startedDragAtBottom = false
                            bottomPullHapticTriggered = false
                            if shouldRefresh {
                                isRefreshingHistory = true
                                bottomPullOffset = 0
                                Task {
                                    await coordinator.rebuildTimelineFromServer()
                                    await MainActor.run {
                                        withAnimation(.easeOut(duration: 0.2)) {
                                            isRefreshingHistory = false
                                        }
                                        userScrolledUp = false
                                        scrollToBottom(proxy: proxy, animated: true)
                                    }
                                }
                            } else {
                                withAnimation(.easeOut(duration: 0.2)) {
                                    bottomPullOffset = 0
                                }
                            }
                        }
                )

                if (!isAtBottom || userScrolledUp) && coordinator.messages.count > 2 {
                    Button(action: {
                        haptic.impactOccurred()
                        userScrolledUp = false
                        hasUnseenUpdates = false
                        scrollToBottom(proxy: proxy, animated: true)
                    }) {
                        ZStack(alignment: .topTrailing) {
                            Image(systemName: "arrow.down")
                                .font(.system(size: 14, weight: .bold))
                                .foregroundColor(.white)
                                .frame(width: 38, height: 38)
                                .background(
                                    Circle()
                                        .fill(.ultraThinMaterial)
                                        .overlay(
                                            Circle()
                                                .stroke(hasUnseenUpdates ? Color.cyan.opacity(0.6) : Color.white.opacity(0.20), lineWidth: 1)
                                        )
                                        .shadow(color: .black.opacity(0.35), radius: 6, x: 0, y: 2)
                                )

                            if hasUnseenUpdates {
                                Circle()
                                    .fill(Color.cyan)
                                    .frame(width: 9, height: 9)
                                    .offset(x: 1, y: -1)
                            }
                        }
                    }
                    .accessibilityLabel("回到底部")
                    .padding(.trailing, 16)
                    .padding(.bottom, coordinator.voiceInputMode == .liveContinuous ? 72 : 16)
                    .transition(.scale.combined(with: .opacity))
                }
            }

            if coordinator.unreadCount > 0, let targetId = coordinator.firstUnreadMessageId {
                Button(action: {
                    haptic.impactOccurred()
                    let targetToScroll = targetId
                    isAtBottom = false
                    userScrolledUp = true
                    lastUserScrollUpGestureAt = Date()
                    withAnimation(.easeInOut(duration: 0.32)) {
                        proxy.scrollTo(targetToScroll, anchor: .top)
                    }
                }) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(Color.cyan)
                            .frame(width: 7, height: 7)
                        Text("\(coordinator.unreadCount) 則未讀新訊息")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundColor(.white)
                        Image(systemName: "arrow.up")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(.cyan)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(
                        Capsule()
                            .fill(Color(red: 0.08, green: 0.16, blue: 0.26).opacity(0.95))
                            .overlay(
                                Capsule()
                                    .stroke(Color.cyan.opacity(0.55), lineWidth: 1)
                            )
                            .shadow(color: .black.opacity(0.42), radius: 8, x: 0, y: 3)
                    )
                }
                .buttonStyle(.plain)
                .padding(.top, 10)
            }
        }
        .onAppear {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) {
                    if coordinator.unreadCount > 0, let firstUnreadId = coordinator.firstUnreadMessageId {
                        scrollToFirstUnread(proxy: proxy, targetId: firstUnreadId, animated: false)
                    } else {
                        userScrolledUp = false
                        scrollToBottom(proxy: proxy, animated: false)
                    }
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)) { _ in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                    if coordinator.unreadCount > 0, let firstUnreadId = coordinator.firstUnreadMessageId {
                        scrollToFirstUnread(proxy: proxy, targetId: firstUnreadId, animated: false)
                    } else if !userScrolledUp {
                        scrollToBottom(proxy: proxy, animated: false)
                    }
                }
            }
            .onChange(of: coordinator.firstUnreadMessageId) { _, newFirstUnreadId in
                if coordinator.unreadCount > 0, let targetId = newFirstUnreadId {
                    scrollToFirstUnread(proxy: proxy, targetId: targetId, animated: false)
                }
            }
            .onChange(of: coordinator.messages.count) { _, _ in
                let isNewUserTurn = coordinator.messages.last?.role == .user
                if !isNewUserTurn && coordinator.unreadCount > 0, let firstUnreadId = coordinator.firstUnreadMessageId {
                    scrollToFirstUnread(proxy: proxy, targetId: firstUnreadId, animated: false)
                    return
                }
                // 使用者送出新訊息、或是新回覆氣泡跳出（且使用者並非剛在 4 秒內手動上滑）時，強制自動置底並恢復跟隨
                let isActivelyReadingHistory = userScrolledUp && (isDraggingBottom || Date().timeIntervalSince(lastUserScrollUpGestureAt) < 4.0)
                if isNewUserTurn || !isActivelyReadingHistory {
                    userScrolledUp = false
                    hasUnseenUpdates = false
                    scrollToBottom(proxy: proxy, animated: true)
                } else {
                    hasUnseenUpdates = true
                }
            }
            .onChange(of: scrollToMessageId) { _, targetId in
                guard let targetId = targetId else { return }
                isAtBottom = false
                userScrolledUp = true
                lastUserScrollUpGestureAt = Date()
                withAnimation(.easeInOut(duration: 0.3)) {
                    proxy.scrollTo(targetId, anchor: .center)
                }
                scrollToMessageId = nil
            }
            .onChange(of: coordinator.currentStreamingText) { oldText, newText in
                // 當新一輪串流剛開始跳出文字（空 -> 非空），且使用者並非正在手滑回看，自動鎖定置底
                if oldText.isEmpty && !newText.isEmpty {
                    let isActivelyReadingHistory = userScrolledUp && (isDraggingBottom || Date().timeIntervalSince(lastUserScrollUpGestureAt) < 4.0)
                    if !isActivelyReadingHistory {
                        userScrolledUp = false
                        hasUnseenUpdates = false
                        scrollToBottom(proxy: proxy, animated: true)
                        return
                    }
                }
                if !userScrolledUp && !isDraggingBottom {
                    followBottom(proxy: proxy)
                } else if !newText.isEmpty {
                    hasUnseenUpdates = true
                }
            }
            .onChange(of: coordinator.messages.last?.content) { _, _ in
                // 與 currentStreamingText 同一 token 的雙重寫入，只要使用者未手動上滑就持續節流跟隨到底部
                if !userScrolledUp && !isDraggingBottom {
                    followBottom(proxy: proxy)
                } else {
                    hasUnseenUpdates = true
                }
            }
            .onChange(of: coordinator.messages.last?.status) { _, newStatus in
                if newStatus == .completed {
                    if !userScrolledUp && !isDraggingBottom {
                        hasUnseenUpdates = false
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) {
                            guard !userScrolledUp && !isDraggingBottom else { return }
                            scrollToBottom(proxy: proxy, animated: true)
                        }
                    } else {
                        hasUnseenUpdates = true
                    }
                }
            }
            .onChange(of: coordinator.liveTranscript) { old, _ in
                // 使用者開始講話（空→非空）時強制歸位底部並恢復自動跟隨
                if old.isEmpty && !coordinator.liveTranscript.isEmpty {
                    userScrolledUp = false
                    hasUnseenUpdates = false
                    scrollToBottom(proxy: proxy, animated: false)
                } else if !coordinator.liveTranscript.isEmpty {
                    if !userScrolledUp && !isDraggingBottom {
                        followBottom(proxy: proxy)
                    } else {
                        hasUnseenUpdates = true
                    }
                }
            }
        }
    }
    private func unreadDividerRow(count: Int) -> some View {
        HStack(spacing: 10) {
            Rectangle()
                .fill(
                    LinearGradient(
                        colors: [Color.clear, Color.cyan.opacity(0.45)],
                        startPoint: .leading,
                        endPoint: .trailing
                    )
                )
                .frame(height: 1)

            HStack(spacing: 5) {
                Circle()
                    .fill(Color.cyan)
                    .frame(width: 6, height: 6)
                Text("以下為未讀訊息（\(count) 則）")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundColor(.cyan)
                    .lineLimit(1)
                    .fixedSize()
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 4)
            .background(
                Capsule()
                    .fill(Color.cyan.opacity(0.12))
                    .overlay(
                        Capsule()
                            .stroke(Color.cyan.opacity(0.35), lineWidth: 0.8)
                    )
            )

            Rectangle()
                .fill(
                    LinearGradient(
                        colors: [Color.cyan.opacity(0.45), Color.clear],
                        startPoint: .leading,
                        endPoint: .trailing
                    )
                )
                .frame(height: 1)
        }
        .padding(.vertical, 4)
    }

    /// 定位至第一則未讀訊息頂端：先鎖定目標訊息以觸發 LazyVStack 實體化，再微調對齊 unread_divider，
    /// 並標記 userScrolledUp = true 避免其他監聽器將畫面搶回底部。
    private func scrollToFirstUnread(proxy: ScrollViewProxy, targetId: UUID, animated: Bool) {
        isAtBottom = false
        userScrolledUp = true
        lastUserScrollUpGestureAt = Date()
        if animated {
            withAnimation(.easeInOut(duration: 0.25)) {
                proxy.scrollTo(targetId, anchor: .top)
            }
        } else {
            proxy.scrollTo(targetId, anchor: .top)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) {
            guard coordinator.unreadCount > 0, coordinator.firstUnreadMessageId == targetId else { return }
            proxy.scrollTo("unread_divider", anchor: .top)
        }
    }

    /// 置底：若原本不在底部（LazyVStack 底部氣泡尚未實體化），先定位最後一則訊息再沉降至 bottom_anchor，
    /// 避免長距離跳轉因估算高度失準而衝過頭變成一片空白；已在底部時僅對 bottom_anchor 快照一次。
    private func scrollToBottom(proxy: ScrollViewProxy, animated: Bool) {
        lastFollowScrollAt = Date()
        if !isAtBottom, let lastId = coordinator.messages.last?.id {
            proxy.scrollTo(lastId, anchor: .bottom)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
                guard !isDraggingBottom && !userScrolledUp else { return }
                isAtBottom = true
                if animated {
                    withAnimation(.easeOut(duration: 0.18)) {
                        proxy.scrollTo("bottom_anchor", anchor: .bottom)
                    }
                } else {
                    proxy.scrollTo("bottom_anchor", anchor: .bottom)
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.28) {
                guard !isDraggingBottom && !userScrolledUp else { return }
                isAtBottom = true
                proxy.scrollTo("bottom_anchor", anchor: .bottom)
            }
            return
        }

        isAtBottom = true
        if animated {
            withAnimation(.easeOut(duration: 0.2)) {
                proxy.scrollTo("bottom_anchor", anchor: .bottom)
            }
            // LazyVStack 長訊息展開後高度會變動，離散事件才需要一次沉降對齊
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                if !userScrolledUp && !isDraggingBottom {
                    proxy.scrollTo("bottom_anchor", anchor: .bottom)
                }
            }
        } else {
            proxy.scrollTo("bottom_anchor", anchor: .bottom)
        }
    }

    /// 高頻跟隨（串流 token / 即時轉錄 partial）：不做動畫、不排延遲二次捲動，
    /// 0.15s 節流一次，避免與手勢互搶造成跳動。
    private func followBottom(proxy: ScrollViewProxy, minInterval: TimeInterval = 0.15) {
        let now = Date()
        guard now.timeIntervalSince(lastFollowScrollAt) >= minInterval else { return }
        lastFollowScrollAt = now
        proxy.scrollTo("bottom_anchor", anchor: .bottom)
    }

    private func isSpeakingMessage(_ msg: ChatMessage) -> Bool {
        guard msg.role == .assistant,
              msg.id == coordinator.speakingMessageId,
              case .speaking = coordinator.state else {
            return false
        }
        return true
    }

    private func shouldShowTimestampSeparator(at index: Int) -> Bool {
        guard index > 0 else { return true }
        let prev = coordinator.messages[index - 1].timestamp
        let curr = coordinator.messages[index].timestamp
        return curr.timeIntervalSince(prev) >= 600
    }

    private func formatMessageTimestamp(_ date: Date) -> String {
        let cal = Calendar.current
        let timeStr = date.formatted(date: .omitted, time: .shortened)
        if cal.isDateInToday(date) {
            return "今天 \(timeStr)"
        } else if cal.isDateInYesterday(date) {
            return "昨天 \(timeStr)"
        } else {
            let dateStr = date.formatted(.dateTime.month(.defaultDigits).day(.defaultDigits))
            return "\(dateStr) \(timeStr)"
        }
    }

    // MARK: - 邊講邊跳字的即時預覽氣泡 (徹底解決「不知道有沒有聽到」與「何時送出」)
    private var liveTranscriptPreviewBubble: some View {
        HStack {
            Spacer(minLength: 48)

            VStack(alignment: .trailing, spacing: 6) {
                HStack(spacing: 8) {
                    Image(systemName: "waveform")
                        .font(.system(size: 13, weight: .bold))
                        .foregroundColor(.cyan)
                    Text(coordinator.liveTranscript)
                        .font(.system(size: 16))
                        .foregroundColor(.white)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .background(
                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .fill(Color(red: 0.14, green: 0.22, blue: 0.38))
                        .overlay(
                            RoundedRectangle(cornerRadius: 20, style: .continuous)
                                .stroke(Color.cyan.opacity(0.45), lineWidth: 1)
                        )
                )

                // 自動斷句送出進度條
                if coordinator.silenceProgress > 0.05 {
                    HStack(spacing: 6) {
                        Text("即將自動送出...")
                            .font(.system(size: 11))
                            .foregroundColor(.cyan.opacity(0.85))
                        ProgressView(value: Double(coordinator.silenceProgress))
                            .progressViewStyle(LinearProgressViewStyle(tint: .cyan))
                            .frame(width: 64)
                    }
                    .padding(.trailing, 4)
                }
            }
        }
    }

    private var zeroStateDashboard: some View {
        let activeTasks = coordinator.quotaSnapshot?.activeTaskCount ?? 0
        let ctx = latestContextUsage
        let quota = dynamicQuotaInfo(for: coordinator.selectedModelFamily)
        let quotaText: String = {
            if !coordinator.currentEngineSupportsQuota {
                return "∞ 無額度"
            }
            return coordinator.quotaSnapshot != nil ? String(format: "%.0f%%", quota.pct) : "--%"
        }()

        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Mac mini 隨時待命")
                    .font(.title2.weight(.bold))
                    .foregroundColor(.primary)
                Text("點選下方卡片快速查看狀態，或直接開口交談")
                    .font(.subheadline)
                    .foregroundColor(.secondary)
            }
            .padding(.horizontal, 4)

            // 1. 今日簡報與待辦卡片
            Button(action: {
                haptic.impactOccurred()
                coordinator.sendQuickReply("請給我今日簡報與待辦事項")
            }) {
                HStack(spacing: 12) {
                    Image(systemName: "calendar.badge.clock")
                        .font(.title3)
                        .foregroundColor(.cyan)
                        .frame(width: 40, height: 40)
                        .background(Circle().fill(Color.cyan.opacity(0.14)))
                    VStack(alignment: .leading, spacing: 2) {
                        Text("今日簡報與待辦")
                            .font(.headline)
                            .foregroundColor(.primary)
                        Text("一鍵彙整行事曆行程與近期專案進度")
                            .font(.caption)
                            .foregroundColor(.secondary)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold))
                        .foregroundColor(.secondary)
                }
                .padding(14)
                .background(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .fill(.ultraThinMaterial)
                        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.white.opacity(0.1), lineWidth: 1))
                )
            }
            .buttonStyle(.plain)

            // 2. 背景任務與系統狀態卡片
            Button(action: {
                haptic.impactOccurred()
                coordinator.refreshQuotaStatus(force: true)
                showQuotaSheet = true
            }) {
                HStack(spacing: 12) {
                    Image(systemName: "bolt.shield.fill")
                        .font(.title3)
                        .foregroundColor(activeTasks > 0 ? .cyan : .green)
                        .frame(width: 40, height: 40)
                        .background(Circle().fill((activeTasks > 0 ? Color.cyan : Color.green).opacity(0.14)))
                    VStack(alignment: .leading, spacing: 2) {
                        Text("背景任務與系統狀態")
                            .font(.headline)
                            .foregroundColor(.primary)
                        Text("執行中 \(activeTasks) 項 · Context \(ctx.pctText) · 配額 \(quotaText)")
                            .font(.caption)
                            .foregroundColor(.secondary)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold))
                        .foregroundColor(.secondary)
                }
                .padding(14)
                .background(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .fill(.ultraThinMaterial)
                        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.white.opacity(0.1), lineWidth: 1))
                )
            }
            .buttonStyle(.plain)

            // 3. 居家與採買快查
            HStack(spacing: 10) {
                Button(action: {
                    haptic.impactOccurred()
                    coordinator.sendQuickReply("查詢目前待買清單")
                }) {
                    Label("待買清單", systemImage: "cart.fill")
                        .font(.subheadline.weight(.semibold))
                        .foregroundColor(.primary)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.ultraThinMaterial))
                }
                .buttonStyle(.plain)

                Button(action: {
                    haptic.impactOccurred()
                    coordinator.sendQuickReply("查詢酷澎最新追蹤價格與狀態")
                }) {
                    Label("酷澎盯價", systemImage: "tag.fill")
                        .font(.subheadline.weight(.semibold))
                        .foregroundColor(.primary)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.ultraThinMaterial))
                }
                .buttonStyle(.plain)

                Button(action: {
                    haptic.impactOccurred()
                    coordinator.sendQuickReply("查詢目前家裡電器與溫濕度狀態")
                }) {
                    Label("家電狀態", systemImage: "house.fill")
                        .font(.subheadline.weight(.semibold))
                        .foregroundColor(.primary)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.ultraThinMaterial))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 16)
    }

    // MARK: - 4. 底部 Gemini 膠囊輸入列與 Live 狀態控制
    private var bottomInputSection: some View {
        VStack(spacing: 10) {
            // 若處於 ((|)) Live 連續語音對談模式，顯示浮動聲波控制膠囊
            if coordinator.isLiveMode {
                liveVoiceFloatingBar
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            } else if showQuickSkillBar && coordinator.pendingImagesData.isEmpty && coordinator.pendingImageData == nil {
                let activeTasks = coordinator.quotaSnapshot?.activeTaskCount ?? 0
                let pendingBacklog = coordinator.quotaSnapshot?.pendingBacklogCount ?? 0
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        Button(action: {
                            haptic.impactOccurred()
                            isInputFocused = false
                            showQuickPromptDrawer = true
                        }) {
                            Label("常用指令", systemImage: "square.grid.2x2")
                                .font(.caption.weight(.semibold))
                                .foregroundColor(.primary)
                                .lineLimit(1)
                                .minimumScaleFactor(0.9)
                                .fixedSize(horizontal: true, vertical: false)
                                .padding(.horizontal, 9)
                                .frame(minHeight: 34)
                                .liquidGlass(in: Capsule())
                        }
                        .buttonStyle(.plain)

                        Button(action: {
                            haptic.impactOccurred()
                            isInputFocused = false
                            showBacklogDrawer = true
                        }) {
                            HStack(spacing: 4) {
                                Image(systemName: "tray.full.fill")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(pendingBacklog > 0 ? .orange : .secondary)
                                Text("Backlog")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(.primary)
                                    .lineLimit(1)
                                    .minimumScaleFactor(0.9)
                                    .fixedSize(horizontal: true, vertical: false)
                                if pendingBacklog > 0 {
                                    Text("\(pendingBacklog)")
                                        .font(.system(size: 10, weight: .bold, design: .rounded))
                                        .foregroundColor(.orange)
                                        .padding(.horizontal, 5)
                                        .frame(minWidth: 16, minHeight: 16)
                                        .background(
                                            Capsule()
                                                .fill(Color.orange.opacity(0.18))
                                                .overlay(Capsule().stroke(Color.orange.opacity(0.45), lineWidth: 0.8))
                                        )
                                        .monospacedDigit()
                                        .fixedSize(horizontal: true, vertical: false)
                                }
                            }
                            .padding(.horizontal, 9)
                            .frame(minHeight: 34)
                            .liquidGlass(in: Capsule())
                        }
                        .buttonStyle(.plain)

                        Button(action: {
                            haptic.impactOccurred()
                            isInputFocused = false
                            showBackgroundTasksSheet = true
                        }) {
                            HStack(spacing: 4) {
                                Image(systemName: "gearshape.2.fill")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(activeTasks > 0 ? .green : .secondary)
                                Text("背景任務")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(.primary)
                                    .lineLimit(1)
                                    .minimumScaleFactor(0.9)
                                    .fixedSize(horizontal: true, vertical: false)
                                if activeTasks > 0 {
                                    Text("\(activeTasks)")
                                        .font(.system(size: 10, weight: .bold, design: .rounded))
                                        .foregroundColor(.green)
                                        .padding(.horizontal, 5)
                                        .frame(minWidth: 16, minHeight: 16)
                                        .background(
                                            Capsule()
                                                .fill(Color.green.opacity(0.18))
                                                .overlay(Capsule().stroke(Color.green.opacity(0.45), lineWidth: 0.8))
                                        )
                                        .monospacedDigit()
                                        .fixedSize(horizontal: true, vertical: false)
                                }
                            }
                            .padding(.horizontal, 9)
                            .frame(minHeight: 34)
                            .liquidGlass(in: Capsule())
                        }
                        .buttonStyle(.plain)

                        let browserCount = coordinator.activeBrowserSessions.count
                        Button(action: {
                            haptic.impactOccurred()
                            isInputFocused = false
                            showBrowserOverviewSheet = true
                        }) {
                            HStack(spacing: 4) {
                                Image(systemName: "safari.fill")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(.cyan)
                                Text("瀏覽器")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(.primary)
                                    .lineLimit(1)
                                    .minimumScaleFactor(0.9)
                                    .fixedSize(horizontal: true, vertical: false)
                                if browserCount > 0 {
                                    Text("\(browserCount)")
                                        .font(.system(size: 10, weight: .bold, design: .rounded))
                                        .foregroundColor(.cyan)
                                        .padding(.horizontal, 5)
                                        .frame(minWidth: 16, minHeight: 16)
                                        .background(
                                            Capsule()
                                                .fill(Color.cyan.opacity(0.18))
                                                .overlay(Capsule().stroke(Color.cyan.opacity(0.45), lineWidth: 0.8))
                                        )
                                        .monospacedDigit()
                                        .fixedSize(horizontal: true, vertical: false)
                                }
                            }
                            .padding(.horizontal, 9)
                            .frame(minHeight: 34)
                            .liquidGlass(in: Capsule())
                        }
                        .buttonStyle(.plain)

                        if !coordinator.conversationQueue.isEmpty {
                            let queueCount = coordinator.conversationQueue.totalCount
                            Button(action: {
                                haptic.impactOccurred()
                                isInputFocused = false
                                showConversationQueueSheet = true
                            }) {
                                HStack(spacing: 4) {
                                    Image(systemName: "list.bullet.indent")
                                        .font(.caption.weight(.semibold))
                                        .foregroundColor(.cyan)
                                    Text("對話佇列")
                                        .font(.caption.weight(.semibold))
                                        .foregroundColor(.primary)
                                        .lineLimit(1)
                                        .minimumScaleFactor(0.9)
                                        .fixedSize(horizontal: true, vertical: false)
                                    Text("\(queueCount)")
                                        .font(.system(size: 10, weight: .bold, design: .rounded))
                                        .foregroundColor(.cyan)
                                        .padding(.horizontal, 5)
                                        .frame(minWidth: 16, minHeight: 16)
                                        .background(
                                            Capsule()
                                                .fill(Color.cyan.opacity(0.18))
                                                .overlay(Capsule().stroke(Color.cyan.opacity(0.45), lineWidth: 0.8))
                                        )
                                        .monospacedDigit()
                                        .fixedSize(horizontal: true, vertical: false)
                                }
                                .padding(.horizontal, 9)
                                .frame(minHeight: 34)
                                .liquidGlass(in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .transition(.scale(scale: 0.88).combined(with: .opacity))
                        }
                    }
                    .fixedSize(horizontal: true, vertical: false)
                    .padding(.horizontal, 2)
                }
                .animation(.easeInOut(duration: 0.2), value: coordinator.conversationQueue.totalCount)
            }

            // 若有附加圖片（支援單張與多張），於輸入列上方顯示橫向縮圖預覽列
            let allPendingImages: [Data] = {
                if !coordinator.pendingImagesData.isEmpty {
                    return coordinator.pendingImagesData
                } else if let single = coordinator.pendingImageData {
                    return [single]
                }
                return []
            }()

            if let quoted = quotedMessage {
                HStack(spacing: 8) {
                    Rectangle()
                        .fill(Color.cyan.opacity(0.85))
                        .frame(width: 3)
                        .cornerRadius(2)

                    VStack(alignment: .leading, spacing: 2) {
                        if let tid = quoted.turnId {
                            Text("引用對話 #\(tid)")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundColor(.cyan)
                            Text(quoted.content.replacingOccurrences(of: "\n", with: " "))
                                .font(.system(size: 11.5))
                                .foregroundColor(Color(white: 0.72))
                                .lineLimit(1)
                        } else {
                            Text(quoted.role == .user ? "引用你的提問" : "引用助理回覆")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundColor(.cyan)
                            Text(quoted.content.replacingOccurrences(of: "\n", with: " "))
                                .font(.system(size: 12))
                                .foregroundColor(Color(white: 0.78))
                                .lineLimit(1)
                        }
                    }

                    Spacer()

                    Button(action: {
                        haptic.impactOccurred()
                        quotedMessage = nil
                    }) {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 16))
                            .foregroundColor(Color(white: 0.55))
                    }
                    .accessibilityLabel("取消引用")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(Color.white.opacity(0.08))
                )
            }
            if let backlogItem = discussingBacklogItem {
                HStack(spacing: 8) {
                    Rectangle()
                        .fill(Color.cyan)
                        .frame(width: 3)
                        .cornerRadius(2)

                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text("討論 Backlog 提案：\(backlogItem.title)")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundColor(.cyan)
                                .lineLimit(1)

                            Text("@\(backlogItem.project)")
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .foregroundColor(.cyan.opacity(0.9))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1)
                                .background(Color.cyan.opacity(0.16))
                                .clipShape(Capsule())
                        }

                        if !backlogItem.context.isEmpty {
                            Text(backlogItem.context.replacingOccurrences(of: "\n", with: " "))
                                .font(.system(size: 12))
                                .foregroundColor(Color(white: 0.78))
                                .lineLimit(1)
                        }
                    }

                    Spacer()

                    if !backlogItem.context.isEmpty {
                        Button(action: {
                            haptic.impactOccurred()
                            readingBacklogSpecItem = backlogItem
                        }) {
                            HStack(spacing: 3) {
                                Image(systemName: "doc.text.magnifyingglass")
                                    .font(.system(size: 10, weight: .semibold))
                                Text("展開全文")
                                    .font(.system(size: 10.5, weight: .semibold))
                            }
                            .foregroundColor(.cyan)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(Color.cyan.opacity(0.18))
                            .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("展開 Backlog 規格全文")
                    }

                    Button(action: {
                        haptic.impactOccurred()
                        discussingBacklogItem = nil
                    }) {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 16))
                            .foregroundColor(Color(white: 0.55))
                    }
                    .accessibilityLabel("取消討論 Backlog 提案")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(Color.cyan.opacity(0.12))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .stroke(Color.cyan.opacity(0.35), lineWidth: 1)
                        )
                )
            }
            if let actionItem = discussingActionItem {
                HStack(spacing: 8) {
                    Rectangle()
                        .fill(Color.orange)
                        .frame(width: 3)
                        .cornerRadius(2)

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            if !actionItem.shortId.isEmpty {
                                Text("#\(actionItem.shortId)")
                                    .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                                    .foregroundColor(.orange)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1.5)
                                    .background(Color.orange.opacity(0.18))
                                    .clipShape(Capsule())
                            }

                            Text(actionItem.displayStatusLabel)
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundColor(.cyan)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(Color.cyan.opacity(0.16))
                                .clipShape(Capsule())

                            if !actionItem.agent.isEmpty {
                                Text("@\(actionItem.agent)")
                                    .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                    .foregroundColor(.white.opacity(0.8))
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1.5)
                                    .background(Color.white.opacity(0.1))
                                    .clipShape(Capsule())
                            }
                        }

                        Text(actionItem.displayTaskTitle)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundColor(.white.opacity(0.92))
                            .lineLimit(1)
                    }

                    Spacer()

                    Button(action: {
                        haptic.impactOccurred()
                        discussingActionItem = nil
                    }) {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 16))
                            .foregroundColor(Color(white: 0.55))
                    }
                    .accessibilityLabel("取消引用派工任務")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(Color.orange.opacity(0.12))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .stroke(Color.orange.opacity(0.32), lineWidth: 1)
                        )
                )
            }
            if let taskItem = discussingTaskItem {
                let catTitle: String = {
                    switch taskItem.normalizedCategory {
                    case "daemon": return "常駐守護"
                    case "monitor": return "定期輪詢"
                    case "ci": return "建置與 CI 追蹤"
                    default: return "一次性派工"
                    }
                }()
                HStack(spacing: 8) {
                    Rectangle()
                        .fill(Color.cyan)
                        .frame(width: 3)
                        .cornerRadius(2)

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Text("#\(taskItem.task_id)")
                                .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                                .foregroundColor(.cyan)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(Color.cyan.opacity(0.18))
                                .clipShape(Capsule())

                            Text(taskItem.status)
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .foregroundColor(taskItem.status == "RUNNING" ? .green : (taskItem.status == "COMPLETED" ? .mint : .red))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background((taskItem.status == "RUNNING" ? Color.green : (taskItem.status == "COMPLETED" ? Color.mint : Color.red)).opacity(0.16))
                                .clipShape(Capsule())

                            Text(catTitle)
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundColor(.white.opacity(0.8))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(Color.white.opacity(0.1))
                                .clipShape(Capsule())
                        }

                        Text(taskItem.name)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundColor(.white.opacity(0.92))
                            .lineLimit(1)
                    }

                    Spacer()

                    Button(action: {
                        haptic.impactOccurred()
                        discussingTaskItem = nil
                    }) {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 16))
                            .foregroundColor(Color(white: 0.55))
                    }
                    .accessibilityLabel("取消引用背景任務")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(Color.cyan.opacity(0.12))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .stroke(Color.cyan.opacity(0.32), lineWidth: 1)
                        )
                )
            }
            if coordinator.isFetchingLocation || coordinator.pendingLocationLabel != nil || !coordinator.pendingFiles.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        if coordinator.isFetchingLocation {
                            HStack(spacing: 6) {
                                ProgressView()
                                    .scaleEffect(0.75)
                                    .tint(.cyan)
                                Text("取得目前位置...")
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundColor(.white.opacity(0.85))
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(Capsule().fill(Color.cyan.opacity(0.18)))
                        } else if let loc = coordinator.pendingLocationLabel {
                            HStack(spacing: 6) {
                                Image(systemName: "location.fill")
                                    .font(.system(size: 11))
                                    .foregroundColor(.cyan)
                                Text(loc)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundColor(.white.opacity(0.92))
                                    .lineLimit(1)
                                    .frame(maxWidth: 200, alignment: .leading)
                                Button(action: {
                                    haptic.impactOccurred()
                                    coordinator.pendingLocationLabel = nil
                                }) {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 14))
                                        .foregroundColor(Color(white: 0.6))
                                }
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(Capsule().fill(Color.cyan.opacity(0.18)))
                        }

                        ForEach(coordinator.pendingFiles) { file in
                            HStack(spacing: 6) {
                                Image(systemName: "doc.fill")
                                    .font(.system(size: 11))
                                    .foregroundColor(.orange)
                                Text(file.filename)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundColor(.white.opacity(0.92))
                                    .lineLimit(1)
                                    .frame(maxWidth: 160, alignment: .leading)
                                Button(action: {
                                    haptic.impactOccurred()
                                    coordinator.pendingFiles.removeAll { $0.id == file.id }
                                }) {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 14))
                                        .foregroundColor(Color(white: 0.6))
                                }
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(Capsule().fill(Color.orange.opacity(0.18)))
                        }
                    }
                }
            }

            if !allPendingImages.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("已附加 \(allPendingImages.count) 張照片（最多 \(Self.maxAttachedImages) 張）")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundColor(Color(white: 0.72))

                        Spacer()

                        Button(action: {
                            haptic.impactOccurred()
                            coordinator.pendingImagesData.removeAll()
                            coordinator.pendingImageData = nil
                        }) {
                            Text("全部清除")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundColor(.secondary)
                        }
                    }

                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(Array(allPendingImages.enumerated()), id: \.offset) { idx, imgData in
                                if let uiImg = UIImage(data: imgData) {
                                    ZStack(alignment: .topTrailing) {
                                        Image(uiImage: uiImg)
                                            .resizable()
                                            .scaledToFill()
                                            .frame(width: 58, height: 58)
                                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                                            .overlay(
                                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                                    .stroke(Color.white.opacity(0.2), lineWidth: 1)
                                            )

                                        Button(action: {
                                            haptic.impactOccurred()
                                            if !coordinator.pendingImagesData.isEmpty && idx < coordinator.pendingImagesData.count {
                                                coordinator.pendingImagesData.remove(at: idx)
                                            } else {
                                                coordinator.pendingImageData = nil
                                            }
                                        }) {
                                            Image(systemName: "xmark.circle.fill")
                                                .font(.system(size: 17))
                                                .foregroundColor(.white)
                                                .background(Circle().fill(Color.black.opacity(0.65)))
                                        }
                                        .offset(x: 4, y: -4)
                                    }
                                    .padding(.top, 4)
                                    .padding(.trailing, 4)
                                }
                            }

                            if allPendingImages.count < Self.maxAttachedImages {
                                Button(action: {
                                    haptic.impactOccurred()
                                    isInputFocused = false
                                    showPhotoLibraryPicker = true
                                }) {
                                    VStack(spacing: 3) {
                                        Image(systemName: "plus")
                                            .font(.system(size: 16, weight: .semibold))
                                        Text("加選")
                                            .font(.system(size: 10))
                                    }
                                    .foregroundColor(.white.opacity(0.75))
                                    .frame(width: 58, height: 58)
                                    .background(
                                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                                            .strokeBorder(Color.white.opacity(0.25), style: StrokeStyle(lineWidth: 1, dash: [4]))
                                    )
                                }
                                .padding(.top, 4)
                            }
                        }
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .fill(Color(red: 0.13, green: 0.15, blue: 0.20))
                )
            }
            if showMentionPicker {
                herdrMentionPickerOverlay
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }

            // Gemini 標誌性深色膠囊輸入列
            let isMaintenanceBusy = coordinator.isBrainMaintenanceBusy
            HStack(alignment: .bottom, spacing: 8) {
                // 左側 [ + ] 相簿選圖 / 附加檔案 / 帶入目前位置（改用 Button + confirmationDialog 避免在多行 TextField 取得焦點時 Menu 觸控失效）
                Button(action: {
                    haptic.impactOccurred()
                    isInputFocused = false
                    showAttachmentSheet = true
                }) {
                    Image(systemName: "plus")
                        .font(.system(size: 21, weight: .medium))
                        .foregroundColor(.white.opacity(0.88))
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(isMaintenanceBusy)
                .opacity(isMaintenanceBusy ? 0.4 : 1.0)
                .accessibilityLabel("附加圖片、檔案或目前位置")
                .confirmationDialog("附加內容", isPresented: $showAttachmentSheet, titleVisibility: .hidden) {
                    Button("從相簿選取圖片") {
                        showPhotoLibraryPicker = true
                    }
                    Button("附加檔案或文件") {
                        showFileImporter = true
                    }
                    Button("帶入目前位置") {
                        coordinator.attachCurrentLocation()
                    }
                    Button("搜尋對話紀錄") {
                        showSearchSheet = true
                    }
                    Button("取消", role: .cancel) {}
                }

                // 文字輸入框：「問問助理」
                TextField(
                    "",
                    text: $coordinator.textInput,
                    prompt: Text(
                        coordinator.isCompactingContext
                            ? "正在壓縮對話記憶，請稍候..."
                            : (coordinator.isRestartingBrain ? "大腦重開中，請稍候..." : "問問助理")
                    )
                    .foregroundColor(Color(white: 0.55)),
                    axis: .vertical
                )
                .font(.system(size: max(14.0, chatBaseFontSize)))
                .lineLimit(1...5)
                .foregroundColor(.white)
                .focused($isInputFocused)
                .disabled(isMaintenanceBusy)
                .opacity(isMaintenanceBusy ? 0.55 : 1.0)
                .padding(.vertical, 6)
                .frame(minHeight: 44, alignment: .center)
                .onChange(of: coordinator.textInput) { _, newValue in
                    if let (_, query) = activeMentionToken(in: newValue) {
                        mentionQuery = query
                        if !showMentionPicker {
                            showMentionPicker = true
                            refreshHerdrAgentsForMention()
                        }
                    } else if showMentionPicker {
                        showMentionPicker = false
                        mentionQuery = ""
                    }
                }

                // 右側按鈕區：📷 隨身眼睛拍照 + (有字或有圖時顯示 ↑ 送出 / 無字時顯示 ((|)) Live 連續對談)
                HStack(spacing: 6) {
                    // 📷 隨身眼睛快拍按鈕
                    Button(action: {
                        haptic.impactOccurred()
                        isInputFocused = false
                        showVisionCamera = true
                    }) {
                        Image(systemName: "camera.fill")
                            .font(.system(size: 19, weight: .medium))
                            .foregroundColor(.white.opacity(0.88))
                            .frame(minWidth: 44, minHeight: 44)
                    }
                    .disabled(isMaintenanceBusy)
                    .opacity(isMaintenanceBusy ? 0.4 : 1.0)
                    .accessibilityLabel("隨身眼睛拍照")
                    if coordinator.isProcessingOrSpeaking {
                        // 思考/工具執行/朗讀中：優先顯示紅色 ⏹️ 立即中止按鈕，並鎖定每次只能送一筆
                        Button(action: {
                            haptic.impactOccurred()
                            coordinator.cancelCurrentTurn()
                        }) {
                            Circle()
                                .fill(
                                    LinearGradient(
                                        colors: [Color(red: 0.95, green: 0.25, blue: 0.25), Color(red: 0.78, green: 0.14, blue: 0.18)],
                                        startPoint: .topLeading,
                                        endPoint: .bottomTrailing
                                    )
                                )
                                .frame(width: 44, height: 44)
                                .shadow(color: Color.red.opacity(0.45), radius: 8)
                                .overlay(
                                    Image(systemName: "stop.fill")
                                        .font(.system(size: 16, weight: .bold))
                                        .foregroundColor(.white)
                                )
                        }
                        .accessibilityLabel("停止進行中任務")
                    } else if !coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        || !coordinator.pendingImagesData.isEmpty
                        || coordinator.pendingImageData != nil
                        || !coordinator.pendingFiles.isEmpty
                        || discussingBacklogItem != nil
                        || discussingActionItem != nil
                        || discussingTaskItem != nil {
                        // 有文字或已附加照片時：顯示藍色 ↑ 送出按鈕（若輸入框含 @已知專案，自動夾帶專案路徑與派工討論標記送交主大腦）
                        Button(action: {
                            haptic.impactOccurred()
                            isInputFocused = false
                            if let quoted = quotedMessage {
                                let userText = coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines)
                                if let tid = quoted.turnId {
                                    let tag = "[引用對話 #\(tid)]"
                                    if !userText.contains(tag) {
                                        coordinator.textInput = userText.isEmpty ? tag : "\(tag) \(userText)"
                                    }
                                } else {
                                    let snippet = quoted.content
                                        .replacingOccurrences(of: "\n", with: " ")
                                        .trimmingCharacters(in: .whitespacesAndNewlines)
                                    let truncated = snippet.count > 160 ? String(snippet.prefix(160)) + "..." : snippet
                                    let roleLabel = quoted.role == .user ? "我先前提問" : "助理先前回覆"
                                    coordinator.textInput = "【引用\(roleLabel)：『\(truncated)』】\n\(userText)"
                                }
                                quotedMessage = nil
                            }
                            if let backlogItem = discussingBacklogItem {
                                let userText = coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines)
                                var headerParts = [
                                    "【討論 Backlog 提案｜ID: \(backlogItem.id)｜專案: @\(backlogItem.project)｜標題：\(backlogItem.title)】"
                                ]
                                if !backlogItem.context.isEmpty {
                                    headerParts.append("提案脈絡：\(backlogItem.context)")
                                }
                                headerParts.append("（目前進入 refining 討論收斂狀態，先與主人討論確認作法與細節，尚未派工）")
                                let header = headerParts.joined(separator: "\n")
                                coordinator.textInput = userText.isEmpty ? header : "\(header)\n\n\(userText)"
                                if backlogItem.status == "pending" {
                                    let targetId = backlogItem.id
                                    Task {
                                        if let res = await MacMiniAPIClient.shared.updateBacklogStatus(id: targetId, status: "refining") {
                                            await MainActor.run {
                                                if var snap = coordinator.quotaSnapshot {
                                                    snap.pendingBacklogCount = res.pendingCount
                                                    coordinator.quotaSnapshot = snap
                                                }
                                            }
                                        }
                                    }
                                }
                                discussingBacklogItem = nil
                            }
                            if let actionItem = discussingActionItem {
                                let userText = coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines)
                                let shortTag = actionItem.shortId.isEmpty ? actionItem.id : actionItem.shortId
                                let agentTag = actionItem.agent.isEmpty ? "" : "｜代理: @\(actionItem.agent)"
                                let header = "[引用派工 #\(shortTag)]（ID: \(actionItem.id)｜狀態: \(actionItem.displayStatusLabel)\(agentTag)｜標題：\(actionItem.displayTaskTitle)）"
                                coordinator.textInput = userText.isEmpty ? header : "\(header)\n\(userText)"
                                discussingActionItem = nil
                            }
                            if let taskItem = discussingTaskItem {
                                let userText = coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines)
                                let header = "[引用任務 #\(taskItem.task_id)]（名稱：\(taskItem.name)｜分類：\(taskItem.normalizedCategory)｜狀態：\(taskItem.status)）"
                                coordinator.textInput = userText.isEmpty ? header : "\(header)\n\(userText)"
                                discussingTaskItem = nil
                            }
                            let userText = coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines)
                            let mentionedProjects = matchedHerdrProjects(in: userText)
                            if !mentionedProjects.isEmpty {
                                let projLines = mentionedProjects.map { "@\($0.name)（目錄：\($0.cwd)）" }.joined(separator: "、")
                                let header = "【指定派工專案：\(projLines)｜主人透過 @ 指定此專案準備派工，請先與主人討論確認需求與驗收標準，待確認後再由主大腦透過 herdr_coordinator.py 派工】"
                                coordinator.textInput = userText.isEmpty ? header : "\(header)\n\(userText)"
                            }
                            coordinator.sendTextMessage()
                        }) {
                            Circle()
                                .fill(Color(red: 0.20, green: 0.45, blue: 0.95))
                                .frame(width: 44, height: 44)
                                .overlay(
                                    Image(systemName: "arrow.up")
                                        .font(.system(size: 18, weight: .bold))
                                        .foregroundColor(.white)
                                )
                        }
                        .disabled(isMaintenanceBusy)
                        .opacity(isMaintenanceBusy ? 0.45 : 1.0)
                        .accessibilityLabel("送出訊息")
                    } else {
                        // 無文字且無附件時：顯示 ((|)) Gemini Live 即時連續語音對談按鈕
                        Button(action: {
                            haptic.impactOccurred()
                            isInputFocused = false
                            withAnimation(.spring(response: 0.3, dampingFraction: 0.78)) {
                                coordinator.toggleLiveVoiceMode()
                            }
                        }) {
                            ZStack {
                                Circle()
                                    .fill(
                                        coordinator.isLiveMode
                                            ? LinearGradient(
                                                colors: [Color(red: 0.22, green: 0.52, blue: 1.0), Color(red: 0.10, green: 0.32, blue: 0.85)],
                                                startPoint: .topLeading,
                                                endPoint: .bottomTrailing
                                            )
                                            : LinearGradient(
                                                colors: [Color(red: 0.11, green: 0.21, blue: 0.44), Color(red: 0.09, green: 0.17, blue: 0.36)],
                                                startPoint: .topLeading,
                                                endPoint: .bottomTrailing
                                            )
                                    )
                                    .frame(width: 44, height: 44)
                                    .shadow(color: coordinator.isLiveMode ? Color.blue.opacity(0.55) : .clear, radius: 10)

                                GeminiLiveWaveformIcon(
                                    isActive: coordinator.isLiveMode,
                                    db: coordinator.currentDb
                                )
                            }
                        }
                        .disabled(isMaintenanceBusy)
                        .opacity(isMaintenanceBusy ? 0.45 : 1.0)
                        .accessibilityLabel("開啟或結束即時語音對談")
                    }
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .liquidGlass(
                in: RoundedRectangle(cornerRadius: 30, style: .continuous),
                tint: coordinator.isSingleDictationMode
                    ? Color.red.opacity(0.22)
                    : (coordinator.isLiveMode ? Color.blue.opacity(0.24) : nil)
            )
        }
        .animation(.easeOut(duration: 0.18), value: showMentionPicker)
    }

    // MARK: - @ 已知專案協作選單（僅選取已知專案並帶入 @專案名稱 文字，送交主大腦討論確認後派工）
    private var herdrMentionPickerOverlay: some View {
        let projectItems = filteredHerdrProjects
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Image(systemName: "folder.fill.badge.person.crop")
                    .font(.system(size: 11.5, weight: .bold))
                    .foregroundColor(.cyan)
                Text("選擇專案（帶入 @專案 與主大腦討論派工）")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(.white.opacity(0.88))
                Spacer()
                if isLoadingHerdrAgents {
                    ProgressView()
                        .scaleEffect(0.7)
                        .tint(.cyan)
                }
                Button(action: {
                    showMentionPicker = false
                }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundColor(.white.opacity(0.6))
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 12)
            .padding(.top, 9)

            if projectItems.isEmpty && !isLoadingHerdrAgents {
                Text(herdrProjects.isEmpty ? "目前 Workspace 沒有可用的已知專案" : "找不到符合「@\(mentionQuery)」的專案")
                    .font(.system(size: 12.5))
                    .foregroundColor(.white.opacity(0.55))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 12)
            } else {
                ScrollView(.vertical, showsIndicators: true) {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(projectItems) { project in
                            Button(action: {
                                haptic.impactOccurred()
                                applyProjectSpawnSelection(project)
                            }) {
                                HStack(spacing: 10) {
                                    Image(systemName: "folder.fill")
                                        .font(.system(size: 13))
                                        .foregroundColor(.cyan)
                                        .frame(width: 18)

                                    VStack(alignment: .leading, spacing: 1.5) {
                                        Text("@\(project.name)")
                                            .font(.system(size: 13.5, weight: .bold))
                                            .foregroundColor(.white)
                                        Text(project.hasAgentsMd ? "已知專案 · 含 AGENTS.md 規範" : "已知專案 · Workspace 目錄")
                                            .font(.system(size: 10.5))
                                            .foregroundColor(.white.opacity(0.58))
                                            .lineLimit(1)
                                    }

                                    Spacer()

                                    Text("討論派工")
                                        .font(.system(size: 10.5, weight: .bold))
                                        .foregroundColor(.cyan)
                                        .padding(.horizontal, 7)
                                        .padding(.vertical, 3)
                                        .background(Capsule().fill(Color.cyan.opacity(0.16)))
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 7)
                                .background(
                                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                                        .fill(Color.cyan.opacity(0.08))
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.bottom, 8)
                }
                .frame(minHeight: projectItems.count > 1 ? 260 : 54, idealHeight: min(CGFloat(projectItems.count) * 54 + 12, 380), maxHeight: 380)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color(red: 0.11, green: 0.14, blue: 0.21).opacity(0.97))
                .overlay(
                    RoundedRectangle(cornerRadius: 18, style: .continuous)
                        .stroke(Color.cyan.opacity(0.32), lineWidth: 1)
                )
                .shadow(color: .black.opacity(0.45), radius: 12, y: -4)
        )
    }

    private var filteredHerdrProjects: [HerdrProjectInfo] {
        let q = mentionQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return herdrProjects }
        return herdrProjects.filter {
            $0.name.lowercased().contains(q)
        }
    }

    private func matchedHerdrProjects(in text: String) -> [HerdrProjectInfo] {
        guard !herdrProjects.isEmpty else { return [] }
        let lower = text.lowercased()
        return herdrProjects.filter { proj in
            let token = "@\(proj.name.lowercased())"
            guard let range = lower.range(of: token) else { return false }
            let afterOk = range.upperBound == lower.endIndex
                || lower[range.upperBound].isWhitespace
                || lower[range.upperBound].isNewline
                || "，。、！？：；,.!?:;)）]" .contains(lower[range.upperBound])
            let beforeOk = range.lowerBound == lower.startIndex
                || lower[lower.index(before: range.lowerBound)].isWhitespace
                || lower[lower.index(before: range.lowerBound)].isNewline
            return beforeOk && afterOk
        }
    }

    private func activeMentionToken(in text: String) -> (Range<String.Index>, String)? {
        guard let atIdx = text.lastIndex(of: "@") else { return nil }
        if atIdx > text.startIndex {
            let prev = text[text.index(before: atIdx)]
            guard prev.isWhitespace || prev.isNewline else { return nil }
        }
        let afterAt = text.index(after: atIdx)
        let querySlice = text[afterAt...]
        if querySlice.contains(where: { $0.isWhitespace || $0.isNewline }) {
            return nil
        }
        return (atIdx..<text.endIndex, String(querySlice))
    }

    private func refreshHerdrAgentsForMention() {
        isLoadingHerdrAgents = true
        Task {
            let fetchedProjects = await MacMiniAPIClient.shared.fetchHerdrProjects()
            await MainActor.run {
                self.herdrProjects = fetchedProjects
                self.isLoadingHerdrAgents = false
            }
        }
    }

    private func applyProjectSpawnSelection(_ project: HerdrProjectInfo) {
        if let (range, _) = activeMentionToken(in: coordinator.textInput) {
            coordinator.textInput.replaceSubrange(range, with: "@\(project.name) ")
        } else {
            coordinator.textInput += "@\(project.name) "
        }
        showMentionPicker = false
        mentionQuery = ""
        isInputFocused = true
    }
    // MARK: - Gemini Live 浮動聲波狀態列 (支援點擊打斷、立即送出、暫停麥克風)
    private var liveVoiceFloatingBar: some View {
        HStack(spacing: 12) {
            // 動態聲波指示器
            HStack(spacing: 3) {
                ForEach(0..<4, id: \.self) { i in
                    Capsule()
                        .fill(liveStateColor)
                        .frame(width: 3.5, height: liveBarHeight(index: i))
                        .animation(.easeOut(duration: 0.12), value: coordinator.currentDb)
                }
            }
            .frame(width: 24, height: 22)

            // 狀態描述 (點擊可立即送出或打斷助理)
            Button(action: {
                haptic.impactOccurred()
                coordinator.handleLiveActionTap()
            }) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(liveStatusTitle)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundColor(.white)
                        .lineLimit(1)

                    Text(liveStatusSubtitle)
                        .font(.system(size: 11))
                        .foregroundColor(.white.opacity(0.65))
                        .lineLimit(1)
                }
            }
            .buttonStyle(.plain)

            Spacer()

            // 停頓自動送出圓環進度
            if coordinator.silenceProgress > 0.05 {
                ZStack {
                    Circle()
                        .stroke(Color.white.opacity(0.15), lineWidth: 3)
                        .frame(width: 24, height: 24)
                    Circle()
                        .trim(from: 0, to: CGFloat(coordinator.silenceProgress))
                        .stroke(Color.cyan, style: StrokeStyle(lineWidth: 3, lineCap: .round))
                        .frame(width: 24, height: 24)
                        .rotationEffect(.degrees(-90))
                }
            }

            // 暫停/恢復收音按鈕
            Button(action: {
                haptic.impactOccurred()
                coordinator.togglePause()
            }) {
                Image(systemName: coordinator.state == .paused ? "mic.slash.fill" : "pause.fill")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(coordinator.state == .paused ? .orange : .white.opacity(0.85))
                    .frame(width: 32, height: 32)
                    .background(Color.white.opacity(0.12))
                    .clipShape(Circle())
            }

            // 結束 Live 語音對談按鈕
            Button(action: {
                haptic.impactOccurred()
                withAnimation {
                    coordinator.stopSession()
                }
            }) {
                Image(systemName: "xmark")
                    .font(.system(size: 13, weight: .bold))
                    .foregroundColor(.white)
                    .frame(width: 32, height: 32)
                    .background(Color.red.opacity(0.75))
                    .clipShape(Circle())
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(
            Capsule()
                .fill(.ultraThinMaterial)
                .overlay(
                    Capsule()
                        .stroke(liveStateColor.opacity(0.45), lineWidth: 1)
                )
                .shadow(color: .black.opacity(0.35), radius: 8, x: 0, y: 3)
        )
    }

    private var liveStateColor: Color {
        switch coordinator.state {
        case .listening(let isSpeaking, _):
            return isSpeaking ? .green : .cyan
        case .transcribing, .thinkingAndStreaming:
            return .yellow
        case .speaking:
            return Color(red: 0.35, green: 0.65, blue: 1.0)
        case .paused, .idle:
            return .gray
        }
    }

    private var liveStatusTitle: String {
        switch coordinator.state {
        case .listening(let isSpeaking, _):
            return isSpeaking ? "正在聽您說話..." : "Live 連續聆聽中"
        case .transcribing:
            return "正在辨識語音..."
        case .thinkingAndStreaming(let tool):
            let cleanTool = tool?.replacingOccurrences(of: "⚙️ ", with: "").replacingOccurrences(of: "⚙️", with: "").trimmingCharacters(in: .whitespaces)
            return (cleanTool?.isEmpty == false) ? cleanTool! : "Gemini 思考處理中..."
        case .speaking:
            return "助理語音回答中"
        case .paused:
            return "麥克風已暫停"
        case .idle:
            return "點擊開始語音對談"
        }
    }

    private var liveStatusSubtitle: String {
        switch coordinator.state {
        case .listening(let isSpeaking, _):
            return isSpeaking ? "講完停頓自動送出｜點此立即送出" : "請直接開口，無需按住螢幕"
        case .transcribing, .thinkingAndStreaming:
            return "說「等一下」或點此即可立即中止思考"
        case .speaking:
            return "說「等一下」或點此即可立即打斷"
        case .paused:
            return "點擊恢復聆聽"
        default:
            return "免持連續對話模式"
        }
    }

    private func liveBarHeight(index: Int) -> CGFloat {
        let base: CGFloat = 6
        if case .listening(let isSpeaking, _) = coordinator.state, isSpeaking {
            let normalized = CGFloat(max(0, min(1, (coordinator.currentDb + 50) / 35)))
            let multipliers: [CGFloat] = [0.6, 1.0, 0.8, 0.5]
            return base + normalized * 14 * multipliers[index % 4]
        } else if case .speaking = coordinator.state {
            let heights: [CGFloat] = [10, 18, 14, 9]
            return heights[index % 4]
        }
        return base
    }

    // MARK: - 除錯診斷 HUD
    private var debugHUDView: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label("收音與連線診斷 (\(coordinator.serverStatusText))", systemImage: "wrench.and.screwdriver.fill")
                    .font(.caption)
                    .bold()
                    .foregroundColor(.cyan)
                Spacer()
                Button("重新檢測") {
                    coordinator.checkServerHealth()
                }
                .font(.caption2)
                .foregroundColor(.yellow)
            }

            HStack {
                Text("即時音量: \(String(format: "%.1f", coordinator.currentDb)) dB")
                Spacer()
                Text("底噪: \(String(format: "%.1f", coordinator.vad.ambientNoiseFloor)) dB")
                Spacer()
                Text("停頓設定: \(coordinator.pauseSeconds) 秒")
            }
            .font(.caption2)
            .foregroundColor(.secondary)
        }
        .padding(12)
        .background(Color(white: 0.1).opacity(0.9))
        .cornerRadius(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.cyan.opacity(0.3), lineWidth: 1))
    }

    // 圖片壓縮輔助（限制最長邊 1280px，JPEG 0.78 品質，兼顧清晰度與秒傳速度）
    static func compressImage(_ image: UIImage) -> Data? {
        let maxDim: CGFloat = 1280
        let size = image.size
        let ratio = min(maxDim / max(size.width, 1), maxDim / max(size.height, 1), 1.0)
        let targetSize = CGSize(width: size.width * ratio, height: size.height * ratio)

        let renderer = UIGraphicsImageRenderer(size: targetSize)
        let resized = renderer.image { _ in
            image.draw(in: CGRect(origin: .zero, size: targetSize))
        }
        return resized.jpegData(compressionQuality: 0.78)
    }

    // 高效能 ImageIO 直接縮圖壓縮（不解碼完整高畫素 Bitmap，大幅降低記憶體與延遲）
    nonisolated static func compressImageData(_ rawData: Data, maxDim: Int = 1280, quality: CGFloat = 0.78) -> Data? {
        let sourceOptions = [kCGImageSourceShouldCache: false] as CFDictionary
        if let source = CGImageSourceCreateWithData(rawData as CFData, sourceOptions) {
            let thumbOptions: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceShouldCacheImmediately: false,
                kCGImageSourceThumbnailMaxPixelSize: maxDim
            ]
            if let cgImage = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbOptions as CFDictionary) {
                return UIImage(cgImage: cgImage).jpegData(compressionQuality: quality)
            }
        }
        return nil
    }
}

// MARK: - 相機拍照 UIImagePickerController 封裝
struct CameraImagePicker: UIViewControllerRepresentable {
    var onImagePicked: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = UIImagePickerController.isSourceTypeAvailable(.camera) ? .camera : .photoLibrary
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    final class Coordinator: NSObject, UINavigationControllerDelegate, UIImagePickerControllerDelegate {
        let parent: CameraImagePicker
        init(_ parent: CameraImagePicker) {
            self.parent = parent
        }

        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey : Any]) {
            if let img = info[.originalImage] as? UIImage {
                parent.onImagePicked(img)
            }
            parent.dismiss()
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) {
            parent.dismiss()
        }
    }
}

// MARK: - 右下角 ((|)) 聲波圖示
struct GeminiLiveWaveformIcon: View {
    let isActive: Bool
    let db: Float

    var body: some View {
        HStack(spacing: 3.2) {
            Capsule()
                .fill(Color.white)
                .frame(width: 2.6, height: isActive ? barHeight(0.55) : 9)
            Capsule()
                .fill(Color.white)
                .frame(width: 2.6, height: isActive ? barHeight(1.0) : 17)
            Capsule()
                .fill(Color.white)
                .frame(width: 2.6, height: isActive ? barHeight(0.7) : 12)
        }
        .animation(.easeOut(duration: 0.12), value: db)
    }

    private func barHeight(_ factor: CGFloat) -> CGFloat {
        let level = CGFloat(max(0.15, min(1.0, (db + 52) / 36)))
        return 7 + level * 13 * factor
    }
}

// MARK: - Gemini 風格對話訊息列
private enum GalleryPhotoSource: Identifiable, Equatable {
    case data(Data, id: String)
    case url(URL)

    var id: String {
        switch self {
        case .data(_, let id): return "data_\(id)"
        case .url(let url): return "url_\(url.absoluteString)"
        }
    }
}

private struct PreviewPhotoItem: Identifiable {
    let id = UUID()
    let photos: [GalleryPhotoSource]
    let initialIndex: Int
}

private final class PhotoAlbumSaver: NSObject {
    static let shared = PhotoAlbumSaver()
    private var completions: [UnsafeMutableRawPointer: (Bool, String) -> Void] = [:]

    func save(_ source: GalleryPhotoSource, completion: @escaping @MainActor (Bool, String) -> Void) {
        Task {
            let imageData: Data?
            switch source {
            case .data(let data, _):
                imageData = data
            case .url(let url):
                imageData = try? await URLSession.shared.data(from: url).0
            }
            guard let data = imageData, let uiImage = UIImage(data: data) else {
                await completion(false, "無法取得圖片資料")
                return
            }
            await MainActor.run {
                let box = Unmanaged.passRetained(NSObject()).toOpaque()
                self.completions[box] = { ok, msg in
                    Task { @MainActor in completion(ok, msg) }
                }
                UIImageWriteToSavedPhotosAlbum(
                    uiImage,
                    self,
                    #selector(self.image(_:didFinishSavingWithError:contextInfo:)),
                    box
                )
            }
        }
    }

    @objc private func image(_ image: UIImage, didFinishSavingWithError error: Error?, contextInfo: UnsafeMutableRawPointer?) {
        guard let ptr = contextInfo else { return }
        Unmanaged<NSObject>.fromOpaque(ptr).release()
        let cb = completions.removeValue(forKey: ptr)
        if let err = error {
            cb?(false, "儲存失敗：\(err.localizedDescription)")
        } else {
            cb?(true, "已儲存至相簿")
        }
    }
}

private struct ZoomableGalleryPhotoPage: View {
    let source: GalleryPhotoSource
    let dragOffset: CGFloat
    @Binding var currentScale: CGFloat

    var body: some View {
        Group {
            switch source {
            case .data(let data, _):
                if let uiImg = UIImage(data: data) {
                    styledImage(Image(uiImage: uiImg))
                }
            case .url(let url):
                AsyncImage(url: url) { phase in
                    switch phase {
                    case .success(let image):
                        styledImage(image)
                    case .failure:
                        VStack(spacing: 10) {
                            Image(systemName: "photo.badge.exclamationmark")
                                .font(.system(size: 36))
                                .foregroundColor(.white.opacity(0.6))
                            Text("圖片載入失敗")
                                .font(.footnote)
                                .foregroundColor(.white.opacity(0.6))
                        }
                    case .empty:
                        ProgressView()
                            .tint(.white)
                            .scaleEffect(1.2)
                    @unknown default:
                        EmptyView()
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    @ViewBuilder
    private func styledImage(_ image: Image) -> some View {
        image
            .resizable()
            .scaledToFit()
            .scaleEffect(currentScale * max(0.85, 1.0 - dragOffset / 1200.0))
            .offset(y: dragOffset)
            .gesture(
                MagnificationGesture()
                    .onChanged { val in
                        currentScale = max(1.0, min(val, 4.0))
                    }
                    .onEnded { _ in
                        if currentScale < 1.1 {
                            withAnimation(.spring()) { currentScale = 1.0 }
                        }
                    }
            )
            .onTapGesture(count: 2) {
                withAnimation(.spring()) {
                    currentScale = currentScale > 1.2 ? 1.0 : 2.2
                }
            }
    }
}

private struct FullScreenPhotoViewer: View {
    let photos: [GalleryPhotoSource]
    let initialIndex: Int
    @Environment(\.dismiss) private var dismiss
    @State private var currentIndex: Int = 0
    @State private var scale: CGFloat = 1.0
    @State private var dragOffset: CGFloat = 0
    @State private var saveFeedback: String? = nil
    @State private var isSaving: Bool = false

    init(photos: [GalleryPhotoSource], initialIndex: Int = 0) {
        self.photos = photos
        self.initialIndex = max(0, min(initialIndex, max(0, photos.count - 1)))
        self._currentIndex = State(initialValue: self.initialIndex)
    }

    private func saveCurrentPhoto() {
        guard !isSaving, photos.indices.contains(currentIndex) else { return }
        isSaving = true
        PhotoAlbumSaver.shared.save(photos[currentIndex]) { _, message in
            isSaving = false
            withAnimation(.easeInOut(duration: 0.2)) {
                saveFeedback = message
            }
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                withAnimation(.easeInOut(duration: 0.2)) {
                    if saveFeedback == message { saveFeedback = nil }
                }
            }
        }
    }

    var body: some View {
        ZStack(alignment: .top) {
            Color.black
                .opacity(max(0.15, 1.0 - Double(dragOffset / 380.0)))
                .ignoresSafeArea()

            TabView(selection: $currentIndex) {
                ForEach(Array(photos.enumerated()), id: \.offset) { idx, src in
                    ZoomableGalleryPhotoPage(
                        source: src,
                        dragOffset: dragOffset,
                        currentScale: $scale
                    )
                    .contextMenu {
                        Button {
                            saveCurrentPhoto()
                        } label: {
                            Label("儲存到相簿", systemImage: "square.and.arrow.down")
                        }
                    }
                    .tag(idx)
                }
            }
            .tabViewStyle(.page(indexDisplayMode: .never))
            .onChange(of: currentIndex) {
                scale = 1.0
            }
            .simultaneousGesture(
                DragGesture(minimumDistance: 18)
                    .onChanged { value in
                        guard scale <= 1.05 else { return }
                        if value.translation.height > 0 && abs(value.translation.height) > abs(value.translation.width) {
                            dragOffset = value.translation.height
                        }
                    }
                    .onEnded { value in
                        guard scale <= 1.05 else {
                            dragOffset = 0
                            return
                        }
                        if value.translation.height > 110 || value.predictedEndTranslation.height > 220 {
                            dismiss()
                        } else {
                            withAnimation(.spring(response: 0.3, dampingFraction: 0.8)) {
                                dragOffset = 0
                            }
                        }
                    }
            )

            HStack(spacing: 12) {
                if photos.count > 1 {
                    Text("\(currentIndex + 1) / \(photos.count)")
                        .font(.system(size: 13, weight: .semibold, design: .monospaced))
                        .foregroundColor(.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(Capsule().fill(Color.black.opacity(0.55)))
                }
                Spacer()
                Button(action: { saveCurrentPhoto() }) {
                    Group {
                        if isSaving {
                            ProgressView().tint(.white)
                        } else {
                            Image(systemName: "arrow.down.circle.fill")
                                .font(.system(size: 30))
                                .foregroundColor(.white.opacity(0.85))
                        }
                    }
                    .frame(width: 32, height: 32)
                }
                .disabled(isSaving)

                Button(action: { dismiss() }) {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 30))
                        .foregroundColor(.white.opacity(0.85))
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 16)
            .opacity(dragOffset > 20 ? 0.4 : 1.0)

            if let msg = saveFeedback {
                VStack {
                    Spacer()
                    Text(msg)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundColor(.white)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 10)
                        .background(Capsule().fill(Color.black.opacity(0.78)))
                        .padding(.bottom, 42)
                }
                .transition(.opacity)
            }
        }
        .presentationBackground(.clear)
    }
}

struct GeminiMessageRow: View {
    let message: ChatMessage
    let isCurrentlySpeaking: Bool
    let onTapSpeak: () -> Void
    var onTapQuickReply: ((String) -> Void)? = nil
    var onTapSelectText: (() -> Void)? = nil
    var onOpenBrowserTakeover: ((BrowserSessionInfo) -> Void)? = nil

    @State private var isThoughtExpanded: Bool = false
    @State private var isToolsExpanded: Bool = false
    @State private var isReportExpandedOverride: Bool? = nil
    @State private var isLongContentExpanded: Bool = false
    @State private var previewPhoto: PreviewPhotoItem? = nil
    @AppStorage("chatBaseFontSize") private var chatBaseFontSize: Double = 15.0

    private var isBackgroundReportError: Bool {
        guard message.isBackgroundReport else { return false }
        if let status = message.metadata?.task_status?.lowercased() {
            return status == "error" || status == "failed"
        }
        if let code = message.metadata?.exit_code {
            return code != 0
        }
        // 舊紀錄尚未帶入結構化狀態碼時，一律視為正常（藍色預設收合）
        return false
    }

    private var isBackgroundReportExpanded: Bool {
        isReportExpandedOverride ?? (message.isProactiveReport || isBackgroundReportError)
    }

    private func cleanReportTitle(_ raw: String) -> String {
        raw
            .replacingOccurrences(of: "**", with: "")
            .trimmingCharacters(in: CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "*")))
    }

    private var backgroundReportTitle: String {
        if let metaName = message.metadata?.task_name {
            let cleaned = cleanReportTitle(metaName)
            if !cleaned.isEmpty { return cleaned }
        }
        if message.isMemoryDistill {
            return "每日記憶沉澱"
        }
        let text = message.content
        if let start = text.range(of: "「"), let end = text[start.upperBound...].range(of: "」") {
            let name = cleanReportTitle(String(text[start.upperBound..<end.lowerBound]))
            if !name.isEmpty { return name }
        }
        if text.contains("CI 監控") {
            return "CI 監控"
        }
        if message.isProactiveReport {
            return "任務完工彙報"
        }
        let firstLine = cleanReportTitle(text.components(separatedBy: .newlines).first ?? "")
        if !firstLine.isEmpty {
            return firstLine
        }
        return "背景任務"
    }

    private var reportBadgeIcon: String {
        if message.isMemoryDistill { return "brain.head.profile" }
        if message.isProactiveReport { return "megaphone.fill" }
        return isBackgroundReportError ? "exclamationmark.triangle.fill" : "bell.badge.fill"
    }

    private var reportBadgeLabel: String {
        if message.isMemoryDistill { return "記憶沉澱" }
        if message.isProactiveReport { return "主動彙報" }
        return "背景回報"
    }

    private var reportBadgeForeground: Color {
        if message.isMemoryDistill { return Color(red: 0.80, green: 0.64, blue: 1.0) }
        if message.isProactiveReport { return Color(red: 0.42, green: 0.90, blue: 0.76) }
        return isBackgroundReportError ? Color(red: 1.0, green: 0.56, blue: 0.58) : Color(red: 0.48, green: 0.80, blue: 1.0)
    }

    private var reportBadgeBackground: Color {
        if message.isMemoryDistill { return Color.purple.opacity(0.22) }
        if message.isProactiveReport { return Color.teal.opacity(0.22) }
        return isBackgroundReportError ? Color.red.opacity(0.22) : Color.blue.opacity(0.18)
    }

    private var reportBadgeStroke: Color {
        if message.isMemoryDistill { return Color.purple.opacity(0.46) }
        if message.isProactiveReport { return Color.teal.opacity(0.46) }
        return isBackgroundReportError ? Color.red.opacity(0.45) : Color.blue.opacity(0.36)
    }

    private var reportCardFill: Color {
        if message.isMemoryDistill { return Color(red: 0.16, green: 0.11, blue: 0.25).opacity(0.88) }
        if message.isProactiveReport { return Color(red: 0.08, green: 0.19, blue: 0.18).opacity(0.88) }
        return isBackgroundReportError
            ? Color(red: 0.30, green: 0.10, blue: 0.13).opacity(0.88)
            : Color(red: 0.09, green: 0.14, blue: 0.22).opacity(0.88)
    }

    private var reportCardStroke: Color {
        if message.isMemoryDistill { return Color.purple.opacity(0.38) }
        if message.isProactiveReport { return Color.teal.opacity(0.38) }
        return isBackgroundReportError
            ? Color(red: 0.95, green: 0.42, blue: 0.46).opacity(0.45)
            : Color.blue.opacity(0.28)
    }

    private var isUser: Bool {
        message.role == .user
    }

    private var hasThoughts: Bool {
        !message.thoughtProcess.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var bubbleTimestampText: String {
        if message.role == .assistant && (message.status == .streaming || message.status == .sending) {
            return "進行中"
        }
        let cal = Calendar.current
        let timeStr = message.timestamp.formatted(date: .omitted, time: .shortened)
        if cal.isDateInToday(message.timestamp) {
            return "今天 \(timeStr)"
        } else if cal.isDateInYesterday(message.timestamp) {
            return "昨天 \(timeStr)"
        } else {
            let dateStr = message.timestamp.formatted(.dateTime.month(.defaultDigits).day(.defaultDigits))
            return "\(dateStr) \(timeStr)"
        }
    }

    var body: some View {
        if isUser {
            // 使用者訊息：右側深灰藍圓角氣泡（含附加照片縮圖）
            HStack {
                Spacer(minLength: 52)
                VStack(alignment: .trailing, spacing: 8) {
                    if let multi = message.attachedImagesData, multi.count > 1 {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(multi.indices, id: \.self) { idx in
                                    if let uiImg = UIImage(data: multi[idx]) {
                                        Image(uiImage: uiImg)
                                            .resizable()
                                            .scaledToFill()
                                            .frame(width: 110, height: 110)
                                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                                            .onTapGesture {
                                                let sources = multi.enumerated().map { GalleryPhotoSource.data($0.element, id: "\(message.id.uuidString)_\($0.offset)") }
                                                previewPhoto = PreviewPhotoItem(photos: sources, initialIndex: idx)
                                            }
                                    }
                                }
                            }
                        }
                        .frame(maxWidth: 240)
                    } else if let imgData = message.attachedImageData, let uiImg = UIImage(data: imgData) {
                        Image(uiImage: uiImg)
                            .resizable()
                            .scaledToFill()
                            .frame(maxWidth: 200, maxHeight: 200)
                            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                            .onTapGesture {
                                previewPhoto = PreviewPhotoItem(
                                    photos: [.data(imgData, id: message.id.uuidString)],
                                    initialIndex: 0
                                )
                            }
                    }

                    if let fileNames = message.attachedFileNames, !fileNames.isEmpty {
                        VStack(alignment: .trailing, spacing: 6) {
                            ForEach(fileNames, id: \.self) { name in
                                HStack(spacing: 8) {
                                    Image(systemName: name.lowercased().hasSuffix(".pdf") ? "doc.richtext.fill" : "doc.fill")
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundColor(Color(red: 0.45, green: 0.72, blue: 1.0))
                                    Text(name)
                                        .font(.system(size: 13, weight: .medium))
                                        .foregroundColor(.white.opacity(0.92))
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 8)
                                .liquidGlass(
                                    in: RoundedRectangle(cornerRadius: 14, style: .continuous),
                                    tint: Color.blue.opacity(0.18),
                                    interactive: false
                                )
                            }
                        }
                    }

                    Text(message.content)
                        .font(.system(size: chatBaseFontSize))
                        .foregroundColor(.white)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 11)
                        .liquidGlass(
                            in: RoundedRectangle(cornerRadius: 20, style: .continuous),
                            tint: Color.blue.opacity(0.24),
                            interactive: false
                        )
                        .textSelection(.enabled)

                    HStack(spacing: 5) {
                        if let tid = message.turnId {
                            Text("#\(tid)")
                                .font(.caption2.monospacedDigit())
                                .foregroundColor(Color(white: 0.44))
                        }
                        Text(bubbleTimestampText)
                            .font(.caption2)
                            .foregroundColor(Color(white: 0.48))
                    }
                    .padding(.trailing, 4)
                }
            }
            .fullScreenCover(item: $previewPhoto) { item in
                FullScreenPhotoViewer(photos: item.photos, initialIndex: item.initialIndex)
            }
        } else {
            // 助理回覆：左側 Gemini 四色星芒標頭 + 乾淨無框全寬文字與工具膠囊
            VStack(alignment: .leading, spacing: 10) {
                if message.isReportCard {
                    Button(action: {
                        withAnimation(.easeInOut(duration: 0.2)) {
                            isReportExpandedOverride = !isBackgroundReportExpanded
                        }
                    }) {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 8) {
                                GeminiSparkleIcon(
                                    size: 22,
                                    isAnimating: message.status == .streaming || isCurrentlySpeaking
                                )

                                HStack(spacing: 4) {
                                    Image(systemName: reportBadgeIcon)
                                        .font(.system(size: 10.5, weight: .semibold))
                                    Text(reportBadgeLabel)
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .lineLimit(1)
                                }
                                .fixedSize(horizontal: true, vertical: false)
                                .foregroundColor(reportBadgeForeground)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(reportBadgeBackground)
                                .overlay(
                                    Capsule().stroke(reportBadgeStroke, lineWidth: 0.8)
                                )
                                .clipShape(Capsule())

                                Spacer(minLength: 4)

                                if message.role == .assistant && (message.status == .streaming || message.status == .sending) {
                                    HStack(spacing: 4) {
                                        ProgressView()
                                            .controlSize(.mini)
                                            .tint(.cyan)
                                        Text("進行中")
                                            .font(.caption2.weight(.semibold))
                                    }
                                    .foregroundColor(.cyan)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(Color.cyan.opacity(0.14))
                                    .overlay(Capsule().stroke(Color.cyan.opacity(0.32), lineWidth: 0.8))
                                    .clipShape(Capsule())
                                } else {
                                    HStack(spacing: 5) {
                                        if message.isUnread {
                                            Circle()
                                                .fill(Color.cyan)
                                                .frame(width: 6, height: 6)
                                                .shadow(color: .cyan.opacity(0.8), radius: 3)
                                        }
                                        if let tid = message.turnId {
                                            Text("#\(tid)")
                                                .font(.caption2.monospacedDigit())
                                                .foregroundColor(Color(white: 0.44))
                                        }
                                        Text(bubbleTimestampText)
                                            .font(.caption2)
                                            .foregroundColor(message.isUnread ? .cyan.opacity(0.9) : Color(white: 0.48))
                                    }
                                }

                                Image(systemName: "chevron.down")
                                    .font(.system(size: 10.5, weight: .bold))
                                    .foregroundColor(Color(white: 0.65))
                                    .rotationEffect(.degrees(isBackgroundReportExpanded ? 180 : 0))
                            }

                            Text(backgroundReportTitle)
                                .font(.system(size: 13.5, weight: .semibold))
                                .foregroundColor(.white.opacity(0.92))
                                .multilineTextAlignment(.leading)
                                .lineLimit(2)
                                .truncationMode(.tail)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                } else {
                    HStack(spacing: 10) {
                        GeminiSparkleIcon(
                            size: 22,
                            isAnimating: message.status == .streaming || isCurrentlySpeaking
                        )

                        if message.status == .streaming && message.content.isEmpty && message.toolHistory.isEmpty && !hasThoughts {
                            Text("正在思考...")
                                .font(.system(size: 14, weight: .medium))
                                .foregroundColor(.secondary)
                        } else if isCurrentlySpeaking {
                            HStack(spacing: 4) {
                                Image(systemName: "speaker.wave.2.fill")
                                    .font(.system(size: 12))
                                Text("朗讀中")
                                    .font(.system(size: 12, weight: .medium))
                            }
                            .foregroundColor(.cyan)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Color.cyan.opacity(0.15))
                            .clipShape(Capsule())
                        }

                        Spacer()

                        if message.role == .assistant && (message.status == .streaming || message.status == .sending) {
                            HStack(spacing: 4) {
                                ProgressView()
                                    .controlSize(.mini)
                                    .tint(.cyan)
                                Text("進行中")
                                    .font(.caption2.weight(.semibold))
                            }
                            .foregroundColor(.cyan)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Color.cyan.opacity(0.14))
                            .overlay(Capsule().stroke(Color.cyan.opacity(0.32), lineWidth: 0.8))
                            .clipShape(Capsule())
                        } else {
                            HStack(spacing: 5) {
                                if message.isUnread {
                                    Circle()
                                        .fill(Color.cyan)
                                        .frame(width: 6, height: 6)
                                        .shadow(color: .cyan.opacity(0.8), radius: 3)
                                }
                                if let tid = message.turnId {
                                    Text("#\(tid)")
                                        .font(.caption2.monospacedDigit())
                                        .foregroundColor(Color(white: 0.44))
                                }
                                Text(bubbleTimestampText)
                                    .font(.caption2)
                                    .foregroundColor(message.isUnread ? .cyan.opacity(0.9) : Color(white: 0.48))
                            }
                        }
                        if !message.content.isEmpty {
                            Button(action: onTapSpeak) {
                                Image(systemName: isCurrentlySpeaking ? "stop.circle.fill" : "speaker.wave.2")
                                    .font(.system(size: 15))
                                    .foregroundColor(isCurrentlySpeaking ? .cyan : .secondary)
                                    .padding(6)
                            }
                        }
                    }
                }

                // 1. 工具呼叫軌跡（預設摺疊僅顯示最新一筆，點擊可展開完整步驟）
                if !message.toolHistory.isEmpty {
                    let rawTool = message.toolHistory.last ?? ""
                    let latestTool = rawTool.replacingOccurrences(of: "⚙️ ", with: "").replacingOccurrences(of: "⚙️", with: "").trimmingCharacters(in: .whitespaces)
                    let extraCount = max(0, message.toolHistory.count - 1)
                    VStack(alignment: .leading, spacing: 6) {
                        Button(action: {
                            withAnimation(.spring(response: 0.25, dampingFraction: 0.8)) {
                                isToolsExpanded.toggle()
                            }
                        }) {
                            HStack(spacing: 6) {
                                Image(systemName: "terminal.fill")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundColor(.cyan.opacity(0.9))
                                Text(latestTool)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundColor(Color(white: 0.85))
                                    .lineLimit(1)
                                if extraCount > 0 {
                                    Text("(\(message.toolHistory.count))")
                                        .font(.system(size: 11, weight: .semibold, design: .rounded))
                                        .foregroundColor(.secondary)
                                }
                                Image(systemName: isToolsExpanded ? "chevron.up" : "chevron.down")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundColor(.secondary)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(.ultraThinMaterial)
                            .overlay(
                                Capsule().stroke(Color.white.opacity(0.16), lineWidth: 0.8)
                            )
                            .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)

                        if isToolsExpanded {
                            toolHistoryExpandedList
                        }
                    }
                }

                // 2. 大腦思考推導過程（預設摺疊，點擊可展開）
                if hasThoughts {
                    let isActivelyThinking = (message.status == .streaming && message.content.isEmpty)
                    VStack(alignment: .leading, spacing: 6) {
                        Button(action: {
                            withAnimation(.spring(response: 0.25, dampingFraction: 0.8)) {
                                isThoughtExpanded.toggle()
                            }
                        }) {
                            HStack(spacing: 6) {
                                Image(systemName: "brain.head.profile")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundColor(.purple.opacity(0.9))
                                Text(isActivelyThinking ? "大腦正在推導思考..." : "檢視思考推導過程")
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundColor(Color(white: 0.78))
                                Image(systemName: isThoughtExpanded ? "chevron.up" : "chevron.down")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundColor(.secondary)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Color.purple.opacity(0.12))
                            .overlay(
                                Capsule().stroke(Color.purple.opacity(0.28), lineWidth: 0.8)
                            )
                            .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)

                        if isThoughtExpanded {
                            Text(message.thoughtProcess.trimmingCharacters(in: .whitespacesAndNewlines))
                                .font(.system(size: 13))
                                .foregroundColor(Color(white: 0.68))
                                .textSelection(.enabled)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .fill(Color.white.opacity(0.04))
                                        .overlay(
                                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                                .stroke(Color.white.opacity(0.08), lineWidth: 0.8)
                                        )
                                )
                        }
                    }
                }

                let bodyExtracted = MarkdownMessageView.extractBodyImages(from: message.content)
                let cleanedBodyContent = bodyExtracted.cleanedText

                // 助理回覆正文（背景回報預設摺疊，異常時預設展開；超過 20 行預設摺疊並提供一鍵展開）
                if !message.isReportCard || isBackgroundReportExpanded {
                    if !cleanedBodyContent.isEmpty {
                        let contentLines = cleanedBodyContent.components(separatedBy: .newlines)
                        let isCollapsibleLongText = message.status != .streaming && contentLines.count > 20
                        let displayContent = (isCollapsibleLongText && !isLongContentExpanded)
                            ? contentLines.prefix(20).joined(separator: "\n")
                            : cleanedBodyContent

                        MarkdownMessageView(content: displayContent)
                            .textSelection(.enabled)

                        if isCollapsibleLongText {
                            Button(action: {
                                withAnimation(.easeInOut(duration: 0.2)) {
                                    isLongContentExpanded.toggle()
                                }
                            }) {
                                HStack(spacing: 6) {
                                    Text(isLongContentExpanded ? "收合內容" : "展開全文（共 \(contentLines.count) 行）")
                                        .font(.system(size: 12.5, weight: .semibold))
                                    Image(systemName: isLongContentExpanded ? "chevron.up" : "chevron.down")
                                        .font(.system(size: 10.5, weight: .bold))
                                }
                                .foregroundColor(.cyan)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                .background(Color.cyan.opacity(0.12))
                                .overlay(
                                    Capsule().stroke(Color.cyan.opacity(0.32), lineWidth: 0.9)
                                )
                                .clipShape(Capsule())
                            }
                            .buttonStyle(.plain)
                            .padding(.top, 2)
                        }
                    }
                }

                // 反問確認時自動生成的一鍵快速回覆膠囊 (Quick-Reply Chips)
                if !message.quickReplies.isEmpty, let onSelect = onTapQuickReply {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(message.quickReplies, id: \.self) { opt in
                                Button(action: {
                                    onSelect(opt)
                                }) {
                                    HStack(spacing: 5) {
                                        Image(systemName: "sparkles")
                                            .font(.system(size: 11, weight: .bold))
                                            .foregroundColor(.cyan)
                                        Text(opt)
                                            .font(.system(size: 13.5, weight: .semibold))
                                            .foregroundColor(.white)
                                    }
                                    .padding(.horizontal, 13)
                                    .padding(.vertical, 8)
                                    .background(
                                        Capsule()
                                            .fill(Color(red: 0.12, green: 0.22, blue: 0.38))
                                            .overlay(
                                                Capsule()
                                                    .stroke(Color.cyan.opacity(0.45), lineWidth: 1)
                                            )
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.top, 2)
                    }
                }

                // 助理附帶圖片（合併 metadata image_urls 與正文抽離圖片並去重，支援單張與多張橫向滑動，點擊全螢幕左右滑動瀏覽）
                let assistantUrls: [URL] = {
                    var urls = message.assistantImageUrls
                    var seen = Set(urls.map(\.absoluteString))
                    for raw in bodyExtracted.imageURLStrings {
                        if let resolved = ChatMessage.resolveImageURL(raw), !seen.contains(resolved.absoluteString) {
                            seen.insert(resolved.absoluteString)
                            urls.append(resolved)
                        }
                    }
                    return urls
                }()
                if assistantUrls.count == 1, let singleUrl = assistantUrls.first {
                    AsyncImage(url: singleUrl) { phase in
                        switch phase {
                        case .success(let image):
                            image
                                .resizable()
                                .scaledToFill()
                                .frame(maxWidth: 260, maxHeight: 220)
                                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                                .onTapGesture {
                                    previewPhoto = PreviewPhotoItem(photos: [.url(singleUrl)], initialIndex: 0)
                                }
                                .contextMenu {
                                    Button {
                                        PhotoAlbumSaver.shared.save(.url(singleUrl)) { _, _ in }
                                    } label: {
                                        Label("儲存圖片到相簿", systemImage: "square.and.arrow.down")
                                    }
                                }
                        case .failure:
                            HStack(spacing: 6) {
                                Image(systemName: "photo.badge.exclamationmark")
                                Text("圖片載入失敗")
                            }
                            .font(.caption)
                            .foregroundColor(.secondary)
                            .padding(12)
                            .background(RoundedRectangle(cornerRadius: 12).fill(Color.white.opacity(0.06)))
                        case .empty:
                            RoundedRectangle(cornerRadius: 16, style: .continuous)
                                .fill(Color.white.opacity(0.06))
                                .frame(width: 220, height: 160)
                                .overlay(ProgressView().tint(.white))
                        @unknown default:
                            EmptyView()
                        }
                    }
                    .padding(.top, 4)
                } else if assistantUrls.count > 1 {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 10) {
                            ForEach(Array(assistantUrls.enumerated()), id: \.offset) { idx, imgUrl in
                                AsyncImage(url: imgUrl) { phase in
                                    switch phase {
                                    case .success(let image):
                                        image
                                            .resizable()
                                            .scaledToFill()
                                            .frame(width: 136, height: 136)
                                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                                            .onTapGesture {
                                                let sources = assistantUrls.map { GalleryPhotoSource.url($0) }
                                                previewPhoto = PreviewPhotoItem(photos: sources, initialIndex: idx)
                                            }
                                            .contextMenu {
                                                Button {
                                                    PhotoAlbumSaver.shared.save(.url(imgUrl)) { _, _ in }
                                                } label: {
                                                    Label("儲存圖片到相簿", systemImage: "square.and.arrow.down")
                                                }
                                            }
                                    case .failure:
                                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                                            .fill(Color.white.opacity(0.06))
                                            .frame(width: 136, height: 136)
                                            .overlay(
                                                Image(systemName: "photo.badge.exclamationmark")
                                                    .foregroundColor(.secondary)
                                            )
                                    case .empty:
                                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                                            .fill(Color.white.opacity(0.06))
                                            .frame(width: 136, height: 136)
                                            .overlay(ProgressView().tint(.white))
                                    @unknown default:
                                        EmptyView()
                                    }
                                }
                            }
                        }
                    }
                    .padding(.top, 4)
                }
                if let browserSession = message.metadata?.browser_session {
                    LiveBrowserSessionCard(session: browserSession) { selected in
                        onOpenBrowserTakeover?(selected)
                    }
                    .padding(.top, 4)
                }


                // HTML 報告連結（若有）
                if let widgetHtml = message.widgetHtml {
                    HTMLWidgetView(html: widgetHtml)
                        .padding(.top, 4)
                }

                if let reportUrl = message.reportUrl, let url = URL(string: reportUrl) {
                    Link(destination: url) {
                        HStack(spacing: 6) {
                            Image(systemName: "safari.fill")
                            Text("開啟專屬報告")
                                .font(.footnote)
                                .bold()
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(Color.blue.opacity(0.2))
                        .foregroundColor(.cyan)
                        .cornerRadius(10)
                    }
                }

                // 單輪模型與花費 Metadata（已完成且有紀錄時顯示）
                if message.status == .completed,
                   let metaText = message.metadata?.summaryText,
                   !metaText.isEmpty {
                    Text(metaText)
                        .font(.caption2)
                        .foregroundColor(Color(white: 0.48))
                        .padding(.top, 2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, message.isReportCard ? 14 : 0)
            .padding(.vertical, message.isReportCard ? 12 : 0)
            .background(
                Group {
                    if message.isReportCard {
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .fill(reportCardFill)
                    }
                }
            )
            .overlay(
                Group {
                    if message.isReportCard {
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .stroke(message.isUnread ? Color.cyan.opacity(0.55) : reportCardStroke, lineWidth: message.isUnread ? 1.2 : 1)
                    }
                }
            )
            .fullScreenCover(item: $previewPhoto) { item in
                FullScreenPhotoViewer(photos: item.photos, initialIndex: item.initialIndex)
            }
        }
    }

    @ViewBuilder
    private var toolHistoryExpandedList: some View {
        let indexedTools: [(Int, String)] = Array(message.toolHistory.enumerated())
        VStack(alignment: .leading, spacing: 4) {
            ForEach(indexedTools, id: \.0) { idx, tool in
                HStack(spacing: 6) {
                    Text("\(idx + 1).")
                        .font(.system(size: 11, weight: .semibold, design: .rounded))
                        .foregroundColor(.secondary)
                    Text(tool)
                        .font(.system(size: 12))
                        .foregroundColor(Color(white: 0.72))
                        .textSelection(.enabled)
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.white.opacity(0.04))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(Color.white.opacity(0.08), lineWidth: 0.8)
                )
        )
    }
}

// MARK: - AGY 配額與大腦 Context 詳情面板 (點擊右上配額膠囊彈出)
struct QuotaDetailSheetView: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    @Environment(\.dismiss) private var dismiss
    @State private var showBrainContextSheet: Bool = false

    private var snap: QuotaSnapshot {
        coordinator.quotaSnapshot ?? QuotaSnapshot()
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.06, green: 0.07, blue: 0.10).ignoresSafeArea()

                ScrollView {
                    VStack(spacing: 14) {
                        // 1. ACP 統一大腦 Context 記憶容量（置頂免滑動即可操作）
                        contextMemoryCard

                        if coordinator.selectedEngineId == "omp" {
                            ompGatewaysCard
                        }

                        // 2. AGY 標準 5 小時 / 7 天對稱雙欄配額卡片
                        agySymmetricQuotaCard

                        if coordinator.selectedEngineId != "omp" && !snap.gateways.isEmpty {
                            ompGatewaysCard
                        }

                        // 3. Prompt / Flow Credits 配額卡片
                        creditsCard
                    }
                    .padding(16)
                }
            }
            .navigationTitle("AI 配額與系統狀態")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button(action: {
                        coordinator.refreshQuotaStatus(force: true)
                    }) {
                        HStack(spacing: 4) {
                            if coordinator.isRefreshingQuota {
                                ProgressView()
                                    .scaleEffect(0.75)
                            } else {
                                Image(systemName: "arrow.clockwise")
                            }
                            Text("刷新")
                                .font(.subheadline)
                        }
                    }
                    .disabled(coordinator.isRefreshingQuota)
                }

                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") {
                        dismiss()
                    }
                    .bold()
                }
            }
            .sheet(isPresented: $showBrainContextSheet) {
                BrainContextDetailSheetView()
            }
        }
        .preferredColorScheme(.dark)
    }

    @ViewBuilder
    private var ompGatewaysCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("OMP Gateway 配額", systemImage: "server.rack")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                Spacer()
                Text("\(snap.gateways.count) 節點")
                    .font(.caption2.weight(.semibold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Color.blue.opacity(0.2))
                    .foregroundColor(.cyan)
                    .cornerRadius(6)
            }

            Divider()
                .background(Color.white.opacity(0.08))

            if snap.gateways.isEmpty {
                Text("尚未偵測到 gemini-gw-* 節點設定")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                VStack(spacing: 12) {
                    ForEach(Array(snap.gateways.enumerated()), id: \.element.id) { idx, gw in
                        if idx > 0 {
                            Divider()
                                .background(Color.white.opacity(0.08))
                        }
                        gatewayQuotaRow(gw)
                    }
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.white.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    private func gatewayQuotaRow(_ gw: GatewayQuotaItem) -> some View {
        let statusLabel: String = {
            if !gw.online { return "離線" }
            if !gw.hasUsage { return "未開用量頁" }
            return gw.plan ?? "在線"
        }()
        let statusColor: Color = !gw.online ? .red : (gw.hasUsage ? .green : .orange)
        let pct5h = gw.rolling5hRemainingPct
        let pct7d = gw.weeklyRemainingPct
        let color5h: Color = pct5h != nil ? (pct5h! >= 50 ? .cyan : (pct5h! >= 20 ? .orange : .red)) : .secondary
        let color7d: Color = pct7d != nil ? (pct7d! >= 50 ? .green : (pct7d! >= 20 ? .orange : .red)) : .secondary

        let cacheDisplayTime = !gw.dataUpdatedAtTaipei.isEmpty
            ? gw.dataUpdatedAtTaipei
            : (!gw.pageLoadedAtTaipei.isEmpty ? gw.pageLoadedAtTaipei : gw.fetchedAtTaipei)
        let cacheText: String? = {
            guard gw.hasUsage, !cacheDisplayTime.isEmpty else { return nil }
            if let age = gw.ageMinutes, age > 0 {
                return "快取 \(cacheDisplayTime)（\(age)分前）"
            }
            return "快取 \(cacheDisplayTime)"
        }()

        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Text(gw.label)
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundColor(.white)
                if let cacheText {
                    Text(cacheText)
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundColor(gw.stale ? .orange : .secondary)
                        .lineLimit(1)
                }
                Spacer()
                Text(statusLabel)
                    .font(.caption2.weight(.semibold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(statusColor.opacity(0.18))
                    .foregroundColor(statusColor)
                    .cornerRadius(6)
            }
            HStack(spacing: 12) {
                symmetricOptionalQuotaColumn(
                    icon: "bolt.circle.fill",
                    title: "5 小時配額",
                    percent: pct5h,
                    resetText: gw.rolling5hRefreshesIn,
                    taipeiTime: "",
                    color: color5h
                )

                Divider()
                    .frame(height: 62)
                    .background(Color.white.opacity(0.08))

                symmetricOptionalQuotaColumn(
                    icon: "calendar.badge.clock",
                    title: "7 天週配額",
                    percent: pct7d,
                    resetText: gw.weeklyRefreshesIn,
                    taipeiTime: "",
                    color: color7d
                )
            }
        }
    }

    private var agySymmetricQuotaCard: some View {
        let pct5h = snap.rolling5hRemainingPct
        let color5h: Color = pct5h >= 50 ? .cyan : (pct5h >= 20 ? .orange : .red)
        let pct7d = snap.weeklyRemainingPct
        let color7d: Color = pct7d >= 50 ? .green : (pct7d >= 20 ? .orange : .red)

        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("AGY 訂閱配額", systemImage: "sparkles")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                Spacer()
                Text(snap.planTier)
                    .font(.caption2)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Color.blue.opacity(0.2))
                    .foregroundColor(.cyan)
                    .cornerRadius(6)
            }

            Divider()
                .background(Color.white.opacity(0.08))

            HStack(spacing: 12) {
                symmetricQuotaColumn(
                    icon: "bolt.circle.fill",
                    title: "5 小時配額",
                    percent: pct5h,
                    resetText: snap.rolling5hRefreshesIn,
                    taipeiTime: snap.rolling5hResetTimeTaipei,
                    color: color5h
                )

                Divider()
                    .frame(height: 62)
                    .background(Color.white.opacity(0.08))

                symmetricQuotaColumn(
                    icon: "calendar.badge.clock",
                    title: "7 天週配額",
                    percent: pct7d,
                    resetText: snap.weeklyRefreshesIn,
                    taipeiTime: snap.weeklyResetTimeTaipei,
                    color: color7d
                )
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.white.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    private func symmetricQuotaColumn(
        icon: String,
        title: String,
        percent: Double,
        resetText: String,
        taipeiTime: String,
        color: Color
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundColor(color)
                Text(title)
                    .font(.caption.weight(.semibold))
                    .foregroundColor(Color(white: 0.78))
                Spacer()
                Text(String(format: "%.1f%%", percent))
                    .font(.system(size: 14, weight: .bold, design: .rounded))
                    .foregroundColor(color)
                    .monospacedDigit()
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.white.opacity(0.1))
                        .frame(height: 7)
                    Capsule()
                        .fill(color)
                        .frame(width: max(6, geo.size.width * CGFloat(min(1.0, max(0.0, percent / 100.0)))), height: 7)
                }
            }
            .frame(height: 7)

            Text("重設：\(resetText)" + (taipeiTime.isEmpty ? "" : " (\(taipeiTime))"))
                .font(.system(size: 10.5))
                .foregroundColor(.secondary)
                .lineLimit(1)
                .minimumScaleFactor(0.85)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func symmetricOptionalQuotaColumn(
        icon: String,
        title: String,
        percent: Double?,
        resetText: String,
        taipeiTime: String,
        color: Color
    ) -> some View {
        let resolvedPct = percent ?? 0.0
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundColor(color)
                Text(title)
                    .font(.caption.weight(.semibold))
                    .foregroundColor(Color(white: 0.78))
                    .lineLimit(1)
                Spacer()
                Text(percent != nil ? String(format: "%.1f%%", percent!) : "--%")
                    .font(.system(size: 14, weight: .bold, design: .rounded))
                    .foregroundColor(color)
                    .monospacedDigit()
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.white.opacity(0.1))
                        .frame(height: 7)
                    Capsule()
                        .fill(percent != nil ? color : Color.gray.opacity(0.35))
                        .frame(width: max(6, geo.size.width * CGFloat(min(1.0, max(0.0, resolvedPct / 100.0)))), height: 7)
                }
            }
            .frame(height: 7)

            Text("重設：\(resetText)" + (taipeiTime.isEmpty ? "" : " (\(taipeiTime))"))
                .font(.system(size: 10.5))
                .foregroundColor(.secondary)
                .lineLimit(1)
                .minimumScaleFactor(0.85)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var creditsCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("Prompt / Flow Credits", systemImage: "creditcard.fill")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                Spacer()
                Text(snap.planTier)
                    .font(.caption2)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Color.blue.opacity(0.2))
                    .foregroundColor(.cyan)
                    .cornerRadius(6)
            }

            Divider()
                .background(Color.white.opacity(0.08))

            HStack(spacing: 20) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Available Prompt")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                    HStack(alignment: .firstTextBaseline, spacing: 4) {
                        Text("\(snap.promptCredits.formatted())")
                            .font(.system(size: 17, weight: .bold, design: .rounded))
                            .foregroundColor(.white)
                        if snap.monthlyPromptCredits > 0 {
                            Text("/ \(snap.monthlyPromptCredits.formatted())")
                                .font(.caption2)
                                .foregroundColor(Color(white: 0.6))
                        }
                    }
                }

                Spacer()

                VStack(alignment: .trailing, spacing: 3) {
                    Text("Available Flow")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                    HStack(alignment: .firstTextBaseline, spacing: 4) {
                        Text("\(snap.flowCredits.formatted())")
                            .font(.system(size: 17, weight: .bold, design: .rounded))
                            .foregroundColor(.white)
                        if snap.monthlyFlowCredits > 0 {
                            Text("/ \(snap.monthlyFlowCredits.formatted())")
                                .font(.caption2)
                                .foregroundColor(Color(white: 0.6))
                        }
                    }
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.white.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    private var contextMemoryCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label("ACP 統一大腦 Context 用量", systemImage: "brain.head.profile")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                Spacer()
                Text(String(format: "%.1f%%", snap.contextPercent))
                    .font(.system(size: 15, weight: .bold, design: .rounded))
                    .foregroundColor(.purple)
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.white.opacity(0.1))
                        .frame(height: 7)
                    Capsule()
                        .fill(Color.purple)
                        .frame(width: max(6, geo.size.width * CGFloat(min(1.0, snap.contextPercent / 100.0))), height: 7)
                }
            }
            .frame(height: 7)

            HStack {
                Text("\(snap.contextTokens.formatted()) / \(snap.contextLimit.formatted()) tokens")
                    .font(.caption2)
                    .foregroundColor(.secondary)
                Spacer()
                Text("Session: \(String(snap.sessionId.prefix(8)))")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundColor(.secondary)
            }

            Divider()
                .background(Color.white.opacity(0.1))
                .padding(.vertical, 2)

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 10) {
                    Button(action: {
                        coordinator.compactBrainContext()
                    }) {
                        HStack(spacing: 6) {
                            if coordinator.isCompactingContext {
                                ProgressView()
                                    .scaleEffect(0.75)
                            } else {
                                Image(systemName: "wand.and.stars")
                                    .font(.system(size: 12, weight: .bold))
                            }
                            Text(coordinator.isCompactingContext ? "正在壓縮..." : "壓縮記憶")
                                .font(.system(size: 13, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 13)
                        .padding(.vertical, 8)
                        .background(
                            Capsule()
                                .fill(Color.purple.opacity(0.28))
                                .overlay(
                                    Capsule()
                                        .stroke(Color.purple.opacity(0.55), lineWidth: 1)
                                )
                        )
                    }
                    .disabled(coordinator.isCompactingContext || coordinator.isRestartingBrain || coordinator.isProcessingOrSpeaking)

                    Button(action: {
                        coordinator.restartBrainSession()
                    }) {
                        HStack(spacing: 6) {
                            if coordinator.isRestartingBrain {
                                ProgressView()
                                    .scaleEffect(0.75)
                            } else {
                                Image(systemName: "arrow.counterclockwise")
                                    .font(.system(size: 12, weight: .bold))
                            }
                            Text(coordinator.isRestartingBrain ? "重開中..." : "開新對話")
                                .font(.system(size: 13, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 13)
                        .padding(.vertical, 8)
                        .background(
                            Capsule()
                                .fill(Color.orange.opacity(0.24))
                                .overlay(
                                    Capsule()
                                        .stroke(Color.orange.opacity(0.55), lineWidth: 1)
                                )
                        )
                    }
                    .disabled(coordinator.isRestartingBrain || coordinator.isCompactingContext || coordinator.isProcessingOrSpeaking)

                    Button(action: {
                        showBrainContextSheet = true
                    }) {
                        HStack(spacing: 6) {
                            Image(systemName: "list.bullet.rectangle.portrait")
                                .font(.system(size: 12, weight: .bold))
                            Text("檢視明細")
                                .font(.system(size: 13, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 13)
                        .padding(.vertical, 8)
                        .background(
                            Capsule()
                                .fill(Color.cyan.opacity(0.24))
                                .overlay(
                                    Capsule()
                                        .stroke(Color.cyan.opacity(0.55), lineWidth: 1)
                                )
                        )
                    }

                    Spacer()
                }

                if let statusMsg = coordinator.compactStatusMessage {
                    Text(statusMsg)
                        .font(.caption2)
                        .foregroundColor(.cyan)
                        .lineLimit(2)
                } else {
                    Text("壓縮記憶保留摘要；開新對話會徹底重置目前大腦 Session")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.white.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    private func quotaRowCard(
        icon: String,
        title: String,
        percent: Double,
        subtitle: String,
        color: Color
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label(title, systemImage: icon)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                Spacer()
                Text(String(format: "%.1f%%", percent))
                    .font(.system(size: 16, weight: .bold, design: .rounded))
                    .foregroundColor(color)
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.white.opacity(0.1))
                        .frame(height: 7)
                    Capsule()
                        .fill(color)
                        .frame(width: max(6, geo.size.width * CGFloat(min(1.0, percent / 100.0))), height: 7)
                }
            }
            .frame(height: 7)

            Text(subtitle)
                .font(.caption)
                .foregroundColor(Color(white: 0.72))
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.white.opacity(0.05))
        )
    }
}

// MARK: - 原生 AirPlay / 藍牙音訊路由選擇視圖封裝
struct AudioRoutePickerViewWrapper: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let picker = AVRoutePickerView()
        picker.activeTintColor = .systemCyan
        picker.tintColor = .white
        picker.prioritizesVideoDevices = false
        return picker
    }

    func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}

// MARK: - 圓形扇區填充形狀 (Context 視窗佔比視覺化)
struct ContextPieFillShape: Shape {
    var progress: Double

    var animatableData: Double {
        get { progress }
        set { progress = newValue }
    }

    func path(in rect: CGRect) -> Path {
        let clamped = min(1.0, max(0.0, progress))
        var path = Path()
        guard clamped > 0 else { return path }
        let center = CGPoint(x: rect.midX, y: rect.midY)
        let radius = min(rect.width, rect.height) / 2.0
        path.move(to: center)
        path.addArc(
            center: center,
            radius: radius,
            startAngle: .degrees(-90),
            endAngle: .degrees(-90 + 360.0 * clamped),
            clockwise: false
        )
        path.closeSubpath()
        return path
    }
}

private struct TaskLogTimelineCardView: View {
    let entry: MacMiniAPIClient.TaskLogEntry
    let wrapLines: Bool
    let tint: Color
    @State private var isExpanded = false

    private var displayMessage: String {
        let trimmedMsg = entry.msg.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedMsg.isEmpty {
            return trimmedMsg
        }
        let rawTrimmed = (entry.raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if rawTrimmed.hasPrefix("{"), rawTrimmed.hasSuffix("}"),
           let data = rawTrimmed.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let parsedMsg = obj["msg"] as? String,
           !parsedMsg.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return parsedMsg.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return rawTrimmed
    }

    private var messageLines: [String] {
        displayMessage.components(separatedBy: "\n")
    }

    private var itemList: [String] {
        entry.items ?? []
    }

    private var detailText: String {
        (entry.details ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var hasCollapsibleContent: Bool {
        !itemList.isEmpty || !detailText.isEmpty || messageLines.count > 4
    }

    private var summaryTitle: String {
        let firstLine = messageLines.first?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !firstLine.isEmpty {
            return firstLine
        }
        if !itemList.isEmpty {
            return "明細清單（共 \(itemList.count) 項）"
        }
        return "執行明細"
    }

    private var collapseBadgeLabel: String {
        if !itemList.isEmpty && !detailText.isEmpty {
            return "展開 \(itemList.count) 項明細與補充"
        }
        if !itemList.isEmpty {
            return "展開 \(itemList.count) 項明細"
        }
        if messageLines.count > 4 {
            return "展開完整 \(messageLines.count) 行明細"
        }
        return "展開補充細節"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Circle()
                    .fill(tint)
                    .frame(width: 6, height: 6)
                if !entry.ts.isEmpty {
                    Text(entry.ts)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundColor(.secondary)
                }
                Text(entry.level)
                    .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                    .foregroundColor(tint)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(tint.opacity(0.16))
                    .cornerRadius(4)
                if !entry.stage.isEmpty {
                    Text(entry.stage)
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                        .foregroundColor(.cyan)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.cyan.opacity(0.12))
                        .cornerRadius(4)
                }
                if let pct = entry.progress {
                    Text("\(Int(pct.rounded()))%")
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundColor(.green)
                }
                Spacer(minLength: 0)
            }

            if hasCollapsibleContent {
                DisclosureGroup(isExpanded: $isExpanded) {
                    VStack(alignment: .leading, spacing: 6) {
                        if messageLines.count > 4 {
                            let bodyLines = messageLines.dropFirst().joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
                            if !bodyLines.isEmpty {
                                Text(bodyLines)
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundColor(tint.opacity(0.95))
                                    .fixedSize(horizontal: !wrapLines, vertical: true)
                                    .textSelection(.enabled)
                            }
                        }

                        if !itemList.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(Array(itemList.enumerated()), id: \.offset) { idx, item in
                                    HStack(alignment: .top, spacing: 6) {
                                        Text("•")
                                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                                            .foregroundColor(.cyan)
                                        Text(LocalizedStringKey(item))
                                            .font(.system(size: 11.5))
                                            .foregroundColor(Color(white: 0.92))
                                            .fixedSize(horizontal: !wrapLines, vertical: true)
                                            .textSelection(.enabled)
                                    }
                                    .accessibilityIdentifier("task_log_item_\(idx)")
                                }
                            }
                            .padding(8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(0.05)))
                        }

                        if !detailText.isEmpty {
                            Text(LocalizedStringKey(detailText))
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundColor(.secondary)
                                .fixedSize(horizontal: !wrapLines, vertical: true)
                                .textSelection(.enabled)
                                .padding(8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(0.04)))
                        }
                    }
                    .padding(.top, 6)
                } label: {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(summaryTitle)
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundColor(tint)
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: !wrapLines, vertical: true)
                        Text(isExpanded ? "收合明細" : collapseBadgeLabel)
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundColor(.cyan.opacity(0.9))
                    }
                }
                .tint(.cyan)
            } else {
                Text(displayMessage)
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundColor(tint)
                    .fixedSize(horizontal: !wrapLines, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.white.opacity(0.045)))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(tint.opacity(0.18), lineWidth: 0.6)
        )
    }
}

struct TaskLogViewerSheet: View {
    let task: MacMiniAPIClient.TrackedTaskItem
    @ObservedObject var coordinator: VoiceSessionCoordinator
    var onDiscussTask: ((MacMiniAPIClient.TrackedTaskItem) -> Void)? = nil
    let onAttachAndClose: () -> Void
    @Environment(\.dismiss) private var dismiss

    @State private var logResp: MacMiniAPIClient.TaskLogResponse? = nil
    @State private var isLoading = true
    @State private var errorsOnly = false
    @State private var showHeartbeats = false
    @State private var wrapLines = true
    @State private var showRawMode = false
    @State private var tailCount = 200
    @State private var selectableTextItem: SelectableTextItem? = nil

    private func isHeartbeatEntry(_ entry: MacMiniAPIClient.TaskLogEntry) -> Bool {
        entry.heartbeat == true || entry.level.uppercased() == "HEARTBEAT"
    }

    private var hiddenHeartbeatCount: Int {
        (logResp?.entries ?? []).filter { isHeartbeatEntry($0) }.count
    }

    private var structuredEntries: [MacMiniAPIClient.TaskLogEntry] {
        let all = logResp?.entries ?? []
        return all.filter { entry in
            if !showHeartbeats && isHeartbeatEntry(entry) {
                return false
            }
            if !errorsOnly {
                return true
            }
            let lvl = entry.level.uppercased()
            if lvl == "ERROR" || lvl == "WARN" || lvl == "WARNING" { return true }
            let low = entry.msg.lowercased()
            return low.contains("error") || low.contains("fail") || low.contains("exception")
                || low.contains("traceback") || entry.msg.contains("❌") || entry.msg.contains("⚠️") || entry.msg.contains("🚨")
        }
    }

    private var displayedLines: [String] {
        if !(logResp?.entries ?? []).isEmpty && !showRawMode {
            return structuredEntries.flatMap { entry -> [String] in
                var headerParts: [String] = []
                if !entry.ts.isEmpty { headerParts.append("[\(entry.ts)]") }
                headerParts.append("[\(entry.level)]")
                if !entry.stage.isEmpty { headerParts.append("(\(entry.stage))") }
                if let pct = entry.progress { headerParts.append("\(Int(pct.rounded()))%") }
                headerParts.append(entry.msg)
                var lines = [headerParts.joined(separator: " ")]
                if let items = entry.items, !items.isEmpty {
                    lines.append(contentsOf: items.map { "  • \($0)" })
                }
                if let details = entry.details, !details.isEmpty {
                    lines.append("  \(details)")
                }
                return lines
            }
        }
        let all = (logResp?.content ?? "").components(separatedBy: "\n")
        return all.filter { line in
            let low = line.lowercased()
            if !showHeartbeats && (low.contains("\"level\": \"heartbeat\"") || low.contains("\"level\":\"heartbeat\"") || low.contains("💓")) {
                return false
            }
            if !errorsOnly { return true }
            return low.contains("error") || low.contains("fail") || low.contains("exception")
                || low.contains("traceback") || line.contains("❌") || line.contains("⚠️")
                || line.contains("🚨")
        }
    }

    private func levelTint(_ level: String, fallbackText: String = "") -> Color {
        let up = level.uppercased()
        if up == "ERROR" { return Color(red: 1.0, green: 0.45, blue: 0.45) }
        if up == "WARN" || up == "WARNING" { return .orange }
        if up == "HEARTBEAT" { return .cyan.opacity(0.85) }
        let low = fallbackText.lowercased()
        if low.contains("error") || low.contains("fail") || low.contains("traceback") || fallbackText.contains("❌") || fallbackText.contains("🚨") {
            return Color(red: 1.0, green: 0.45, blue: 0.45)
        }
        if low.contains("warn") || fallbackText.contains("⚠️") {
            return .orange
        }
        if fallbackText.contains("✅") || low.contains("success") || low.contains("healthy") {
            return Color(red: 0.45, green: 0.90, blue: 0.55)
        }
        return Color(white: 0.88)
    }

    private func lineColor(_ line: String) -> Color {
        levelTint("", fallbackText: line)
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.05, green: 0.06, blue: 0.09).ignoresSafeArea()

                VStack(spacing: 12) {
                    // 上層摘要卡
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(task.name)
                                .font(.system(size: 15, weight: .bold))
                                .foregroundColor(.white)
                                .lineLimit(2)
                            Spacer()
                            let statusColor: Color = task.status == "RUNNING" ? .green : (task.status == "COMPLETED" ? .mint : .red)
                            Text(task.status)
                                .font(.system(size: 11, weight: .bold, design: .rounded))
                                .foregroundColor(statusColor)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(statusColor.opacity(0.16))
                                .cornerRadius(6)
                        }
                        Text("ID: \(task.task_id)  ·  開始: \(task.started_at ?? "-")")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(.secondary)
                        if let stage = task.last_stage, !stage.isEmpty {
                            HStack(spacing: 8) {
                                Text("階段：\(stage)")
                                    .font(.caption2.weight(.semibold))
                                    .foregroundColor(.cyan)
                                if let pct = task.progress, pct >= 0 {
                                    Text("進度：\(Int(pct.rounded()))%")
                                        .font(.caption2.weight(.bold))
                                        .foregroundColor(.green)
                                }
                            }
                        }
                        if let resp = logResp {
                            let fmtTag = (resp.is_jsonl == true) ? " · JSONL" : ""
                            let hbTag = (!showHeartbeats && hiddenHeartbeatCount > 0) ? " · 已隱藏 \(hiddenHeartbeatCount) 筆心跳" : ""
                            Text("共 \(resp.total_lines) 行 · 顯示最後 \(resp.tail_lines) 行 · \(ByteCountFormatter.string(fromByteCount: Int64(resp.file_size_bytes), countStyle: .file))\(fmtTag)\(hbTag)")
                                .font(.caption2)
                                .foregroundColor(.secondary)
                        }
                    }
                    .padding(12)
                    .background(RoundedRectangle(cornerRadius: 12).fill(Color.white.opacity(0.06)))

                    // 控制列
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            Toggle("只看異常", isOn: $errorsOnly)
                                .toggleStyle(.button)
                                .font(.caption)
                                .tint(.orange)
                            Toggle(hiddenHeartbeatCount > 0 ? "顯示心跳 (\(hiddenHeartbeatCount))" : "顯示心跳", isOn: $showHeartbeats)
                                .toggleStyle(.button)
                                .font(.caption)
                                .tint(.teal)
                            Toggle("自動換行", isOn: $wrapLines)
                                .toggleStyle(.button)
                                .font(.caption)
                                .tint(.cyan)
                            if !(logResp?.entries ?? []).isEmpty {
                                Toggle("原始文本", isOn: $showRawMode)
                                    .toggleStyle(.button)
                                    .font(.caption)
                                    .tint(.purple)
                            }
                            Button {
                                selectableTextItem = SelectableTextItem(
                                    title: task.name,
                                    text: displayedLines.joined(separator: "\n")
                                )
                            } label: {
                                Label("選取文字", systemImage: "selection.pin.in.out")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(.cyan)
                            }
                            .disabled(displayedLines.isEmpty)
                            if logResp?.truncated == true && tailCount < 600 {
                                Button("載入更多") {
                                    tailCount = 600
                                    Task {
                                        isLoading = true
                                        logResp = await coordinator.apiClient.fetchTaskLog(taskId: task.task_id, tail: tailCount)
                                        isLoading = false
                                    }
                                }
                                .font(.caption.bold())
                                .foregroundColor(.cyan)
                            }
                        }
                    }

                    // 下層日誌檢視區
                    if isLoading {
                        Spacer()
                        ProgressView("載入日誌中...")
                        Spacer()
                    } else if displayedLines.isEmpty {
                        Spacer()
                        Text(errorsOnly ? "目前尾段日誌中無異常關鍵字" : (!showHeartbeats && hiddenHeartbeatCount > 0 ? "目前僅有心跳紀錄（可點選上方「顯示心跳」檢視）" : "尚無日誌內容"))
                            .font(.subheadline)
                            .foregroundColor(.secondary)
                            .multilineTextAlignment(.center)
                        Spacer()
                    } else if !(logResp?.entries ?? []).isEmpty && !showRawMode {
                        ScrollView(wrapLines ? .vertical : [.vertical, .horizontal]) {
                            LazyVStack(alignment: .leading, spacing: 8) {
                                ForEach(Array(structuredEntries.enumerated()), id: \.offset) { _, entry in
                                    let tint = levelTint(entry.level, fallbackText: entry.msg)
                                    TaskLogTimelineCardView(
                                        entry: entry,
                                        wrapLines: wrapLines,
                                        tint: tint
                                    )
                                }
                            }
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.black.opacity(0.45)))
                    } else {
                        ScrollView(wrapLines ? .vertical : [.vertical, .horizontal]) {
                            LazyVStack(alignment: .leading, spacing: 4) {
                                ForEach(Array(displayedLines.enumerated()), id: \.offset) { _, line in
                                    Text(line)
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .foregroundColor(lineColor(line))
                                        .fixedSize(horizontal: !wrapLines, vertical: true)
                                        .textSelection(.enabled)
                                }
                            }
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.black.opacity(0.45)))
                    }

                    // 底部 CTA：一鍵帶入對話給 AI 分析
                    Button(action: {
                        let tailSnippet = displayedLines.suffix(80).joined(separator: "\n")
                        coordinator.textInput = "[引用任務 #\(task.task_id)] 請幫我分析背景任務「\(task.name)」（狀態：\(task.status)）的日誌並找出問題：\n\n\(tailSnippet)"
                        onAttachAndClose()
                    }) {
                        Label("帶入對話請 AI 分析", systemImage: "sparkles")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundColor(.white)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                            .background(Color.cyan.opacity(0.85))
                            .cornerRadius(12)
                    }
                    .disabled((logResp?.content ?? "").isEmpty)
                }
                .padding(14)
            }
            .navigationTitle("任務日誌")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        if let onDiscussTask {
                            onDiscussTask(task)
                        } else {
                            let userText = coordinator.textInput.trimmingCharacters(in: .whitespacesAndNewlines)
                            let tag = "[引用任務 #\(task.task_id)]"
                            if !userText.contains(tag) {
                                coordinator.textInput = userText.isEmpty ? tag : "\(tag) \(userText)"
                            }
                            onAttachAndClose()
                        }
                    } label: {
                        Label("帶入對話", systemImage: "bubble.left.and.text.bubble.right")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundColor(.cyan)
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("關閉") { dismiss() }
                }
            }
            .sheet(item: $selectableTextItem) { item in
                SelectableTextSheetView(title: item.title, text: item.text)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .task {
                isLoading = true
                logResp = await coordinator.apiClient.fetchTaskLog(taskId: task.task_id, tail: tailCount)
                isLoading = false
            }
        }
        .preferredColorScheme(.dark)
    }
}

// MARK: - 對話全文搜尋面板（同時搜尋提問與回覆，支援本地即時與後端全量紀錄）
private struct HistorySearchSheetView: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    let onJumpToMessage: (UUID) -> Void
    let onQuoteSnippet: (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var searchText: String = ""
    @State private var roleFilter: String = "all"
    @State private var remoteHits: [HistorySearchHit] = []
    @State private var isSearchingRemote: Bool = false
    @State private var searchTask: Task<Void, Never>? = nil
    @State private var expandedHitIds: Set<String> = []
    @State private var selectableTextItem: SelectableTextItem? = nil

    private var localMatches: [ChatMessage] {
        let terms = searchText
            .split(whereSeparator: { $0.isWhitespace })
            .map { $0.lowercased() }
        guard !terms.isEmpty else { return [] }
        return coordinator.messages.reversed().filter { msg in
            if roleFilter == "user" && msg.role != .user { return false }
            if roleFilter == "assistant" && msg.role != .assistant { return false }
            let lower = msg.content.lowercased()
            return !lower.isEmpty && terms.allSatisfy { lower.contains($0) }
        }
    }

    private func triggerSearch() {
        searchTask?.cancel()
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else {
            remoteHits = []
            isSearchingRemote = false
            return
        }
        isSearchingRemote = true
        let role = roleFilter
        searchTask = Task {
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard !Task.isCancelled else { return }
            let hits = await coordinator.apiClient.searchHistory(query: q, role: role, limit: 50)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                remoteHits = hits
                isSearchingRemote = false
            }
        }
    }

    private func findLocalMessageId(for hit: HistorySearchHit) -> UUID? {
        let targetText = (hit.matchedIn == "user" ? hit.query : hit.reply)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !targetText.isEmpty else { return nil }
        return coordinator.messages.last(where: {
            $0.content.trimmingCharacters(in: .whitespacesAndNewlines) == targetText
        })?.id
    }

    private func highlightedText(_ text: String) -> AttributedString {
        var attr = AttributedString(text)
        let terms = searchText
            .split(whereSeparator: { $0.isWhitespace })
            .map { String($0) }
        for term in terms where !term.isEmpty {
            var searchStart = attr.startIndex
            while searchStart < attr.endIndex,
                  let range = attr[searchStart...].range(of: term, options: [.caseInsensitive, .diacriticInsensitive]) {
                attr[range].foregroundColor = .cyan
                attr[range].font = .system(size: 13.5, weight: .bold)
                searchStart = range.upperBound
            }
        }
        return attr
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 10) {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                        .foregroundColor(.secondary)
                    TextField("搜尋你的提問或助理回覆...", text: $searchText)
                        .textInputAutocapitalization(.never)
                        .disableAutocorrection(true)
                        .submitLabel(.search)
                        .onChange(of: searchText) { triggerSearch() }

                    if !searchText.isEmpty {
                        Button(action: {
                            searchText = ""
                            remoteHits = []
                        }) {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundColor(.secondary)
                        }
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color.white.opacity(0.08)))
                .padding(.horizontal, 16)

                Picker("篩選", selection: $roleFilter) {
                    Text("全部").tag("all")
                    Text("我問的").tag("user")
                    Text("助理答的").tag("assistant")
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, 16)
                .onChange(of: roleFilter) { triggerSearch() }

                if searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    VStack(spacing: 10) {
                        Spacer()
                        Image(systemName: "text.magnifyingglass")
                            .font(.system(size: 36))
                            .foregroundColor(.cyan.opacity(0.75))
                        Text("輸入關鍵字搜尋所有歷史對話")
                            .font(.subheadline.weight(.medium))
                            .foregroundColor(.secondary)
                        Text("支援多個關鍵字空白分隔，同時搜尋提問與回覆")
                            .font(.caption)
                            .foregroundColor(Color(white: 0.45))
                        Spacer()
                    }
                } else {
                    List {
                        if !remoteHits.isEmpty {
                            Section("雲端完整紀錄（\(remoteHits.count) 筆）") {
                                ForEach(remoteHits) { hit in
                                    let isExpanded = expandedHitIds.contains(hit.id)
                                    let localId = findLocalMessageId(for: hit)
                                    VStack(alignment: .leading, spacing: 6) {
                                        HStack {
                                            Text(hit.matchedIn == "user" ? "你的提問" : (hit.matchedIn == "both" ? "問答皆命中" : "助理回覆"))
                                                .font(.caption2.weight(.semibold))
                                                .foregroundColor(hit.matchedIn == "user" ? .blue : .cyan)
                                                .padding(.horizontal, 7)
                                                .padding(.vertical, 2)
                                                .background(Capsule().fill(Color.white.opacity(0.08)))
                                            Spacer()
                                            Text(String(hit.timestamp.prefix(16)).replacingOccurrences(of: "T", with: " "))
                                                .font(.caption2)
                                                .foregroundColor(.secondary)
                                        }

                                        if !hit.query.isEmpty {
                                            Text(highlightedText("問：\(hit.query)"))
                                                .font(.system(size: 13.5))
                                                .lineLimit(isExpanded ? nil : 2)
                                                .textSelection(.enabled)
                                        }
                                        if !hit.reply.isEmpty {
                                            Text(highlightedText("答：\(hit.reply)"))
                                                .font(.system(size: 13))
                                                .foregroundColor(Color(white: 0.85))
                                                .lineLimit(isExpanded ? nil : 3)
                                                .textSelection(.enabled)
                                        }

                                        HStack(spacing: 12) {
                                            if let lid = localId {
                                                Button("跳轉到對話") {
                                                    onJumpToMessage(lid)
                                                }
                                                .font(.caption.weight(.semibold))
                                                .foregroundColor(.cyan)
                                            } else {
                                                Button(isExpanded ? "收合" : "展開全文") {
                                                    if isExpanded { expandedHitIds.remove(hit.id) }
                                                    else { expandedHitIds.insert(hit.id) }
                                                }
                                                .font(.caption.weight(.semibold))
                                                .foregroundColor(.cyan)
                                            }

                                            Button("選取文字") {
                                                let combined = [
                                                    hit.query.isEmpty ? nil : "【提問】\n\(hit.query)",
                                                    hit.reply.isEmpty ? nil : "【回覆】\n\(hit.reply)"
                                                ].compactMap { $0 }.joined(separator: "\n\n")
                                                selectableTextItem = SelectableTextItem(title: "選取搜尋紀錄文字", text: combined)
                                            }
                                            .font(.caption.weight(.semibold))
                                            .foregroundColor(.cyan)

                                            Button("引用追問") {
                                                let snippet = hit.reply.isEmpty ? hit.query : hit.reply
                                                onQuoteSnippet(snippet)
                                            }
                                            .font(.caption.weight(.semibold))
                                            .foregroundColor(.blue)
                                        }
                                        .buttonStyle(.borderless)
                                        .padding(.top, 2)
                                    }
                                    .padding(.vertical, 4)
                                }
                            }
                        } else if !localMatches.isEmpty {
                            Section("近期對話（\(localMatches.count) 筆）") {
                                ForEach(localMatches) { msg in
                                    Button(action: { onJumpToMessage(msg.id) }) {
                                        VStack(alignment: .leading, spacing: 4) {
                                            HStack {
                                                Text(msg.role == .user ? "你的提問" : "助理回覆")
                                                    .font(.caption2.weight(.semibold))
                                                    .foregroundColor(msg.role == .user ? .blue : .cyan)
                                                Spacer()
                                                Text(msg.timestamp.formatted(date: .abbreviated, time: .shortened))
                                                    .font(.caption2)
                                                    .foregroundColor(.secondary)
                                            }
                                            Text(highlightedText(msg.content))
                                                .font(.system(size: 13.5))
                                                .foregroundColor(.primary)
                                                .lineLimit(3)
                                                .textSelection(.enabled)
                                        }
                                    }
                                    .contextMenu {
                                        Button {
                                            selectableTextItem = SelectableTextItem(title: "選取對話文字", text: msg.content)
                                        } label: {
                                            Label("選取文字", systemImage: "selection.pin.in.out")
                                        }
                                        Button {
                                            UIPasteboard.general.string = msg.content
                                        } label: {
                                            Label("複製全文", systemImage: "doc.on.doc")
                                        }
                                    }
                                }
                            }
                        } else if isSearchingRemote {
                            HStack(spacing: 8) {
                                ProgressView()
                                Text("正在搜尋 Mac mini 完整歷史紀錄...")
                                    .font(.footnote)
                                    .foregroundColor(.secondary)
                            }
                        } else {
                            Text("找不到符合「\(searchText)」的對話紀錄")
                                .font(.footnote)
                                .foregroundColor(.secondary)
                        }
                    }
                    .listStyle(.insetGrouped)
                }
            }
            .padding(.top, 8)
            .navigationTitle("搜尋對話")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("關閉") { dismiss() }
                }
            }
            .sheet(item: $selectableTextItem) { item in
                SelectableTextSheetView(title: item.title, text: item.text)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
        }
        .preferredColorScheme(.dark)
    }
}

// MARK: - Apple Liquid Glass 通用表面修飾器（iOS 26+ 原生 glassEffect，舊版自動降級為高光液態材質）
private extension View {
    @ViewBuilder
    func liquidGlass<S: Shape>(in shape: S, tint: Color? = nil, interactive: Bool = true) -> some View {
        if #available(iOS 26.0, *) {
            if let tint = tint {
                self.glassEffect(
                    interactive ? .regular.tint(tint).interactive() : .regular.tint(tint),
                    in: shape
                )
            } else {
                self.glassEffect(
                    interactive ? .regular.interactive() : .regular,
                    in: shape
                )
            }
        } else {
            self
                .background(
                    shape
                        .fill(.ultraThinMaterial)
                        .overlay(
                            shape.fill(
                                LinearGradient(
                                    colors: [
                                        (tint ?? Color.white).opacity(tint != nil ? 0.28 : 0.14),
                                        Color.white.opacity(0.03)
                                    ],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                )
                            )
                        )
                        .overlay(
                            shape.stroke(
                                LinearGradient(
                                    colors: [
                                        Color.white.opacity(0.45),
                                        Color.white.opacity(0.08),
                                        Color.white.opacity(0.22)
                                    ],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                ),
                                lineWidth: 1
                            )
                        )
                )
                .shadow(color: Color.black.opacity(0.28), radius: 12, x: 0, y: 6)
        }
    }
}

// MARK: - 單則對話截圖分享卡片與渲染輔助
extension HandsFreeMainView {
    @MainActor
    func shareMessageAsScreenshot(_ message: ChatMessage) {
        Task { @MainActor in
            var widgetSnapshot: UIImage? = nil
            if let widgetHtml = message.metadata?.widget_html?.trimmingCharacters(in: .whitespacesAndNewlines),
               !widgetHtml.isEmpty {
                widgetSnapshot = await HTMLWidgetView.renderSnapshot(html: widgetHtml, width: 350)
            }

            let card = MessageScreenshotCard(
                message: message,
                baseFontSize: chatBaseFontSize,
                widgetSnapshot: widgetSnapshot
            )
            let renderer = ImageRenderer(content: card)
            renderer.scale = UIScreen.main.scale
            guard let image = renderer.uiImage else { return }

            let activityVC = UIActivityViewController(activityItems: [image], applicationActivities: nil)
            guard let scene = UIApplication.shared.connectedScenes.first(where: { $0.activationState == .foregroundActive }) as? UIWindowScene,
                  let root = scene.windows.first(where: { $0.isKeyWindow })?.rootViewController else {
                return
            }
            var topVC = root
            while let presented = topVC.presentedViewController {
                topVC = presented
            }
            if let popover = activityVC.popoverPresentationController {
                popover.sourceView = topVC.view
                popover.sourceRect = CGRect(x: topVC.view.bounds.midX, y: topVC.view.bounds.midY, width: 0, height: 0)
                popover.permittedArrowDirections = []
            }
            topVC.present(activityVC, animated: true)
        }
    }
}

private struct MessageScreenshotCard: View {
    let message: ChatMessage
    let baseFontSize: Double
    let widgetSnapshot: UIImage?

    private var formattedTime: String {
        let df = DateFormatter()
        df.locale = Locale(identifier: "zh_TW")
        df.dateFormat = "yyyy/MM/dd HH:mm"
        return df.string(from: message.timestamp)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                if message.role == .assistant {
                    GeminiSparkleIcon(size: 20, isAnimating: false)
                    Text("Mac mini 隨身助理")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundColor(.white.opacity(0.92))
                } else {
                    Image(systemName: "person.circle.fill")
                        .font(.system(size: 18))
                        .foregroundColor(Color(red: 0.48, green: 0.78, blue: 1.0))
                    Text("我的提問")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundColor(.white.opacity(0.92))
                }
                Spacer()
                Text(formattedTime)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundColor(Color(white: 0.55))
            }

            if let fileNames = message.attachedFileNames, !fileNames.isEmpty {
                HStack(spacing: 6) {
                    ForEach(fileNames, id: \.self) { name in
                        HStack(spacing: 5) {
                            Image(systemName: name.lowercased().hasSuffix(".pdf") ? "doc.richtext.fill" : "doc.fill")
                                .font(.system(size: 12))
                                .foregroundColor(Color(red: 0.45, green: 0.72, blue: 1.0))
                            Text(name)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundColor(.white.opacity(0.9))
                                .lineLimit(1)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.blue.opacity(0.18))
                        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                    }
                }
            }

            if let imgData = message.attachedImageData, let uiImg = UIImage(data: imgData) {
                Image(uiImage: uiImg)
                    .resizable()
                    .scaledToFit()
                    .frame(maxHeight: 220)
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
            }

            if !message.content.isEmpty {
                MarkdownMessageView(content: message.content)
                    .textSelection(.enabled)
            }

            if let widgetSnapshot {
                Image(uiImage: widgetSnapshot)
                    .resizable()
                    .scaledToFit()
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .stroke(Color.white.opacity(0.12), lineWidth: 1)
                    )
            }
        }
        .padding(20)
        .frame(width: 390, alignment: .leading)
        .background(
            LinearGradient(
                colors: [
                    Color(red: 0.04, green: 0.06, blue: 0.13),
                    Color(red: 0.07, green: 0.11, blue: 0.24)
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
        )
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .stroke(Color.white.opacity(0.14), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
    }
}

// MARK: - Herdr 派工督工中心 (Action Queue & Dispatch Hub) 抽屜面板
private struct PendingActionsSheetView: View {
    @Binding var actions: [PendingActionItem]
    @Binding var history: [PendingActionItem]
    @Binding var subagents: [ActiveSubagentItem]
    let onRefresh: () async -> Void
    let onResolve: (PendingActionItem, String, Bool, String?) async -> Bool
    let onDiscussAction: (PendingActionItem) -> Void

    private enum HubTab: String, CaseIterable {
        case active = "active"
        case history = "history"
    }

    @Environment(\.dismiss) private var dismiss
    @State private var selectedTab: HubTab = .active
    @State private var customReplies: [String: String] = [:]
    @State private var busyIds: Set<String> = []
    @State private var selectedQuestionAnswers: [String: [String: String]] = [:]
    @State private var selectedActionForTerminal: PendingActionItem? = nil
    @State private var expandedRounds: Set<String> = []
    @State private var expandedCardIds: Set<String> = []
    @State private var collapsedCardIds: Set<String> = []
    @State private var selectedSubagentForLog: ActiveSubagentItem? = nil
    @State private var selectableTextItem: SelectableTextItem? = nil
    @State private var isRefreshing: Bool = false
    @State private var copiedActionId: String? = nil
    @State private var showRoleProfilesSheet: Bool = false
    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.05, green: 0.07, blue: 0.14).ignoresSafeArea()

                VStack(spacing: 0) {
                    Picker("檢視分頁", selection: $selectedTab) {
                        Text("📌 進行中 / 待命 (\(actions.count + subagents.count))").tag(HubTab.active)
                        Text("🕘 歷史紀錄 (\(history.count))").tag(HubTab.history)
                    }
                    .pickerStyle(.segmented)
                    .padding(.horizontal, 16)
                    .padding(.top, 10)
                    .padding(.bottom, 6)

                    let currentList = selectedTab == .active ? actions : history
                    let hasActiveItems = selectedTab == .active ? (!actions.isEmpty || !subagents.isEmpty) : !history.isEmpty

                    if !hasActiveItems {
                        Spacer()
                        VStack(spacing: 12) {
                            Image(systemName: selectedTab == .active ? "checkmark.seal.fill" : "clock.arrow.circlepath")
                                .font(.system(size: 40))
                                .foregroundColor(.cyan.opacity(0.8))
                            Text(selectedTab == .active ? "目前沒有執行中或待命的 Workers" : "尚無已關閉的歷史 Worker 紀錄")
                                .font(.headline)
                                .foregroundColor(.white)
                            Text(
                                selectedTab == .active
                                    ? "當主大腦派出探索、調研、開發或 Backlog Worker 時，這裡會即時顯示進度、待拍板問題、長駐狀態與結果。"
                                    : "手動關閉或超時自動回收的 Workers 都會永久保存在這裡，包含主大腦統整結果與產出，隨時可喚醒續派。"
                            )
                            .font(.subheadline)
                            .foregroundColor(.white.opacity(0.6))
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 28)
                        }
                        Spacer()
                    } else {
                        ScrollView {
                            LazyVStack(spacing: 12) {
                                if selectedTab == .active && !subagents.isEmpty {
                                    VStack(alignment: .leading, spacing: 8) {
                                        HStack(spacing: 6) {
                                            Circle()
                                                .fill(Color.green)
                                                .frame(width: 7, height: 7)
                                            Text("運行中子代理（\(subagents.count)）")
                                                .font(.system(size: 12.5, weight: .bold))
                                                .foregroundColor(.green.opacity(0.95))
                                            Spacer()
                                            Text("點擊查看即時 Log")
                                                .font(.system(size: 11))
                                                .foregroundColor(.white.opacity(0.48))
                                        }
                                        .padding(.horizontal, 2)

                                        ForEach(subagents) { sub in
                                            subagentCard(for: sub)
                                        }
                                    }
                                }

                                ForEach(currentList) { item in
                                    actionCard(for: item, isHistoryTab: selectedTab == .history)
                                }
                            }
                            .padding(16)
                        }
                    }
                }
            }
            .navigationTitle("Workers")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button(action: {
                        isRefreshing = true
                        Task {
                            await onRefresh()
                            await MainActor.run { isRefreshing = false }
                        }
                    }) {
                        if isRefreshing {
                            ProgressView().tint(.cyan)
                        } else {
                            Image(systemName: "arrow.clockwise")
                        }
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    HStack(spacing: 12) {
                        Button {
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                            showRoleProfilesSheet = true
                        } label: {
                            Image(systemName: "gearshape.fill")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundColor(.cyan)
                        }
                        .accessibilityLabel("角色模型與思考深度設定")
                        Button("完成") { dismiss() }
                    }
                }
            }
            .task {
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                    await onRefresh()
                }
            }
            .sheet(item: $selectedSubagentForLog) { sub in
                SubagentLogViewerSheet(subagent: sub)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .sheet(item: $selectedActionForTerminal) { actionItem in
                HerdrTerminalMonitorSheet(actionItem: actionItem)
                    .presentationDetents([.fraction(0.8), .large])
                    .presentationDragIndicator(.visible)
            }
            .sheet(item: $selectableTextItem) { item in
                SelectableTextSheetView(title: item.title, text: item.text)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .sheet(isPresented: $showRoleProfilesSheet) {
                RoleProfilesSettingsSheet()
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
        }
        .preferredColorScheme(.dark)
    }

    private func subagentCard(for sub: ActiveSubagentItem) -> some View {
        let elapsedStr = formatElapsed(sub.elapsedSeconds)
        let statusText = elapsedStr.isEmpty ? "工作中" : "工作中 · \(elapsedStr)"

        return Button {
            selectedSubagentForLog = sub
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Circle()
                        .fill(Color.green)
                        .frame(width: 8, height: 8)
                    Text(sub.role)
                        .font(.system(size: 14, weight: .bold))
                        .foregroundColor(.white)
                        .lineLimit(1)
                    Text(statusText)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.green)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2.5)
                        .background(Capsule().fill(Color.green.opacity(0.16)))
                    Spacer(minLength: 4)
                    if sub.toolCount > 0 {
                        Text("\(sub.toolCount) tools")
                            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                            .foregroundColor(.cyan.opacity(0.9))
                    }
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.white.opacity(0.45))
                }

                if !sub.currentStep.isEmpty {
                    Text("🔧 \(sub.currentStep)")
                        .font(.system(size: 12, weight: .medium, design: .monospaced))
                        .foregroundColor(.cyan.opacity(0.92))
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                }

                if let lastLog = sub.logs.last, !lastLog.isEmpty {
                    Text(lastLog)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundColor(Color(red: 0.65, green: 0.95, blue: 0.72).opacity(0.9))
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(Color.black.opacity(0.45))
                        )
                }
            }
            .padding(13)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(Color(red: 0.09, green: 0.14, blue: 0.20))
                    .overlay(
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .stroke(Color.green.opacity(0.38), lineWidth: 1)
                    )
            )
        }
        .buttonStyle(.plain)
    }

    private func formatElapsed(_ seconds: Int) -> String {
        PendingActionItem.formatDuration(seconds)
    }

    private func statusInfo(for item: PendingActionItem, isHistoryTab: Bool) -> (label: String, color: Color) {
        if isHistoryTab || item.isArchived {
            let reason = item.displayCloseReason
            return (reason.isEmpty ? "已關閉" : "已關閉 · \(reason)", .gray)
        }
        if item.isWaitingDecision {
            return ("待您決策", .orange)
        }
        if item.isNeedsAttention {
            return ("待處理", Color(red: 1.0, green: 0.36, blue: 0.24))
        }
        if item.isIdle {
            return ("長駐待命", .mint)
        }
        if item.isCompleted {
            return ("完工待檢閱", .cyan)
        }
        if item.isRetrying {
            let elapsedStr = formatElapsed(item.effectiveElapsedSeconds)
            let suffix = elapsedStr.isEmpty ? "" : " · \(elapsedStr)"
            return ("重修 \(item.retryCount)/\(item.maxRetries)\(suffix)", .yellow)
        }
        let elapsedStr = formatElapsed(item.effectiveElapsedSeconds)
        let suffix = elapsedStr.isEmpty ? "" : " · \(elapsedStr)"
        return ("執行中\(suffix)", .green)
    }

    private func isCardExpanded(_ item: PendingActionItem, isHistoryTab: Bool) -> Bool {
        if expandedCardIds.contains(item.id) {
            return true
        }
        if collapsedCardIds.contains(item.id) {
            return false
        }
        if isHistoryTab || item.isArchived {
            return false
        }
        return item.isWaitingDecision || item.isRetrying || item.isNeedsAttention
    }

    private func toggleCardExpansion(_ item: PendingActionItem, isHistoryTab: Bool) {
        let currentlyExpanded = isCardExpanded(item, isHistoryTab: isHistoryTab)
        withAnimation(.easeInOut(duration: 0.2)) {
            if currentlyExpanded {
                expandedCardIds.remove(item.id)
                collapsedCardIds.insert(item.id)
            } else {
                collapsedCardIds.remove(item.id)
                expandedCardIds.insert(item.id)
            }
        }
    }

     private func actionCard(for item: PendingActionItem, isHistoryTab: Bool) -> some View {
         let isBusy = busyIds.contains(item.id)
         let st = statusInfo(for: item, isHistoryTab: isHistoryTab)
        let isExpanded = isCardExpanded(item, isHistoryTab: isHistoryTab)
        let canOpenTerminal = !item.agent.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !(item.source.lowercased().hasPrefix("brain"))
        let showRounds = expandedRounds.contains(item.id)
        let draftBinding = Binding<String>(
             get: { customReplies[item.id] ?? "" },
             set: { customReplies[item.id] = $0 }
         )
        let rawTaskTitle = item.taskTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallbackPromptTitle: String = {
            let raw = item.taskPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !raw.isEmpty else { return "" }
            return raw
                .components(separatedBy: .newlines)
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .first { !$0.isEmpty && !$0.hasPrefix("【協調指令規範】") } ?? ""
        }()
        let primaryTitle = !rawTaskTitle.isEmpty ? rawTaskTitle : (!fallbackPromptTitle.isEmpty ? fallbackPromptTitle : "未命名派工任務")
        let workspaceSubtitle = item.title.trimmingCharacters(in: .whitespacesAndNewlines)
        let showWorkspaceSubtitle = !workspaceSubtitle.isEmpty
        let timeLabel = item.formattedTimestamp
        let shortModel = item.modelName.split(separator: "/").last.map(String.init) ?? item.modelName
        let shortSid = String(item.sessionId.prefix(8))
        let hasMetaPills = !shortModel.isEmpty || !item.thinkingLevel.isEmpty || item.contextTokens > 0 || !shortSid.isEmpty

        return VStack(alignment: .leading, spacing: 10) {
            // 1. 雙層標頭列（第 1 層：LLM 提煉任務短標題 + 操作按鈕；第 2 層：狀態膠囊 + 時間 + 專案視窗）
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .top, spacing: 8) {
                    Button(action: {
                        toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                    }) {
                        HStack(alignment: .top, spacing: 7) {
                            Circle()
                                .fill(st.color)
                                .frame(width: 8, height: 8)
                                .padding(.top, 5)
                            Text(primaryTitle)
                                .font(.system(size: 14.5, weight: .bold))
                                .foregroundColor(.white)
                                .lineLimit(isExpanded ? nil : 2)
                                .fixedSize(horizontal: false, vertical: isExpanded)
                                .multilineTextAlignment(.leading)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)

                    Button(action: {
                        toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                    }) {
                        Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(.white.opacity(0.6))
                            .frame(width: 24, height: 24)
                            .background(Circle().fill(Color.white.opacity(0.07)))
                    }
                    .buttonStyle(.plain)
                }

                let cleanShortId = item.shortId.replacingOccurrences(of: "^#+", with: "", options: .regularExpression)
                FlowLayout(horizontalSpacing: 6, verticalSpacing: 5) {
                    if !cleanShortId.isEmpty {
                        let isCopied = (copiedActionId == item.id)
                        Button(action: {
                            UIPasteboard.general.string = item.id
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                            copiedActionId = item.id
                            let targetId = item.id
                            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                                if copiedActionId == targetId {
                                    copiedActionId = nil
                                }
                            }
                        }) {
                            HStack(spacing: 2.5) {
                                Image(systemName: isCopied ? "checkmark" : "number")
                                    .font(.system(size: 8.5, weight: .bold))
                                Text(isCopied ? "已複製" : cleanShortId)
                                    .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                                    .lineLimit(1)
                            }
                            .fixedSize(horizontal: true, vertical: false)
                            .foregroundColor(isCopied ? .green : .white.opacity(0.88))
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 2.5)
                            .background(Capsule().fill(isCopied ? Color.green.opacity(0.18) : Color.white.opacity(0.1)))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("複製完整派工編號 \(item.id)")
                    }

                    Button(action: {
                        toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                    }) {
                        Text(st.label)
                            .font(.system(size: 10.5, weight: .semibold))
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                            .foregroundColor(st.color)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2.5)
                            .background(Capsule().fill(st.color.opacity(0.16)))
                    }
                    .buttonStyle(.plain)

                    if !item.displayRoleBadge.isEmpty {
                        Button(action: {
                            toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                        }) {
                            Text(item.displayRoleBadge)
                                .font(.system(size: 10, weight: .semibold))
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .foregroundColor(.white.opacity(0.85))
                                .padding(.horizontal, 6.5)
                                .padding(.vertical, 2.5)
                                .background(Capsule().fill(Color.white.opacity(0.1)))
                        }
                        .buttonStyle(.plain)
                    }

                    if !item.engine.isEmpty {
                        Button(action: {
                            toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                        }) {
                            Text(item.engine.uppercased())
                                .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .foregroundColor(.cyan.opacity(0.9))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2.5)
                                .background(Capsule().fill(Color.cyan.opacity(0.14)))
                        }
                        .buttonStyle(.plain)
                    }

                    if !isHistoryTab && item.sessionAlive {
                        Button(action: {
                            toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                        }) {
                            Text("🟢 長駐")
                                .font(.system(size: 9.5, weight: .bold))
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .foregroundColor(.mint)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2.5)
                                .background(Capsule().fill(Color.mint.opacity(0.14)))
                        }
                        .buttonStyle(.plain)
                    }

                    if item.roundNo > 1 {
                        Button(action: {
                            toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                        }) {
                            Text("第 \(item.roundNo) 輪")
                                .font(.system(size: 10, weight: .bold))
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .foregroundColor(.cyan)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2.5)
                                .background(Capsule().fill(Color.cyan.opacity(0.16)))
                        }
                        .buttonStyle(.plain)
                    }
                }

                // 第 3 層：輕量純文字指標列（建立時間 · 總耗時 · 工具次數 · 工作區路徑，徹底告別擠壓換行）
                let totalElapsedStr = !item.isWorking ? formatElapsed(item.effectiveElapsedSeconds) : ""
                let showTools = (isHistoryTab || item.isArchived || item.isCompleted) && item.toolCount > 0
                if !timeLabel.isEmpty || !totalElapsedStr.isEmpty || showTools || showWorkspaceSubtitle {
                    Button(action: {
                        toggleCardExpansion(item, isHistoryTab: isHistoryTab)
                    }) {
                        HStack(spacing: 8) {
                            if !timeLabel.isEmpty {
                                HStack(spacing: 3) {
                                    Image(systemName: "clock")
                                        .font(.system(size: 9.5))
                                    Text(timeLabel)
                                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                                        .lineLimit(1)
                                }
                                .foregroundColor(.white.opacity(0.6))
                                .fixedSize(horizontal: true, vertical: false)
                            }

                            if !totalElapsedStr.isEmpty {
                                HStack(spacing: 3) {
                                    Image(systemName: "timer")
                                        .font(.system(size: 9.5))
                                    Text(totalElapsedStr)
                                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                                        .lineLimit(1)
                                }
                                .foregroundColor(.cyan.opacity(0.85))
                                .fixedSize(horizontal: true, vertical: false)
                            }

                            if showTools {
                                HStack(spacing: 3) {
                                    Image(systemName: "wrench.and.screwdriver")
                                        .font(.system(size: 9))
                                    Text("\(item.toolCount) 次")
                                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                                        .lineLimit(1)
                                }
                                .foregroundColor(.white.opacity(0.62))
                                .fixedSize(horizontal: true, vertical: false)
                            }

                            if showWorkspaceSubtitle {
                                HStack(spacing: 3) {
                                    Image(systemName: "terminal")
                                        .font(.system(size: 9))
                                    Text(workspaceSubtitle)
                                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                                        .lineLimit(1)
                                        .truncationMode(.tail)
                                }
                                .foregroundColor(.white.opacity(0.55))
                            }

                            Spacer(minLength: 0)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.plain)
                }
            }

            // 1.5 模型 / 思考強度 / Token / Session ID 自動換行規格膠囊列（防截斷）
            if hasMetaPills {
                let tokText = item.contextTokens >= 1000
                    ? String(format: "%.1fk tok", Double(item.contextTokens) / 1000.0)
                    : "\(item.contextTokens) tok"
                let metaBadges: [(id: String, icon: String, text: String, color: Color, mono: Bool)] = [
                    !shortModel.isEmpty ? ("model", "cpu", shortModel, .purple, false) : nil,
                    !item.thinkingLevel.isEmpty ? ("think", "brain.head.profile", item.thinkingLevel, .orange, false) : nil,
                    item.contextTokens > 0 ? ("tok", "gauge.with.dots.needle.33percent", tokText, .cyan, true) : nil,
                    (isExpanded && !shortSid.isEmpty) ? ("sid", "number", "#\(shortSid)", .white, true) : nil
                ].compactMap { $0 }

                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 5) {
                        ForEach(metaBadges, id: \.id) { b in
                            Label(b.text, systemImage: b.icon)
                                .font(.system(size: 10.5, weight: .semibold, design: b.mono ? .monospaced : .default))
                                .foregroundColor(b.color.opacity(0.95))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2.5)
                                .background(Capsule().fill(b.color.opacity(0.15)))
                        }
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 5) {
                            ForEach(Array(metaBadges.prefix(2)), id: \.id) { b in
                                Label(b.text, systemImage: b.icon)
                                    .font(.system(size: 10.5, weight: .semibold, design: b.mono ? .monospaced : .default))
                                    .foregroundColor(b.color.opacity(0.95))
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2.5)
                                    .background(Capsule().fill(b.color.opacity(0.15)))
                            }
                        }
                        if metaBadges.count > 2 {
                            HStack(spacing: 5) {
                                ForEach(Array(metaBadges.dropFirst(2)), id: \.id) { b in
                                    Label(b.text, systemImage: b.icon)
                                        .font(.system(size: 10.5, weight: .semibold, design: b.mono ? .monospaced : .default))
                                        .foregroundColor(b.color.opacity(0.95))
                                        .padding(.horizontal, 7)
                                        .padding(.vertical, 2.5)
                                        .background(Capsule().fill(b.color.opacity(0.15)))
                                }
                            }
                        }
                    }
                }
            }

            if isExpanded {
                // 2. 前幾輪歷史紀錄摺疊區（多輪蓋樓）
                if !item.rounds.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Button(action: {
                            if showRounds {
                                expandedRounds.remove(item.id)
                            } else {
                                expandedRounds.insert(item.id)
                            }
                        }) {
                            HStack(spacing: 5) {
                                Image(systemName: showRounds ? "chevron.down" : "chevron.right")
                                    .font(.system(size: 10, weight: .bold))
                                Text("📂 查看前 \(item.rounds.count) 輪派工與驗收紀錄")
                                    .font(.system(size: 12, weight: .semibold))
                                Spacer()
                            }
                            .foregroundColor(.cyan.opacity(0.88))
                        }
                        .buttonStyle(.plain)

                        if showRounds {
                            VStack(alignment: .leading, spacing: 8) {
                                ForEach(item.rounds, id: \.roundNo) { r in
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text("第 \(r.roundNo) 輪 · \(r.taskPrompt)")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundColor(.white.opacity(0.88))
                                            .textSelection(.enabled)
                                        if !r.summary.isEmpty {
                                            MarkdownMessageView(content: r.summary)
                                        }
                                    }
                                    .padding(8)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .background(
                                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                                            .fill(Color.white.opacity(0.05))
                                    )
                                }
                            }
                        }
                    }
                }

                // 3. 三段式區塊 A：📋 需求（優先顯示 LLM 解析精煉後的需求重點）
                let requirementBody = item.taskSummary.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    ? item.taskPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
                    : item.taskSummary.trimmingCharacters(in: .whitespacesAndNewlines)
                if !requirementBody.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("📋 需求")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(Color(red: 0.58, green: 0.77, blue: 0.99))
                        MarkdownMessageView(content: requirementBody)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(Color.white.opacity(0.045))
                    )
                }

                // 4. 三段式區塊 B：⏳ 進度（移除冗雜工具流水帳，僅保留高價值階段動態與打回資訊）
                let progressText: String = {
                    if item.isRetrying && !item.rejectReason.isEmpty {
                        return "⚠️ 品管打回第 \(item.retryCount)/\(item.maxRetries) 次重修：\(item.rejectReason)"
                    }
                    if item.isWorking {
                        let rawPreview = item.livePreview.trimmingCharacters(in: .whitespacesAndNewlines)
                        let preview = rawPreview.replacingOccurrences(
                            of: #"^\[\d{2}:\d{2}:\d{2}\]\s*"#,
                            with: "",
                            options: .regularExpression
                        )
                        return preview.isEmpty ? "工人正在執行任務中..." : preview
                    }
                    let durStr = formatElapsed(item.effectiveElapsedSeconds)
                    if !durStr.isEmpty {
                        return item.isWaitingDecision
                            ? "已執行 \(durStr)，暫停等待主人決策拍板"
                            : "已完成驗收（總耗時 \(durStr)）"
                    }
                    return item.isWaitingDecision ? "暫停等待主人決策拍板" : "已完成驗收"
                }()
                VStack(alignment: .leading, spacing: 4) {
                    Text("⏳ 進度")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundColor(item.isRetrying ? .yellow : Color(red: 0.43, green: 0.91, blue: 0.72))
                    MarkdownMessageView(content: progressText)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(item.isRetrying ? Color.yellow.opacity(0.11) : Color.white.opacity(0.045))
                )

                // 5. 三段式區塊 C：執行中顯示「即時動態」，正式結案後才顯示綠色「✅ 結果」框
                let rawResultBody = (item.isCompleted || isHistoryTab) && !item.summary.isEmpty ? item.summary : item.question
                let isPlaceholderQuestion = item.isWorking && (
                    rawResultBody.hasPrefix("🔨") || rawResultBody.hasPrefix("🔁") || rawResultBody == "工人正在執行任務..."
                )
                let resultBody = isPlaceholderQuestion ? "" : rawResultBody
                let isSectionCompleted = !item.isWorking && (item.isCompleted || isHistoryTab)

                if !resultBody.isEmpty || canOpenTerminal {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(item.isWorking ? "📡 即時動態" : (isSectionCompleted ? "✅ 結果" : "💬 回覆與動態"))
                                .font(.system(size: 11, weight: .bold))
                                .foregroundColor(
                                    item.isWorking
                                        ? .cyan
                                        : (isSectionCompleted ? Color(red: 0.43, green: 0.91, blue: 0.72) : Color(red: 0.99, green: 0.83, blue: 0.30))
                                )
                            Spacer()
                            if canOpenTerminal {
                                Button(action: {
                                    selectedActionForTerminal = item
                                }) {
                                    HStack(spacing: 4) {
                                        Image(systemName: "terminal.fill")
                                            .font(.system(size: 10.5))
                                        Text("終端機實況")
                                            .font(.system(size: 11, weight: .semibold))
                                    }
                                    .foregroundColor(.cyan)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3.5)
                                    .background(Capsule().fill(Color.cyan.opacity(0.14)))
                                }
                                .buttonStyle(.plain)
                            }
                        }

                        if !resultBody.isEmpty {
                            MarkdownMessageView(content: resultBody)
                        } else if canOpenTerminal {
                            Text("點擊右上角「終端機實況」可大視窗唯讀監看終端輸出與工具軌跡")
                                .font(.system(size: 11.5))
                                .foregroundColor(.white.opacity(0.55))
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(isSectionCompleted ? Color.green.opacity(0.10) : Color.white.opacity(0.045))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .stroke(isSectionCompleted ? Color.green.opacity(0.32) : Color.clear, lineWidth: 1)
                            )
                    )
                }
            }
            // 7. 待決策選項按鈕（支援多題分組勾選合併送出，或單題一鍵直出）
            if item.isWaitingDecision && !isHistoryTab {
                if item.questionItems.count >= 2 {
                    let itemAnswers = selectedQuestionAnswers[item.id] ?? [:]
                    let answeredCount = item.questionItems.filter { !(itemAnswers[$0.id] ?? "").isEmpty }.count
                    let extraNote = (customReplies[item.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    let canSubmitCombined = !isBusy && (answeredCount > 0 || !extraNote.isEmpty)

                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(item.questionItems) { qItem in
                            let chosen = itemAnswers[qItem.id] ?? ""
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(spacing: 6) {
                                    Text(qItem.title)
                                        .font(.system(size: 12.5, weight: .bold))
                                        .foregroundColor(.cyan)
                                    Spacer()
                                    if !chosen.isEmpty {
                                        Image(systemName: "checkmark.circle.fill")
                                            .font(.system(size: 12))
                                            .foregroundColor(.green)
                                    }
                                }
                                ForEach(qItem.options, id: \.self) { opt in
                                    let isSelected = (chosen == opt)
                                    Button(action: {
                                        var currentMap = selectedQuestionAnswers[item.id] ?? [:]
                                        if isSelected {
                                            currentMap.removeValue(forKey: qItem.id)
                                        } else {
                                            currentMap[qItem.id] = opt
                                        }
                                        selectedQuestionAnswers[item.id] = currentMap
                                    }) {
                                        HStack(spacing: 8) {
                                            Image(systemName: isSelected ? "largecircle.fill.circle" : "circle")
                                                .font(.system(size: 13))
                                                .foregroundColor(isSelected ? .cyan : .white.opacity(0.5))
                                            Text(opt)
                                                .font(.system(size: 12.5, weight: .semibold))
                                                .foregroundColor(.white)
                                                .multilineTextAlignment(.leading)
                                            Spacer()
                                        }
                                        .padding(.horizontal, 11)
                                        .padding(.vertical, 8)
                                        .background(
                                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                                .fill(isSelected ? Color.cyan.opacity(0.24) : Color.white.opacity(0.06))
                                                .overlay(
                                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                                        .stroke(isSelected ? Color.cyan.opacity(0.75) : Color.white.opacity(0.14), lineWidth: 1)
                                                )
                                        )
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(isBusy)
                                }
                            }
                            .padding(10)
                            .background(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .fill(Color.white.opacity(0.04))
                            )
                        }

                        HStack(spacing: 8) {
                            TextField("補充說明（選填）...", text: draftBinding)
                                .font(.system(size: 13))
                                .foregroundColor(.white)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                                .background(
                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                        .fill(Color.white.opacity(0.07))
                                )

                            Button(action: {
                                var lines: [String] = []
                                for qItem in item.questionItems {
                                    if let ans = itemAnswers[qItem.id], !ans.isEmpty {
                                        lines.append("\(qItem.id): \(ans)")
                                    }
                                }
                                if !extraNote.isEmpty {
                                    lines.append("補充說明: \(extraNote)")
                                }
                                let combined = lines.joined(separator: "\n")
                                guard !combined.isEmpty else { return }
                                selectedQuestionAnswers.removeValue(forKey: item.id)
                                submit(item: item, answer: combined, dismiss: false, actionMode: nil, isFromHistory: false)
                            }) {
                                Text(isBusy ? "送出中" : "送出回覆 (\(answeredCount)/\(item.questionItems.count))")
                                    .font(.system(size: 13, weight: .bold))
                                    .foregroundColor(.white)
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 8)
                                    .background(Capsule().fill(canSubmitCombined ? Color.cyan.opacity(0.88) : Color.white.opacity(0.16)))
                            }
                            .buttonStyle(.plain)
                            .disabled(!canSubmitCombined)
                        }
                    }
                } else {
                    let singleOptions = item.questionItems.first?.options ?? item.options
                    if !singleOptions.isEmpty {
                        VStack(spacing: 6) {
                            ForEach(singleOptions, id: \.self) { opt in
                                Button(action: {
                                    submit(item: item, answer: opt, dismiss: false, actionMode: nil, isFromHistory: false)
                                }) {
                                    HStack {
                                        Text(opt)
                                            .font(.system(size: 13, weight: .semibold))
                                            .foregroundColor(.white)
                                            .multilineTextAlignment(.leading)
                                        Spacer()
                                        Image(systemName: "paperplane.fill")
                                            .font(.system(size: 11))
                                            .foregroundColor(.cyan)
                                    }
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 9)
                                    .background(
                                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                                            .fill(Color.cyan.opacity(0.14))
                                            .overlay(
                                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                                    .stroke(Color.cyan.opacity(0.35), lineWidth: 1)
                                            )
                                    )
                                }
                                .buttonStyle(.plain)
                                .disabled(isBusy)
                            }
                        }
                    }
                }
            }

            // 8. 底部互動輸入框（單題補充 / 完工原視窗續派修改 / 歷史紀錄喚醒續派）
            if (!item.isWorking && !(item.isWaitingDecision && !isHistoryTab && item.questionItems.count >= 2)) || isHistoryTab {
                let placeholderText = isHistoryTab
                    ? "在此視窗繼續交辦新任務..."
                    : (item.isCompleted ? "不滿意或要加功能？輸入指令直接原視窗續派..." : "或輸入補充決策指令...")
                let buttonTitle = isBusy
                    ? "送出中"
                    : (isHistoryTab ? "喚醒續派" : (item.isCompleted ? "續派" : "送出"))
                let actionMode: String? = (item.isCompleted || isHistoryTab) ? "followup" : nil

                HStack(spacing: 8) {
                    TextField(placeholderText, text: draftBinding)
                        .font(.system(size: 13))
                        .foregroundColor(.white)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                        .background(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .fill(Color.white.opacity(0.07))
                        )

                    Button(action: {
                        let ans = (customReplies[item.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !ans.isEmpty else { return }
                        submit(item: item, answer: ans, dismiss: false, actionMode: actionMode, isFromHistory: isHistoryTab)
                    }) {
                        Text(buttonTitle)
                            .font(.system(size: 13, weight: .bold))
                            .foregroundColor(.white)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 8)
                            .background(Capsule().fill(item.isCompleted || isHistoryTab ? Color.cyan.opacity(0.85) : Color.blue))
                    }
                    .buttonStyle(.plain)
                    .disabled(isBusy || (customReplies[item.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }

            // 9. 卡片底部操作列（帶入討論 + 執行中「中止」＋ 結案關窗 / 結案歸檔 / 歸檔 / 刪除）
            let isCompletedPrimary = item.isCompleted && !isHistoryTab
            let archiveTitle = isHistoryTab
                ? "刪除紀錄"
                : (item.isCompleted ? "⏹️ 關閉 Worker" : "關閉並歸檔")
            HStack(spacing: 8) {
                Button(action: {
                    onDiscussAction(item)
                }) {
                    HStack(spacing: 5) {
                        Image(systemName: "bubble.left.and.text.bubble.right")
                            .font(.system(size: 12, weight: .semibold))
                        Text("帶入討論")
                            .font(.system(size: 13, weight: .bold))
                    }
                    .foregroundColor(.orange)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 9)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(Color.orange.opacity(0.15))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .stroke(Color.orange.opacity(0.4), lineWidth: 1)
                            )
                    )
                }
                .buttonStyle(.plain)
                .disabled(isBusy)

                if item.isWorking && !isHistoryTab {
                    Button(action: {
                        submit(item: item, answer: "", dismiss: false, actionMode: "abort", isFromHistory: false)
                    }) {
                        HStack(spacing: 5) {
                            Image(systemName: "stop.circle.fill")
                                .font(.system(size: 12))
                            Text("中止")
                                .font(.system(size: 13, weight: .bold))
                        }
                        .foregroundColor(.red.opacity(0.95))
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 9)
                        .background(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .fill(Color.red.opacity(0.16))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                        .stroke(Color.red.opacity(0.42), lineWidth: 1)
                                )
                        )
                    }
                    .buttonStyle(.plain)
                    .disabled(isBusy)
                }

                Button(action: {
                    submit(item: item, answer: "", dismiss: true, actionMode: nil, isFromHistory: isHistoryTab)
                }) {
                    HStack(spacing: 6) {
                        Text(archiveTitle)
                            .font(.system(size: 13, weight: .bold))
                    }
                    .foregroundColor(isCompletedPrimary ? .cyan : .white.opacity(0.75))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 9)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(isCompletedPrimary ? Color.cyan.opacity(0.18) : Color.white.opacity(0.06))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .stroke(isCompletedPrimary ? Color.cyan.opacity(0.45) : Color.white.opacity(0.12), lineWidth: 1)
                            )
                    )
                }
                .buttonStyle(.plain)
                .disabled(isBusy)
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(red: 0.11, green: 0.14, blue: 0.22))
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .stroke(st.color.opacity(0.35), lineWidth: 1)
                )
        )
    }

    private func submit(
        item: PendingActionItem,
        answer: String,
        dismiss: Bool,
        actionMode: String?,
        isFromHistory: Bool
    ) {
        busyIds.insert(item.id)
        Task {
            let ok = await onResolve(item, answer, dismiss, actionMode)
            await MainActor.run {
                busyIds.remove(item.id)
                customReplies.removeValue(forKey: item.id)
                if ok && isFromHistory && !dismiss {
                    selectedTab = .active
                }
            }
        }
    }
}

/// 統一派工角色模型與思考深度設定（coding / research / general / reviewer）
private struct RoleProfilesSettingsSheet: View {
    @Environment(\.dismiss) private var dismiss
    @State private var profiles: [String: RoleProfileItem] = RoleProfileItem.defaultProfiles
    @State private var brainCatalog: BrainCatalogResponse? = nil
    @State private var isLoading: Bool = true
    @State private var isSaving: Bool = false
    @State private var statusBanner: String? = nil

    private let roleKeys: [String] = ["coding", "research", "general", "reviewer"]
    private let thinkingOptions: [(id: String, label: String)] = [
        ("low", "low"),
        ("med", "med"),
        ("high", "high"),
    ]

    private var availableEngines: [BrainEngineOption] {
        brainCatalog?.engines ?? [
            BrainEngineOption(id: "agy", label: "Antigravity (agy)", supportsQuota: true, selectedModel: "hydrogen", models: []),
            BrainEngineOption(id: "omp", label: "Oh-My-Pi (omp)", supportsQuota: true, selectedModel: "Gemini-GW-LB/gemini-4-hydrogen", models: [
                BrainModelOption(id: "Gemini-GW-LB/gemini-4-hydrogen", label: "Gemini 4 Hydrogen (LB)"),
                BrainModelOption(id: "Gemini-GW-LB/gemini-4-neon", label: "Gemini 4 Neon (LB)")
            ])
        ]
    }

    private func models(for engineId: String) -> [BrainModelOption] {
        let targetEngine = engineId.isEmpty ? (brainCatalog?.activeEngine ?? "omp") : engineId
        return availableEngines.first(where: { $0.id == targetEngine })?.models ?? []
    }

    private func engineLabel(for engineId: String) -> String {
        if engineId.isEmpty {
            if let active = brainCatalog?.activeEngine, !active.isEmpty {
                return "跟隨主腦 (\(active))"
            }
            return "跟隨主腦"
        }
        return availableEngines.first(where: { $0.id == engineId })?.label ?? engineId
    }

    private func modelLabel(for profile: RoleProfileItem) -> String {
        if profile.model.isEmpty {
            return profile.engine.isEmpty ? "跟隨主腦模型" : "引擎預設模型"
        }
        let list = models(for: profile.engine)
        return list.first(where: { $0.id == profile.model })?.label ?? profile.model
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.05, green: 0.07, blue: 0.14).ignoresSafeArea()

                if isLoading {
                    ProgressView("載入角色設定...")
                        .tint(.cyan)
                        .foregroundColor(.white)
                } else {
                    ScrollView {
                        VStack(spacing: 12) {
                            if let banner = statusBanner {
                                Text(banner)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundColor(.cyan)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .background(RoundedRectangle(cornerRadius: 10).fill(Color.cyan.opacity(0.12)))
                            }

                            ForEach(roleKeys, id: \.self) { roleKey in
                                roleCard(for: roleKey)
                            }
                        }
                        .padding(16)
                    }
                }
            }
            .navigationTitle("角色模型設定")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
            .task {
                await loadData()
            }
        }
        .preferredColorScheme(.dark)
    }

    @ViewBuilder
    private func roleCard(for roleKey: String) -> some View {
        let current = profiles[roleKey] ?? RoleProfileItem.defaultProfiles[roleKey] ?? RoleProfileItem()
        let roleModels = models(for: current.engine)

        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(roleKey)
                    .font(.system(size: 15, weight: .bold, design: .monospaced))
                    .foregroundColor(.white)
                Spacer()
                if isSaving {
                    ProgressView()
                        .scaleEffect(0.75)
                        .tint(.cyan)
                }
            }

            Divider().background(Color.white.opacity(0.12))

            HStack {
                Text("引擎")
                    .font(.system(size: 12.5))
                    .foregroundColor(.white.opacity(0.75))
                Spacer()
                Menu {
                    Button {
                        updateRole(roleKey, engine: "", model: "", thinking: current.thinking)
                    } label: {
                        if current.engine.isEmpty {
                            Label("跟隨主腦", systemImage: "checkmark")
                        } else {
                            Text("跟隨主腦")
                        }
                    }
                    Divider()
                    ForEach(availableEngines) { eng in
                        Button {
                            let validIds = eng.models.map(\.id)
                            let nextModel = validIds.contains(current.model) ? current.model : ""
                            updateRole(roleKey, engine: eng.id, model: nextModel, thinking: current.thinking)
                        } label: {
                            if current.engine == eng.id {
                                Label(eng.label, systemImage: "checkmark")
                            } else {
                                Text(eng.label)
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(engineLabel(for: current.engine))
                            .font(.system(size: 12.5, weight: .semibold))
                        Image(systemName: "chevron.up.chevron.down")
                            .font(.system(size: 9.5, weight: .semibold))
                    }
                    .foregroundColor(.orange)
                }
                .disabled(isSaving)
            }

            HStack {
                Text("模型")
                    .font(.system(size: 12.5))
                    .foregroundColor(.white.opacity(0.75))
                Spacer()
                Menu {
                    Button {
                        updateRole(roleKey, engine: current.engine, model: "", thinking: current.thinking)
                    } label: {
                        let defaultLabel = current.engine.isEmpty ? "跟隨主腦模型" : "引擎預設模型"
                        if current.model.isEmpty {
                            Label(defaultLabel, systemImage: "checkmark")
                        } else {
                            Text(defaultLabel)
                        }
                    }
                    if !roleModels.isEmpty {
                        Divider()
                        ForEach(roleModels) { m in
                            Button {
                                updateRole(roleKey, engine: current.engine, model: m.id, thinking: current.thinking)
                            } label: {
                                if current.model == m.id {
                                    Label(m.label, systemImage: "checkmark")
                                } else {
                                    Text(m.label)
                                }
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(modelLabel(for: current))
                            .font(.system(size: 12.5, weight: .semibold))
                            .lineLimit(1)
                        Image(systemName: "chevron.up.chevron.down")
                            .font(.system(size: 9.5, weight: .semibold))
                    }
                    .foregroundColor(.cyan)
                }
                .disabled(isSaving)
            }

            HStack {
                Text("思考深度")
                    .font(.system(size: 12.5))
                    .foregroundColor(.white.opacity(0.75))
                Spacer()
                Menu {
                    ForEach(thinkingOptions, id: \.id) { opt in
                        Button {
                            updateRole(roleKey, engine: current.engine, model: current.model, thinking: opt.id)
                        } label: {
                            if current.thinking == opt.id {
                                Label(opt.label, systemImage: "checkmark")
                            } else {
                                Text(opt.label)
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(current.thinking.isEmpty ? "med" : current.thinking)
                            .font(.system(size: 12.5, weight: .semibold, design: .monospaced))
                        Image(systemName: "chevron.up.chevron.down")
                            .font(.system(size: 9.5, weight: .semibold))
                    }
                    .foregroundColor(.green)
                }
                .disabled(isSaving)
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(red: 0.11, green: 0.14, blue: 0.22))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(Color.white.opacity(0.10), lineWidth: 1)
                )
        )
    }

    private func loadData() async {
        isLoading = true
        async let cfgTask = MacMiniAPIClient.shared.fetchAutoDispatchConfig()
        async let catTask = MacMiniAPIClient.shared.fetchBrainOptions()
        let (cfg, cat) = await (cfgTask, catTask)
        if let cfg {
            profiles = cfg.roleProfiles
        }
        if let cat {
            brainCatalog = cat
        }
        isLoading = false
    }

    private func updateRole(_ roleKey: String, engine: String, model: String, thinking: String) {
        var next = profiles
        next[roleKey] = RoleProfileItem(engine: engine, model: model, thinking: thinking)
        profiles = next
        statusBanner = nil
        Task {
            isSaving = true
            if let updated = await MacMiniAPIClient.shared.updateAutoDispatchConfig(roleProfiles: next) {
                profiles = updated.roleProfiles
                statusBanner = "已同步更新 \(roleKey) 角色設定"
            } else {
                statusBanner = "儲存失敗，請確認 Mac mini 連線"
            }
            isSaving = false
        }
    }
}

/// Herdr 派工終端機大視窗即時唯讀監看抽屜（每 2 秒自動輪詢最新終端輸出、頂部結構化工具軌跡列與自動捲動追隨）。
private struct HerdrTerminalMonitorSheet: View {
    let actionItem: PendingActionItem
    @Environment(\.dismiss) private var dismiss

    @State private var detail: HerdrAgentTerminalResponse? = nil
    @State private var isLoading: Bool = true
    @State private var wrapLines: Bool = true
    @State private var showTimestamp: Bool = true
    @State private var followTail: Bool = true
    @State private var copiedAll: Bool = false
    @State private var loadFailed: Bool = false

    private var displayTitle: String {
        let t = actionItem.displayTaskTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? actionItem.title : t
    }

    private var workspaceLabel: String {
        let w = (detail?.title ?? actionItem.title).trimmingCharacters(in: .whitespacesAndNewlines)
        return w
    }

    private var currentStatus: String {
        let raw = (detail?.status ?? actionItem.status).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return raw.isEmpty ? "unknown" : raw
    }

    private var isWorking: Bool {
        currentStatus == "working" || currentStatus == "retrying"
    }

    private var statusBadge: (label: String, color: Color) {
        switch currentStatus {
        case "working":
            return ("執行中", .green)
        case "retrying":
            return ("重修中", .yellow)
        case "waiting_decision", "blocked":
            return ("待決策", .orange)
        case "completed", "idle", "done":
            return ("已完成", .cyan)
        default:
            return (currentStatus.uppercased(), .gray)
        }
    }

    private var elapsedSeconds: Int {
        max(detail?.elapsedSeconds ?? 0, actionItem.effectiveElapsedSeconds)
    }

    private var formattedElapsed: String {
        PendingActionItem.formatDuration(elapsedSeconds, zeroText: "0s")
    }

    private var toolCalls: [String] {
        if let live = detail?.toolCalls, !live.isEmpty {
            return live
        }
        return actionItem.toolCalls
    }

    private var toolCount: Int {
        max(detail?.toolCount ?? 0, actionItem.toolCount, toolCalls.count)
    }

    private var terminalText: String {
        if let t = detail?.terminal, !t.isEmpty {
            return t
        }
        return actionItem.terminalTail
    }

    private var terminalLines: [String] {
        let raw = terminalText
        guard !raw.isEmpty else { return [] }
        let lines = raw.components(separatedBy: .newlines)
        if showTimestamp {
            return lines
        }
        return lines.map { line in
            line.replacingOccurrences(
                of: #"^\[\d{2}:\d{2}:\d{2}\]\s*"#,
                with: "",
                options: .regularExpression
            )
        }
    }

    private func lineColor(_ line: String) -> Color {
        let low = line.lowercased()
        if line.contains("⚠️") || line.contains("❌") || low.contains("error") || low.contains("failed") || low.contains("traceback") {
            return Color(red: 1.0, green: 0.52, blue: 0.48)
        }
        if line.contains("✅") || low.contains("passed") || low.contains("succeeded") {
            return Color(red: 0.45, green: 0.94, blue: 0.62)
        }
        if line.contains("🔧") || line.hasPrefix("$ ") || line.hasPrefix("❯ ") {
            return .cyan
        }
        return Color(red: 0.72, green: 0.95, blue: 0.78)
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.04, green: 0.05, blue: 0.08).ignoresSafeArea()

                VStack(spacing: 10) {
                    // 1. 頂部結構化工具軌跡列（狀態 + 累計耗時 + 最近工具呼叫軌跡）
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(alignment: .center, spacing: 8) {
                            Text(displayTitle)
                                .font(.system(size: 14.5, weight: .bold))
                                .foregroundColor(.white)
                                .lineLimit(2)
                            Spacer(minLength: 6)
                            HStack(spacing: 4) {
                                Circle()
                                    .fill(statusBadge.color)
                                    .frame(width: 7, height: 7)
                                Text(statusBadge.label)
                                    .font(.system(size: 11, weight: .bold))
                                    .foregroundColor(statusBadge.color)
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3.5)
                            .background(Capsule().fill(statusBadge.color.opacity(0.16)))
                        }

                        HStack(spacing: 10) {
                            Label(formattedElapsed, systemImage: "timer")
                                .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                                .foregroundColor(.cyan)

                            if toolCount > 0 {
                                Label("\(toolCount) 次工具", systemImage: "wrench.and.screwdriver")
                                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                                    .foregroundColor(.purple.opacity(0.95))
                            }

                            if !workspaceLabel.isEmpty {
                                Text(workspaceLabel)
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundColor(.white.opacity(0.55))
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                            }

                            Spacer()
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .background(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(Color.white.opacity(0.06))
                            .overlay(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .stroke(Color.white.opacity(0.09), lineWidth: 1)
                            )
                    )

                    // 2. 唯讀檢視輔助工具列（自動換行、追隨最新行、一鍵複製全文）
                    HStack(spacing: 8) {
                        Toggle("顯示時間", isOn: $showTimestamp)
                            .toggleStyle(.button)
                            .font(.caption)
                            .tint(.orange)

                        Toggle("自動換行", isOn: $wrapLines)
                            .toggleStyle(.button)
                            .font(.caption)
                            .tint(.cyan)

                        Toggle("追隨最新", isOn: $followTail)
                            .toggleStyle(.button)
                            .font(.caption)
                            .tint(.green)
                        Spacer()

                        Button {
                            UIPasteboard.general.string = terminalText
                            copiedAll = true
                            DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) {
                                copiedAll = false
                            }
                        } label: {
                            Label(copiedAll ? "已複製全文" : "複製全文", systemImage: copiedAll ? "checkmark" : "doc.on.doc")
                                .font(.caption.weight(.semibold))
                                .foregroundColor(copiedAll ? .green : .cyan)
                                .padding(.horizontal, 9)
                                .padding(.vertical, 5)
                                .background(Capsule().fill((copiedAll ? Color.green : Color.cyan).opacity(0.16)))
                        }
                        .buttonStyle(.plain)
                        .disabled(terminalText.isEmpty)
                    }

                    // 3. 深色等寬終端機唯讀輸出區（自動捲動追隨最新一行）
                    if isLoading && terminalLines.isEmpty {
                        Spacer()
                        ProgressView("正在連線讀取終端機畫面...")
                            .tint(.cyan)
                        Spacer()
                    } else if terminalLines.isEmpty {
                        Spacer()
                        VStack(spacing: 8) {
                            Image(systemName: "terminal")
                                .font(.system(size: 28))
                                .foregroundColor(.white.opacity(0.35))
                            Text(loadFailed ? "終端機視窗已關閉或暫無可讀取輸出" : "目前終端機尚無可視輸出紀錄")
                                .font(.subheadline)
                                .foregroundColor(.secondary)
                        }
                        Spacer()
                    } else {
                        ScrollViewReader { proxy in
                            ScrollView(wrapLines ? [.vertical] : [.vertical, .horizontal]) {
                                LazyVStack(alignment: .leading, spacing: 3) {
                                    ForEach(Array(terminalLines.enumerated()), id: \.offset) { idx, line in
                                        Text(line.isEmpty ? " " : line)
                                            .font(.system(size: 11.5, design: .monospaced))
                                            .foregroundColor(lineColor(line))
                                            .fixedSize(horizontal: !wrapLines, vertical: false)
                                            .frame(maxWidth: wrapLines ? .infinity : nil, alignment: .leading)
                                            .textSelection(.enabled)
                                            .id(idx)
                                    }
                                    Color.clear
                                        .frame(height: 1)
                                        .id("terminal_bottom")
                                }
                                .padding(12)
                            }
                            .background(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .fill(Color.black.opacity(0.82))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                                            .stroke(Color.white.opacity(0.10), lineWidth: 1)
                                    )
                            )
                            .onAppear {
                                if followTail {
                                    proxy.scrollTo("terminal_bottom", anchor: .bottom)
                                }
                            }
                            .onChange(of: terminalText) { _, _ in
                                if followTail {
                                    withAnimation(.easeOut(duration: 0.15)) {
                                        proxy.scrollTo("terminal_bottom", anchor: .bottom)
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(14)
            }
            .navigationTitle("終端機實況（唯讀）")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        Task { await reload() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("關閉") { dismiss() }
                        .bold()
                }
            }
            .task {
                await reload()
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 2_000_000_000)
                    await reload()
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    private func reload() async {
        let targetAgent = actionItem.agent.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !targetAgent.isEmpty else {
            await MainActor.run {
                self.isLoading = false
                self.loadFailed = true
            }
            return
        }
        let fetched = await MacMiniAPIClient.shared.fetchHerdrAgentTerminal(agent: targetAgent, lines: 140)
        await MainActor.run {
            if let fetched {
                self.detail = fetched
                self.loadFailed = false
            } else if self.detail == nil {
                self.loadFailed = true
            }
            self.isLoading = false
        }
    }
}

/// 運行中子代理即時終端機與工具執行 Log 檢視面板（支援 2.5 秒自動輪詢與手動刷新）。
private struct SubagentLogViewerSheet: View {
    let subagent: ActiveSubagentItem
    @Environment(\.dismiss) private var dismiss

    @State private var detail: SubagentLogsResponse? = nil
    @State private var isLoading: Bool = true
    @State private var wrapLines: Bool = true
    @State private var tailCount: Int = 60
    @State private var selectableTextItem: SelectableTextItem? = nil

    private var currentRole: String {
        detail?.role ?? subagent.role
    }

    private var currentStatus: String {
        detail?.status ?? subagent.status
    }

    private var isWorking: Bool {
        currentStatus == "working"
    }

    private var displayedLogs: [String] {
        detail?.logs ?? subagent.logs
    }

    private func lineColor(_ line: String) -> Color {
        let low = line.lowercased()
        if line.contains("⚠️") || low.contains("error") || low.contains("fail") || low.contains("traceback") {
            return Color(red: 1.0, green: 0.50, blue: 0.45)
        }
        if line.contains("✅") {
            return Color(red: 0.45, green: 0.92, blue: 0.58)
        }
        if line.contains("🔧") {
            return .cyan
        }
        return Color(white: 0.86)
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.05, green: 0.06, blue: 0.09).ignoresSafeArea()

                VStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(currentRole)
                                .font(.system(size: 15, weight: .bold))
                                .foregroundColor(.white)
                                .lineLimit(2)
                            Spacer()
                            Text(isWorking ? "WORKING" : "FINISHED")
                                .font(.system(size: 11, weight: .bold, design: .rounded))
                                .foregroundColor(isWorking ? .green : .cyan)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background((isWorking ? Color.green : Color.cyan).opacity(0.16))
                                .cornerRadius(6)
                        }
                        let elapsed = detail?.elapsedSeconds ?? subagent.elapsedSeconds
                        let tools = detail?.toolCount ?? subagent.toolCount
                        Text("ID: \(subagent.conversationId.prefix(8))…  ·  已運行 \(elapsed)s  ·  工具 \(tools) 次")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(.secondary)

                        let step = detail?.currentStep ?? subagent.currentStep
                        if !step.isEmpty {
                            Text("🔧 \(step)")
                                .font(.system(size: 12, weight: .medium, design: .monospaced))
                                .foregroundColor(.cyan.opacity(0.92))
                                .lineLimit(2)
                        }
                    }
                    .padding(12)
                    .background(RoundedRectangle(cornerRadius: 12).fill(Color.white.opacity(0.06)))

                    HStack(spacing: 10) {
                        Toggle("自動換行", isOn: $wrapLines)
                            .toggleStyle(.button)
                            .font(.caption)
                            .tint(.cyan)
                        Button {
                            selectableTextItem = SelectableTextItem(
                                title: currentRole,
                                text: displayedLogs.joined(separator: "\n")
                            )
                        } label: {
                            Label("選取文字", systemImage: "selection.pin.in.out")
                                .font(.caption.weight(.semibold))
                                .foregroundColor(.cyan)
                        }
                        .disabled(displayedLogs.isEmpty)
                        Spacer()
                        if tailCount < 150 {
                            Button("載入更多") {
                                tailCount = 150
                                Task { await reload() }
                            }
                            .font(.caption)
                            .foregroundColor(.cyan)
                        }
                    }

                    if isLoading && displayedLogs.isEmpty {
                        Spacer()
                        ProgressView("載入子代理即時 Log...")
                            .tint(.cyan)
                        Spacer()
                    } else if displayedLogs.isEmpty {
                        Spacer()
                        Text("目前尚無工具或終端機輸出紀錄")
                            .font(.subheadline)
                            .foregroundColor(.secondary)
                        Spacer()
                    } else {
                        ScrollView(wrapLines ? [.vertical] : [.vertical, .horizontal]) {
                            LazyVStack(alignment: .leading, spacing: 4) {
                                ForEach(Array(displayedLogs.enumerated()), id: \.offset) { _, line in
                                    Text(line)
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .foregroundColor(lineColor(line))
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .textSelection(.enabled)
                                }
                            }
                            .padding(12)
                        }
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.black.opacity(0.65)))
                    }
                }
                .padding(16)
            }
            .navigationTitle("子代理即時 Log")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        Task { await reload() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .bold()
                }
            }
            .sheet(item: $selectableTextItem) { item in
                SelectableTextSheetView(title: item.title, text: item.text)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .task {
                await reload()
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 2_500_000_000)
                    await reload()
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    private func reload() async {
        let fetched = await MacMiniAPIClient.shared.fetchSubagentLogs(
            conversationId: subagent.conversationId,
            tail: tailCount
        )
        await MainActor.run {
            if let fetched {
                self.detail = fetched
            }
            self.isLoading = false
        }
    }
}

// MARK: - 大腦 Context 分層明細抽屜 (分層佔比 + 雙模式排序 + 單則按需展開原文)
struct BrainContextDetailSheetView: View {
    enum SortOrder: String, CaseIterable {
        case chronological = "chronological"
        case tokenDesc = "token_desc"

        var title: String {
            switch self {
            case .chronological: return "時間順序（預設）"
            case .tokenDesc: return "Token 佔用降序"
            }
        }

        var icon: String {
            switch self {
            case .chronological: return "clock"
            case .tokenDesc: return "arrow.down.wide.short"
            }
        }
    }

    @Environment(\.dismiss) private var dismiss
    @State private var snapshot: BrainContextSnapshot? = nil
    @State private var isLoading: Bool = true
    @State private var errorMessage: String? = nil
    @State private var selectedLayerFilter: String = "all"
    @State private var sortOrder: SortOrder = .chronological
    @State private var expandedItemId: String? = nil
    @State private var loadingItemId: String? = nil
    @State private var itemDetailsCache: [String: BrainContextSelectedItem] = [:]
    @State private var copiedItemId: String? = nil

    private var filteredItems: [BrainContextItem] {
        let all = snapshot?.items ?? []
        let filtered = selectedLayerFilter == "all" ? all : all.filter { $0.layer == selectedLayerFilter }
        switch sortOrder {
        case .chronological:
            return filtered
        case .tokenDesc:
            return filtered.sorted { lhs, rhs in
                if lhs.tokens != rhs.tokens {
                    return lhs.tokens > rhs.tokens
                }
                return false
            }
        }
    }

    private func layerColor(_ key: String) -> Color {
        switch key {
        case "system": return .purple
        case "tools": return .blue
        case "messages": return .cyan
        case "tool_outputs": return .orange
        default: return .gray
        }
    }

    private func computedPercent(_ item: BrainContextItem) -> Double {
        if let p = item.percent {
            return p
        }
        let total = snapshot?.totalTokens ?? 0
        guard total > 0 else { return 0 }
        return (Double(item.tokens) / Double(total)) * 100.0
    }

    private func isHeavyItem(_ item: BrainContextItem) -> Bool {
        if let heavy = item.isHeavy {
            return heavy
        }
        return computedPercent(item) > 10.0 || item.tokens > 15_000
    }

    private func copyFullText(for itemId: String, text: String) {
        UIPasteboard.general.string = text
        copiedItemId = itemId
        Task {
            try? await Task.sleep(nanoseconds: 1_600_000_000)
            await MainActor.run {
                if copiedItemId == itemId {
                    copiedItemId = nil
                }
            }
        }
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.05, green: 0.06, blue: 0.09).ignoresSafeArea()

                if isLoading && snapshot == nil {
                    VStack(spacing: 12) {
                        ProgressView("正在分析大腦 Context 結構...")
                            .tint(.cyan)
                    }
                } else if let err = errorMessage, snapshot == nil {
                    VStack(spacing: 12) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.title2)
                            .foregroundColor(.orange)
                        Text(err)
                            .font(.subheadline)
                            .foregroundColor(.secondary)
                        Button("重試") {
                            Task { await loadOverview() }
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.cyan)
                    }
                    .padding()
                } else if let snap = snapshot {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 14) {
                            // 1. 總覽與分層佔比卡片
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    Label("Context Window 分層佔比", systemImage: "chart.bar.xaxis")
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundColor(.white)
                                    Spacer()
                                    Text(String(format: "%.1f%%", snap.usagePercent))
                                        .font(.system(size: 15, weight: .bold, design: .rounded))
                                        .foregroundColor(.cyan)
                                }

                                Text("\(snap.totalTokens.formatted()) / \(snap.contextLimit.formatted()) tokens  ·  Session \(String(snap.sessionId.prefix(8)))")
                                    .font(.caption2)
                                    .foregroundColor(.secondary)

                                // 堆疊比例條
                                GeometryReader { geo in
                                    HStack(spacing: 2) {
                                        ForEach(snap.layers) { layer in
                                            if layer.tokens > 0 && snap.totalTokens > 0 {
                                                let ratio = CGFloat(layer.tokens) / CGFloat(max(1, snap.totalTokens))
                                                RoundedRectangle(cornerRadius: 3)
                                                    .fill(layerColor(layer.key))
                                                    .frame(width: max(4, (geo.size.width - 6) * ratio), height: 9)
                                            }
                                        }
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .background(Capsule().fill(Color.white.opacity(0.08)).frame(height: 9))
                                }
                                .frame(height: 9)

                                Divider().background(Color.white.opacity(0.08))

                                ForEach(snap.layers) { layer in
                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack {
                                            Circle()
                                                .fill(layerColor(layer.key))
                                                .frame(width: 8, height: 8)
                                            Text(layer.label)
                                                .font(.system(size: 13, weight: .semibold))
                                                .foregroundColor(.white)
                                            Text("(\(layer.itemCount))")
                                                .font(.caption2)
                                                .foregroundColor(.secondary)
                                            Spacer()
                                            Text("\(layer.tokens.formatted()) tok · \(String(format: "%.1f%%", layer.percent))")
                                                .font(.system(size: 12, weight: .medium, design: .monospaced))
                                                .foregroundColor(layerColor(layer.key))
                                        }
                                        GeometryReader { geo in
                                            ZStack(alignment: .leading) {
                                                Capsule().fill(Color.white.opacity(0.08)).frame(height: 5)
                                                Capsule()
                                                    .fill(layerColor(layer.key))
                                                    .frame(width: max(4, geo.size.width * CGFloat(min(1.0, max(0.0, layer.percent / 100.0)))), height: 5)
                                            }
                                        }
                                        .frame(height: 5)
                                    }
                                }
                            }
                            .padding(14)
                            .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color.white.opacity(0.05)))
                            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.white.opacity(0.08), lineWidth: 1))

                            // 2. 分層篩選膠囊
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 8) {
                                    filterChip(key: "all", title: "全部 (\(snap.items.count))")
                                    ForEach(snap.layers) { layer in
                                        filterChip(key: layer.key, title: "\(layer.label) (\(layer.itemCount))")
                                    }
                                }
                            }

                            // 2.5 雙模式排序切換膠囊
                            HStack(spacing: 8) {
                                ForEach(SortOrder.allCases, id: \.self) { mode in
                                    let active = sortOrder == mode
                                    Button {
                                        withAnimation(.easeInOut(duration: 0.16)) {
                                            sortOrder = mode
                                        }
                                    } label: {
                                        HStack(spacing: 5) {
                                            Image(systemName: mode.icon)
                                                .font(.system(size: 10.5, weight: .semibold))
                                            Text(mode.title)
                                                .font(.caption2.weight(.semibold))
                                        }
                                        .foregroundColor(active ? .black : .white.opacity(0.85))
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 5.5)
                                        .background(Capsule().fill(active ? Color.orange : Color.white.opacity(0.08)))
                                    }
                                    .buttonStyle(.plain)
                                }
                                Spacer()
                            }

                            // 3. 條目精簡清單（點擊按需向後端請求原文片段）
                            VStack(alignment: .leading, spacing: 8) {
                                Text("上下文條目清單（點擊單則按需展開原文）")
                                    .font(.caption.weight(.semibold))
                                    .foregroundColor(.secondary)

                                if filteredItems.isEmpty {
                                    Text("此分類目前無紀錄條目")
                                        .font(.caption)
                                        .foregroundColor(.secondary)
                                        .padding(.vertical, 12)
                                } else {
                                    ForEach(filteredItems) { item in
                                        contextItemRow(item)
                                    }
                                }
                            }
                        }
                        .padding(16)
                    }
                }
            }
            .navigationTitle("大腦 Context 分層明細")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        Task { await loadOverview() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .disabled(isLoading)
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .bold()
                }
            }
            .task {
                await loadOverview()
            }
        }
        .preferredColorScheme(.dark)
    }

    private func filterChip(key: String, title: String) -> some View {
        let active = selectedLayerFilter == key
        return Button {
            selectedLayerFilter = key
        } label: {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundColor(active ? .black : .white)
                .padding(.horizontal, 11)
                .padding(.vertical, 6)
                .background(Capsule().fill(active ? Color.cyan : Color.white.opacity(0.08)))
        }
    }

    @ViewBuilder
    private func contextItemRow(_ item: BrainContextItem) -> some View {
        let isExpanded = expandedItemId == item.id
        let detail = itemDetailsCache[item.id]
        let isFetching = loadingItemId == item.id
        let pct = computedPercent(item)
        let heavy = isHeavyItem(item)
        let isCopied = copiedItemId == item.id

        VStack(alignment: .leading, spacing: 6) {
            Button {
                toggleItem(item)
            } label: {
                HStack(alignment: .top, spacing: 8) {
                    Circle()
                        .fill(layerColor(item.layer))
                        .frame(width: 7, height: 7)
                        .padding(.top, 5)

                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Text(item.title)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundColor(.white)
                                .lineLimit(1)
                            Spacer(minLength: 4)
                            Text("~\(item.tokens.formatted()) tok · \(String(format: "%.1f%%", pct))")
                                .font(.system(size: 11, weight: heavy ? .bold : .regular, design: .monospaced))
                                .foregroundColor(heavy ? Color(red: 1.0, green: 0.42, blue: 0.28) : layerColor(item.layer))
                            Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundColor(.secondary)
                        }

                        HStack(spacing: 6) {
                            if let ts = item.timestampTaipei, !ts.isEmpty {
                                Label(ts, systemImage: "clock")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundColor(.secondary)
                            }
                            if let dur = item.durationText, !dur.isEmpty {
                                Text(dur)
                                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                                    .foregroundColor(dur == "常駐" ? .secondary : .cyan)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1.5)
                                    .background(Capsule().fill(Color.white.opacity(0.07)))
                            }
                            if heavy {
                                HStack(spacing: 3) {
                                    Image(systemName: "flame.fill")
                                        .font(.system(size: 9))
                                    Text("高佔用")
                                        .font(.system(size: 10, weight: .bold))
                                }
                                .foregroundColor(.white)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(Capsule().fill(LinearGradient(colors: [.orange, .red], startPoint: .leading, endPoint: .trailing)))
                            }
                            Spacer()
                        }

                        if !isExpanded {
                            Text(item.preview)
                                .font(.caption2)
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                        }
                    }
                }
            }
            .buttonStyle(.plain)

            if isExpanded {
                Divider().background(Color.white.opacity(0.08))
                if isFetching {
                    HStack(spacing: 6) {
                        ProgressView().scaleEffect(0.7)
                        Text("載入原文片段中...")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }
                    .padding(.vertical, 4)
                } else if let detail {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("原文明細（\(detail.charCount.formatted()) 字元）")
                                .font(.caption2)
                                .foregroundColor(.secondary)
                            Spacer()
                            Button {
                                copyFullText(for: item.id, text: detail.content)
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: isCopied ? "checkmark" : "doc.on.doc")
                                        .font(.system(size: 10, weight: .semibold))
                                    Text(isCopied ? "已複製" : "複製")
                                        .font(.caption2.weight(.semibold))
                                }
                                .foregroundColor(isCopied ? .green : .cyan)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3.5)
                                .background(Capsule().fill(Color.white.opacity(0.09)))
                            }
                            .buttonStyle(.plain)
                        }

                        ScrollView {
                            Text(detail.content)
                                .font(.system(size: 11.5, design: .monospaced))
                                .foregroundColor(Color(white: 0.88))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                        }
                        .frame(maxHeight: 220)
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.black.opacity(0.45)))

                        if detail.truncated {
                            Text("已截斷顯示前 6,000 字元（總長 \(detail.charCount.formatted()) 字元）")
                                .font(.caption2)
                                .foregroundColor(.orange)
                        }
                    }
                } else {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Spacer()
                            Button {
                                copyFullText(for: item.id, text: item.preview)
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: isCopied ? "checkmark" : "doc.on.doc")
                                        .font(.system(size: 10, weight: .semibold))
                                    Text(isCopied ? "已複製" : "複製")
                                        .font(.caption2.weight(.semibold))
                                }
                                .foregroundColor(isCopied ? .green : .cyan)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3.5)
                                .background(Capsule().fill(Color.white.opacity(0.09)))
                            }
                            .buttonStyle(.plain)
                        }
                        Text(item.preview)
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }
                }
            }
        }
        .padding(11)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(heavy ? Color.orange.opacity(0.07) : Color.white.opacity(0.04)))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(heavy ? Color.orange.opacity(0.35) : Color.white.opacity(0.07), lineWidth: 1))
    }

    private func loadOverview() async {
        await MainActor.run {
            isLoading = true
            errorMessage = nil
        }
        let fetched = await MacMiniAPIClient.shared.fetchBrainContext()
        await MainActor.run {
            if let fetched {
                self.snapshot = fetched
            } else {
                self.errorMessage = "無法取得大腦 Context 明細，請確認 Mac mini 連線狀態"
            }
            self.isLoading = false
        }
    }

    private func toggleItem(_ item: BrainContextItem) {
        if expandedItemId == item.id {
            expandedItemId = nil
            return
        }
        expandedItemId = item.id
        if itemDetailsCache[item.id] != nil {
            return
        }
        loadingItemId = item.id
        Task {
            let resp = await MacMiniAPIClient.shared.fetchBrainContext(itemId: item.id)
            await MainActor.run {
                if let sel = resp?.selectedItem {
                    itemDetailsCache[item.id] = sel
                }
                if loadingItemId == item.id {
                    loadingItemId = nil
                }
            }
        }
    }
}

// MARK: - 對話佇列管理面板 (Conversation Queue Sheet)
struct ConversationQueueSheetView: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    @Environment(\.dismiss) private var dismiss
    @State private var isRefreshing: Bool = false
    @State private var busyTurnIds: Set<String> = []
    @State private var isClearingAll: Bool = false

    private var queue: ConversationQueueSnapshot {
        coordinator.conversationQueue
    }

    var body: some View {
        NavigationStack {
            Group {
                if queue.isEmpty {
                    ContentUnavailableView(
                        "目前無排隊對話",
                        systemImage: "checkmark.circle",
                        description: Text("大腦目前處於閒置狀態，沒有執行中或排隊等待的對話回合。")
                    )
                } else {
                    List {
                        if let active = queue.activeTurn {
                            Section("執行中") {
                                activeTurnRow(active)
                            }
                        }

                        if !queue.pendingQueue.isEmpty {
                            Section {
                                ForEach(Array(queue.pendingQueue.enumerated()), id: \.element.id) { index, item in
                                    pendingTurnRow(item, position: index + 1)
                                        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                            Button(role: .destructive) {
                                                Task { await cancelTurn(item.turnId) }
                                            } label: {
                                                Label("取消", systemImage: "trash")
                                            }
                                        }
                                }
                            } header: {
                                HStack {
                                    Text("排隊等待中 (\(queue.pendingQueue.count))")
                                    Spacer()
                                    Button(role: .destructive) {
                                        Task { await clearAllPending() }
                                    } label: {
                                        if isClearingAll {
                                            ProgressView().scaleEffect(0.7)
                                        } else {
                                            Text("清空排隊")
                                                .font(.caption.weight(.semibold))
                                        }
                                    }
                                    .disabled(isClearingAll)
                                }
                            }
                        }
                    }
                    .listStyle(.insetGrouped)
                    .refreshable {
                        await reload()
                    }
                }
            }
            .navigationTitle("對話佇列")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        Task { await reload() }
                    } label: {
                        if isRefreshing {
                            ProgressView().scaleEffect(0.75)
                        } else {
                            Image(systemName: "arrow.clockwise")
                        }
                    }
                    .disabled(isRefreshing)
                }

                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .bold()
                }
            }
            .task {
                await reload()
            }
        }
        .preferredColorScheme(.dark)
    }

    private func activeTurnRow(_ item: ConversationQueueTurnItem) -> some View {
        let isBusy = busyTurnIds.contains(item.turnId)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Circle()
                    .fill(Color.cyan)
                    .frame(width: 8, height: 8)
                Text(item.clientDisplayName)
                    .font(.caption.weight(.semibold))
                    .foregroundColor(.cyan)
                Text("#\(item.turnId)")
                    .font(.caption2.monospaced())
                    .foregroundColor(.secondary)
                Spacer()
                Button(role: .destructive) {
                    Task { await cancelTurn(item.turnId) }
                } label: {
                    if isBusy {
                        ProgressView().scaleEffect(0.7)
                    } else {
                        Label("中斷", systemImage: "stop.circle.fill")
                            .font(.caption.weight(.semibold))
                    }
                }
                .buttonStyle(.borderless)
                .disabled(isBusy)
            }

            Text(item.query.trimmingCharacters(in: .whitespacesAndNewlines))
                .font(.system(size: 14, weight: .medium))
                .foregroundColor(.primary)
                .lineLimit(3)

            if let toolSummary = item.currentToolSummary {
                HStack(spacing: 6) {
                    Image(systemName: "wrench.and.screwdriver.fill")
                        .font(.caption2)
                        .foregroundColor(.orange)
                    Text(toolSummary)
                        .font(.caption)
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(Color.orange.opacity(0.12)))
            } else {
                Text("大腦思考整合中…")
                    .font(.caption)
                    .foregroundColor(.secondary)
            }
        }
        .padding(.vertical, 4)
    }

    private func pendingTurnRow(_ item: ConversationQueueTurnItem, position: Int) -> some View {
        let isBusy = busyTurnIds.contains(item.turnId)
        return HStack(spacing: 10) {
            Text("#\(position)")
                .font(.system(size: 12, weight: .bold, design: .rounded))
                .foregroundColor(.cyan)
                .frame(width: 26, height: 26)
                .background(Circle().fill(Color.cyan.opacity(0.16)))
                .monospacedDigit()

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(item.clientDisplayName)
                        .font(.caption2.weight(.semibold))
                        .foregroundColor(.secondary)
                    Text(item.turnId)
                        .font(.caption2.monospaced())
                        .foregroundColor(.secondary.opacity(0.8))
                }
                Text(item.query.trimmingCharacters(in: .whitespacesAndNewlines))
                    .font(.system(size: 14))
                    .foregroundColor(.primary)
                    .lineLimit(2)
            }

            Spacer()

            Button(role: .destructive) {
                Task { await cancelTurn(item.turnId) }
            } label: {
                if isBusy {
                    ProgressView().scaleEffect(0.75)
                } else {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 18))
                        .foregroundColor(.secondary)
                }
            }
            .buttonStyle(.borderless)
            .disabled(isBusy)
        }
        .padding(.vertical, 2)
    }

    private func reload() async {
        isRefreshing = true
        if let snap = await coordinator.apiClient.fetchVoiceChatQueue() {
            coordinator.conversationQueue = snap
        }
        isRefreshing = false
    }

    private func cancelTurn(_ turnId: String) async {
        busyTurnIds.insert(turnId)
        _ = await coordinator.apiClient.cancelQueueTurn(turnId: turnId)
        await reload()
        busyTurnIds.remove(turnId)
    }

    private func clearAllPending() async {
        isClearingAll = true
        _ = await coordinator.apiClient.clearPendingQueue()
        await reload()
        isClearingAll = false
    }
}

private struct FlowLayout: Layout {
    var horizontalSpacing: CGFloat = 6
    var verticalSpacing: CGFloat = 5

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var currentX: CGFloat = 0
        var currentY: CGFloat = 0
        var rowHeight: CGFloat = 0
        var maxRowWidth: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if currentX > 0 && currentX + size.width > maxWidth {
                maxRowWidth = max(maxRowWidth, currentX - horizontalSpacing)
                currentX = 0
                currentY += rowHeight + verticalSpacing
                rowHeight = 0
            }
            currentX += size.width + horizontalSpacing
            rowHeight = max(rowHeight, size.height)
        }
        maxRowWidth = max(maxRowWidth, max(0, currentX - horizontalSpacing))
        let totalHeight = subviews.isEmpty ? 0 : currentY + rowHeight
        return CGSize(width: proposal.width ?? maxRowWidth, height: totalHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var currentX = bounds.minX
        var currentY = bounds.minY
        var rowHeight: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if currentX > bounds.minX && currentX + size.width > bounds.maxX {
                currentX = bounds.minX
                currentY += rowHeight + verticalSpacing
                rowHeight = 0
            }
            subview.place(at: CGPoint(x: currentX, y: currentY), proposal: .unspecified)
            currentX += size.width + horizontalSpacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}
