import Foundation

public enum VoiceInputMode: String, Equatable {
    case none           // 待命 / 純文字輸入模式
    case singleTurn     // 🎙️ 單次語音輸入（講完自動送出，助理回覆後不自動重開麥克風）
    case liveContinuous // ((|)) Gemini Live 即時連續語音對談（講完自動送出 -> 語音回答 -> 自動重開麥克風）
    case cameraFollowUp // 📷 隨身眼睛補充語音（專供相機拍完後聽寫，不走常規發送管線）
}

public enum ModelFamily: String, CaseIterable, Identifiable {
    case hydrogen = "hydrogen"
    case neon = "neon"
    case argon = "argon"
    case flash = "flash"
    case claude = "claude"
    case opus = "opus"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .hydrogen: return "Hydrogen"
        case .neon: return "Neon"
        case .argon: return "Argon"
        case .flash: return "Flash"
        case .claude: return "Sonnet 5.5"
        case .opus: return "Opus 5.5"
        }
    }

    public var fullName: String {
        switch self {
        case .hydrogen: return "Gemini 4 Hydrogen"
        case .neon: return "Gemini 4 Neon"
        case .argon: return "Gemini 4 Argon"
        case .flash: return "Gemini 3.8 Flash"
        case .claude: return "Claude Sonnet 5.5"
        case .opus: return "Claude Opus 5.5"
        }
    }

    public var icon: String {
        switch self {
        case .hydrogen: return "flame.fill"
        case .neon: return "sparkles.rectangle.stack.fill"
        case .argon: return "atom"
        case .flash: return "bolt.fill"
        case .claude: return "sparkles"
        case .opus: return "crown.fill"
        }
    }
}

public enum STTRecognitionMode: String, CaseIterable, Identifiable {
    case hybrid = "hybrid"
    case localOnly = "localOnly"
    case remoteOnly = "remoteOnly"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .hybrid:
            return "智慧雙軌 (推薦 · 預設)"
        case .localOnly:
            return "本機即時辨識 (Apple Speech 零延遲)"
        case .remoteOnly:
            return "後端伺服器辨識 (Whisper 高精確度)"
        }
    }

    public var subtitle: String {
        switch self {
        case .hybrid:
            return "邊講邊跳字預覽；若本機無字自動交由後端 Whisper 補正"
        case .localOnly:
            return "純本機離線極速處理，講完 0 延遲直接送出文字"
        case .remoteOnly:
            return "講完將完整音檔傳送至 Mac mini Whisper 深度轉錄"
        }
    }

    public var icon: String {
        switch self {
        case .hybrid:
            return "arrow.triangle.swap"
        case .localOnly:
            return "iphone.gen3"
        case .remoteOnly:
            return "server.rack"
        }
    }
}

public enum ThinkingLevel: String, CaseIterable, Identifiable {
    case low = "low"
    case med = "med"
    case high = "high"
    case xhigh = "xhigh"

    public var id: String { rawValue }

    public var headerTitle: String {
        switch self {
        case .low:
            return "快速 (Low)"
        case .med:
            return "中等 (Med)"
        case .high:
            return "深度 (High)"
        case .xhigh:
            return "極深 (XHigh)"
        }
    }

    public var menuSubtitle: String {
        switch self {
        case .low:
            return "極速回應日常指令與家電控制"
        case .med:
            return "平衡速度與邏輯推理 (預設)"
        case .high:
            return "複雜架構設計與深度專案分析"
        case .xhigh:
            return "最高深度推理與極致複雜任務"
        }
    }
}

public enum ResponseLengthOption: String, CaseIterable, Identifiable, Codable {
    case balanced = "balanced"  // ⚖️ 第一階段：標準均衡 (80~150字，預設)
    case moderate = "moderate"  // 📝 第二階段：細節說明 (250~350字)
    case detailed = "detailed"  // 📚 第三階段：完整詳解 (無字數限制)

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .balanced: return "標準均衡 (80~150字)"
        case .moderate: return "細節說明 (250~350字)"
        case .detailed: return "完整詳解 (深度完整)"
        }
    }

    public var shortTag: String {
        switch self {
        case .balanced: return "標準"
        case .moderate: return "細節"
        case .detailed: return "詳解"
        }
    }

    public var icon: String {
        switch self {
        case .balanced: return "scalemass.fill"
        case .moderate: return "text.alignleft"
        case .detailed: return "book.fill"
        }
    }

    public var promptInstruction: String {
        switch self {
        case .balanced:
            return "【回覆長度約束：標準模式】以結構化條理分明方式回覆，嚴格控制在 80~150 字以內，重點突出，適合語音聆聽。"
        case .moderate:
            return "【回覆長度約束：細節模式】以結構化條理分明方式回覆，控制在 250~350 字左右，講清架構設計與方案重點，同時保持語音聆聽流暢。"
        case .detailed:
            return "【回覆長度約束：深度模式】解除字數限制，提供深入、完整、條理分明的詳細解答與具體步驟。"
        }
    }
}

public enum SessionState: Equatable {
    case idle
    case listening(isSpeaking: Bool, currentDb: Float)
    case transcribing
    case thinkingAndStreaming(toolStatus: String?)
    case speaking(currentSentence: String)
    case paused

    public static func == (lhs: SessionState, rhs: SessionState) -> Bool {
        switch (lhs, rhs) {
        case (.idle, .idle), (.transcribing, .transcribing), (.paused, .paused):
            return true
        case (.listening(let lSpeaking, _), .listening(let rSpeaking, _)):
            return lSpeaking == rSpeaking
        case (.thinkingAndStreaming(let lTool), .thinkingAndStreaming(let rTool)):
            return lTool == rTool
        case (.speaking(let lSent), .speaking(let rSent)):
            return lSent == rSent
        default:
            return false
        }
    }

    public var statusDescription: String {
        switch self {
        case .idle:
            return "待命"
        case .listening(let isSpeaking, _):
            return isSpeaking ? "正在聆聽您說話..." : "請開口說話，講完自動送出..."
        case .transcribing:
            return "正在語音辨識..."
        case .thinkingAndStreaming(let toolStatus):
            if let tool = toolStatus, !tool.isEmpty {
                return tool
            }
            return "正在思考..."
        case .speaking(let sentence):
            return sentence.isEmpty ? "助理回答中..." : sentence
        case .paused:
            return "麥克風已暫停"
        }
    }
}

public enum MessageRole: String, Codable {
    case user
    case assistant
    case system
}

public enum MessageStatus: String, Codable {
    case sending
    case streaming
    case completed
    case error
}

public struct TurnUsage: Codable, Equatable {
    public var input_tokens: Int?
    public var output_tokens: Int?
    public var thought_tokens: Int?
    public var cached_read_tokens: Int?
    public var total_tokens: Int?
}

public struct BrowserTakeoverState: Codable, Equatable {
    public var active: Bool
    public var port: Int?
    public var tab_id: String?
    public var target_id: String?
    public var session_id: String?
    public var url: String?
    public var title: String?
    public var viewport_width: Int?
    public var viewport_height: Int?
    public var reason: String?
    public var paused_at: String?
    public var resumed_at: String?
}
public struct BrowserSessionInfo: Codable, Equatable, Identifiable {
    public var session_id: String
    public var target_id: String
    public var port: Int
    public var instance: String
    public var instance_label: String?
    public var title: String
    public var url: String
    public var active: Bool?
    public var takeover_active: Bool?
    public var thumbnail_url: String?
    public var thumbnail_path: String?
    public var image_url: String?
    public var status: String?
    public var updated_at_iso: String?

    public var id: String { session_id }

    public var displayInstanceBadge: String {
        if let lbl = instance_label, !lbl.isEmpty {
            return lbl
        }
        return port == 9227 ? "背景巡檢 (9227)" : "互動瀏覽器 (\(port))"
    }

    public var displayStatusLabel: String {
        if takeover_active == true || status == "takeover" {
            return "人工接手中"
        }
        switch (status ?? "").lowercased() {
        case "running":
            return "進行中"
        case "completed":
            return "已完成"
        default:
            return "運作中"
        }
    }

