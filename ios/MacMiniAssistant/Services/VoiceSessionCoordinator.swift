import Foundation
import SwiftUI
import Combine
import AVFoundation
import CoreLocation
import WidgetKit

public struct PendingUploadFile: Identifiable, Sendable {
    public let id: UUID
    public let filename: String
    public let data: Data

    public init(id: UUID = UUID(), filename: String, data: Data) {
        self.id = id
        self.filename = filename
        self.data = data
    }
}

@MainActor
public final class VoiceSessionCoordinator: ObservableObject {
    @Published public var state: SessionState = .idle
    @Published public var voiceInputMode: VoiceInputMode = .none
    @Published public var selectedModelFamily: ModelFamily = {
        let saved = UserDefaults.standard.string(forKey: "macmini_model_family") ?? "hydrogen"
        return ModelFamily(rawValue: saved) ?? .hydrogen
    }() {
        didSet {
            UserDefaults.standard.set(selectedModelFamily.rawValue, forKey: "macmini_model_family")
        }
    }
    @Published public var thinkingLevel: ThinkingLevel = {
        let saved = UserDefaults.standard.string(forKey: "macmini_thinking_level") ?? "med"
        return ThinkingLevel(rawValue: saved) ?? .med
    }() {
        didSet {
            UserDefaults.standard.set(thinkingLevel.rawValue, forKey: "macmini_thinking_level")
        }
    }

    @Published public var responseLength: ResponseLengthOption = {
        let saved = UserDefaults.standard.string(forKey: "macmini_response_length") ?? "balanced"
        return ResponseLengthOption(rawValue: saved) ?? .balanced
    }() {
        didSet {
            UserDefaults.standard.set(responseLength.rawValue, forKey: "macmini_response_length")
        }
    }

    // 車載藍牙 / 手機揚聲器 / 聽筒音訊路由狀態
    @Published public var currentAudioRouteName: String = "手機揚聲器"
    @Published public var currentAudioRouteIcon: String = "speaker.wave.3.fill"
    @Published public var isBluetoothOrCarConnected: Bool = false
    @Published public var isForcedSpeaker: Bool = true

    public var effectiveLevel: String {
        if selectedEngineId == "agy" {
            return "\(selectedModelFamily.rawValue):\(thinkingLevel.rawValue)"
        }
        return thinkingLevel.rawValue
    }

    /// 依目前選擇的引擎與模型，動態回傳支援的思考深度清單
    public var supportedThinkingLevels: [ThinkingLevel] {
        let currentModelId = selectedEngineId == "agy" ? selectedModelFamily.rawValue : selectedEngineModelId
        if let eng = brainCatalog?.engines.first(where: { $0.id == selectedEngineId }),
           let modelOpt = eng.models.first(where: { $0.id == currentModelId }),
           let rawLevels = modelOpt.thinkingLevels, !rawLevels.isEmpty {
            let mapped = rawLevels.compactMap { ThinkingLevel(rawValue: $0.lowercased()) }
            if !mapped.isEmpty {
                return mapped
            }
        }
        if selectedEngineId == "agy" && selectedModelFamily == .hydrogen {
            return [.low, .med, .high, .xhigh]
        }
        return [.low, .med, .high]
    }

    /// 切換模型或引擎後，若現行思考深度不被新模型支援則自動降級回預設值
    public func clampThinkingLevelIfNeeded() {
        let supported = supportedThinkingLevels
        if !supported.contains(thinkingLevel) {
            thinkingLevel = supported.contains(.med) ? .med : (supported.first ?? .med)
        }
    }
    @Published public var sttMode: STTRecognitionMode = {
        let saved = UserDefaults.standard.string(forKey: "macmini_stt_mode") ?? "hybrid"
        return STTRecognitionMode(rawValue: saved) ?? .hybrid
    }() {
        didSet {
            UserDefaults.standard.set(sttMode.rawValue, forKey: "macmini_stt_mode")
            vad.sttMode = sttMode
        }
    }
    @Published public var currentDb: Float = -60.0
    @Published public var silenceProgress: Float = 0.0
    @Published public var silenceElapsed: TimeInterval = 0.0
    @Published public var pauseSeconds: Int = {
        let saved = UserDefaults.standard.integer(forKey: "macmini_pause_seconds")
        return saved > 0 ? saved : 2
    }() {
        didSet {
            UserDefaults.standard.set(pauseSeconds, forKey: "macmini_pause_seconds")
            vad.silenceDuration = TimeInterval(pauseSeconds)
        }
    }
    @Published public var ttsSpeed: TTSSpeedOption = {
        let saved = UserDefaults.standard.string(forKey: "macmini_tts_speed_rate") ?? "+0%"
        return TTSSpeedOption(rawValue: saved) ?? .normal
    }() {
        didSet {
            UserDefaults.standard.set(ttsSpeed.rawValue, forKey: "macmini_tts_speed_rate")
            speechPlayer.speechRate = AVSpeechUtteranceDefaultSpeechRate * ttsSpeed.localRateMultiplier
        }
    }
    @Published public var earconSoundEnabled: Bool = {
        if UserDefaults.standard.object(forKey: "macmini_earcon_enabled") == nil {
            return true
        }
        return UserDefaults.standard.bool(forKey: "macmini_earcon_enabled")
    }() {
        didSet {
            UserDefaults.standard.set(earconSoundEnabled, forKey: "macmini_earcon_enabled")
        }
    }
    @Published public var pendingFiles: [PendingUploadFile] = []
    @Published public var pendingLocationLabel: String? = nil
    @Published public var isFetchingLocation: Bool = false
    @Published public var brainCatalog: BrainCatalogResponse? = nil
    @Published public var selectedEngineId: String = UserDefaults.standard.string(forKey: "macmini_brain_engine") ?? "agy" {
        didSet {
            UserDefaults.standard.set(selectedEngineId, forKey: "macmini_brain_engine")
        }
    }
    @Published public var selectedEngineModelId: String = UserDefaults.standard.string(forKey: "macmini_brain_model") ?? "" {
        didSet {
            UserDefaults.standard.set(selectedEngineModelId, forKey: "macmini_brain_model")
        }
    }
    private let locationFetcher = OneShotLocationFetcher()
    public var onVisionVoiceFollowUpFinished: ((String) -> Void)? = nil
    public var onVisionVoicePartialTranscript: ((String) -> Void)? = nil
    @Published public var pendingImageData: Data? = nil
    @Published public var pendingImagesData: [Data] = []
    @Published public var messages: [ChatMessage] = []
    @Published public var speakingMessageId: UUID? = nil
    @Published public var sessionHistory: [ChatSession] = []
    @Published public var currentSessionId: UUID = UUID()
    @Published public var liveTranscript: String = ""
    @Published public var textInput: String = ""
    @Published public var currentStreamingText: String = ""
    @Published public var currentToolStatus: String? = nil
    @Published public var conversationQueue: ConversationQueueSnapshot = .empty
    @Published public var speakToolStatusEnabled: Bool = {
        if UserDefaults.standard.object(forKey: "macmini_speak_tool_status_enabled") == nil {
            return true
        }
        return UserDefaults.standard.bool(forKey: "macmini_speak_tool_status_enabled")
    }() {
        didSet {
            UserDefaults.standard.set(speakToolStatusEnabled, forKey: "macmini_speak_tool_status_enabled")
        }
    }
    @Published public var bargeInEnabled: Bool = {
        if UserDefaults.standard.object(forKey: "macmini_barge_in_enabled") == nil {
            return true
        }
        return UserDefaults.standard.bool(forKey: "macmini_barge_in_enabled")
    }() {
        didSet {
            UserDefaults.standard.set(bargeInEnabled, forKey: "macmini_barge_in_enabled")
            if !bargeInEnabled && vad.isBargeInMonitoring {
                vad.stopListening()
            }
        }
    }
    @Published public var liveIdleTimeoutMinutes: Int = {
        let saved = UserDefaults.standard.integer(forKey: "macmini_live_idle_timeout_minutes")
        return saved > 0 ? saved : 5
    }() {
        didSet {
            UserDefaults.standard.set(liveIdleTimeoutMinutes, forKey: "macmini_live_idle_timeout_minutes")
            resetIdleAutoStopTimer()
        }
    }
    @Published public var errorMessage: String? = nil
    @Published public var lastDiagnosticSummary: String = "尚無異常紀錄"

    // 伺服器健康診斷與 AGY 配額快照
    @Published public var isServerReachable: Bool = false
    @Published public var serverStatusText: String = "連線檢查中..."
    @Published public var showDebugHUD: Bool = {
        UserDefaults.standard.bool(forKey: "macmini_show_debug_hud")
    }() {
        didSet {
            UserDefaults.standard.set(showDebugHUD, forKey: "macmini_show_debug_hud")
        }
    }
    @Published public var autoCompactEnabled: Bool = {
        if UserDefaults.standard.object(forKey: "macmini_auto_compact_enabled") == nil {
            return true
        }
        return UserDefaults.standard.bool(forKey: "macmini_auto_compact_enabled")
    }() {
        didSet {
            UserDefaults.standard.set(autoCompactEnabled, forKey: "macmini_auto_compact_enabled")
        }
    }
    @Published public var autoCompactThresholdPct: Double = {
        let saved = UserDefaults.standard.double(forKey: "macmini_auto_compact_threshold_pct")
        return (saved >= 10.0 && saved <= 80.0) ? saved : 20.0
    }() {
        didSet {
            let clamped = min(80.0, max(10.0, autoCompactThresholdPct))
            if clamped != autoCompactThresholdPct {
                autoCompactThresholdPct = clamped
                return
            }
            UserDefaults.standard.set(clamped, forKey: "macmini_auto_compact_threshold_pct")
        }
    }
    @Published public var quotaSnapshot: QuotaSnapshot? = nil
    @Published public var isRefreshingQuota: Bool = false
    @Published public var isCompactingContext: Bool = false
    @Published public var isRestartingBrain: Bool = false
    @Published public var compactStatusMessage: String? = nil
    @Published public var activeBrowserSessions: [BrowserSessionInfo] = []
    @Published public var liveBrowserSession: BrowserSessionInfo? = nil
    @Published public var unreadCount: Int = 0
    @Published public var firstUnreadMessageId: UUID? = nil
    private var autoMarkReadTask: Task<Void, Never>? = nil
    private var highestUnreadTurnId: Int? = nil
    public let vad = AudioRecorderVAD()
    public let speechPlayer = NativeSpeechPlayer()
    public let apiClient = MacMiniAPIClient.shared

    private var activeStreamTask: Task<Void, Never>?
    private var thinkingPulseTask: Task<Void, Never>?
    private var idleAutoStopTask: Task<Void, Never>?
    private var healthCheckTimer: Timer?
    private var backgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    private var activeRemoteTurnId: String? = nil
    private var activeRemoteAssistantMessageId: UUID? = nil
    private var silenceWarned = false
    private var shouldSpeakCurrentTurn = true
    private var dictationBaseText: String = ""

    private let selectionHaptic = UISelectionFeedbackGenerator()
    private let rigidHaptic = UIImpactFeedbackGenerator(style: .rigid)
    private let softHaptic = UIImpactFeedbackGenerator(style: .soft)
    private let notifyHaptic = UINotificationFeedbackGenerator()

    public var isLiveMode: Bool {
        voiceInputMode == .liveContinuous
    }

    public var isSingleDictationMode: Bool {
        voiceInputMode == .singleTurn
    }

    public init() {
        vad.silenceDuration = TimeInterval(pauseSeconds)
        vad.sttMode = sttMode
        speechPlayer.speechRate = AVSpeechUtteranceDefaultSpeechRate * ttsSpeed.localRateMultiplier
        loadSessionHistory()
        loadUnifiedTimeline()
        setupCallbacks()
        setupAudioNotifications()
        startHealthMonitoring()
        startAutoHistoryPolling()
        Task {
            await self.syncRemoteHistory()
            await self.refreshBrainOptions()
            await self.refreshVoiceVocabulary()
        }
    }

    public var currentEngineSupportsQuota: Bool {
        if let eng = brainCatalog?.engines.first(where: { $0.id == selectedEngineId }) {
            return eng.supportsQuota
        }
        return selectedEngineId == "agy"
    }

    public var currentEngineDisplayName: String {
        if selectedEngineId == "agy" {
            return selectedModelFamily.displayName
        }
        let rawId = selectedEngineModelId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !rawId.isEmpty {
            let parts = rawId.split(separator: "/", maxSplits: 1).map(String.init)
            let provider = parts.count == 2 ? parts[0] : ""
            let slug = (parts.count == 2 ? parts[1] : parts[0]).lowercased()
            let shortFamily: String? = {
                if slug.contains("hydrogen") { return ModelFamily.hydrogen.displayName }
                if slug.contains("neon") { return ModelFamily.neon.displayName }
                if slug.contains("argon") { return ModelFamily.argon.displayName }
                if slug.contains("flash") { return ModelFamily.flash.displayName }
                if slug.contains("sonnet") || slug.contains("claude") { return ModelFamily.claude.displayName }
                if slug.contains("opus") { return ModelFamily.opus.displayName }
                return nil
            }()
            let gwSuffix: String = {
                if let range = provider.range(of: #"(?i)gw-[0-9]+"#, options: .regularExpression) {
                    return " (\(provider[range].uppercased()))"
                }
                return ""
            }()
            if let shortFamily {
                return "\(shortFamily)\(gwSuffix)"
            }
        }
        if let eng = brainCatalog?.engines.first(where: { $0.id == selectedEngineId }) {
            if let model = eng.models.first(where: { $0.id == selectedEngineModelId }) ?? eng.models.first {
                return model.label
            }
            return eng.label
        }
        return selectedEngineModelId.isEmpty ? "OMP" : selectedEngineModelId
    }