    public var preferredThumbnailPath: String? {
        if let t = thumbnail_url, !t.isEmpty { return t }
        if let img = image_url, !img.isEmpty { return img }
        return nil
    }
}

public struct BrowserScreencastFrame: Codable, Equatable {
    public var ok: Bool
    public var port: Int
    public var instance: String?
    public var target_id: String
    public var session_id: String?
    public var url: String
    public var title: String
    public var viewport_width: Int
    public var viewport_height: Int
    public var format: String?
    public var quality: Int?
    public var frame_b64: String?
    public var frame_updated_at: Double?
    public var frame_hash: String?
    public var thumbnail_path: String?
    public var takeover: BrowserTakeoverState?
}

public struct BrowserInputDispatchResponse: Codable, Equatable {
    public var ok: Bool
    public var kind: String?
    public var port: Int?
    public var target_id: String?
    public var session_id: String?
    public var switched_tab: Bool?
    public var url: String?
    public var title: String?
    public var viewport_width: Int?
    public var viewport_height: Int?
}
public struct TurnMetadata: Codable, Equatable {
    public var model: String?
    public var thinking_level: String?
    public var ttft_sec: Double?
    public var total_sec: Double?
    public var usage: TurnUsage?
    public var estimated_cost_usd: Double?
    public var widget_html: String?
    public var image_urls: [String]?
    public var task_name: String?
    public var task_status: String?
    public var exit_code: Int?
    public var proactive_report: Bool?
    public var browser_session: BrowserSessionInfo?
    public var summaryText: String {
        var parts: [String] = []
        var modelAlreadyShowsThinking = false
        if let m = model, !m.isEmpty {
            var rawModel = m
            var gatewaySuffix = ""
            if let slashIdx = rawModel.firstIndex(of: "/") {
                let provider = String(rawModel[..<slashIdx])
                rawModel = String(rawModel[rawModel.index(after: slashIdx)...])
                if provider.lowercased().hasPrefix("gemini-gw-") {
                    let gwTag = String(provider.dropFirst("gemini-".count))
                    gatewaySuffix = " (\(gwTag))"
                }
            }
            let lowerRaw = rawModel.lowercased()
            if lowerRaw.hasSuffix("-low") || lowerRaw.hasSuffix("-medium") || lowerRaw.hasSuffix("-med") || lowerRaw.hasSuffix("-high") || lowerRaw.hasSuffix("-xhigh") {
                modelAlreadyShowsThinking = true
            }
            let shortModel = rawModel
                .replacingOccurrences(of: "gemini-4-hydrogen-", with: "G4 Hydrogen ")
                .replacingOccurrences(of: "gemini-4-hydrogen", with: "G4 Hydrogen")
                .replacingOccurrences(of: "gemini-4-neon-", with: "G4 Neon ")
                .replacingOccurrences(of: "gemini-4-neon", with: "G4 Neon")
                .replacingOccurrences(of: "gemini-4-argon-", with: "G4 Argon ")
                .replacingOccurrences(of: "gemini-4-argon", with: "G4 Argon")
                .replacingOccurrences(of: "gemini-3.8-flash-", with: "G3.8 Flash ")
                .replacingOccurrences(of: "gemini-3.8-flash", with: "G3.8 Flash")
                .replacingOccurrences(of: "claude-sonnet-5-5-", with: "Sonnet 5.5 ")
                .replacingOccurrences(of: "claude-sonnet-5-5", with: "Sonnet 5.5")
                .replacingOccurrences(of: "claude-opus-5-5-", with: "Opus 5.5 ")
                .replacingOccurrences(of: "claude-opus-5-5", with: "Opus 5.5")
            parts.append(shortModel + gatewaySuffix)
        }
        if !modelAlreadyShowsThinking, let rawLvl = thinking_level?.trimmingCharacters(in: .whitespacesAndNewlines), !rawLvl.isEmpty {
            let normLvl = rawLvl.contains(":") ? String(rawLvl.split(separator: ":").last ?? "") : rawLvl
            let levelLabel: String? = {
                switch normLvl.lowercased() {
                case "off", "none": return "無思考"
                case "minimal": return "Minimal思考"
                case "low": return "Low思考"
                case "med", "medium": return "Med思考"
                case "high": return "High思考"
                case "xhigh", "max": return "XHigh思考"
                default: return nil
                }
            }()
            if let lbl = levelLabel {
                parts.append(lbl)
            }
        }
        if let t = total_sec, t > 0 {
            parts.append(String(format: "%.1fs", t))
        }
        if let cost = estimated_cost_usd, cost > 0 {
            parts.append(String(format: "~$%.4f", cost))
        }
        if let c = usage?.cached_read_tokens, c > 0 {
            let cStr = c >= 1000 ? String(format: "%.1fk", Double(c) / 1000.0) : "\(c)"
            parts.append("Cache \(cStr)")
        }
        return parts.joined(separator: " · ")
    }
}

public struct ChatMessage: Identifiable, Codable, Equatable {
    public let id: UUID
    public let role: MessageRole
    public var content: String
    public var timestamp: Date
    public var status: MessageStatus
    public var toolHistory: [String]
    public var thoughtProcess: String
    public var quickReplies: [String]
    public var reportUrl: String?
    public var attachedImageData: Data?
    public var attachedImagesData: [Data]?
    public var attachedFileNames: [String]?
    public var metadata: TurnMetadata?
    public var source: String?
    public var serverTurnId: Int?
    public var turnId: Int? {
        get { serverTurnId }
        set { serverTurnId = newValue }
    }
    public var isUnread: Bool = false
    public var isSystemNotice: Bool = false
    public var systemNoticeIcon: String? = nil
    public var isSystemNoticeLoading: Bool = false
    public var isProactiveReport: Bool {
        metadata?.proactive_report == true
    }

    public var isBackgroundReport: Bool {
        source == "background_report" && !isProactiveReport
    }

    public var isMemoryDistill: Bool {
        source == "memory_distill"
    }

    public var isReportCard: Bool {
        isProactiveReport || isBackgroundReport || isMemoryDistill
    }

    public var widgetHtml: String? {
        let trimmed = metadata?.widget_html?.trimmingCharacters(in: .whitespacesAndNewlines)
        return (trimmed?.isEmpty == false) ? trimmed : nil
    }
    public static func resolveImageURL(_ raw: String) -> URL? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let url = URL(string: trimmed), url.scheme == "http" || url.scheme == "https" {
            return url
        }
        if trimmed.hasPrefix("/static/") || trimmed.hasPrefix("/reports/") {
            let base = MacMiniAPIClient.shared.baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            guard !base.isEmpty else { return nil }
            return URL(string: base + trimmed)
        }
        return nil
    }

    public var assistantImageUrls: [URL] {
        guard let rawUrls = metadata?.image_urls, !rawUrls.isEmpty else { return [] }
        var result: [URL] = []
        var seen = Set<String>()
        for raw in rawUrls {
            if let url = Self.resolveImageURL(raw), !seen.contains(url.absoluteString) {
                seen.insert(url.absoluteString)
                result.append(url)
            }
        }
        return result
    }

    public init(
        id: UUID = UUID(),
        role: MessageRole,
        content: String,
        timestamp: Date = Date(),
        status: MessageStatus = .completed,
        toolHistory: [String] = [],
        thoughtProcess: String = "",
        quickReplies: [String] = [],
        reportUrl: String? = nil,
        attachedImageData: Data? = nil,
        attachedImagesData: [Data]? = nil,
        attachedFileNames: [String]? = nil,
        metadata: TurnMetadata? = nil,
        source: String? = nil,
        serverTurnId: Int? = nil,
        isUnread: Bool = false,
        isSystemNotice: Bool = false,
        systemNoticeIcon: String? = nil,
        isSystemNoticeLoading: Bool = false
    ) {
        self.id = id
        self.role = role
        self.content = content
        self.timestamp = timestamp
        self.status = status
        self.toolHistory = toolHistory
        self.thoughtProcess = thoughtProcess
        self.quickReplies = quickReplies
        self.reportUrl = reportUrl
        self.attachedImageData = attachedImageData ?? attachedImagesData?.first
        self.attachedImagesData = attachedImagesData ?? (attachedImageData != nil ? [attachedImageData!] : nil)
        self.attachedFileNames = attachedFileNames
        self.metadata = metadata
        self.source = source
        self.serverTurnId = serverTurnId
        self.isUnread = isUnread
        self.isSystemNotice = isSystemNotice
        self.systemNoticeIcon = systemNoticeIcon
        self.isSystemNoticeLoading = isSystemNoticeLoading
    }

    enum CodingKeys: String, CodingKey {
        case id, role, content, timestamp, status, toolHistory, thoughtProcess, quickReplies, reportUrl, attachedImageData, attachedImagesData, attachedFileNames, metadata, source, serverTurnId, isUnread, isSystemNotice, systemNoticeIcon, isSystemNoticeLoading
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try container.decode(UUID.self, forKey: .id)
        self.role = try container.decode(MessageRole.self, forKey: .role)
        self.content = try container.decode(String.self, forKey: .content)
        self.timestamp = try container.decode(Date.self, forKey: .timestamp)
        self.status = try container.decode(MessageStatus.self, forKey: .status)
        self.toolHistory = try container.decodeIfPresent([String].self, forKey: .toolHistory) ?? []
        self.thoughtProcess = try container.decodeIfPresent(String.self, forKey: .thoughtProcess) ?? ""
        self.quickReplies = try container.decodeIfPresent([String].self, forKey: .quickReplies) ?? []
        self.reportUrl = try container.decodeIfPresent(String.self, forKey: .reportUrl)
        self.attachedImageData = try container.decodeIfPresent(Data.self, forKey: .attachedImageData)
        self.attachedImagesData = try container.decodeIfPresent([Data].self, forKey: .attachedImagesData)
        self.attachedFileNames = try container.decodeIfPresent([String].self, forKey: .attachedFileNames)
        self.metadata = try container.decodeIfPresent(TurnMetadata.self, forKey: .metadata)
        self.source = try container.decodeIfPresent(String.self, forKey: .source)
        self.serverTurnId = try container.decodeIfPresent(Int.self, forKey: .serverTurnId)
        self.isUnread = try container.decodeIfPresent(Bool.self, forKey: .isUnread) ?? false
        self.isSystemNotice = try container.decodeIfPresent(Bool.self, forKey: .isSystemNotice) ?? false
        self.systemNoticeIcon = try container.decodeIfPresent(String.self, forKey: .systemNoticeIcon)
        self.isSystemNoticeLoading = try container.decodeIfPresent(Bool.self, forKey: .isSystemNoticeLoading) ?? false
    }
}

public struct ChatSession: Identifiable, Codable, Equatable {
    public let id: UUID
    public var title: String
    public var updatedAt: Date
    public var messages: [ChatMessage]

    public init(
        id: UUID = UUID(),
        title: String,
        updatedAt: Date = Date(),
        messages: [ChatMessage] = []
    ) {
        self.id = id
        self.title = title
        self.updatedAt = updatedAt
        self.messages = messages
    }
}

public enum SSEEvent {
    case queued(turnId: String, position: Int)
    case cancelled(turnId: String)
    case thoughtDelta(delta: String)
    case status(text: String, tts: String?)
    case textDelta(delta: String)
    case ttsSentence(sentence: String)
    case audioChunk(seq: Int, sentence: String, audioData: Data)
    case done(fullReply: String, latency: Double, thinkingLevel: String, reportUrl: String, quickReplies: [String], metadata: TurnMetadata?, turnId: Int?)
    case browserStatus(browser: BrowserSessionInfo)
    case error(message: String)
}

public struct GatewayQuotaItem: Codable, Equatable, Identifiable {
    public let id: String
    public let label: String
    public let online: Bool
    public let cdpConnected: Bool
    public let hasUsage: Bool
    public let plan: String?
    public let rolling5hRemainingPct: Double?
    public let rolling5hRefreshesIn: String
    public let weeklyRemainingPct: Double?
    public let weeklyRefreshesIn: String
    public let fetchedAtTaipei: String
    public let pageLoadedAtTaipei: String
    public let dataUpdatedAtTaipei: String
    public let ageMinutes: Int?
    public let stale: Bool

    public init(
        id: String,
        label: String,
        online: Bool = false,
        cdpConnected: Bool = false,
        hasUsage: Bool = false,
        plan: String? = nil,
        rolling5hRemainingPct: Double? = nil,
        rolling5hRefreshesIn: String = "--",
        weeklyRemainingPct: Double? = nil,
        weeklyRefreshesIn: String = "--",
        fetchedAtTaipei: String = "",
        pageLoadedAtTaipei: String = "",
        dataUpdatedAtTaipei: String = "",
        ageMinutes: Int? = nil,
        stale: Bool = false
    ) {
        self.id = id
        self.label = label
        self.online = online
        self.cdpConnected = cdpConnected
        self.hasUsage = hasUsage
        self.plan = plan
        self.rolling5hRemainingPct = rolling5hRemainingPct
        self.rolling5hRefreshesIn = rolling5hRefreshesIn
        self.weeklyRemainingPct = weeklyRemainingPct
        self.weeklyRefreshesIn = weeklyRefreshesIn
        self.fetchedAtTaipei = fetchedAtTaipei
        self.pageLoadedAtTaipei = pageLoadedAtTaipei
        self.dataUpdatedAtTaipei = dataUpdatedAtTaipei
        self.ageMinutes = ageMinutes
        self.stale = stale
    }
}

public struct QuotaSnapshot: Equatable {
    public var weeklyRemainingPct: Double
    public var weeklyRefreshesIn: String
    public var weeklyResetTimeTaipei: String
    public var rolling5hRemainingPct: Double
    public var rolling5hRefreshesIn: String
    public var rolling5hResetTimeTaipei: String
    public var contextPercent: Double
    public var contextTokens: Int
    public var contextLimit: Int
    public var contextUsageRatio: Double
    public var currentModel: String
    public var sessionId: String
    public var planTier: String
    // Gemini 4 Argon
    public var argonRemainingPct: Double
    public var argonRefreshesIn: String
    public var argonResetTimeTaipei: String

    // Prompt Credits / Flow Credits
    public var promptCredits: Int
    public var flowCredits: Int
    public var monthlyPromptCredits: Int
    public var monthlyFlowCredits: Int

    // Third Party (Claude / GPT 3P)
    public var thirdPartyRemainingPct: Double
    public var thirdPartyRefreshesIn: String

    // 背景子代理 / 常駐任務
    public var activeTaskCount: Int
    public var activeTaskNames: [String]
    public var pendingBacklogCount: Int
    public var gateways: [GatewayQuotaItem]

    public init(
        weeklyRemainingPct: Double = 100.0,
        weeklyRefreshesIn: String = "--",
        weeklyResetTimeTaipei: String = "",
        rolling5hRemainingPct: Double = 100.0,
        rolling5hRefreshesIn: String = "--",
        rolling5hResetTimeTaipei: String = "",
        contextPercent: Double = 0.0,
        contextTokens: Int = 0,
        contextLimit: Int = 1_000_000,
        contextUsageRatio: Double? = nil,
        currentModel: String = "gemini-3.8-flash-medium",
        sessionId: String = "N/A",
        planTier: String = "Google AI Pro",
        argonRemainingPct: Double = 100.0,
        argonRefreshesIn: String = "--",
        argonResetTimeTaipei: String = "",
        promptCredits: Int = 0,
        flowCredits: Int = 0,
        monthlyPromptCredits: Int = 0,
        monthlyFlowCredits: Int = 0,
        thirdPartyRemainingPct: Double = 100.0,
        thirdPartyRefreshesIn: String = "--",
        activeTaskCount: Int = 0,
        activeTaskNames: [String] = [],
        pendingBacklogCount: Int = 0,
        gateways: [GatewayQuotaItem] = []
    ) {
        self.weeklyRemainingPct = weeklyRemainingPct
        self.weeklyRefreshesIn = weeklyRefreshesIn
        self.weeklyResetTimeTaipei = weeklyResetTimeTaipei
        self.rolling5hRemainingPct = rolling5hRemainingPct
        self.rolling5hRefreshesIn = rolling5hRefreshesIn
        self.rolling5hResetTimeTaipei = rolling5hResetTimeTaipei
        self.contextPercent = contextPercent
        self.contextTokens = contextTokens
        self.contextLimit = contextLimit
        self.contextUsageRatio = contextUsageRatio ?? (contextLimit > 0 ? Double(contextTokens) / Double(contextLimit) : contextPercent / 100.0)
        self.currentModel = currentModel
        self.sessionId = sessionId
        self.planTier = planTier
        self.argonRemainingPct = argonRemainingPct
        self.argonRefreshesIn = argonRefreshesIn
        self.argonResetTimeTaipei = argonResetTimeTaipei
        self.promptCredits = promptCredits
        self.flowCredits = flowCredits
        self.monthlyPromptCredits = monthlyPromptCredits
        self.monthlyFlowCredits = monthlyFlowCredits
        self.thirdPartyRemainingPct = thirdPartyRemainingPct
        self.thirdPartyRefreshesIn = thirdPartyRefreshesIn
        self.activeTaskCount = activeTaskCount
        self.activeTaskNames = activeTaskNames
        self.pendingBacklogCount = pendingBacklogCount
        self.gateways = gateways
    }
}