    public func refreshVoiceVocabulary() async {
        if let words = await apiClient.fetchVoiceVocabulary() {
            self.vad.updateContextualVocabulary(words)
        }
    }

    public func refreshBrainOptions() async {
        if let cat = await apiClient.fetchBrainOptions() {
            self.brainCatalog = cat
            self.selectedEngineId = cat.activeEngine
            if !cat.activeModel.isEmpty {
                self.selectedEngineModelId = cat.activeModel
            } else if let eng = cat.engines.first(where: { $0.id == cat.activeEngine }) {
                self.selectedEngineModelId = eng.selectedModel
            }
            self.clampThinkingLevelIfNeeded()
        }
    }

    public func selectBrainEngine(_ engineId: String, modelId: String? = nil) {
        self.selectedEngineId = engineId
        if let m = modelId, !m.isEmpty {
            self.selectedEngineModelId = m
        } else if let eng = brainCatalog?.engines.first(where: { $0.id == engineId }) {
            self.selectedEngineModelId = eng.selectedModel
        }
        self.clampThinkingLevelIfNeeded()
        Task {
            if let updated = await apiClient.selectBrainEngine(engine: engineId, model: modelId) {
                self.brainCatalog = updated
                self.selectedEngineId = updated.activeEngine
                if !updated.activeModel.isEmpty {
                    self.selectedEngineModelId = updated.activeModel
                }
                self.clampThinkingLevelIfNeeded()
            }
        }
    }

    private func startAutoHistoryPolling() {
        Task { @MainActor [weak self] in
            while let self = self {
                let intervalNs: UInt64 = (self.activeRemoteTurnId != nil) ? 2_500_000_000 : 10_000_000_000
                try? await Task.sleep(nanoseconds: intervalNs)
                guard !Task.isCancelled else { break }
                guard UIApplication.shared.applicationState == .active else { continue }
                let isRemoteTracking = (self.activeRemoteTurnId != nil)
                guard !self.isSyncingHistory, (isRemoteTracking || self.messages.last?.status != .streaming) else { continue }
                switch self.state {
                case .transcribing, .thinkingAndStreaming, .speaking:
                    if isRemoteTracking && self.activeStreamTask == nil {
                        await self.syncRemoteHistory()
                    }
                    continue
                default:
                    await self.syncRemoteHistory()
                }
            }
        }
    }

    private func setupAudioNotifications() {
        NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification,
            object: nil,
            queue: .main
        ) { [weak self] notification in
            guard let userInfo = notification.userInfo,
                  let typeValue = userInfo[AVAudioSessionInterruptionTypeKey] as? UInt,
                  let type = AVAudioSession.InterruptionType(rawValue: typeValue) else { return }

            Task { @MainActor [weak self] in
                guard let self = self else { return }
                if type == .began {
                    self.speechPlayer.stopImmediately()
                } else if type == .ended {
                    if let optionsValue = userInfo[AVAudioSessionInterruptionOptionKey] as? UInt,
                       AVAudioSession.InterruptionOptions(rawValue: optionsValue).contains(.shouldResume) {
                        try? AVAudioSession.sharedInstance().setActive(true)
                        if self.voiceInputMode != .none, case .listening = self.state {
                            try? self.vad.startListening()
                        }
                    }
                }
            }
        }