public enum EdgeTTSVoice: String, CaseIterable, Identifiable {
    case hsiaoChen = "zh-TW-HsiaoChenNeural"
    case yunJhe = "zh-TW-YunJheNeural"
    case hsiaoYu = "zh-TW-HsiaoYuNeural"
    case systemLocal = "local"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .hsiaoChen:
            return "曉臻 (女聲，親切自然 - 推薦)"
        case .yunJhe:
            return "雲哲 (男聲，自然沉穩)"
        case .hsiaoYu:
            return "曉雨 (女聲，溫柔輕聲)"
        case .systemLocal:
            return "iOS 原生離線語音 (本地)"
        }
    }
}

public enum TTSSpeedOption: String, CaseIterable, Identifiable {
    case normal = "+0%"
    case brisk = "+15%"
    case fast = "+25%"
    case turbo = "+45%"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .normal: return "1.0x 標準"
        case .brisk:  return "1.15x 輕快"
        case .fast:   return "1.25x 快速"
        case .turbo:  return "1.45x 極速"
        }
    }

    public var localRateMultiplier: Float {
        switch self {
        case .normal: return 1.05
        case .brisk:  return 1.15
        case .fast:   return 1.25
        case .turbo:  return 1.40
        }
    }
}

// MARK: - 隨身眼睛視覺動作預設集 (Vision Action Presets)
public struct VisionActionPreset: Identifiable, Codable, Equatable {
    public var id: String
    public var title: String
    public var icon: String
    public var prompt: String
    public var isBuiltIn: Bool

    public init(
        id: String = UUID().uuidString,
        title: String,
        icon: String,
        prompt: String,
        isBuiltIn: Bool = false
    ) {
        self.id = id
        self.title = title
        self.icon = icon
        self.prompt = prompt
        self.isBuiltIn = isBuiltIn
    }

    public static let defaultPresets: [VisionActionPreset] = [
        VisionActionPreset(
            id: "builtin_general",
            title: "萬物百科",
            icon: "sparkles",
            prompt: "請詳細說明眼前這張照片的物品名稱、規格、主要特徵、成分或重要資訊，並條理分明地說明用途與注意事項。",
            isBuiltIn: true
        ),
        VisionActionPreset(
            id: "builtin_shopee",
            title: "蝦皮上架",
            icon: "bag.fill",
            prompt: "請使用 skill shopee-seller 解析這張商品照片，自動匹配台灣蝦皮官方分類、撰寫 SEO 標題與規格並準備上架。",
            isBuiltIn: true
        ),
        VisionActionPreset(
            id: "builtin_baby",
            title: "嬰幼兒備品",
            icon: "heart.fill",
            prompt: "請詳細解析眼前這項嬰幼兒用品/備品的品名、適用年齡與月齡、材質安全性、使用方式與清潔消毒注意事項，並評估是否適合作為待產與新生兒備品。",
            isBuiltIn: true
        )
    ]
}

public final class VisionPresetStore {
    private static let userDefaultsKey = "macmini_vision_action_presets"
    public static let voiceFollowUpKey = "macmini_vision_voice_followup_enabled"

    public static func loadPresets() -> [VisionActionPreset] {
        if let data = UserDefaults.standard.data(forKey: userDefaultsKey),
           let list = try? JSONDecoder().decode([VisionActionPreset].self, from: data),
           !list.isEmpty {
            return list
        }
        return VisionActionPreset.defaultPresets
    }

    public static func savePresets(_ presets: [VisionActionPreset]) {
        if let data = try? JSONEncoder().encode(presets) {
            UserDefaults.standard.set(data, forKey: userDefaultsKey)
        }
    }

    public static var isVoiceFollowUpEnabled: Bool {
        get {
            // 預設為 false (極速模式，拍完立即發送)
            UserDefaults.standard.bool(forKey: voiceFollowUpKey)
        }
        set {
            UserDefaults.standard.set(newValue, forKey: voiceFollowUpKey)
        }
    }
}

public struct QuickPromptPreset: Identifiable, Codable, Equatable {
    public let id: String
    public var title: String
    public var icon: String
    public var prompt: String
    public var isBuiltIn: Bool

    public init(
        id: String = UUID().uuidString,
        title: String,
        icon: String,
        prompt: String,
        isBuiltIn: Bool = false
    ) {
        self.id = id
        self.title = title
        self.icon = icon
        self.prompt = prompt
        self.isBuiltIn = isBuiltIn
    }

    public static let defaultPresets: [QuickPromptPreset] = [
        QuickPromptPreset(
            id: "quick_briefing",
            title: "今日簡報",
            icon: "calendar.badge.clock",
            prompt: "請給我今日簡報與待辦事項",
            isBuiltIn: true
        ),
        QuickPromptPreset(
            id: "quick_shopping",
            title: "待買清單",
            icon: "cart.fill",
            prompt: "查詢目前待買清單",
            isBuiltIn: true
        ),
        QuickPromptPreset(
            id: "quick_coupang",
            title: "酷澎盯價",
            icon: "tag.fill",
            prompt: "查詢酷澎最新追蹤價格與狀態",
            isBuiltIn: true
        ),
        QuickPromptPreset(
            id: "quick_fb_monitor",
            title: "FB巡檢",
            icon: "text.magnifyingglass",
            prompt: "查詢FB社團近期巡檢狀態與貼文",
            isBuiltIn: true
        ),
        QuickPromptPreset(
            id: "quick_home",
            title: "家電狀態",
            icon: "house.fill",
            prompt: "查詢目前家裡電器與溫濕度狀態",
            isBuiltIn: true
        ),
    ]
}

public final class QuickPromptStore {
    private static let userDefaultsKey = "macmini_quick_prompt_presets"

    public static func loadPresets() -> [QuickPromptPreset] {
        if let data = UserDefaults.standard.data(forKey: userDefaultsKey),
           let list = try? JSONDecoder().decode([QuickPromptPreset].self, from: data),
           !list.isEmpty {
            return list
        }
        return QuickPromptPreset.defaultPresets
    }

    public static func savePresets(_ presets: [QuickPromptPreset]) {
        if let data = try? JSONEncoder().encode(presets) {
            UserDefaults.standard.set(data, forKey: userDefaultsKey)
        }
    }
}

public struct BrainModelOption: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let label: String
    public let thinkingLevels: [String]?

    enum CodingKeys: String, CodingKey {
        case id
        case label
        case thinkingLevels = "thinking_levels"
    }

    public init(id: String, label: String, thinkingLevels: [String]? = nil) {
        self.id = id
        self.label = label
        self.thinkingLevels = thinkingLevels
    }
}

public struct BrainEngineOption: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let label: String
    public let supportsQuota: Bool
    public let selectedModel: String
    public let models: [BrainModelOption]

    enum CodingKeys: String, CodingKey {
        case id
        case label
        case supportsQuota = "supports_quota"
        case selectedModel = "selected_model"
        case models
    }
}

public struct BrainCatalogResponse: Codable, Equatable, Sendable {
    public let activeEngine: String
    public let activeModel: String
    public let supportsQuota: Bool
    public let engines: [BrainEngineOption]

    enum CodingKeys: String, CodingKey {
        case activeEngine = "active_engine"
        case activeModel = "active_model"
        case supportsQuota = "supports_quota"
        case engines
    }
}

public struct HistorySearchHit: Codable, Identifiable, Equatable, Sendable {
    public let timestamp: String
    public let query: String
    public let reply: String
    public let matchedIn: String
    public let source: String?

    public var id: String { "\(timestamp)_\(matchedIn)_\(query.prefix(16))" }

    enum CodingKeys: String, CodingKey {
        case timestamp
        case query
        case reply
        case matchedIn = "matched_in"
        case source
    }

    public init(timestamp: String, query: String, reply: String, matchedIn: String, source: String? = nil) {
        self.timestamp = timestamp
        self.query = query
        self.reply = reply
        self.matchedIn = matchedIn
        self.source = source
    }
}

public struct HistorySearchResponse: Codable, Sendable {
    public let results: [HistorySearchHit]
    public let total: Int?
}

public struct HerdrAgentInfo: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let label: String
    public let name: String
    public let project: String
    public let engine: String
    public let model: String?
    public let status: String
    public let paneId: String
    public let cwd: String
    public let focused: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case label
        case name
        case project
        case engine
        case model
        case status
        case paneId = "pane_id"
        case cwd
        case focused
    }
}

public struct HerdrAgentsResponse: Codable, Sendable {
    public let agents: [HerdrAgentInfo]
}

public struct HerdrProjectInfo: Codable, Identifiable, Equatable, Sendable {
    public var id: String { cwd }
    public let name: String
    public let cwd: String
    public let hasGit: Bool
    public let hasAgentsMd: Bool

    enum CodingKeys: String, CodingKey {
        case name
        case cwd
        case hasGit = "has_git"
        case hasAgentsMd = "has_agents_md"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        self.cwd = (try? c.decodeIfPresent(String.self, forKey: .cwd)) ?? ""
        self.hasGit = (try? c.decodeIfPresent(Bool.self, forKey: .hasGit)) ?? false
        self.hasAgentsMd = (try? c.decodeIfPresent(Bool.self, forKey: .hasAgentsMd)) ?? false
    }
}

public struct HerdrProjectsResponse: Codable, Sendable {
    public let projects: [HerdrProjectInfo]
}

public struct HerdrSpawnDispatchResponse: Codable, Sendable {
    public let status: String
    public let agent: String?
    public let pane_id: String?
    public let actions: [PendingActionItem]?
    public let history: [PendingActionItem]?
}

public struct HerdrAgentTerminalResponse: Codable, Equatable, Sendable {
    public let agent: String
    public let paneId: String
    public let title: String
    public let cwd: String
    public let modelName: String
    public let status: String
    public let elapsedSeconds: Int
    public let toolCount: Int
    public let toolCalls: [String]
    public let terminal: String
    public let lines: Int
    public let isLive: Bool

    enum CodingKeys: String, CodingKey {
        case agent
        case paneId = "pane_id"
        case title
        case cwd
        case modelName = "model_name"
        case status
        case elapsedSeconds = "elapsed_seconds"
        case toolCount = "tool_count"
        case toolCalls = "tool_calls"
        case terminal
        case lines
        case isLive = "is_live"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.agent = (try? c.decodeIfPresent(String.self, forKey: .agent)) ?? ""
        self.paneId = (try? c.decodeIfPresent(String.self, forKey: .paneId)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.cwd = (try? c.decodeIfPresent(String.self, forKey: .cwd)) ?? ""
        self.modelName = (try? c.decodeIfPresent(String.self, forKey: .modelName)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "unknown"
        self.elapsedSeconds = (try? c.decodeIfPresent(Int.self, forKey: .elapsedSeconds)) ?? 0
        self.toolCount = (try? c.decodeIfPresent(Int.self, forKey: .toolCount)) ?? 0
        self.toolCalls = (try? c.decodeIfPresent([String].self, forKey: .toolCalls)) ?? []
        self.terminal = (try? c.decodeIfPresent(String.self, forKey: .terminal)) ?? ""
        self.lines = (try? c.decodeIfPresent(Int.self, forKey: .lines)) ?? 0
        self.isLive = (try? c.decodeIfPresent(Bool.self, forKey: .isLive)) ?? false
    }
}
public struct HerdrRoundRecord: Codable, Equatable, Sendable {
    public let roundNo: Int
    public let taskPrompt: String
    public let summary: String
    public let completedAt: String
    public let toolCount: Int

    enum CodingKeys: String, CodingKey {
        case roundNo = "round_no"
        case taskPrompt = "task_prompt"
        case summary
        case completedAt = "completed_at"
        case toolCount = "tool_count"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.roundNo = (try? c.decodeIfPresent(Int.self, forKey: .roundNo)) ?? 1
        self.taskPrompt = (try? c.decodeIfPresent(String.self, forKey: .taskPrompt)) ?? ""
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.completedAt = (try? c.decodeIfPresent(String.self, forKey: .completedAt)) ?? ""
        self.toolCount = (try? c.decodeIfPresent(Int.self, forKey: .toolCount)) ?? 0
    }
}

public struct PendingQuestionItem: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let options: [String]

    enum CodingKeys: String, CodingKey {
        case id
        case title
        case options
    }

    public init(id: String, title: String, options: [String]) {
        self.id = id
        self.title = title
        self.options = options
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.options = (try? c.decodeIfPresent([String].self, forKey: .options)) ?? []
    }
}

public struct PendingActionItem: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let agent: String
    public let title: String
    public let question: String
    public let options: [String]
    public let questionItems: [PendingQuestionItem]
    public let source: String
    public let createdAt: String
    public let updatedAt: String
    public let archivedAt: String
    public let status: String
    public let taskPrompt: String
    public let taskTitle: String
    public let taskSummary: String
    public let summary: String
    public let elapsedSeconds: Int
    public let toolCount: Int
    public let toolCalls: [String]
    public let livePreview: String
    public let terminalTail: String
    public let retryCount: Int
    public let maxRetries: Int
    public let rejectReason: String
    public let ephemeral: Bool
    public let paneClosed: Bool
    public let roundNo: Int
    public let rounds: [HerdrRoundRecord]
    public let sessionId: String
    public let modelName: String
    public let thinkingLevel: String
    public let contextTokens: Int
    public let workerRole: String
    public let origin: String
    public let engine: String
    public let worktreeBranch: String
    public let sessionAlive: Bool
    public let idleExpiresAt: String
    public let closeReason: String
    public let closedAt: String
    public let artifacts: [String]
    public var isWaitingDecision: Bool {
        status == "waiting_decision"
    }

    public var isWorking: Bool {
        status == "working" || status == "retrying"
    }

    public var isRetrying: Bool {
        status == "retrying"
    }

    public var isCompleted: Bool {
        status == "completed" || status == "idle"
    }

    public var isIdle: Bool {
        status == "idle"
    }

    public var isNeedsAttention: Bool {
        status == "failed" || status == "needs_attention"
    }

    public var isArchived: Bool {
        status == "archived" || status == "closed"
    }

    public var displayRoleBadge: String {
        switch workerRole.lowercased() {
        case "research": return "🔍 探索"
        case "coding": return "🛠 開發"
        case "backlog": return "📋 Backlog"
        case "general": return "⚙️ 任務"
        default: return ""
        }
    }

    public var displayCloseReason: String {
        switch closeReason.lowercased() {
        case "manual_close": return "手動關閉"
        case "idle_timeout": return "超時回收"
        case "aborted": return "手動中止"
        case "error": return "異常終止"
        default: return ""
        }
    }

    public var shortId: String {
        let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        return String(trimmed.suffix(6))
    }