        NotificationCenter.default.addObserver(
            forName: AVAudioSession.routeChangeNotification,
            object: nil,
            queue: .main
        ) { [weak self] notification in
            guard let userInfo = notification.userInfo,
                  let reasonValue = userInfo[AVAudioSessionRouteChangeReasonKey] as? UInt,
                  let reason = AVAudioSession.RouteChangeReason(rawValue: reasonValue) else { return }

            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.updateCurrentAudioRoute()
                if reason == .oldDeviceUnavailable {
                    self.speechPlayer.stopImmediately()
                }
            }
        }
        updateCurrentAudioRoute()

        NotificationCenter.default.addObserver(
            forName: UIApplication.willEnterForegroundNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.checkServerHealth()
                Task { @MainActor [weak self] in
                    guard let self = self else { return }
                    await self.syncRemoteHistory(waitForLock: true)
                    await self.refreshVoiceVocabulary()
                }
                if self.voiceInputMode != .none, case .listening = self.state {
                    try? AVAudioSession.sharedInstance().setActive(true)
                    try? self.vad.startListening()
                }
            }
        }
    }

    private func setupCallbacks() {
        vad.onDbUpdate = { [weak self] db in
            guard let self = self else { return }
            self.currentDb = db
            if case .listening(let isSpeaking, _) = self.state {
                self.state = .listening(isSpeaking: isSpeaking, currentDb: db)
            }
        }

        vad.onSpeechStarted = { [weak self] in
            guard let self = self else { return }
            self.silenceProgress = 0.0
            self.silenceElapsed = 0.0
            self.silenceWarned = false
            self.state = .listening(isSpeaking: true, currentDb: self.currentDb)
            self.resetIdleAutoStopTimer()
            self.selectionHaptic.selectionChanged()
        }

        // 當助理思考或回答中，偵測到主人說「等一下」打斷 (Voice Barge-in)
        vad.onBargeInDetected = { [weak self] in
            guard let self = self, self.bargeInEnabled else { return }
            self.speechPlayer.stopImmediately()
            self.activeStreamTask?.cancel()
            self.activeStreamTask = nil

            let lvl = self.effectiveLevel
            Task {
                await self.apiClient.cancelVoiceChat(level: lvl)
            }

            // 將被中途打斷的助理訊息標記為完成，保留目前已生成的文字
            if let idx = self.messages.lastIndex(where: { $0.role == .assistant && $0.status == .streaming }) {
                let currentText = self.messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines)
                if currentText.isEmpty {
                    self.messages[idx].content = "⏹️ 已中止思考"
                } else if !currentText.hasSuffix("⏹️") {
                    self.messages[idx].content += " ⏹️"
                }
                self.messages[idx].status = .completed
                self.syncCurrentSessionToHistory()
            }

            self.currentToolStatus = nil
            self.currentStreamingText = ""
            self.liveTranscript = ""
            self.silenceProgress = 0.0
            self.silenceElapsed = 0.0
            self.silenceWarned = false
            self.state = .listening(isSpeaking: false, currentDb: self.currentDb)
            self.resetIdleAutoStopTimer()
            self.rigidHaptic.impactOccurred()
        }

        vad.onPartialTranscript = { [weak self] text in
            guard let self = self else { return }
            self.liveTranscript = text
            if self.voiceInputMode == .singleTurn {
                self.textInput = self.dictationBaseText.isEmpty ? text : "\(self.dictationBaseText) \(text)"
            }
            if self.voiceInputMode == .cameraFollowUp {
                self.onVisionVoicePartialTranscript?(text)
            }
            if case .listening(let isSpeaking, _) = self.state, !isSpeaking {
                self.state = .listening(isSpeaking: true, currentDb: self.currentDb)
            }
        }

        vad.onSilenceProgress = { [weak self] ratio, elapsed in
            guard let self = self else { return }
            self.silenceProgress = ratio
            self.silenceElapsed = elapsed
            if ratio >= 0.75 && !self.silenceWarned {
                self.silenceWarned = true
                self.rigidHaptic.impactOccurred()
            }
        }

        // 做法 A 主通道：iOS 原生 SFSpeechRecognizer 即時完成斷句
        vad.onTranscriptFinished = { [weak self] transcript in
            guard let self = self else { return }
            self.silenceProgress = 0.0
            self.silenceElapsed = 0.0
            self.silenceWarned = false
            let clean = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
            self.liveTranscript = ""
            self.notifyHaptic.notificationOccurred(.success)

            // 📷 相機補充語音模式：將文字交給相機回呼組合為單一 Prompt，絕不觸發常規發送！
            if self.voiceInputMode == .cameraFollowUp {
                self.voiceInputMode = .none
                self.state = .idle
                let cb = self.onVisionVoiceFollowUpFinished
                self.onVisionVoiceFollowUpFinished = nil
                cb?(clean)
                return
            }

            if self.voiceInputMode == .singleTurn {
                // 🎙️ 左側麥克風：僅將 STT 文字放入輸入框，不自動送出
                if !clean.isEmpty {
                    self.textInput = self.dictationBaseText.isEmpty ? clean : "\(self.dictationBaseText) \(clean)"
                }
                self.voiceInputMode = .none
                self.state = .idle
                return
            }

            // 🛡️ 只有在明確處於 .liveContinuous 連續對話模式時，才自動將語音發送至大腦！
            guard self.voiceInputMode == .liveContinuous else {
                return
            }

            self.handleDirectTranscript(transcript)
        }

        // 備援通道：當 SFSpeechRecognizer 離線或未授權時，上傳音檔交給後端 Whisper
        vad.onSpeechFinished = { [weak self] audioURL in
            guard let self = self else { return }
            self.silenceProgress = 0.0
            self.silenceElapsed = 0.0
            self.silenceWarned = false
            self.liveTranscript = ""
            self.notifyHaptic.notificationOccurred(.success)

            if self.voiceInputMode == .cameraFollowUp {
                self.voiceInputMode = .none
                self.state = .idle
                return
            }

            if self.voiceInputMode == .singleTurn {
                self.voiceInputMode = .none
                self.state = .idle
                return
            }

            // 🛡️ 只有在明確處於 .liveContinuous 連續對話模式時，才自動送 Whisper 辨識並發送！
            guard self.voiceInputMode == .liveContinuous else {
                return
            }

            self.handleSpeechFinished(audioURL: audioURL)
        }

        speechPlayer.onSentenceStarted = { [weak self] sentence in
            guard let self = self else { return }
            self.state = .speaking(currentSentence: sentence)
            self.softHaptic.impactOccurred()
            // 在 Live 模式中，助理一開口即自動啟動 Voice Barge-in 監聽，主人隨時發聲即可打斷
            if self.bargeInEnabled && self.voiceInputMode == .liveContinuous && !self.vad.isBargeInMonitoring {
                self.vad.startBargeInMonitoring()
            }
        }

        speechPlayer.onQueueFinished = { [weak self] in
            guard let self = self else { return }
            self.handleQueueFinished()
        }
    }

    public func startHealthMonitoring() {
        checkServerHealth()
        healthCheckTimer?.invalidate()
        healthCheckTimer = Timer.scheduledTimer(withTimeInterval: 12.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.checkServerHealth()
            }
        }
    }

    public func checkServerHealth() {
        Task {
            let (ok, ms, detail) = await apiClient.checkHealth()
            self.isServerReachable = ok
            self.serverStatusText = ok ? "Mac mini (\(ms)ms)" : "離線: \(detail)"
            if ok {
                if let snap = await apiClient.fetchQuotaStatus(forceRefresh: false) {
                    self.quotaSnapshot = snap
                }
                if let qSnap = await apiClient.fetchVoiceChatQueue() {
                    self.conversationQueue = qSnap
                }
                let sessions = await apiClient.fetchBrowserSessions(includeThumbnails: false)
                self.activeBrowserSessions = sessions
            }
            AppGroupStore.shared.updateSnapshot(
                isReachable: ok,
                latency: ms,
                message: self.serverStatusText,
                flashPercent: self.quotaSnapshot?.rolling5hRemainingPct,
                proPercent: self.quotaSnapshot?.weeklyRemainingPct
            )
            WidgetCenter.shared.reloadAllTimelines()
        }
    }

    public func refreshQuotaStatus(force: Bool = true) {
        guard !isRefreshingQuota else { return }
        isRefreshingQuota = true
        Task {
            defer { self.isRefreshingQuota = false }
            if let snap = await apiClient.fetchQuotaStatus(forceRefresh: force) {
                self.quotaSnapshot = snap
                let widgetGateways = snap.gateways.map {
                    AppGroupStore.GatewayQuotaWidgetItem(
                        id: $0.id,
                        label: $0.label,
                        online: $0.online,
                        hasUsage: $0.hasUsage,
                        rolling5hRemainingPct: $0.rolling5hRemainingPct,
                        weeklyRemainingPct: $0.weeklyRemainingPct
                    )
                }
                AppGroupStore.shared.updateSnapshot(
                    isReachable: self.isServerReachable,
                    latency: 0,
                    message: self.serverStatusText,
                    flashPercent: snap.rolling5hRemainingPct,
                    proPercent: snap.weeklyRemainingPct,
                    activeEngineId: self.selectedEngineId,
                    gatewayQuotas: widgetGateways
                )
                WidgetCenter.shared.reloadAllTimelines()
            }
            if let qSnap = await apiClient.fetchVoiceChatQueue() {
                self.conversationQueue = qSnap
            }
        }
    }

    public func refreshConversationQueue() {
        Task {
            if let qSnap = await apiClient.fetchVoiceChatQueue() {
                self.conversationQueue = qSnap
            }
        }
    }

    /// 觸發 ACP 原生 `/compact` 無損壓縮對話記憶（支援手動觸發與對話結束自動觸發，並於對話流顯示狀態氣泡）
    public func compactBrainContext(isAutomatic: Bool = false, triggerPercent: Double? = nil) {
        guard !isCompactingContext && !isRestartingBrain else { return }
        if !isAutomatic, case .listening = state {
            stopSession()
        }
        isCompactingContext = true
        let pctLabel = triggerPercent.map { String(format: "%.0f%%", $0) }
        let startBanner = isAutomatic
            ? "正在自動壓縮對話記憶" + (pctLabel.map { "（目前 \($0)）" } ?? "") + "..."
            : "正在執行 ACP /compact 無損壓縮..."
        compactStatusMessage = startBanner
        if !isAutomatic {
            rigidHaptic.impactOccurred()
        }

        let noticeId = UUID()
        let noticeText = isAutomatic
            ? "正在自動壓縮對話記憶" + (pctLabel.map { "（已達 \($0) 門檻）" } ?? "") + "..."
            : "正在壓縮對話記憶..."
        messages.append(ChatMessage(
            id: noticeId,
            role: .system,
            content: noticeText,
            status: .streaming,
            isSystemNotice: true,
            systemNoticeIcon: "sparkles",
            isSystemNoticeLoading: true
        ))
        saveUnifiedTimeline()

        Task {
            defer { self.isCompactingContext = false }
            let (ok, msg) = await apiClient.compactContext()
            if let idx = self.messages.firstIndex(where: { $0.id == noticeId }) {
                self.messages[idx].content = ok
                    ? "✅ 已完成對話記憶壓縮（\(msg.replacingOccurrences(of: "壓縮完成", with: "").trimmingCharacters(in: CharacterSet(charactersIn: "（）： ")))）"
                    : "⚠️ 對話記憶壓縮未完成（\(msg)）"
                self.messages[idx].systemNoticeIcon = ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"
                self.messages[idx].isSystemNoticeLoading = false
                self.saveUnifiedTimeline()
            }
            self.compactStatusMessage = (ok ? "✅ " : "⚠️ ") + msg
            if ok {
                self.notifyHaptic.notificationOccurred(.success)
            }
            if let snap = await apiClient.fetchQuotaStatus(forceRefresh: true) {
                self.quotaSnapshot = snap
            }
            try? await Task.sleep(nanoseconds: 3_500_000_000)
            if !self.isCompactingContext && !self.isRestartingBrain {
                self.compactStatusMessage = nil
            }
        }
    }

    /// 每次對話回合完全結束後，檢查 Context 佔用百分比是否達自動壓縮門檻
    private func evaluateAutoCompactAfterTurn() {
        guard autoCompactEnabled, !isCompactingContext, !isRestartingBrain, !isProcessingOrSpeaking else { return }
        let threshold = autoCompactThresholdPct
        Task { @MainActor [weak self] in
            guard let self = self else { return }
            guard self.autoCompactEnabled, !self.isCompactingContext, !self.isRestartingBrain, !self.isProcessingOrSpeaking else { return }
            let latestSnap = await self.apiClient.fetchQuotaStatus(forceRefresh: false)
            if let snap = latestSnap {
                self.quotaSnapshot = snap
            }
            guard let activeSnap = latestSnap ?? self.quotaSnapshot else { return }
            let usagePct = activeSnap.contextLimit > 0
                ? (Double(activeSnap.contextTokens) / Double(activeSnap.contextLimit)) * 100.0
                : activeSnap.contextPercent
            guard usagePct >= threshold else { return }
            guard !self.isCompactingContext, !self.isRestartingBrain, !self.isProcessingOrSpeaking else { return }
            self.compactBrainContext(isAutomatic: true, triggerPercent: usagePct)
        }
    }
    /// 強制重開目前主腦全新 Session（清除舊上下文）
    public func restartBrainSession() {
        guard !isRestartingBrain && !isCompactingContext else { return }
        isRestartingBrain = true
        compactStatusMessage = "正在重開大腦全新 Session..."
        rigidHaptic.impactOccurred()
        Task {
            defer { self.isRestartingBrain = false }
            let (ok, msg) = await apiClient.restartBrainSession()
            self.compactStatusMessage = (ok ? "✅ " : "⚠️ ") + msg
            if ok {
                self.notifyHaptic.notificationOccurred(.success)
            }
            if let snap = await apiClient.fetchQuotaStatus(forceRefresh: true) {
                self.quotaSnapshot = snap
            }
        }
    }

    /// 是否正處於記憶壓縮或大腦重開維護中（期間禁止送出新對話）
    public var isBrainMaintenanceBusy: Bool {
        isCompactingContext || isRestartingBrain
    }

    /// 啟動新回合前主動清理舊遠端追蹤與殘留進行中佔位氣泡，防止舊輪次持續干擾輪詢與渲染
    private func cleanupStaleRemoteTurnBeforeNewTurn() {
        let hasStaleRemote = (activeRemoteTurnId != nil) || (activeRemoteAssistantMessageId != nil)
        let hasResidualStreaming = messages.contains { $0.role == .assistant && ($0.status == .streaming || $0.status == .sending) }
        guard hasStaleRemote || hasResidualStreaming || activeStreamTask != nil else { return }

        activeStreamTask?.cancel()
        activeStreamTask = nil
        stopThinkingPulseTask()
        speakingMessageId = nil
        currentStreamingText = ""
        currentToolStatus = nil

        var changed = false
        var emptyIndices: [Int] = []
        for idx in messages.indices where messages[idx].role == .assistant && (messages[idx].status == .streaming || messages[idx].status == .sending) {
            let trimmed = messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                emptyIndices.append(idx)
            } else {
                messages[idx].status = .completed
                messages[idx].timestamp = Date()
            }
            changed = true
        }
        for idx in emptyIndices.reversed() {
            messages.remove(at: idx)
        }

        let hadRemoteTurn = (activeRemoteTurnId != nil)
        activeRemoteTurnId = nil
        activeRemoteAssistantMessageId = nil

        if changed {
            syncCurrentSessionToHistory()
        }

        if hadRemoteTurn {
            let lvl = effectiveLevel
            Task {
                await self.apiClient.cancelVoiceChat(level: lvl)
            }
        }
    }

    /// 畫面已切回待命狀態時，自動清理殘留的串流收尾任務與舊遠端追蹤，避免藍色送出鍵被靜默鎖死
    private func ensureReadyForNewTurn() -> Bool {
        if isProcessingOrSpeaking && activeStreamTask == nil {
            cleanupStaleRemoteTurnBeforeNewTurn()
            if case .thinkingAndStreaming = state {
                state = (voiceInputMode == .liveContinuous) ? .listening(isSpeaking: false, currentDb: currentDb) : .idle
            }
        }
        guard !isProcessingOrSpeaking && !isBrainMaintenanceBusy else { return false }
        cleanupStaleRemoteTurnBeforeNewTurn()
        return true
    }

    /// 點擊快速回覆膠囊 (Quick-Reply Chip) 一鍵送出選項
    public func sendQuickReply(_ option: String) {
        guard ensureReadyForNewTurn() else { return }
        let trimmed = option.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        selectionHaptic.selectionChanged()

        // 清除該則訊息上的快速回覆膠囊，避免重複點擊
        if let idx = messages.lastIndex(where: { $0.role == .assistant && !$0.quickReplies.isEmpty }) {
            messages[idx].quickReplies = []
        }

        if case .listening = state {
            vad.stopListening()
        }
        speechPlayer.stopImmediately()
        shouldSpeakCurrentTurn = (voiceInputMode == .liveContinuous)
        processTranscript(trimmed)
    }

    // MARK: - 語音與對話控制入口

    /// 切換 🎙️ 單次語音轉文字 (STT 填入對話框，不自動送出)
    public func toggleSingleTurnVoice() {
        if voiceInputMode == .singleTurn {
            // 再次點擊 🎙️：停止收音並保留目前對話框內的文字
            vad.stopListening()
            liveTranscript = ""
            silenceProgress = 0.0
            silenceElapsed = 0.0
            voiceInputMode = .none
            state = .idle
            return
        }
        guard !isBrainMaintenanceBusy else { return }

        speechPlayer.stopImmediately()
        dictationBaseText = textInput.trimmingCharacters(in: .whitespacesAndNewlines)
        voiceInputMode = .singleTurn
        vad.keepEngineAliveInBackground = false
        shouldSpeakCurrentTurn = false
        vad.silenceDuration = TimeInterval(pauseSeconds)
        startListeningWithPermissions()
    }

    /// 切換 ((|)) Gemini Live 即時連續語音對談模式
    public func toggleLiveVoiceMode() {
        if voiceInputMode == .liveContinuous {
            stopSession()
            return
        }
        guard !isBrainMaintenanceBusy else { return }

        speechPlayer.stopImmediately()
        voiceInputMode = .liveContinuous
        vad.keepEngineAliveInBackground = true
        speechPlayer.startBackgroundKeepAlive()
        shouldSpeakCurrentTurn = true
        vad.silenceDuration = TimeInterval(pauseSeconds)
        startListeningWithPermissions()
    }

    /// 是否正處於大腦思考、工具執行或語音朗讀中（供畫面顯示 ⏹️ 停止按鈕）
    public var isProcessingOrSpeaking: Bool {
        switch state {
        case .thinkingAndStreaming, .speaking, .transcribing:
            return true
        default:
            return false
        }
    }

    /// 手動或語音中途取消當前 Turn（立即通知後端 ACP session/cancel 強制煞車）
    public func cancelCurrentTurn() {
        activeStreamTask?.cancel()
        activeStreamTask = nil
        speechPlayer.stopImmediately()

        let lvl = effectiveLevel
        Task {
            await apiClient.cancelVoiceChat(level: lvl)
        }

        if let idx = messages.lastIndex(where: { $0.role == .assistant && $0.status == .streaming }) {
            let trimmed = messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                messages[idx].content = "⏹️ 已中止思考"
            } else if !trimmed.hasSuffix("⏹️") {
                messages[idx].content += " ⏹️"
            }
            messages[idx].status = .completed
            syncCurrentSessionToHistory()
        }

        activeRemoteTurnId = nil
        activeRemoteAssistantMessageId = nil
        currentToolStatus = nil
        currentStreamingText = ""
        errorMessage = nil
        rigidHaptic.impactOccurred()

        if voiceInputMode == .liveContinuous {
            if earconSoundEnabled {
                speechPlayer.playListeningReadyEarcon()
            }
            state = .listening(isSpeaking: false, currentDb: currentDb)
            if vad.isBargeInMonitoring {
                vad.transitionFromBargeInToNormalListening()
            } else {
                try? vad.startListening()
            }
        } else {
            endBackgroundExecutionTask()
            speechPlayer.stopBackgroundKeepAlive()
            state = .idle
        }
    }

    /// 在 Live 模式中點擊聲波區域：說話中立即送出 / 思考或朗讀中立即中止 (Cancel / Barge-in)
    public func handleLiveActionTap() {
        switch state {
        case .idle, .paused:
            guard !isBrainMaintenanceBusy else { return }
            if voiceInputMode == .none {
                toggleLiveVoiceMode()
            } else {
                startListeningWithPermissions()
            }
        case .listening:
            if !liveTranscript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                vad.forceFinishSpeech()
            } else if voiceInputMode == .singleTurn {
                stopSession()
            } else {
                togglePause()
            }
        case .speaking, .thinkingAndStreaming, .transcribing:
            // 一鍵中止大腦思考與朗讀，在 Live 模式下立即重新開啟麥克風聽主人重講
            cancelCurrentTurn()
        }
    }

    /// 直接送出鍵盤輸入框的訊息（或單獨送出附加圖片/檔案/定位）
    public func sendTextMessage() {
        guard ensureReadyForNewTurn() else { return }
        let trimmed = textInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let imageCount = pendingImagesData.count + (pendingImageData != nil && pendingImagesData.isEmpty ? 1 : 0)
        let fileCount = pendingFiles.count
        let locationTag = pendingLocationLabel
        guard !trimmed.isEmpty || imageCount > 0 || fileCount > 0 || locationTag != nil else { return }

        var baseQuery = trimmed
        if baseQuery.isEmpty {
            if fileCount > 0 {
                baseQuery = fileCount > 1 ? "請幫我解析這 \(fileCount) 份檔案" : "請幫我解析這份檔案：\(pendingFiles[0].filename)"
            } else if imageCount > 0 {
                baseQuery = imageCount > 1 ? "請幫我分析這 \(imageCount) 張圖片" : "請幫我分析這張圖片"
            } else if locationTag != nil {
                baseQuery = "我目前在這裡，附近有什麼推薦的或需要注意的嗎？"
            }
        }
        let finalQuery: String
        if let loc = locationTag, !loc.isEmpty {
            finalQuery = "\(baseQuery)\n[目前位置：\(loc)]"
        } else {
            finalQuery = baseQuery
        }
        pendingLocationLabel = nil
        textInput = ""
        dictationBaseText = ""
        liveTranscript = ""
        silenceProgress = 0.0
        silenceElapsed = 0.0

        if case .listening = state {
            vad.stopListening()
        }
        speechPlayer.stopImmediately()

        if voiceInputMode == .singleTurn {
            voiceInputMode = .none
        }
        shouldSpeakCurrentTurn = (voiceInputMode == .liveContinuous)
        processTranscript(finalQuery)
    }

    /// 隨身眼睛專用：將多張圖片與自訂動作 Prompt（及可選補充語音）打包送出
    public func sendVisionRequest(
        prompt: String,
        imagesData: [Data],
        extraVoiceNote: String? = nil,
        preEncodedBase64: [String]? = nil
    ) {
        guard !imagesData.isEmpty else { return }
        guard !isBrainMaintenanceBusy else { return }
        if isProcessingOrSpeaking {
            cancelCurrentTurn()
        }
        cleanupStaleRemoteTurnBeforeNewTurn()
        let fullQuery: String
        if let extra = extraVoiceNote?.trimmingCharacters(in: .whitespacesAndNewlines), !extra.isEmpty {
            fullQuery = "\(prompt)\n\n（主人補充語音：\(extra)）"
        } else {
            fullQuery = prompt
        }

        textInput = ""
        dictationBaseText = ""
        liveTranscript = ""
        silenceProgress = 0.0
        silenceElapsed = 0.0

        if case .listening = state {
            vad.stopListening()
        }
        speechPlayer.stopImmediately()
        shouldSpeakCurrentTurn = true // 隨身眼睛拍完一律用語音回覆主人

        let imagesBase64: [String]
        if let pre = preEncodedBase64, pre.count == imagesData.count {
            imagesBase64 = pre
        } else {
            imagesBase64 = imagesData.map { $0.base64EncodedString() }
        }
        let userMessage = ChatMessage(
            role: .user,
            content: fullQuery,
            attachedImageData: imagesData.first,
            attachedImagesData: imagesData
        )
        messages.append(userMessage)

        currentStreamingText = ""
        currentToolStatus = nil
        speechPlayer.resetForNewTurn()
        cancelIdleAutoStopTimer()
        state = .thinkingAndStreaming(toolStatus: nil)
        startThinkingPulseTask()

        let assistantMessageId = UUID()
        let assistantMessage = ChatMessage(id: assistantMessageId, role: .assistant, content: "", status: .streaming)
        messages.append(assistantMessage)
        speakingMessageId = assistantMessageId
        syncCurrentSessionToHistory()

        activeStreamTask?.cancel()
        beginBackgroundExecutionTask()
        speechPlayer.startBackgroundKeepAlive()

        activeStreamTask = Task {
            defer {
                Task { @MainActor in
                    self.endBackgroundExecutionTask()
                    if self.voiceInputMode != .liveContinuous {
                        self.speechPlayer.stopBackgroundKeepAlive()
                    }
                }
            }
            let queryWithConstraint = "\(self.responseLength.promptInstruction)\n\n\(fullQuery)"
            let stream = apiClient.streamVoiceChat(
                query: queryWithConstraint,
                client: "ios-voice",
                level: effectiveLevel,
                imageBase64: imagesBase64.first,
                imagesBase64: imagesBase64
            )

            do {
                for try await event in stream {
                    guard !Task.isCancelled else { break }
                    await MainActor.run {
                        self.handleSSEEvent(event, assistantMessageId: assistantMessageId, speakThisTurn: true)
                    }
                }
            } catch {
                if !Task.isCancelled {
                    await MainActor.run {
                        self.handleStreamError(error, assistantMessageId: assistantMessageId, speakThisTurn: true)
                    }
                }
            }
        }
    }

    /// 隨身眼睛專用：開始監聽拍照後的補充語音（不發送一般對話，完成時回呼回傳純文字）
    public func startVisionVoiceFollowUp(
        onPartial: ((String) -> Void)? = nil,
        onFinished: @escaping (String) -> Void
    ) {
        AudioRecorderVAD.requestPermissions { [weak self] micGranted, speechGranted in
            Task { @MainActor in
                guard let self = self else { return }
                guard micGranted && speechGranted else {
                    print("[VoiceCoordinator] ⚠️ Microphone or Speech permission denied")
                    self.errorMessage = "請至 iPhone 設定允許麥克風與語音辨識權限"
                    return
                }
                self.onVisionVoiceFollowUpFinished = onFinished
                self.onVisionVoicePartialTranscript = onPartial
                self.voiceInputMode = .cameraFollowUp
                self.liveTranscript = ""
                self.silenceProgress = 0.0
                self.silenceElapsed = 0.0
                self.speechPlayer.stopImmediately()
                self.vad.keepEngineAliveInBackground = false
                self.vad.silenceDuration = TimeInterval(self.pauseSeconds)
                self.state = .listening(isSpeaking: false, currentDb: self.currentDb)
                do {
                    try self.vad.startListening()
                    print("[VoiceCoordinator] 🎙️ startListening succeeded in cameraFollowUp mode!")
                } catch {
                    print("[VoiceCoordinator] ❌ startListening failed: \(error)")
                    self.errorMessage = "收音啟動失敗: \(error.localizedDescription)"
                }
            }
        }
    }

    /// 隨身眼睛專用：停止補充語音監聽，若有尚未結算之即時聽寫文字，立即結算回傳
    @discardableResult
    public func stopVisionVoiceFollowUp() -> String {
        let currentLive = liveTranscript.trimmingCharacters(in: .whitespacesAndNewlines)
        if self.voiceInputMode == .cameraFollowUp {
            self.voiceInputMode = .none
            self.state = .idle
            self.vad.stopListening()
            let cb = self.onVisionVoiceFollowUpFinished
            self.onVisionVoiceFollowUpFinished = nil
            self.onVisionVoicePartialTranscript = nil
            if !currentLive.isEmpty {
                cb?(currentLive)
            }
        }
        return currentLive
    }

    /// 停止目前進行中的串流或語音輸入，保持統一連續時間軸不清空
    public func startNewChat() {
        if !messages.isEmpty {
            syncCurrentSessionToHistory()
        }
        stopThinkingPulseTask()
        activeStreamTask?.cancel()
        activeStreamTask = nil
        speechPlayer.stopImmediately()
        vad.stopListening()
        pendingImageData = nil
        pendingImagesData.removeAll()
        liveTranscript = ""
        activeRemoteTurnId = nil
        activeRemoteAssistantMessageId = nil
        currentStreamingText = ""
        currentToolStatus = nil
        errorMessage = nil
        voiceInputMode = .none
        state = .idle
    }

    // MARK: - 統一單一連續時間軸持久化與雲端增量同步
    private var unifiedTimelineURL: URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
        return docs.appendingPathComponent("macmini_unified_timeline.json")
    }

    private var lastSyncedHistoryTimestamp: String? {
        get { UserDefaults.standard.string(forKey: "macmini_last_synced_ts") }
        set { UserDefaults.standard.set(newValue, forKey: "macmini_last_synced_ts") }
    }
    private var isSyncingHistory: Bool = false

    private func normalizeForDedup(_ text: String) -> String {
        return text
            .replacingOccurrences(of: "**", with: "")
            .replacingOccurrences(of: "`", with: "")
            .components(separatedBy: .whitespacesAndNewlines)
            .filter { !$0.isEmpty }
            .joined(separator: " ")
    }

    private func loadUnifiedTimeline() {
        if let data = try? Data(contentsOf: unifiedTimelineURL),
           let decoded = try? JSONDecoder().decode([ChatMessage].self, from: data),
           !decoded.isEmpty {
            // 自動清理舊版同步異常可能殘留的連續重複訊息與重複輪次 (user+assistant)
            var cleaned: [ChatMessage] = []
            for msg in decoded {
                let norm = normalizeForDedup(msg.content)
                if let prev = cleaned.last,
                   prev.role == msg.role,
                   normalizeForDedup(prev.content) == norm {
                    continue
                }
                // 檢查是否為緊接著重複的上一輪 (user+assistant)
                if msg.role == .user,
                   cleaned.count >= 2,
                   cleaned[cleaned.count - 2].role == .user,
                   normalizeForDedup(cleaned[cleaned.count - 2].content) == norm {
                    // 若緊接著的下一則也是重複的 assistant，則跳過整個重複輪次（先標記或直接靠最近檢查）
                }
                cleaned.append(msg)
            }
            // 再做一次相鄰重複輪次 (U1, A1, U1, A1 -> U1, A1) 清理
            var dedupedTurns: [ChatMessage] = []
            var i = 0
            while i < cleaned.count {
                if i + 3 < cleaned.count,
                   cleaned[i].role == .user,
                   cleaned[i + 1].role == .assistant,
                   cleaned[i + 2].role == .user,
                   cleaned[i + 3].role == .assistant,
                   normalizeForDedup(cleaned[i].content) == normalizeForDedup(cleaned[i + 2].content),
                   normalizeForDedup(cleaned[i + 1].content) == normalizeForDedup(cleaned[i + 3].content) {
                    dedupedTurns.append(cleaned[i])
                    dedupedTurns.append(cleaned[i + 1])
                    i += 4
                    continue
                }
                dedupedTurns.append(cleaned[i])
                i += 1
            }

            messages = dedupedTurns
            if dedupedTurns.count != decoded.count {
                saveUnifiedTimeline()
            }
            return
        }
        // 若初次升級尚未建立統一時間軸，從最近一次本地 session 無痛遷移
        if let latest = sessionHistory.first, !latest.messages.isEmpty {
            messages = latest.messages
            saveUnifiedTimeline()
        }
    }

    private func saveUnifiedTimeline() {
        let trimmed = messages.count > 200 ? Array(messages.suffix(200)) : messages
        guard let data = try? JSONEncoder().encode(trimmed) else { return }
        try? data.write(to: unifiedTimelineURL, options: .atomic)
    }

    private func parseServerTimestamp(_ raw: String) -> Date {
        let isoWithFrac = ISO8601DateFormatter()
        isoWithFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = isoWithFrac.date(from: raw) { return d }

        let isoPlain = ISO8601DateFormatter()
        if let d = isoPlain.date(from: raw) { return d }

        // 後端 data/history.jsonl 使用 datetime.now().isoformat()（無時區後綴），依序以微秒/秒解析
        for fmt in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss"] {
            let df = DateFormatter()
            df.locale = Locale(identifier: "en_US_POSIX")
            df.timeZone = TimeZone(identifier: "Asia/Taipei") ?? .current
            df.dateFormat = fmt
            if let d = df.date(from: raw) { return d }
        }
        return Date()
    }

    private func fetchImagesForHistoryItem(_ filenames: [String]?) async -> [Data] {
        guard let names = filenames, !names.isEmpty else { return [] }
        var result: [Data] = []
        for name in names {
            if let data = await apiClient.fetchHistoryImageData(filename: name) {
                result.append(data)
            }
        }
        return result
    }

    public func rebuildTimelineFromServer(limit: Int = 40) async {
        // 若當下剛好有背景歷史同步在跑，短暫等待其釋放鎖，確保手動上滑必能重抓
        for _ in 0..<15 where isSyncingHistory {
            try? await Task.sleep(nanoseconds: 100_000_000)
        }
        guard !isSyncingHistory else { return }
        isSyncingHistory = true
        defer { isSyncingHistory = false }

        let (items, activeTurn, _, serverUnreadCount) = await apiClient.fetchHistoryPayload(limit: limit, since: nil)
        guard !items.isEmpty || activeTurn != nil else { return }

        // 保留本機既有的照片附件與工具/思考軌跡，避免重建時遺失
        let existingSnapshot = messages
        var rebuilt: [ChatMessage] = []
        var latestTs: String? = nil
        var detectedFirstUnreadId: UUID? = nil
        var detectedUnreadCount: Int = 0
        var maxUnreadId: Int? = nil

        for item in items {
            let parsedDate = parseServerTimestamp(item.timestamp)
            let qText = item.query.trimmingCharacters(in: .whitespacesAndNewlines)
            let rText = item.reply.trimmingCharacters(in: .whitespacesAndNewlines)
            let itemIsUnread = (item.is_unread == true) && !rText.isEmpty

            var addedUserId: UUID? = nil
            if !qText.isEmpty {
                let (cleanQText, parsedFiles) = Self.extractAttachedFiles(from: qText)
                let normQ = normalizeForDedup(cleanQText)
                let oldUser = existingSnapshot.last(where: { $0.role == .user && normalizeForDedup($0.content) == normQ })
                var imgList = oldUser?.attachedImagesData
                if (imgList == nil || imgList?.isEmpty == true), oldUser?.attachedImageData == nil {
                    let fetched = await fetchImagesForHistoryItem(item.images)
                    if !fetched.isEmpty { imgList = fetched }
                }
                let finalFileNames = parsedFiles.isEmpty ? oldUser?.attachedFileNames : parsedFiles
                let uMsg = ChatMessage(
                    role: .user,
                    content: cleanQText.isEmpty && !(finalFileNames?.isEmpty ?? true) ? "📎 附加檔案" : cleanQText,
                    timestamp: parsedDate,
                    status: .completed,
                    attachedImageData: oldUser?.attachedImageData ?? imgList?.first,
                    attachedImagesData: imgList,
                    attachedFileNames: finalFileNames,
                    serverTurnId: item.resolvedTurnId,
                    isUnread: itemIsUnread
                )
                addedUserId = uMsg.id
                rebuilt.append(uMsg)
            }
            if !rText.isEmpty {
                let normR = normalizeForDedup(rText)
                let oldAst = (item.resolvedTurnId != nil ? existingSnapshot.last(where: { $0.role == .assistant && $0.serverTurnId == item.resolvedTurnId }) : nil)
                    ?? existingSnapshot.last(where: { $0.role == .assistant && normalizeForDedup($0.content) == normR })
                let serverQR = item.quick_replies ?? []
                let resolvedQR = !serverQR.isEmpty ? serverQR : (oldAst?.quickReplies ?? [])
                let aMsg = ChatMessage(
                    role: .assistant,
                    content: rText,
                    timestamp: parsedDate,
                    status: .completed,
                    toolHistory: oldAst?.toolHistory ?? [],
                    thoughtProcess: oldAst?.thoughtProcess ?? "",
                    quickReplies: resolvedQR,
                    reportUrl: oldAst?.reportUrl,
                    metadata: item.metadata ?? oldAst?.metadata,
                    source: item.source ?? oldAst?.source,
                    serverTurnId: item.resolvedTurnId,
                    isUnread: itemIsUnread
                )
                rebuilt.append(aMsg)
                if itemIsUnread {
                    detectedUnreadCount += 1
                    if detectedFirstUnreadId == nil {
                        detectedFirstUnreadId = addedUserId ?? aMsg.id
                    }
                    if let tid = item.resolvedTurnId {
                        maxUnreadId = max(maxUnreadId ?? tid, tid)
                    }
                }
            }
            if !item.timestamp.isEmpty {
                latestTs = item.timestamp
            }
        }
        // 以伺服器為準強制對齊：僅當後端 activeTurn 仍在執行時才保留進行中氣泡；若 activeTurn 為空則收尾並清空遠端追蹤
        if let active = activeTurn {
            let parsedDate = parseServerTimestamp(active.timestamp)
            let normActiveQ = normalizeForDedup(active.query)
            let hasRecentSameUser = !normActiveQ.isEmpty && rebuilt.suffix(6).contains(where: {
                $0.role == .user && normalizeForDedup($0.content) == normActiveQ
            })
            if !hasRecentSameUser && !active.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                let oldUser = existingSnapshot.last(where: { $0.role == .user && normalizeForDedup($0.content) == normActiveQ })
                rebuilt.append(ChatMessage(
                    role: .user,
                    content: active.query,
                    timestamp: parsedDate,
                    status: .completed,
                    attachedImageData: oldUser?.attachedImageData,
                    attachedImagesData: oldUser?.attachedImagesData
                ))
            }
            if activeStreamTask != nil,
               let streamingIdx = existingSnapshot.lastIndex(where: { $0.role == .assistant && ($0.status == .streaming || $0.status == .sending) }) {
                var merged = existingSnapshot[streamingIdx]
                if !active.reply.isEmpty {
                    merged.content = active.reply
                }
                if !active.thought.isEmpty {
                    merged.thoughtProcess = active.thought
                }
                if !active.tools.isEmpty {
                    merged.toolHistory = active.tools
                }
                merged.status = .streaming
                rebuilt.append(merged)
                activeRemoteTurnId = active.turn_id
                activeRemoteAssistantMessageId = merged.id
            } else {
                let astMsg = ChatMessage(
                    role: .assistant,
                    content: active.reply,
                    timestamp: parsedDate,
                    status: .streaming,
                    toolHistory: active.tools,
                    thoughtProcess: active.thought
                )
                rebuilt.append(astMsg)
                activeRemoteTurnId = active.turn_id
                activeRemoteAssistantMessageId = astMsg.id
            }
        } else {
            activeStreamTask?.cancel()
            activeStreamTask = nil
            activeRemoteTurnId = nil
            activeRemoteAssistantMessageId = nil
            if case .thinkingAndStreaming = state {
                state = (voiceInputMode == .liveContinuous) ? .listening(isSpeaking: false, currentDb: currentDb) : .idle
            }
        }

        messages = rebuilt
        if let ts = latestTs {
            lastSyncedHistoryTimestamp = ts
        }
        let effectiveUnread = max(serverUnreadCount, detectedUnreadCount)
        if effectiveUnread > 0, let firstId = detectedFirstUnreadId {
            self.unreadCount = effectiveUnread
            self.firstUnreadMessageId = firstId
            self.highestUnreadTurnId = maxUnreadId
        } else {
            self.unreadCount = 0
            self.firstUnreadMessageId = nil
            self.highestUnreadTurnId = nil
        }
        saveUnifiedTimeline()
    }

    public func scheduleAutoMarkReadIfForeground() {
        // 已取消進前景 2.5 秒自動已讀：必須由使用者實際滑到底部看到 bottom_anchor 才標記已讀
        autoMarkReadTask?.cancel()
        autoMarkReadTask = nil
    }
    public func acknowledgeUnreadBannerAndMarkRead(clearVisualDivider: Bool = true) {
        autoMarkReadTask?.cancel()
        autoMarkReadTask = nil
        let targetTurnId = highestUnreadTurnId
        self.unreadCount = 0
        self.highestUnreadTurnId = nil
        if clearVisualDivider {
            self.firstUnreadMessageId = nil
        }
        var clearedAny = false
        for idx in messages.indices where messages[idx].isUnread {
            messages[idx].isUnread = false
            clearedAny = true
        }
        if clearedAny || clearVisualDivider {
            saveUnifiedTimeline()
        }
        Task {
            await self.apiClient.markHistoryRead(maxTurnId: targetTurnId)
        }
    }

    /// 使用者在 Action Queue 拍板送出後，僅針對主大腦 (brain) 案件在主對話流顯示氣泡（Herdr 派工專注於督工抽屜內處理）
    @MainActor
    public func recordAndSyncActionDecision(title: String, answer: String, dispatchedTo: String?) {
        guard dispatchedTo == "brain" else { return }

        let userText = title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "已決策：\(answer)"
            : "已決策（\(title)）：\(answer)"
        messages.append(ChatMessage(role: .user, content: userText, status: .completed))
        syncCurrentSessionToHistory()

        let placeholder = ChatMessage(role: .assistant, content: "", status: .streaming)
        let placeholderId = placeholder.id
        messages.append(placeholder)
        syncCurrentSessionToHistory()

        Task { [weak self] in
            guard let self = self else { return }
            for _ in 0..<25 {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                await self.syncRemoteHistory()
                let done = await MainActor.run {
                    if let idx = self.messages.firstIndex(where: { $0.id == placeholderId }) {
                        return self.messages[idx].status == .completed && !self.messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    }
                    return true
                }
                if done { return }
            }
            await MainActor.run {
                if let idx = self.messages.firstIndex(where: { $0.id == placeholderId }),
                   self.messages[idx].status == .streaming {
                    if self.messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        self.messages[idx].content = "⏳ 已交由主大腦背景處理中，稍後可下拉同步結果。"
                    }
                    self.messages[idx].status = .completed
                    self.syncCurrentSessionToHistory()
                }
            }
        }
    }

    public func syncRemoteHistory(limit: Int = 40, waitForLock: Bool = false) async {
        // 初次升級至伺服器為準架構（或補充背景回報來源標記 / 補齊 query 欄位）時，自動以 Mac mini 最新紀錄重建乾淨時間軸
        if !UserDefaults.standard.bool(forKey: "macmini_timeline_v2_rebuilt") ||
           !UserDefaults.standard.bool(forKey: "macmini_timeline_v3_source_backfill") ||
           !UserDefaults.standard.bool(forKey: "macmini_timeline_v4_memory_distill") ||
           !UserDefaults.standard.bool(forKey: "macmini_timeline_v5_query_backfill") {
            await rebuildTimelineFromServer(limit: limit)
            UserDefaults.standard.set(true, forKey: "macmini_timeline_v2_rebuilt")
            UserDefaults.standard.set(true, forKey: "macmini_timeline_v3_source_backfill")
            UserDefaults.standard.set(true, forKey: "macmini_timeline_v4_memory_distill")
            UserDefaults.standard.set(true, forKey: "macmini_timeline_v5_query_backfill")
            return
        }

        if waitForLock {
            for _ in 0..<20 where isSyncingHistory {
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
        }
        guard !isSyncingHistory else { return }
        isSyncingHistory = true
        defer { isSyncingHistory = false }

        let hasUnresolvedTurn = (activeRemoteTurnId != nil)
            || (activeRemoteAssistantMessageId != nil)
            || (activeStreamTask != nil)
            || messages.contains(where: { $0.role == .assistant && ($0.status == .streaming || $0.status == .sending) })
        let (items, activeTurn, _, serverUnreadCount) = await apiClient.fetchHistoryPayload(
            limit: limit,
            since: hasUnresolvedTurn ? nil : lastSyncedHistoryTimestamp
        )
        var changed = false
        var newlyDetectedUnreadCount = 0
        var newlyDetectedFirstId: UUID? = nil
        var newlyDetectedMaxId: Int? = nil

        // 1. 以伺服器資料庫已寫入的最終回覆為準，強制對齊本地進行中（.streaming / .sending）氣泡
        for item in items {
            let parsedDate = parseServerTimestamp(item.timestamp)
            let qText = item.query.trimmingCharacters(in: .whitespacesAndNewlines)
            let rText = item.reply.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !rText.isEmpty else { continue }
            let normQ = normalizeForDedup(qText)
            let normR = normalizeForDedup(rText)

            if let tid = item.resolvedTurnId,
               let byTurnIdx = messages.lastIndex(where: { $0.role == .assistant && $0.serverTurnId == tid }) {
                if messages[byTurnIdx].status == .streaming || messages[byTurnIdx].status == .sending || messages[byTurnIdx].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    messages[byTurnIdx].content = rText
                    messages[byTurnIdx].timestamp = parsedDate
                    messages[byTurnIdx].status = .completed
                    messages[byTurnIdx].metadata = item.metadata ?? messages[byTurnIdx].metadata
                    messages[byTurnIdx].source = item.source ?? messages[byTurnIdx].source
                    if let qr = item.quick_replies, !qr.isEmpty {
                        messages[byTurnIdx].quickReplies = qr
                    }
                    changed = true
                }
                continue
            }

            if !normQ.isEmpty,
               let qIdx = messages.suffix(20).lastIndex(where: {
                   $0.role == .user && normalizeForDedup($0.content) == normQ
               }),
               qIdx + 1 < messages.endIndex,
               messages[qIdx + 1].role == .assistant,
               (messages[qIdx + 1].status == .streaming || messages[qIdx + 1].status == .sending || messages[qIdx + 1].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) {
                messages[qIdx + 1].content = rText
                messages[qIdx + 1].timestamp = parsedDate
                messages[qIdx + 1].status = .completed
                messages[qIdx + 1].serverTurnId = item.resolvedTurnId ?? messages[qIdx + 1].serverTurnId
                messages[qIdx + 1].metadata = item.metadata ?? messages[qIdx + 1].metadata
                messages[qIdx + 1].source = item.source ?? messages[qIdx + 1].source
                if let qr = item.quick_replies, !qr.isEmpty {
                    messages[qIdx + 1].quickReplies = qr
                }
                changed = true
                continue
            }

            if let trackedId = activeRemoteAssistantMessageId,
               let trackedIdx = messages.firstIndex(where: { $0.id == trackedId }),
               (messages[trackedIdx].status == .streaming || messages[trackedIdx].status == .sending),
               (activeTurn == nil || activeTurn?.turn_id != activeRemoteTurnId) {
                messages[trackedIdx].content = rText
                messages[trackedIdx].timestamp = parsedDate
                messages[trackedIdx].status = .completed
                messages[trackedIdx].serverTurnId = item.resolvedTurnId ?? messages[trackedIdx].serverTurnId
                messages[trackedIdx].metadata = item.metadata ?? messages[trackedIdx].metadata
                messages[trackedIdx].source = item.source ?? messages[trackedIdx].source
                if let qr = item.quick_replies, !qr.isEmpty {
                    messages[trackedIdx].quickReplies = qr
                }
                changed = true
                continue
            }

            if let sameReplyIdx = messages.lastIndex(where: {
                $0.role == .assistant && normalizeForDedup($0.content) == normR
            }), (messages[sameReplyIdx].status == .streaming || messages[sameReplyIdx].status == .sending) {
                messages[sameReplyIdx].timestamp = parsedDate
                messages[sameReplyIdx].status = .completed
                messages[sameReplyIdx].serverTurnId = item.resolvedTurnId ?? messages[sameReplyIdx].serverTurnId
                messages[sameReplyIdx].metadata = item.metadata ?? messages[sameReplyIdx].metadata
                messages[sameReplyIdx].source = item.source ?? messages[sameReplyIdx].source
                changed = true
            }
        }

        // 2. 若遠端進行中任務已結束（activeTurn == nil 或已切換至新 turn_id），強制收尾殘留佔位氣泡並清空遠端追蹤 ID
        let isRemoteTurnFinishedOrSwitched = (activeTurn == nil) || (activeRemoteTurnId != nil && activeTurn?.turn_id != activeRemoteTurnId)
        if isRemoteTurnFinishedOrSwitched {
            if let prevAstId = activeRemoteAssistantMessageId,
               let idx = messages.firstIndex(where: { $0.id == prevAstId }),
               (messages[idx].status == .streaming || messages[idx].status == .sending) {
                if messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    messages.remove(at: idx)
                } else {
                    messages[idx].timestamp = Date()
                    messages[idx].status = .completed
                }
                changed = true
            }
            if let staleTask = activeStreamTask {
                staleTask.cancel()
                activeStreamTask = nil
            }
            stopThinkingPulseTask()
            var emptyIndices: [Int] = []
            for idx in messages.indices where messages[idx].role == .assistant && (messages[idx].status == .streaming || messages[idx].status == .sending) {
                if messages[idx].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    emptyIndices.append(idx)
                } else {
                    messages[idx].timestamp = Date()
                    messages[idx].status = .completed
                }
                changed = true
            }
            for idx in emptyIndices.reversed() {
                messages.remove(at: idx)
            }
            if case .thinkingAndStreaming = state {
                state = (voiceInputMode == .liveContinuous) ? .listening(isSpeaking: false, currentDb: currentDb) : .idle
            }
            if activeRemoteTurnId != nil || activeRemoteAssistantMessageId != nil {
                activeRemoteTurnId = nil
                activeRemoteAssistantMessageId = nil
            }
        }

        for item in items {
            let parsedDate = parseServerTimestamp(item.timestamp)

            let qText = item.query.trimmingCharacters(in: .whitespacesAndNewlines)
            let rText = item.reply.trimmingCharacters(in: .whitespacesAndNewlines)
            let normR = normalizeForDedup(rText)
            let normQ = normalizeForDedup(qText)

            // 1) 優先依 serverTurnId 精確去重與屬性補齊（避免兩則不同 turn_id 的無提問主動彙報因內文相近被誤吞）
            if let tid = item.resolvedTurnId,
               let existingByIdIdx = messages.lastIndex(where: {
                   $0.role == .assistant && $0.serverTurnId == tid
               }) {
                if messages[existingByIdIdx].metadata == nil, let meta = item.metadata {
                    messages[existingByIdIdx].metadata = meta
                    changed = true
                }
                if messages[existingByIdIdx].source == nil, let src = item.source {
                    messages[existingByIdIdx].source = src
                    changed = true
                }
                if !rText.isEmpty && (messages[existingByIdIdx].status == .streaming || messages[existingByIdIdx].status == .sending || messages[existingByIdIdx].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) {
                    messages[existingByIdIdx].content = rText
                    messages[existingByIdIdx].timestamp = parsedDate
                    messages[existingByIdIdx].status = .completed
                    changed = true
                }
                if !item.timestamp.isEmpty {
                    lastSyncedHistoryTimestamp = item.timestamp
                }
                continue
            }

            // 2) 若本地氣泡尚未寫入 serverTurnId（例如剛從本機串流結束），依正規化回覆內容比對並回填 serverTurnId
            if !normR.isEmpty,
               let existingIdx = messages.lastIndex(where: {
                   $0.role == .assistant &&
                   ($0.serverTurnId == nil || item.resolvedTurnId == nil || $0.serverTurnId == item.resolvedTurnId) &&
                   normalizeForDedup($0.content) == normR
               }) {
                if messages[existingIdx].serverTurnId == nil, let tid = item.resolvedTurnId {
                    messages[existingIdx].serverTurnId = tid
                    changed = true
                }
                if messages[existingIdx].metadata == nil, let meta = item.metadata {
                    messages[existingIdx].metadata = meta
                    changed = true
                }
                if messages[existingIdx].source == nil, let src = item.source {
                    messages[existingIdx].source = src
                    changed = true
                }
                if messages[existingIdx].status == .streaming || messages[existingIdx].status == .sending {
                    messages[existingIdx].timestamp = parsedDate
                    messages[existingIdx].status = .completed
                    changed = true
                }
                if !item.timestamp.isEmpty {
                    lastSyncedHistoryTimestamp = item.timestamp
                }
                continue
            }

            // 3) 若近期已經有相同問題且緊接著也有同一輪（或尚未綁定 turnId）的助理回覆，同樣視為已存在於本地
            if !normQ.isEmpty,
               let qIdx = messages.suffix(20).lastIndex(where: {
                   $0.role == .user && normalizeForDedup($0.content) == normQ
               }),
               qIdx + 1 < messages.endIndex,
               messages[qIdx + 1].role == .assistant,
               (messages[qIdx + 1].serverTurnId == nil || item.resolvedTurnId == nil || messages[qIdx + 1].serverTurnId == item.resolvedTurnId) {
                if messages[qIdx].serverTurnId == nil, let tid = item.resolvedTurnId {
                    messages[qIdx].serverTurnId = tid
                    changed = true
                }
                if messages[qIdx + 1].serverTurnId == nil, let tid = item.resolvedTurnId {
                    messages[qIdx + 1].serverTurnId = tid
                    changed = true
                }
                if messages[qIdx + 1].status == .streaming || messages[qIdx + 1].status == .sending || messages[qIdx + 1].content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    messages[qIdx + 1].content = rText
                    messages[qIdx + 1].timestamp = parsedDate
                    messages[qIdx + 1].status = .completed
                    messages[qIdx + 1].metadata = item.metadata ?? messages[qIdx + 1].metadata
                    messages[qIdx + 1].source = item.source ?? messages[qIdx + 1].source
                    changed = true
                }
                if !item.timestamp.isEmpty {
                    lastSyncedHistoryTimestamp = item.timestamp
                }
                continue
            }
            let itemIsUnread = (item.is_unread == true) && !rText.isEmpty
            var addedUserId: UUID? = nil
            if !qText.isEmpty {
                let fetched = await fetchImagesForHistoryItem(item.images)
                let uMsg = ChatMessage(
                    role: .user,
                    content: qText,
                    timestamp: parsedDate,
                    status: .completed,
                    attachedImageData: fetched.first,
                    attachedImagesData: fetched.isEmpty ? nil : fetched,
                    serverTurnId: item.resolvedTurnId,
                    isUnread: itemIsUnread
                )
                addedUserId = uMsg.id
                messages.append(uMsg)
                changed = true
            }
            if !rText.isEmpty {
                let aMsg = ChatMessage(
                    role: .assistant,
                    content: rText,
                    timestamp: parsedDate,
                    status: .completed,
                    metadata: item.metadata,
                    source: item.source,
                    serverTurnId: item.resolvedTurnId,
                    isUnread: itemIsUnread
                )
                messages.append(aMsg)
                changed = true
                if itemIsUnread {
                    newlyDetectedUnreadCount += 1
                    if newlyDetectedFirstId == nil {
                        newlyDetectedFirstId = addedUserId ?? aMsg.id
                    }
                    if let tid = item.resolvedTurnId {
                        newlyDetectedMaxId = max(newlyDetectedMaxId ?? tid, tid)
                    }
                }
            }
            if !item.timestamp.isEmpty {
                lastSyncedHistoryTimestamp = item.timestamp
            }
        }

        if newlyDetectedUnreadCount > 0, let firstId = newlyDetectedFirstId {
            if self.firstUnreadMessageId == nil {
                self.firstUnreadMessageId = firstId
            }
            self.unreadCount = max(self.unreadCount + newlyDetectedUnreadCount, serverUnreadCount)
            if let maxId = newlyDetectedMaxId {
                self.highestUnreadTurnId = max(self.highestUnreadTurnId ?? maxId, maxId)
            }
        }

        if changed {
            saveUnifiedTimeline()
        }
        // 若後端目前有正在進行中的對話回合，且本機沒有活躍的串流任務，立即接續顯示思考/工具進度
        if activeStreamTask == nil, let active = activeTurn {
            let parsedDate = parseServerTimestamp(active.timestamp)
            if activeRemoteTurnId == active.turn_id,
               let astId = activeRemoteAssistantMessageId,
               let idx = messages.firstIndex(where: { $0.id == astId }) {
                messages[idx].content = active.reply
                messages[idx].thoughtProcess = active.thought
                messages[idx].toolHistory = active.tools
                messages[idx].status = .streaming
            } else {
                let normActiveQ = normalizeForDedup(active.query)
                let hasRecentSameUser = !normActiveQ.isEmpty && messages.suffix(6).contains(where: {
                    $0.role == .user && normalizeForDedup($0.content) == normActiveQ
                })
                if !hasRecentSameUser && !active.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    messages.append(ChatMessage(role: .user, content: active.query, timestamp: parsedDate, status: .completed))
                }
                // 若最後一則已是尚未完成的本機佔位氣泡，直接沿用更新，避免重開 App 時出現第二個「正在思考...」氣泡
                if let reuseIdx = messages.indices.last,
                   messages[reuseIdx].role == .assistant,
                   messages[reuseIdx].status == .streaming {
                    messages[reuseIdx].content = active.reply
                    messages[reuseIdx].thoughtProcess = active.thought
                    messages[reuseIdx].toolHistory = active.tools
                    activeRemoteTurnId = active.turn_id
                    activeRemoteAssistantMessageId = messages[reuseIdx].id
                } else {
                    let astMsg = ChatMessage(
                        role: .assistant,
                        content: active.reply,
                        timestamp: parsedDate,
                        status: .streaming,
                        toolHistory: active.tools,
                        thoughtProcess: active.thought
                    )
                    messages.append(astMsg)
                    activeRemoteTurnId = active.turn_id
                    activeRemoteAssistantMessageId = astMsg.id
                }
            }
        }
    }

    // MARK: - 歷史對話持久化管理 (Recent Conversation History)
    private var historyFileURL: URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
        return docs.appendingPathComponent("macmini_chat_sessions.json")
    }

    private func loadSessionHistory() {
        guard let data = try? Data(contentsOf: historyFileURL),
              let decoded = try? JSONDecoder().decode([ChatSession].self, from: data) else {
            return
        }
        sessionHistory = decoded.sorted { $0.updatedAt > $1.updatedAt }
    }

    private func saveSessionHistory() {
        let snapshot = sessionHistory
        let url = historyFileURL
        Task.detached(priority: .utility) {
            guard let data = try? JSONEncoder().encode(snapshot) else { return }
            try? data.write(to: url, options: .atomic)
        }
    }

    public func syncCurrentSessionToHistory() {
        guard !messages.isEmpty else { return }
        saveUnifiedTimeline()
        let firstUserText = messages.first(where: { $0.role == .user })?.content.trimmingCharacters(in: .whitespacesAndNewlines) ?? "語音對話"
        let title = String(firstUserText.prefix(28))

        if let idx = sessionHistory.firstIndex(where: { $0.id == currentSessionId }) {
            sessionHistory[idx].title = title
            sessionHistory[idx].updatedAt = Date()
            sessionHistory[idx].messages = messages
        } else {
            let newSession = ChatSession(
                id: currentSessionId,
                title: title,
                updatedAt: Date(),
                messages: messages
            )
            sessionHistory.insert(newSession, at: 0)
        }

        // 依最後更新時間排序，最多保留最近 50 筆對話紀錄
        sessionHistory.sort { $0.updatedAt > $1.updatedAt }
        if sessionHistory.count > 50 {
            sessionHistory = Array(sessionHistory.prefix(50))
        }
        saveSessionHistory()
    }

    public func selectSession(_ session: ChatSession) {
        if !messages.isEmpty {
            syncCurrentSessionToHistory()
        }
        activeStreamTask?.cancel()
        activeStreamTask = nil
        speechPlayer.stopImmediately()
        currentSessionId = session.id
        messages = session.messages
        errorMessage = nil
    }

    public func deleteSession(_ session: ChatSession) {
        sessionHistory.removeAll { $0.id == session.id }
        saveSessionHistory()
        if currentSessionId == session.id {
            currentSessionId = UUID()
            messages.removeAll()
        }
    }

    public func clearAllHistory() {
        sessionHistory.removeAll()
        saveSessionHistory()
        currentSessionId = UUID()
        messages.removeAll()
    }

    public func startSession() {
        if voiceInputMode == .none {
            voiceInputMode = .liveContinuous
            vad.keepEngineAliveInBackground = true
            shouldSpeakCurrentTurn = true
            vad.silenceDuration = TimeInterval(pauseSeconds)
        }
        startListeningWithPermissions()
    }

    private func startListeningWithPermissions() {
        AudioRecorderVAD.requestPermissions { [weak self] micGranted, _ in
            Task { @MainActor in
                self?.handlePermissionResult(micGranted)
            }
        }
    }

    private func handlePermissionResult(_ granted: Bool) {
        guard granted else {
            errorMessage = "請至 iPhone 設定允許麥克風與語音辨識權限"
            state = .idle
            voiceInputMode = .none
            return
        }
        do {
            liveTranscript = ""
            try vad.startListening()
            state = .listening(isSpeaking: false, currentDb: -60.0)
            resetIdleAutoStopTimer()
            errorMessage = nil
        } catch {
            errorMessage = "無法啟動收音: \(error.localizedDescription)"
            state = .idle
            voiceInputMode = .none
        }
    }

    public func stopSession() {
        cancelIdleAutoStopTimer()
        stopThinkingPulseTask()
        activeStreamTask?.cancel()
        activeStreamTask = nil
        endBackgroundExecutionTask()
        vad.keepEngineAliveInBackground = false
        vad.stopListening()
        speechPlayer.stopBackgroundKeepAlive()
        speechPlayer.stopImmediately()
        liveTranscript = ""
        silenceProgress = 0.0
        silenceElapsed = 0.0
        voiceInputMode = .none
        state = .idle
    }

    private func beginBackgroundExecutionTask() {
        endBackgroundExecutionTask()
        backgroundTaskID = UIApplication.shared.beginBackgroundTask(withName: "MacMiniVoiceStream") { [weak self] in
            Task { @MainActor in
                self?.endBackgroundExecutionTask()
            }
        }
    }

    private func endBackgroundExecutionTask() {
        if backgroundTaskID != .invalid {
            UIApplication.shared.endBackgroundTask(backgroundTaskID)
            backgroundTaskID = .invalid
        }
    }

    public func togglePause() {
        if case .paused = state {
            startListeningWithPermissions()
        } else {
            vad.stopListening()
            liveTranscript = ""
            state = .paused
        }
    }

    // 純停止與禮貌應答詞（不觸發 LLM 回覆，保持安靜聆聽）
    private let pureStopWords: Set<String> = [
        "等一下", "等下", "停", "停止", "閉嘴", "不用了", "夠了", "暫停",
        "好", "好的", "知道了", "好知道了", "了解", "謝謝", "好謝謝"
    ]

    // 自然口語掛斷詞（自動關閉 ((|)) Live 連續語音模式退回待機）
    private let hangUpPhrases: [String] = [
        "沒事了", "先這樣", "結束對話", "結束對談", "關閉語音", "謝謝掰掰", "謝謝拜拜", "再見", "掰掰", "拜拜"
    ]

    private func isHangUpCommand(_ stripped: String) -> Bool {
        guard !stripped.isEmpty else { return false }
        if hangUpPhrases.contains(stripped) {
            return true
        }
        // 例如「好先這樣」、「好沒事了」、「好的掰掰」（短句結尾為掛斷詞）
        if stripped.count <= 8 {
            return hangUpPhrases.contains(where: { stripped.hasSuffix($0) })
        }
        return false
    }

    private func handleDirectTranscript(_ text: String) {
        let cleanTranscript = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let strippedPunctuation = cleanTranscript
            .components(separatedBy: .punctuationCharacters.union(.symbols).union(.whitespacesAndNewlines))
            .joined()

        guard !cleanTranscript.isEmpty else {
            resumeOrFinishAfterEmptyInput()
            return
        }

        // 1. 檢查是否為口語自動掛斷指令（如「沒事了」、「先這樣」、「掰掰」）
        if isHangUpCommand(strippedPunctuation) {
            if earconSoundEnabled {
                speechPlayer.playSessionEndEarcon()
            }
            stopSession()
            return
        }

        // 2. 檢查是否為純打斷或禮貌應答詞（如「等一下」、「好，知道了」）
        if pureStopWords.contains(strippedPunctuation) && pendingImageData == nil && pendingImagesData.isEmpty {
            resumeOrFinishAfterEmptyInput()
            return
        }

        if earconSoundEnabled && voiceInputMode == .liveContinuous {
            speechPlayer.playSpeechSentEarcon()
        }
        errorMessage = nil
        cleanupStaleRemoteTurnBeforeNewTurn()
        processTranscript(cleanTranscript)
    }

    private func handleSpeechFinished(audioURL: URL) {
        let wasSingleTurn = (voiceInputMode == .singleTurn)
        state = .transcribing

        Task {
            defer {
                try? FileManager.default.removeItem(at: audioURL)
            }

            do {
                let transcript = try await apiClient.uploadAudioForTranscription(fileURL: audioURL)
                let cleanTranscript = transcript.trimmingCharacters(in: .whitespacesAndNewlines)

                guard cleanTranscript.count >= 1 else {
                    resumeOrFinishAfterEmptyInput()
                    return
                }

                self.errorMessage = nil
                if wasSingleTurn {
                    self.textInput = self.dictationBaseText.isEmpty ? cleanTranscript : "\(self.dictationBaseText) \(cleanTranscript)"
                    self.voiceInputMode = .none
                    self.state = .idle
                } else {
                    self.cleanupStaleRemoteTurnBeforeNewTurn()
                    self.processTranscript(cleanTranscript)
                }
            } catch {
                self.errorMessage = "轉錄失敗: \(error.localizedDescription)"
                resumeOrFinishAfterEmptyInput()
            }
        }
    }

    private func resumeOrFinishAfterEmptyInput() {
        if voiceInputMode == .liveContinuous {
            try? vad.startListening()
            state = .listening(isSpeaking: false, currentDb: currentDb)
        } else {
            voiceInputMode = .none
            state = .idle
        }
    }

    private static func extractAttachedFiles(from rawText: String) -> (cleanText: String, fileNames: [String]) {
        let lines = rawText.components(separatedBy: "\n")
        var fileNames: [String] = []
        var keptLines: [String] = []
        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("📎 ") {
                let name = String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)
                if !name.isEmpty { fileNames.append(name) }
            } else {
                keptLines.append(line)
            }
        }
        let cleaned = keptLines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        return (cleaned, fileNames)
    }

    private func processTranscript(_ text: String) {
        guard ensureReadyForNewTurn() else { return }

        let attachedImg = pendingImageData
        let attachedMulti = pendingImagesData
        let attachedFiles = pendingFiles
        pendingImageData = nil
        pendingImagesData.removeAll()
        pendingFiles.removeAll()

        var effectiveImagesData: [Data] = []
        if !attachedMulti.isEmpty {
            effectiveImagesData = attachedMulti
        } else if let single = attachedImg {
            effectiveImagesData = [single]
        }

        let fullQuery = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let speakThisTurn = shouldSpeakCurrentTurn
        let clientTag = speakThisTurn ? "ios-voice" : "telegram"

        let displayContent = fullQuery.isEmpty && !attachedFiles.isEmpty
            ? (attachedFiles.count > 1 ? "請幫我解析這 \(attachedFiles.count) 份檔案。" : "請幫我解析這份檔案。")
            : text
        let userMessage = ChatMessage(
            role: .user,
            content: displayContent,
            attachedImageData: effectiveImagesData.first,
            attachedImagesData: effectiveImagesData.isEmpty ? nil : effectiveImagesData,
            attachedFileNames: attachedFiles.isEmpty ? nil : attachedFiles.map(\.filename)
        )
        messages.append(userMessage)

        currentStreamingText = ""
        currentToolStatus = nil
        speechPlayer.resetForNewTurn()
        cancelIdleAutoStopTimer()
        state = .thinkingAndStreaming(toolStatus: nil)
        startThinkingPulseTask()
        if bargeInEnabled && voiceInputMode == .liveContinuous && !vad.isBargeInMonitoring {
            vad.startBargeInMonitoring()
        }

        // 若為 🎙️ 單次語音輸入，送出後即可退回一般模式（回覆完不重開麥克風）
        if voiceInputMode == .singleTurn {
            voiceInputMode = .none
        }

        let assistantMessageId = UUID()
        let assistantMessage = ChatMessage(id: assistantMessageId, role: .assistant, content: "", status: .streaming)
        messages.append(assistantMessage)
        speakingMessageId = speakThisTurn ? assistantMessageId : nil
        syncCurrentSessionToHistory()

        beginBackgroundExecutionTask()
        speechPlayer.startBackgroundKeepAlive()
        refreshConversationQueue()

        let imgsData = effectiveImagesData
        let docsData = attachedFiles
        activeStreamTask = Task {
            defer {
                Task { @MainActor in
                    self.activeStreamTask = nil
                    self.endBackgroundExecutionTask()
                    if self.voiceInputMode != .liveContinuous {
                        self.speechPlayer.stopBackgroundKeepAlive()
                    }
                }
            }
            let (imagesBase64, filesPayload): ([String], [[String: String]]) = await Task.detached(priority: .userInitiated) {
                let imgs = imgsData.map { $0.base64EncodedString() }
                let docs = docsData.map { ["filename": $0.filename, "data_base64": $0.data.base64EncodedString()] }
                return (imgs, docs)
            }.value
            let queryWithConstraint = "\(self.responseLength.promptInstruction)\n\n\(fullQuery)"
            let stream = apiClient.streamVoiceChat(
                query: queryWithConstraint,
                client: clientTag,
                level: effectiveLevel,
                imageBase64: imagesBase64.first,
                imagesBase64: imagesBase64,
                files: filesPayload.isEmpty ? nil : filesPayload,
                enableTTS: speakThisTurn
            )

            do {
                for try await event in stream {
                    guard !Task.isCancelled else { break }
                    await MainActor.run {
                        self.handleSSEEvent(event, assistantMessageId: assistantMessageId, speakThisTurn: speakThisTurn)
                    }
                }
            } catch {
                if !Task.isCancelled {
                    await MainActor.run {
                        self.handleStreamError(error, assistantMessageId: assistantMessageId, speakThisTurn: speakThisTurn)
                    }
                }
            }
        }
    }

    private func handleSSEEvent(_ event: SSEEvent, assistantMessageId: UUID, speakThisTurn: Bool) {
        switch event {
        case .queued, .cancelled:
            self.refreshConversationQueue()

        case .thoughtDelta(let delta):
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].thoughtProcess += delta
            }

        case .status(let statusText, let tts):
            self.currentToolStatus = statusText
            self.state = .thinkingAndStreaming(toolStatus: statusText)

            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].toolHistory.append(statusText)
            }

            if speakThisTurn, self.speakToolStatusEnabled, let speakText = tts, !speakText.isEmpty {
                self.speechPlayer.speakStatus(speakText)
            }

        case .textDelta(let delta):
            self.currentStreamingText += delta
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].content += delta
            }

        case .ttsSentence(let sentence):
            self.currentToolStatus = nil
            self.stopThinkingPulseTask()
            if speakThisTurn {
                self.speakingMessageId = assistantMessageId
                if case .thinkingAndStreaming = self.state {
                    self.state = .speaking(currentSentence: sentence)
                }
                self.speechPlayer.enqueueSentence(sentence)
            }

        case .audioChunk(let seq, let sentence, let audioData):
            self.currentToolStatus = nil
            self.stopThinkingPulseTask()
            if speakThisTurn {
                self.speakingMessageId = assistantMessageId
                if case .thinkingAndStreaming = self.state {
                    self.state = .speaking(currentSentence: sentence)
                }
                self.speechPlayer.enqueueAudioChunk(seq: seq, sentence: sentence, audioData: audioData)
            }

        case .done(let fullReply, _, _, let reportUrl, let quickReplies, let metadata, let turnId):
            self.currentToolStatus = nil
            self.stopThinkingPulseTask()
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].content = fullReply.isEmpty ? self.currentStreamingText : fullReply
                self.messages[idx].timestamp = Date()
                self.messages[idx].status = .completed
                self.messages[idx].reportUrl = reportUrl.isEmpty ? nil : reportUrl
                self.messages[idx].quickReplies = quickReplies
                self.messages[idx].metadata = metadata
                if let tid = turnId {
                    self.messages[idx].turnId = tid
                    if idx > 0, self.messages[idx - 1].role == .user, self.messages[idx - 1].turnId == nil {
                        self.messages[idx - 1].turnId = tid
                    }
                }
            }
            self.refreshQuotaStatus(force: false)
            self.refreshConversationQueue()
            if let bSession = metadata?.browser_session {
                self.liveBrowserSession = bSession
                Task {
                    let refreshed = await self.apiClient.fetchBrowserSessions(includeThumbnails: false)
                    self.activeBrowserSessions = refreshed
                }
            }
            if speakThisTurn {
                self.speechPlayer.markGenerationFinished()
            } else {
                self.handleQueueFinished()
                self.evaluateAutoCompactAfterTurn()
            }
        case .error(let msg):
            print("Voice stream error: \(msg)")
            self.errorMessage = "助理回應異常: \(msg)"
            self.lastDiagnosticSummary = "[SSE] \(msg)"
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].timestamp = Date()
                self.messages[idx].status = .error
            }
            self.syncCurrentSessionToHistory()
            self.refreshQuotaStatus(force: false)
            self.refreshConversationQueue()
            if speakThisTurn {
                self.speechPlayer.handleStreamInterruption(currentText: self.currentStreamingText)
            } else {
                self.handleQueueFinished()
            }

        case .browserStatus(let browser):
            self.liveBrowserSession = browser
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                var meta = self.messages[idx].metadata ?? TurnMetadata()
                meta.browser_session = browser
                self.messages[idx].metadata = meta
            }
            if !self.activeBrowserSessions.contains(where: { $0.session_id == browser.session_id }) {
                self.activeBrowserSessions.insert(browser, at: 0)
            } else if let sIdx = self.activeBrowserSessions.firstIndex(where: { $0.session_id == browser.session_id }) {
                self.activeBrowserSessions[sIdx] = browser
            }
        }
    }

    private func handleStreamError(_ error: Error, assistantMessageId: UUID, speakThisTurn: Bool) {
        if Task.isCancelled || error is CancellationError {
            return
        }
        let desc = error.localizedDescription
        if desc.contains("401") {
            self.errorMessage = "身份驗證失敗 (401)：請至右上角 ⚙️ 設定頁填寫正確的 API Key"
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].status = .error
            }
            if speakThisTurn {
                self.speechPlayer.handleStreamInterruption(currentText: self.currentStreamingText)
            } else {
                self.handleQueueFinished()
            }
            return
        }

        // 若因 90s/網路切換/系統超時斷線，先確認後端是否仍在背景執行或已完成寫入歷史，無縫接續進度不誤判失敗
        Task { @MainActor [weak self] in
            guard let self = self else { return }
            let (_, activeTurn, _, _) = await self.apiClient.fetchHistoryPayload(
                limit: 10,
                since: nil
            )
            if let active = activeTurn {
                self.activeStreamTask = nil
                self.stopThinkingPulseTask()
                self.speakingMessageId = nil
                self.currentStreamingText = ""
                self.activeRemoteTurnId = active.turn_id
                self.activeRemoteAssistantMessageId = assistantMessageId
                self.currentToolStatus = active.tools.last
                self.errorMessage = nil
                if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                    if !active.reply.isEmpty {
                        self.messages[idx].content = active.reply
                    }
                    if !active.thought.isEmpty {
                        self.messages[idx].thoughtProcess = active.thought
                    }
                    if !active.tools.isEmpty {
                        self.messages[idx].toolHistory = active.tools
                    }
                    self.messages[idx].status = .streaming
                }
                self.state = .idle
                await self.syncRemoteHistory()
                return
            }

            await self.syncRemoteHistory()
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }),
               self.messages[idx].status == .completed {
                self.errorMessage = nil
                self.handleQueueFinished()
                return
            }

            self.errorMessage = "串流中斷: \(desc)"
            self.lastDiagnosticSummary = "[Stream] \(desc)"
            if let idx = self.messages.firstIndex(where: { $0.id == assistantMessageId }) {
                self.messages[idx].timestamp = Date()
                self.messages[idx].status = .error
            }
            if speakThisTurn {
                self.speechPlayer.handleStreamInterruption(currentText: self.currentStreamingText)
            } else {
                self.handleQueueFinished()
            }
        }
    }

    /// 手動朗讀或停止朗讀特定訊息氣泡
    public func toggleSpeakMessage(_ message: ChatMessage) {
        if case .speaking = state {
            let wasSameMessage = (speakingMessageId == message.id)
            speechPlayer.stopImmediately()
            speakingMessageId = nil
            state = (voiceInputMode == .liveContinuous) ? .listening(isSpeaking: false, currentDb: currentDb) : .idle
            if wasSameMessage {
                return
            }
        }
        let clean = message.content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        speechPlayer.resetForNewTurn()
        speakingMessageId = message.id
        state = .speaking(currentSentence: clean)
        speechPlayer.enqueueSentence(clean)
        speechPlayer.markGenerationFinished()
    }

    private func handleQueueFinished() {
        stopThinkingPulseTask()
        speakingMessageId = nil
        currentStreamingText = ""
        currentToolStatus = nil

        if voiceInputMode == .liveContinuous {
            // Live 連續語音模式：助理講完話後，播放清脆「叮」提示音並無縫切換為正常收音等待下一句！
            if earconSoundEnabled {
                speechPlayer.playListeningReadyEarcon()
            }
            state = .listening(isSpeaking: false, currentDb: currentDb)
            resetIdleAutoStopTimer()
            if vad.isBargeInMonitoring {
                vad.transitionFromBargeInToNormalListening()
            } else {
                try? vad.startListening()
            }
        } else {
            if earconSoundEnabled && shouldSpeakCurrentTurn {
                speechPlayer.playListeningReadyEarcon()
            }
            cancelIdleAutoStopTimer()
            vad.stopListening()
            state = .idle
            if shouldSpeakCurrentTurn {
                evaluateAutoCompactAfterTurn()
            }
        }
    }

    private func resetIdleAutoStopTimer() {
        cancelIdleAutoStopTimer()
        guard voiceInputMode == .liveContinuous else { return }
        let minutes = max(1, liveIdleTimeoutMinutes)
        let timeoutNs = UInt64(minutes) * 60 * 1_000_000_000
        idleAutoStopTask = Task { [weak self] in
            // 連續無音訊輸入達設定分鐘數，自動播放結束音並停止語音對話
            try? await Task.sleep(nanoseconds: timeoutNs)
            await MainActor.run {
                guard let self = self, self.voiceInputMode == .liveContinuous else { return }
                if case .listening(let isSpeaking, _) = self.state, !isSpeaking {
                    if self.earconSoundEnabled {
                        self.speechPlayer.playSessionEndEarcon()
                    }
                    self.stopSession()
                }
            }
        }
    }

    private func cancelIdleAutoStopTimer() {
        idleAutoStopTask?.cancel()
        idleAutoStopTask = nil
    }

    /// 清除本機臨時快取與歷史圖片附件記憶體，並釋放 tmp 暫存檔案
    public func clearLocalCaches() -> Int {
        var removedFiles = 0
        let tmpDir = FileManager.default.temporaryDirectory
        if let files = try? FileManager.default.contentsOfDirectory(at: tmpDir, includingPropertiesForKeys: nil) {
            for fileURL in files {
                if (try? FileManager.default.removeItem(at: fileURL)) != nil {
                    removedFiles += 1
                }
            }
        }
        URLCache.shared.removeAllCachedResponses()
        for idx in messages.indices {
            messages[idx].attachedImageData = nil
            messages[idx].attachedImagesData = nil
        }
        syncCurrentSessionToHistory()
        return removedFiles
    }

    /// 彙整目前連線、大腦引擎與最近異常資訊供一鍵複製診斷
    public func buildDiagnosticReport() -> String {
        let ver = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0.0"
        let build = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "1"
        let lastErr = errorMessage ?? lastDiagnosticSummary
        return """
        MacMiniAssistant v\(ver) (Build \(build))
        Server: \(apiClient.baseURL)
        Status: \(serverStatusText)
        Engine: \(selectedEngineId) / \(currentEngineDisplayName) (\(effectiveLevel))
        STT: \(sttMode.title) | TTS: \(ttsSpeed.title)
        Barge-in: \(bargeInEnabled ? "ON" : "OFF") | Auto-Hangup: \(liveIdleTimeoutMinutes)m
        LastError: \(lastErr)
        """
    }

    private func startThinkingPulseTask() {
        stopThinkingPulseTask()
        guard earconSoundEnabled && shouldSpeakCurrentTurn else { return }
        thinkingPulseTask = Task { [weak self] in
            // 思考超過 2 秒尚未開口時，每 3 秒播放一次柔和脈衝音
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            while !Task.isCancelled {
                let shouldPulse = await MainActor.run { () -> Bool in
                    guard let self = self, self.earconSoundEnabled else { return false }
                    if case .thinkingAndStreaming = self.state {
                        self.speechPlayer.playThinkingPulseEarcon()
                        return true
                    }
                    return false
                }
                if !shouldPulse { break }
                try? await Task.sleep(nanoseconds: 3_000_000_000)
            }
        }
    }

    private func stopThinkingPulseTask() {
        thinkingPulseTask?.cancel()
        thinkingPulseTask = nil
    }

    // 相容舊手勢呼叫
    public func handleScreenTap() {
        handleLiveActionTap()
    }

    public func handleLongPressStart() {
        if case .listening = state {
            vad.forceFinishSpeech()
        }
    }

    public func handleLongPressEnd() {
        if case .listening = state {
            vad.forceFinishSpeech()
        }
    }

    // MARK: - 音訊輸出路由控制 (車載藍牙 / 揚聲器 / 聽筒)
    public func updateCurrentAudioRoute() {
        let session = AVAudioSession.sharedInstance()
        let outputs = session.currentRoute.outputs
        if let output = outputs.first {
            switch output.portType {
            case .bluetoothHFP, .bluetoothA2DP, .bluetoothLE:
                currentAudioRouteName = output.portName.isEmpty ? "藍牙音訊" : output.portName
                currentAudioRouteIcon = "beats.headphones"
                isBluetoothOrCarConnected = true
                isForcedSpeaker = false
            case .carAudio:
                currentAudioRouteName = output.portName.isEmpty ? "車載音訊" : output.portName
                currentAudioRouteIcon = "car.fill"
                isBluetoothOrCarConnected = true
                isForcedSpeaker = false
            case .airPlay:
                currentAudioRouteName = output.portName.isEmpty ? "AirPlay" : output.portName
                currentAudioRouteIcon = "airplayaudio"
                isBluetoothOrCarConnected = true
                isForcedSpeaker = false
            case .builtInSpeaker:
                currentAudioRouteName = "手機揚聲器"
                currentAudioRouteIcon = "speaker.wave.3.fill"
                isBluetoothOrCarConnected = false
                isForcedSpeaker = true
            case .builtInReceiver:
                currentAudioRouteName = "手機聽筒"
                currentAudioRouteIcon = "ear"
                isBluetoothOrCarConnected = false
                isForcedSpeaker = false
            case .headphones:
                currentAudioRouteName = "有線耳機"
                currentAudioRouteIcon = "headphones"
                isBluetoothOrCarConnected = true
                isForcedSpeaker = false
            default:
                currentAudioRouteName = output.portName
                currentAudioRouteIcon = "speaker.wave.2"
                isBluetoothOrCarConnected = false
            }
        }
    }

    public func setAudioRoute(forceSpeaker: Bool) {
        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(
                .playAndRecord,
                mode: .voiceChat,
                options: [.defaultToSpeaker, .allowBluetoothHFP, .allowBluetoothA2DP, .duckOthers]
            )
            if forceSpeaker {
                try session.overrideOutputAudioPort(.speaker)
                isForcedSpeaker = true
            } else {
                try session.overrideOutputAudioPort(.none)
                isForcedSpeaker = false
            }
            try session.setActive(true, options: .notifyOthersOnDeactivation)
            updateCurrentAudioRoute()
        } catch {
            print("[VoiceSessionCoordinator] setAudioRoute error: \(error)")
        }
    }

    public func setAudioRouteToReceiver() {
        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(
                .playAndRecord,
                mode: .voiceChat,
                options: [.allowBluetoothHFP, .allowBluetoothA2DP]
            )
            try session.overrideOutputAudioPort(.none)
            isForcedSpeaker = false
            try session.setActive(true, options: .notifyOthersOnDeactivation)
            updateCurrentAudioRoute()
        } catch {
            print("[VoiceSessionCoordinator] setAudioRouteToReceiver error: \(error)")
        }
    }

    /// 取得目前 GPS 座標並反向地理編碼為地址標籤
    public func attachCurrentLocation() {
        guard !isFetchingLocation else { return }
        isFetchingLocation = true
        locationFetcher.fetchCurrentLocation { [weak self] result in
            Task { @MainActor in
                guard let self = self else { return }
                self.isFetchingLocation = false
                switch result {
                case .success(let label):
                    self.pendingLocationLabel = label
                case .failure(let err):
                    self.errorMessage = err.localizedDescription
                }
            }
        }
    }
}