    public var displayStatusLabel: String {
        switch status {
        case "archived", "closed": return "已關閉"
        case "waiting_decision": return "待您決策"
        case "failed", "needs_attention": return "待處理"
        case "idle": return "長駐待命"
        case "completed": return "完工待檢閱"
        case "retrying": return "重修 \(retryCount)/\(maxRetries)"
        default: return "執行中"
        }
    }
    public var displayTaskTitle: String {
        let trimmedTitle = taskTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedTitle.isEmpty {
            return trimmedTitle
        }
        let raw = taskPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if !raw.isEmpty {
            let firstLine = raw
                .components(separatedBy: .newlines)
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .first { !$0.isEmpty && !$0.hasPrefix("【協調指令規範】") } ?? raw
            return firstLine
        }
        return title
    }
    public static func parseTimestamp(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let isoFrac = ISO8601DateFormatter()
        isoFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = isoFrac.date(from: trimmed) { return d }
        let isoStd = ISO8601DateFormatter()
        isoStd.formatOptions = [.withInternetDateTime]
        if let d = isoStd.date(from: trimmed) { return d }
        let localFrac = DateFormatter()
        localFrac.locale = Locale(identifier: "en_US_POSIX")
        localFrac.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSSSSS"
        if let d = localFrac.date(from: trimmed) { return d }
        let localStd = DateFormatter()
        localStd.locale = Locale(identifier: "en_US_POSIX")
        localStd.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return localStd.date(from: trimmed)
    }

    public static func formatDuration(_ seconds: Int, zeroText: String = "") -> String {
        guard seconds > 0 else { return zeroText }
        if seconds < 60 {
            return "\(seconds)s"
        }
        if seconds >= 3600 {
            let h = seconds / 3600
            let m = (seconds % 3600) / 60
            return String(format: "%dh %02dm", h, m)
        }
        let m = seconds / 60
        let s = seconds % 60
        return "\(m)m \(s)s"
    }

    public var effectiveElapsedSeconds: Int {
        if elapsedSeconds > 0 {
            return elapsedSeconds
        }
        let endRaw = archivedAt.isEmpty ? updatedAt : archivedAt
        guard let startDate = Self.parseTimestamp(createdAt),
              let endDate = Self.parseTimestamp(endRaw) else {
            return 0
        }
        return max(0, Int(endDate.timeIntervalSince(startDate)))
    }

    public var formattedTimestamp: String {
        let raw = createdAt.isEmpty ? updatedAt : createdAt
        guard !raw.isEmpty else { return "" }
        guard let date = Self.parseTimestamp(raw) else {
            if raw.count >= 16, let tIdx = raw.firstIndex(of: "T") {
                let start = raw.index(after: tIdx)
                if let end = raw.index(start, offsetBy: 5, limitedBy: raw.endIndex) {
                    return String(raw[start..<end])
                }
            }
            return ""
        }
        let out = DateFormatter()
        out.locale = Locale(identifier: "zh_TW")
        out.dateFormat = Calendar.current.isDateInToday(date) ? "HH:mm" : "MM/dd HH:mm"
        return out.string(from: date)
    }

    enum CodingKeys: String, CodingKey {
        case id
        case agent
        case title
        case question
        case options
        case questionItems = "question_items"
        case source
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case archivedAt = "archived_at"
        case status
        case taskPrompt = "task_prompt"
        case taskTitle = "task_title"
        case taskSummary = "task_summary"
        case summary
        case elapsedSeconds = "elapsed_seconds"
        case toolCount = "tool_count"
        case toolCalls = "tool_calls"
        case livePreview = "live_preview"
        case terminalTail = "terminal_tail"
        case retryCount = "retry_count"
        case maxRetries = "max_retries"
        case rejectReason = "reject_reason"
        case ephemeral
        case paneClosed = "pane_closed"
        case roundNo = "round_no"
        case rounds
        case sessionId = "session_id"
        case modelName = "model_name"
        case thinkingLevel = "thinking_level"
        case contextTokens = "context_tokens"
        case workerRole = "worker_role"
        case origin
        case engine
        case worktreeBranch = "worktree_branch"
        case sessionAlive = "session_alive"
        case idleExpiresAt = "idle_expires_at"
        case closeReason = "close_reason"
        case closedAt = "closed_at"
        case artifacts
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        self.agent = (try? c.decodeIfPresent(String.self, forKey: .agent)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.question = (try? c.decodeIfPresent(String.self, forKey: .question)) ?? ""
        self.options = (try? c.decodeIfPresent([String].self, forKey: .options)) ?? []
        self.questionItems = (try? c.decodeIfPresent([PendingQuestionItem].self, forKey: .questionItems)) ?? []
        self.source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? "herdr"
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
        self.archivedAt = (try? c.decodeIfPresent(String.self, forKey: .archivedAt)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "waiting_decision"
        self.taskPrompt = (try? c.decodeIfPresent(String.self, forKey: .taskPrompt)) ?? ""
        self.taskTitle = (try? c.decodeIfPresent(String.self, forKey: .taskTitle)) ?? ""
        self.taskSummary = (try? c.decodeIfPresent(String.self, forKey: .taskSummary)) ?? ""
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.elapsedSeconds = (try? c.decodeIfPresent(Int.self, forKey: .elapsedSeconds)) ?? 0
        self.toolCount = (try? c.decodeIfPresent(Int.self, forKey: .toolCount)) ?? 0
        self.toolCalls = (try? c.decodeIfPresent([String].self, forKey: .toolCalls)) ?? []
        self.livePreview = (try? c.decodeIfPresent(String.self, forKey: .livePreview)) ?? ""
        self.terminalTail = (try? c.decodeIfPresent(String.self, forKey: .terminalTail)) ?? ""
        self.retryCount = (try? c.decodeIfPresent(Int.self, forKey: .retryCount)) ?? 0
        self.maxRetries = (try? c.decodeIfPresent(Int.self, forKey: .maxRetries)) ?? 3
        self.rejectReason = (try? c.decodeIfPresent(String.self, forKey: .rejectReason)) ?? ""
        self.ephemeral = (try? c.decodeIfPresent(Bool.self, forKey: .ephemeral)) ?? false
        self.paneClosed = (try? c.decodeIfPresent(Bool.self, forKey: .paneClosed)) ?? false
        self.roundNo = (try? c.decodeIfPresent(Int.self, forKey: .roundNo)) ?? 1
        self.rounds = (try? c.decodeIfPresent([HerdrRoundRecord].self, forKey: .rounds)) ?? []
        self.sessionId = (try? c.decodeIfPresent(String.self, forKey: .sessionId)) ?? ""
        self.modelName = (try? c.decodeIfPresent(String.self, forKey: .modelName)) ?? ""
        self.thinkingLevel = (try? c.decodeIfPresent(String.self, forKey: .thinkingLevel)) ?? ""
        self.contextTokens = (try? c.decodeIfPresent(Int.self, forKey: .contextTokens)) ?? 0
        self.workerRole = (try? c.decodeIfPresent(String.self, forKey: .workerRole)) ?? ""
        self.origin = (try? c.decodeIfPresent(String.self, forKey: .origin)) ?? ""
        self.engine = (try? c.decodeIfPresent(String.self, forKey: .engine)) ?? ""
        self.worktreeBranch = (try? c.decodeIfPresent(String.self, forKey: .worktreeBranch)) ?? ""
        self.sessionAlive = (try? c.decodeIfPresent(Bool.self, forKey: .sessionAlive)) ?? false
        self.idleExpiresAt = (try? c.decodeIfPresent(String.self, forKey: .idleExpiresAt)) ?? ""
        self.closeReason = (try? c.decodeIfPresent(String.self, forKey: .closeReason)) ?? ""
        self.closedAt = (try? c.decodeIfPresent(String.self, forKey: .closedAt)) ?? ""
        self.artifacts = (try? c.decodeIfPresent([String].self, forKey: .artifacts)) ?? []
    }
}

public struct PendingActionsResponse: Codable, Sendable {
    public let actions: [PendingActionItem]
    public let count: Int
    public let attention_count: Int?
    public let working_count: Int?
    public let history: [PendingActionItem]?
    public let dispatched_to: String?
}

public struct PendingActionDetailResponse: Codable, Sendable {
    public let status: String?
    public let action: PendingActionItem
}

public struct ArtifactItem: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let url: String
    public let type: String
    public let createdAt: String
    public let updatedAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case title
        case url
        case type
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "交付產物"
        self.url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        self.type = (try? c.decodeIfPresent(String.self, forKey: .type)) ?? "report"
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }
}

public struct ArtifactsResponse: Codable, Sendable {
    public let artifacts: [ArtifactItem]
    public let total: Int?
}

public struct BacklogItem: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let project: String
    public let context: String
    public let sourceQuery: String
    public let status: String
    public let dispatchTaskId: String
    public let pinned: Bool
    public let autoRetryCount: Int
    public let createdAt: String
    public let updatedAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case title
        case project
        case context
        case sourceQuery = "source_query"
        case status
        case dispatchTaskId = "dispatch_task_id"
        case pinned
        case autoRetryCount = "auto_retry_count"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawTitle = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        let rawContext = (try? c.decodeIfPresent(String.self, forKey: .context)) ?? ""
        self.id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        self.title = Self.normalizeNewlines(rawTitle)
        self.project = (try? c.decodeIfPresent(String.self, forKey: .project)) ?? "general"
        self.context = Self.normalizeNewlines(rawContext)
        self.sourceQuery = (try? c.decodeIfPresent(String.self, forKey: .sourceQuery)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "pending"
        self.dispatchTaskId = (try? c.decodeIfPresent(String.self, forKey: .dispatchTaskId)) ?? ""
        self.pinned = (try? c.decodeIfPresent(Bool.self, forKey: .pinned)) ?? false
        self.autoRetryCount = (try? c.decodeIfPresent(Int.self, forKey: .autoRetryCount)) ?? 0
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }

    private static func normalizeNewlines(_ text: String) -> String {
        text
            .replacingOccurrences(of: "\\r\\n", with: "\n")
            .replacingOccurrences(of: "\\n", with: "\n")
    }
}

public struct RoleProfileItem: Codable, Equatable, Sendable {
    public var engine: String
    public var model: String
    public var thinking: String

    public init(engine: String = "omp", model: String = "", thinking: String = "med") {
        self.engine = engine
        self.model = model
        self.thinking = thinking
    }

    public static let defaultProfiles: [String: RoleProfileItem] = [
        "coding": RoleProfileItem(engine: "omp", model: "Gemini-GW-LB/gemini-4-hydrogen", thinking: "med"),
        "research": RoleProfileItem(engine: "omp", model: "Gemini-GW-LB/gemini-4-neon", thinking: "med"),
        "general": RoleProfileItem(engine: "omp", model: "Gemini-GW-LB/gemini-4-neon", thinking: "low"),
        "reviewer": RoleProfileItem(engine: "omp", model: "Gemini-GW-LB/gemini-4-neon", thinking: "low"),
    ]
}

public struct AutoDispatchConfig: Codable, Equatable, Sendable {
    public var enabled: Bool
    public var engine: String
    public var model: String
    public var roleProfiles: [String: RoleProfileItem]
    public var min5hPct: Double
    public var min7dPct: Double
    public var idleMinutes: Int
    public var cooldownMinutes: Int
    public var maxFailures: Int
    public var lastAutoFinishAt: String
    public var lastUserChatAt: String
    public var activeItemId: String
    public var activeAgent: String
    public var lastDispatchedAt: String

    public init(
        enabled: Bool = false,
        engine: String = "",
        model: String = "",
        roleProfiles: [String: RoleProfileItem] = RoleProfileItem.defaultProfiles,
        min5hPct: Double = 50.0,
        min7dPct: Double = 50.0,
        idleMinutes: Int = 30,
        cooldownMinutes: Int = 60,
        maxFailures: Int = 2,
        lastAutoFinishAt: String = "",
        lastUserChatAt: String = "",
        activeItemId: String = "",
        activeAgent: String = "",
        lastDispatchedAt: String = ""
    ) {
        self.enabled = enabled
        self.engine = engine
        self.model = model
        self.roleProfiles = roleProfiles
        self.min5hPct = min5hPct
        self.min7dPct = min7dPct
        self.idleMinutes = idleMinutes
        self.cooldownMinutes = cooldownMinutes
        self.maxFailures = maxFailures
        self.lastAutoFinishAt = lastAutoFinishAt
        self.lastUserChatAt = lastUserChatAt
        self.activeItemId = activeItemId
        self.activeAgent = activeAgent
        self.lastDispatchedAt = lastDispatchedAt
    }

    enum CodingKeys: String, CodingKey {
        case enabled
        case engine
        case model
        case roleProfiles = "role_profiles"
        case min5hPct = "min_5h_pct"
        case min7dPct = "min_7d_pct"
        case idleMinutes = "idle_minutes"
        case cooldownMinutes = "cooldown_minutes"
        case maxFailures = "max_failures"
        case lastAutoFinishAt = "last_auto_finish_at"
        case lastUserChatAt = "last_user_chat_at"
        case activeItemId = "active_item_id"
        case activeAgent = "active_agent"
        case lastDispatchedAt = "last_dispatched_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? false
        self.engine = (try? c.decodeIfPresent(String.self, forKey: .engine)) ?? ""
        self.model = (try? c.decodeIfPresent(String.self, forKey: .model)) ?? ""
        var merged = RoleProfileItem.defaultProfiles
        if let decodedProfiles = try? c.decodeIfPresent([String: RoleProfileItem].self, forKey: .roleProfiles) {
            for (k, v) in decodedProfiles {
                merged[k] = v
            }
        } else {
            if !self.engine.isEmpty {
                merged["coding"]?.engine = self.engine
            }
            if !self.model.isEmpty {
                merged["coding"]?.model = self.model
            }
        }
        self.roleProfiles = merged
        self.min5hPct = (try? c.decodeIfPresent(Double.self, forKey: .min5hPct)) ?? 50.0
        self.min7dPct = (try? c.decodeIfPresent(Double.self, forKey: .min7dPct)) ?? 50.0
        self.idleMinutes = (try? c.decodeIfPresent(Int.self, forKey: .idleMinutes)) ?? 30
        self.cooldownMinutes = (try? c.decodeIfPresent(Int.self, forKey: .cooldownMinutes)) ?? 60
        self.maxFailures = (try? c.decodeIfPresent(Int.self, forKey: .maxFailures)) ?? 2
        self.lastAutoFinishAt = (try? c.decodeIfPresent(String.self, forKey: .lastAutoFinishAt)) ?? ""
        self.lastUserChatAt = (try? c.decodeIfPresent(String.self, forKey: .lastUserChatAt)) ?? ""
        self.activeItemId = (try? c.decodeIfPresent(String.self, forKey: .activeItemId)) ?? ""
        self.activeAgent = (try? c.decodeIfPresent(String.self, forKey: .activeAgent)) ?? ""
        self.lastDispatchedAt = (try? c.decodeIfPresent(String.self, forKey: .lastDispatchedAt)) ?? ""
    }
}

public struct AutoDispatchConfigResponse: Codable, Sendable {
    public let status: String?
    public let config: AutoDispatchConfig
}

public struct BacklogListResponse: Codable, Sendable {
    public let status: String?
    public let items: [BacklogItem]
    public let pendingCount: Int
    public let counts: [String: Int]?

    enum CodingKeys: String, CodingKey {
        case status
        case items
        case pendingCount = "pending_count"
        case counts
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.status = try? c.decodeIfPresent(String.self, forKey: .status)
        self.items = (try? c.decodeIfPresent([BacklogItem].self, forKey: .items)) ?? []
        self.pendingCount = (try? c.decodeIfPresent(Int.self, forKey: .pendingCount)) ?? 0
        self.counts = try? c.decodeIfPresent([String: Int].self, forKey: .counts)
    }
}

public struct BacklogMutationResponse: Codable, Sendable {
    public let status: String?
    public let item: BacklogItem?
    public let items: [BacklogItem]?
    public let pendingCount: Int
    public let counts: [String: Int]?