private final class OneShotLocationFetcher: NSObject, CLLocationManagerDelegate {
    private let manager = CLLocationManager()
    private let geocoder = CLGeocoder()
    private var completion: ((Result<String, Error>) -> Void)?

    override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyHundredMeters
    }

    func fetchCurrentLocation(completion: @escaping (Result<String, Error>) -> Void) {
        self.completion = completion
        let status = manager.authorizationStatus
        switch status {
        case .notDetermined:
            manager.requestWhenInUseAuthorization()
        case .restricted, .denied:
            finish(.failure(NSError(
                domain: "Location",
                code: 1,
                userInfo: [NSLocalizedDescriptionKey: "請至 iPhone 設定開啟 MacMiniAssistant 的定位權限"]
            )))
        case .authorizedWhenInUse, .authorizedAlways:
            manager.requestLocation()
        @unknown default:
            manager.requestLocation()
        }
    }

    private func finish(_ result: Result<String, Error>) {
        let cb = completion
        completion = nil
        cb?(result)
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        guard completion != nil else { return }
        let status = manager.authorizationStatus
        if status == .authorizedWhenInUse || status == .authorizedAlways {
            manager.requestLocation()
        } else if status == .denied || status == .restricted {
            finish(.failure(NSError(
                domain: "Location",
                code: 1,
                userInfo: [NSLocalizedDescriptionKey: "定位權限未開啟，無法取得目前位置"]
            )))
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let loc = locations.last else { return }
        let coords = String(format: "%.5f, %.5f", loc.coordinate.latitude, loc.coordinate.longitude)
        geocoder.reverseGeocodeLocation(loc) { [weak self] placemarks, _ in
            if let pm = placemarks?.first {
                let parts = [pm.administrativeArea, pm.locality, pm.subLocality, pm.thoroughfare, pm.name]
                    .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
                var deduped: [String] = []
                for p in parts where !deduped.contains(p) {
                    deduped.append(p)
                }
                let addr = deduped.joined(separator: "")
                let label = addr.isEmpty ? coords : "\(addr) (\(coords))"
                self?.finish(.success(label))
            } else {
                self?.finish(.success(coords))
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        finish(.failure(error))
    }
}