    enum CodingKeys: String, CodingKey {
        case status
        case item
        case items
        case pendingCount = "pending_count"
        case counts
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.status = try? c.decodeIfPresent(String.self, forKey: .status)
        self.item = try? c.decodeIfPresent(BacklogItem.self, forKey: .item)
        self.items = try? c.decodeIfPresent([BacklogItem].self, forKey: .items)
        self.pendingCount = (try? c.decodeIfPresent(Int.self, forKey: .pendingCount)) ?? 0
        self.counts = try? c.decodeIfPresent([String: Int].self, forKey: .counts)
    }
}

public struct BacklogDispatchResponse: Codable, Sendable {
    public let status: String?
    public let item: BacklogItem?
    public let dispatchPrompt: String
    public let pendingCount: Int
    public let counts: [String: Int]?

    enum CodingKeys: String, CodingKey {
        case status
        case item
        case dispatchPrompt = "dispatch_prompt"
        case pendingCount = "pending_count"
        case counts
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.status = try? c.decodeIfPresent(String.self, forKey: .status)
        self.item = try? c.decodeIfPresent(BacklogItem.self, forKey: .item)
        self.dispatchPrompt = (try? c.decodeIfPresent(String.self, forKey: .dispatchPrompt)) ?? ""
        self.pendingCount = (try? c.decodeIfPresent(Int.self, forKey: .pendingCount)) ?? 0
        self.counts = try? c.decodeIfPresent([String: Int].self, forKey: .counts)
    }
}

public struct VoiceVocabularyResponse: Codable, Sendable {
    public let status: String
    public let vocabulary: [String]
}

public struct ActiveSubagentItem: Codable, Identifiable, Equatable, Sendable {
    public var id: String { conversationId }
    public let conversationId: String
    public let role: String
    public let typeName: String
    public let status: String
    public let startedAt: String
    public let updatedAt: String
    public let elapsedSeconds: Int
    public let toolCount: Int
    public let currentTool: String
    public let currentStep: String
    public let logs: [String]

    enum CodingKeys: String, CodingKey {
        case conversationId = "conversation_id"
        case role
        case typeName = "type_name"
        case status
        case startedAt = "started_at"
        case updatedAt = "updated_at"
        case elapsedSeconds = "elapsed_seconds"
        case toolCount = "tool_count"
        case currentTool = "current_tool"
        case currentStep = "current_step"
        case logs
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.conversationId = (try? c.decode(String.self, forKey: .conversationId)) ?? UUID().uuidString
        self.role = (try? c.decodeIfPresent(String.self, forKey: .role)) ?? "Subagent"
        self.typeName = (try? c.decodeIfPresent(String.self, forKey: .typeName)) ?? "self"
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "working"
        self.startedAt = (try? c.decodeIfPresent(String.self, forKey: .startedAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
        self.elapsedSeconds = (try? c.decodeIfPresent(Int.self, forKey: .elapsedSeconds)) ?? 0
        self.toolCount = (try? c.decodeIfPresent(Int.self, forKey: .toolCount)) ?? 0
        self.currentTool = (try? c.decodeIfPresent(String.self, forKey: .currentTool)) ?? ""
        self.currentStep = (try? c.decodeIfPresent(String.self, forKey: .currentStep)) ?? ""
        self.logs = (try? c.decodeIfPresent([String].self, forKey: .logs)) ?? []
    }
}

public struct ActiveSubagentsResponse: Codable, Sendable {
    public let subagents: [ActiveSubagentItem]
    public let count: Int
}

public struct SubagentLogsResponse: Codable, Sendable {
    public let conversationId: String
    public let role: String
    public let typeName: String
    public let status: String
    public let elapsedSeconds: Int
    public let toolCount: Int
    public let currentTool: String
    public let currentStep: String
    public let logs: [String]
    public let logText: String
    public let totalEvents: Int

    enum CodingKeys: String, CodingKey {
        case conversationId = "conversation_id"
        case role
        case typeName = "type_name"
        case status
        case elapsedSeconds = "elapsed_seconds"
        case toolCount = "tool_count"
        case currentTool = "current_tool"
        case currentStep = "current_step"
        case logs
        case logText = "log_text"
        case totalEvents = "total_events"
    }
}

public struct BrainContextLayer: Codable, Identifiable, Equatable, Sendable {
    public var id: String { key }
    public let key: String
    public let label: String
    public let description: String
    public let tokens: Int
    public let percent: Double
    public let windowPercent: Double
    public let itemCount: Int

    enum CodingKeys: String, CodingKey {
        case key
        case label
        case description
        case tokens
        case percent
        case windowPercent = "window_percent"
        case itemCount = "item_count"
    }
}

public struct BrainContextItem: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let layer: String
    public let role: String
    public let title: String
    public let preview: String
    public let tokens: Int
    public let charCount: Int
    public let timestampTaipei: String?
    public let durationSeconds: Double?
    public let durationText: String?
    public let percent: Double?
    public let isHeavy: Bool?

    enum CodingKeys: String, CodingKey {
        case id
        case layer
        case role
        case title
        case preview
        case tokens
        case charCount = "char_count"
        case timestampTaipei = "timestamp_taipei"
        case durationSeconds = "duration_seconds"
        case durationText = "duration_text"
        case percent
        case isHeavy = "is_heavy"
    }
}

public struct BrainContextSelectedItem: Codable, Equatable, Sendable {
    public let id: String
    public let content: String
    public let charCount: Int
    public let truncated: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case content
        case charCount = "char_count"
        case truncated
    }
}

public struct BrainContextSnapshot: Codable, Equatable, Sendable {
    public let status: String
    public let engine: String
    public let sessionId: String
    public let model: String
    public let totalTokens: Int
    public let contextLimit: Int
    public let usagePercent: Double
    public let sessionFileFound: Bool
    public let layers: [BrainContextLayer]
    public let items: [BrainContextItem]
    public let selectedItem: BrainContextSelectedItem?

    enum CodingKeys: String, CodingKey {
        case status
        case engine
        case sessionId = "session_id"
        case model
        case totalTokens = "total_tokens"
        case contextLimit = "context_limit"
        case usagePercent = "usage_percent"
        case sessionFileFound = "session_file_found"
        case layers
        case items
        case selectedItem = "selected_item"
    }
}

// MARK: - 對話佇列狀態模型 (Conversation Queue)
public struct ConversationQueueTurnItem: Codable, Identifiable, Equatable, Sendable {
    public let turnId: String
    public let timestamp: String
    public let query: String
    public let status: String
    public let client: String?
    public let thought: String?
    public let tools: [String]?
    public let reply: String?
    public let level: String?

    public var id: String { turnId }

    public var currentToolSummary: String? {
        guard let tools, let last = tools.last, !last.isEmpty else { return nil }
        return last
    }

    public var clientDisplayName: String {
        switch (client ?? "").lowercased() {
        case "ios-voice", "ios": return "iPhone App"
        case "watch": return "Apple Watch"
        case "homepod": return "HomePod"
        case "telegram": return "Telegram"
        case "share": return "分享擴充"
        case "background", "system": return "背景事件"
        default:
            if let c = client, !c.isEmpty { return c }
            return "對話請求"
        }
    }

    enum CodingKeys: String, CodingKey {
        case turnId = "turn_id"
        case timestamp
        case query
        case status
        case client
        case thought
        case tools
        case reply
        case level
    }
}

public struct ConversationQueueSnapshot: Codable, Equatable, Sendable {
    public let activeTurn: ConversationQueueTurnItem?
    public let pendingQueue: [ConversationQueueTurnItem]

    public static let empty = ConversationQueueSnapshot(activeTurn: nil, pendingQueue: [])

    public var totalCount: Int {
        (activeTurn != nil ? 1 : 0) + pendingQueue.count
    }

    public var isEmpty: Bool {
        activeTurn == nil && pendingQueue.isEmpty
    }

    enum CodingKeys: String, CodingKey {
        case activeTurn = "active_turn"
        case pendingQueue = "pending_queue"
    }
}
