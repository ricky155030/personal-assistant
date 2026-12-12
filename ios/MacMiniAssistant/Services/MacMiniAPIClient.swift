import Foundation

public final class MacMiniAPIClient {
    public static let shared = MacMiniAPIClient()

    private let defaults = UserDefaults.standard
    private let serverURLKey = "macmini_server_url"
    private let apiKeyKey = "macmini_api_key"

    public var baseURL: String {
        get {
            defaults.string(forKey: serverURLKey) ?? "http://127.0.0.1:8899"
        }
        set {
            defaults.set(newValue, forKey: serverURLKey)
            AppGroupStore.shared.serverURL = newValue
        }
    }

    public var apiKey: String {
        get {
            defaults.string(forKey: apiKeyKey) ?? ""
        }
        set {
            defaults.set(newValue, forKey: apiKeyKey)
            AppGroupStore.shared.apiKey = newValue
        }
    }

    private let session: URLSession
    private let sseSession: URLSession

    public init() {
        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = 60.0
        config.timeoutIntervalForResource = 600.0
        config.waitsForConnectivity = true
        config.httpShouldUsePipelining = false
        self.session = URLSession(configuration: config)

        let sseConfig = URLSessionConfiguration.default
        sseConfig.timeoutIntervalForRequest = 90.0
        sseConfig.timeoutIntervalForResource = 3600.0
        sseConfig.waitsForConnectivity = true
        sseConfig.httpShouldUsePipelining = false
        self.sseSession = URLSession(configuration: sseConfig)

        // 啟動時同步既有設定至 AppGroupStore，供 Share Extension 直接取用
        if let url = defaults.string(forKey: serverURLKey), !url.isEmpty {
            AppGroupStore.shared.serverURL = url
        }
        if let key = defaults.string(forKey: apiKeyKey), !key.isEmpty {
            AppGroupStore.shared.apiKey = key
        }
    }

    public func checkHealth() async -> (Bool, Int, String) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/health") else {
            return (false, 0, "無效網址")
        }

        let start = Date()
        var request = URLRequest(url: url)
        request.timeoutInterval = 3.5

        do {
            let (_, response) = try await session.data(for: request)
            let ms = Int(Date().timeIntervalSince(start) * 1000)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                return (false, ms, "HTTP \(code)")
            }

            // 進一步驗證 API Key 是否正確（避免健康檢查成功但發送時 401 Unauthorized）
            if let authUrl = URL(string: "\(cleanBase)/api/history?limit=1") {
                var authReq = URLRequest(url: authUrl)
                authReq.timeoutInterval = 3.0
                authReq.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
                if let (_, authResp) = try? await session.data(for: authReq),
                   let authHttp = authResp as? HTTPURLResponse, authHttp.statusCode == 401 {
                    return (false, ms, "端點通，但 API Key 未填或錯誤 (401)")
                }
            }

            return (true, ms, "連線與金鑰驗證正常 (\(ms)ms)")
        } catch {
            return (false, 0, "無法連線 (請確認 Tailscale VPN)")
        }
    }

    public func fetchQuotaStatus(forceRefresh: Bool = false) async -> QuotaSnapshot? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let urlStr = "\(cleanBase)/api/quota?refresh=\(forceRefresh ? "true" : "false")"
        guard let url = URL(string: urlStr) else { return nil }

        var request = URLRequest(url: url)
        request.timeoutInterval = forceRefresh ? 6.0 : 3.5
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")

        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200,
                  let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                return nil
            }
            let quota = root["quota"] as? [String: Any] ?? [:]
            let gemini = quota["gemini"] as? [String: Any] ?? [:]
            let weekly = gemini["weekly_7d"] as? [String: Any] ?? [:]
            let rolling5h = gemini["rolling_5h"] as? [String: Any] ?? [:]
            let argon = (quota["argon"] as? [String: Any]) ?? (quota["gemini_argon"] as? [String: Any]) ?? [:]
            let thirdParty = quota["third_party"] as? [String: Any] ?? [:]
            let p3Weekly = thirdParty["weekly_7d"] as? [String: Any] ?? [:]
            let credits = quota["credits"] as? [String: Any] ?? [:]
            let bgTasks = (root["background_tasks"] as? [String: Any]) ?? (quota["background_tasks"] as? [String: Any]) ?? [:]
            let context = root["context"] as? [String: Any] ?? [:]

            let activeNames = (bgTasks["active_names"] as? [String]) ?? []
            let rawGateways = (quota["gateways"] as? [[String: Any]]) ?? []
            let parsedGateways: [GatewayQuotaItem] = rawGateways.compactMap { item in
                guard let gid = item["id"] as? String, !gid.isEmpty else { return nil }
                return GatewayQuotaItem(
                    id: gid,
                    label: (item["label"] as? String) ?? gid,
                    online: (item["online"] as? Bool) ?? false,
                    cdpConnected: (item["cdp_connected"] as? Bool) ?? false,
                    hasUsage: (item["has_usage"] as? Bool) ?? false,
                    plan: item["plan"] as? String,
                    rolling5hRemainingPct: (item["rolling_5h_remaining_pct"] as? NSNumber)?.doubleValue,
                    rolling5hRefreshesIn: (item["rolling_5h_refreshes_in"] as? String) ?? "--",
                    weeklyRemainingPct: (item["weekly_remaining_pct"] as? NSNumber)?.doubleValue,
                    weeklyRefreshesIn: (item["weekly_refreshes_in"] as? String) ?? "--",
                    fetchedAtTaipei: (item["fetched_at_taipei"] as? String) ?? "",
                    pageLoadedAtTaipei: (item["page_loaded_at_taipei"] as? String) ?? "",
                    dataUpdatedAtTaipei: (item["data_updated_at_taipei"] as? String) ?? "",
                    ageMinutes: (item["age_minutes"] as? NSNumber)?.intValue,
                    stale: (item["stale"] as? Bool) ?? false
                )
            }

            let parsedTokens = (context["current_tokens"] as? NSNumber)?.intValue ?? 0
            let parsedLimit = (context["context_window_limit"] as? NSNumber)?.intValue
                ?? (context["limit"] as? NSNumber)?.intValue
                ?? 1_000_000
            let parsedRatio = (context["context_usage_ratio"] as? NSNumber)?.doubleValue
                ?? (parsedLimit > 0 ? Double(parsedTokens) / Double(parsedLimit) : 0.0)
            let parsedPercent = (context["percent"] as? NSNumber)?.doubleValue ?? (parsedRatio * 100.0)

            return QuotaSnapshot(
                weeklyRemainingPct: (weekly["remaining_pct"] as? NSNumber)?.doubleValue ?? 100.0,
                weeklyRefreshesIn: (weekly["refreshes_in"] as? String) ?? "--",
                weeklyResetTimeTaipei: (weekly["reset_time_taipei"] as? String) ?? "",
                rolling5hRemainingPct: (rolling5h["remaining_pct"] as? NSNumber)?.doubleValue ?? 100.0,
                rolling5hRefreshesIn: (rolling5h["refreshes_in"] as? String) ?? "--",
                rolling5hResetTimeTaipei: (rolling5h["reset_time_taipei"] as? String) ?? "",
                contextPercent: parsedPercent,
                contextTokens: parsedTokens,
                contextLimit: parsedLimit,
                contextUsageRatio: parsedRatio,
                currentModel: (context["current_model"] as? String) ?? "gemini-3.8-flash-medium",
                sessionId: (context["conversation_id"] as? String) ?? "N/A",
                planTier: (quota["plan_tier"] as? String) ?? "Google AI Pro",
                argonRemainingPct: (argon["remaining_pct"] as? NSNumber)?.doubleValue ?? 100.0,
                argonRefreshesIn: (argon["refreshes_in"] as? String) ?? "--",
                argonResetTimeTaipei: (argon["reset_time_taipei"] as? String) ?? "",
                flowCredits: (credits["available_flow_credits"] as? NSNumber)?.intValue ?? 0,
                monthlyPromptCredits: (credits["monthly_prompt_credits"] as? NSNumber)?.intValue ?? 0,
                monthlyFlowCredits: (credits["monthly_flow_credits"] as? NSNumber)?.intValue ?? 0,
                thirdPartyRemainingPct: (p3Weekly["remaining_pct"] as? NSNumber)?.doubleValue ?? 100.0,
                thirdPartyRefreshesIn: (p3Weekly["refreshes_in"] as? String) ?? "--",
                activeTaskCount: (bgTasks["running_count"] as? NSNumber)?.intValue ?? activeNames.count,
                activeTaskNames: activeNames,
                pendingBacklogCount: (root["pending_backlog_count"] as? NSNumber)?.intValue ?? 0,
                gateways: parsedGateways
            )
        } catch {
            return nil
        }
    }

    public func uploadAudioForTranscription(fileURL: URL) async throws -> String {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/v1/audio/transcriptions") else {
            throw URLError(.badURL)
        }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.setValue("close", forHTTPHeaderField: "Connection")

        let boundary = "Boundary-\(UUID().uuidString)"
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

        let audioData = try Data(contentsOf: fileURL)

        var body = Data()
        // language 欄位
        body.append("--\(boundary)\r\n".data(using: .utf8)!)
        body.append("Content-Disposition: form-data; name=\"language\"\r\n\r\n".data(using: .utf8)!)
        body.append("zh\r\n".data(using: .utf8)!)

        // file 欄位
        let filename = fileURL.lastPathComponent
        let ext = fileURL.pathExtension.lowercased()
        let mimeType = ext == "caf" ? "audio/x-caf" : (ext == "m4a" ? "audio/m4a" : "audio/wav")
        body.append("--\(boundary)\r\n".data(using: .utf8)!)
        body.append("Content-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\n".data(using: .utf8)!)
        body.append("Content-Type: \(mimeType)\r\n\r\n".data(using: .utf8)!)
        body.append(audioData)
        body.append("\r\n".data(using: .utf8)!)

        // 結束 boundary
        body.append("--\(boundary)--\r\n".data(using: .utf8)!)
        request.httpBody = body

        let (data, response) = try await session.data(for: request)

        guard let httpResponse = response as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }

        // 靜默忽略純噪音
        if httpResponse.statusCode == 400 {
            return ""
        }

        if httpResponse.statusCode != 200 {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String ?? "HTTP \(httpResponse.statusCode)"
            throw NSError(domain: "Server", code: httpResponse.statusCode, userInfo: [NSLocalizedDescriptionKey: "伺服器回應異常 (\(httpResponse.statusCode)): \(detail)"])
        }

        struct TranscriptionResponse: Codable {
            let text: String
        }

        if let decoded = try? JSONDecoder().decode(TranscriptionResponse.self, from: data) {
            return decoded.text.trimmingCharacters(in: .whitespacesAndNewlines)
        }

        return ""
    }

    /// 中途取消正在思考或執行工具的 ACP Turn (POST /api/voice-chat/cancel)
    public func cancelVoiceChat(level: String? = nil) async {
        let cleanBase = self.baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/voice-chat/cancel") else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 5.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(self.apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.setValue("close", forHTTPHeaderField: "Connection")
        var payload: [String: Any] = ["reason": "ios_user_cancelled"]
        if let lvl = level {
            payload["level"] = lvl
        }
        request.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        _ = try? await self.session.data(for: request)
    }

    /// 觸發 ACP 原生 `/compact` 無損壓縮對話記憶 (POST /api/quota/compact)
    public func compactContext() async -> (Bool, String) {
        let cleanBase = self.baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/quota/compact") else {
            return (false, "無效網址")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 45.0
        request.setValue(self.apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, resp) = try await self.session.data(for: request)
            guard let httpResp = resp as? HTTPURLResponse, httpResp.statusCode == 200,
                  let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let compact = root["compact"] as? [String: Any] else {
                return (false, "伺服器壓縮失敗")
            }
            let ok = (compact["success"] as? Bool) ?? false
            if ok {
                let beforeTok = (compact["before_tokens"] as? NSNumber)?.intValue ?? 0
                let afterTok = (compact["after_tokens"] as? NSNumber)?.intValue ?? 0
                let limitTok = max(1, (compact["context_window_limit"] as? NSNumber)?.intValue ?? 1_000_000)
                let beforePct = (compact["before_pct"] as? NSNumber)?.doubleValue ?? (Double(beforeTok) / Double(limitTok) * 100.0)
                let afterPct = (compact["after_pct"] as? NSNumber)?.doubleValue ?? (Double(afterTok) / Double(limitTok) * 100.0)
                let pctSummary = String(format: "%.0f%% ➔ %.0f%%", beforePct, afterPct)
                return (true, "壓縮完成（\(pctSummary)，\(beforeTok.formatted()) ➔ \(afterTok.formatted()) tokens）")
            } else {
                let err = (compact["error"] as? String) ?? "未知原因"
                return (false, err)
            }
        } catch {
            return (false, error.localizedDescription)
        }
    }

    /// 強制重置目前主腦並開啟全新 Session (POST /api/brain/restart)
    public func restartBrainSession() async -> (Bool, String) {
        let cleanBase = self.baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/brain/restart") else {
            return (false, "無效網址")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 35.0
        request.setValue(self.apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, resp) = try await session.data(for: request)
            guard let httpResp = resp as? HTTPURLResponse, httpResp.statusCode == 200,
                  let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  (root["status"] as? String) == "ok" else {
                return (false, "重開大腦失敗")
            }
            let eng = (root["engine"] as? String) ?? "brain"
            return (true, "已開啟全新 \(eng) Session")
        } catch {
            return (false, "重開大腦逾時或連線異常")
        }
    }

    /// 取得目前大腦 ACP Session Context 分層明細與單則原文片段 (GET /api/brain/context)
    public func fetchBrainContext(itemId: String? = nil, maxItems: Int = 80) async -> BrainContextSnapshot? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var components = URLComponents(string: "\(cleanBase)/api/brain/context")
        var queryItems: [URLQueryItem] = [
            URLQueryItem(name: "max_items", value: String(maxItems))
        ]
        if let itemId, !itemId.isEmpty {
            queryItems.append(URLQueryItem(name: "item_id", value: itemId))
        }
        components?.queryItems = queryItems
        guard let url = components?.url else { return nil }

        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 12.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BrainContextSnapshot.self, from: data)
        } catch {
            return nil
        }
    }

    /// 取得單句 Edge-TTS 語音分片音訊（自動重試 2 次）
    public func fetchTTSAudioChunk(text: String, voice: String? = nil, rate: String? = nil) async throws -> Data {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var components = URLComponents(string: "\(cleanBase)/api/voice-chat/tts")
        let v = voice ?? UserDefaults.standard.string(forKey: "macmini_edge_tts_voice") ?? "zh-TW-HsiaoChenNeural"
        components?.queryItems = [
            URLQueryItem(name: "text", value: text),
            URLQueryItem(name: "voice", value: v)
        ]
        guard let url = components?.url else {
            throw URLError(.badURL)
        }

        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.setValue("close", forHTTPHeaderField: "Connection")

        var lastError: Error?
        for attempt in 0...2 {
            if attempt > 0 {
                try? await Task.sleep(nanoseconds: UInt64(200_000_000 * attempt))
            }
            do {
                let (data, resp) = try await session.data(for: request)
                if let httpResp = resp as? HTTPURLResponse, httpResp.statusCode == 200, !data.isEmpty {
                    return data
                } else {
                    let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                    throw NSError(domain: "Server", code: code, userInfo: [NSLocalizedDescriptionKey: "HTTP \(code)"])
                }
            } catch {
                lastError = error
            }
        }
        throw lastError ?? URLError(.cannotConnectToHost)
    }

    public func streamVoiceChat(
        query: String,
        client: String = "ios-voice",
        level: String? = nil,
        imageBase64: String? = nil,
        imagesBase64: [String]? = nil,
        files: [[String: String]]? = nil,
        enableTTS: Bool = true
    ) -> AsyncThrowingStream<SSEEvent, Error> {
        return AsyncThrowingStream { continuation in
            Task {
                let cleanBase = self.baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
                guard let url = URL(string: "\(cleanBase)/api/voice-chat/stream") else {
                    continuation.finish(throwing: URLError(.badURL))
                    return
                }

                var request = URLRequest(url: url)
                request.httpMethod = "POST"
                request.timeoutInterval = 300.0
                request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                request.setValue(self.apiKey, forHTTPHeaderField: "X-Agent-Key")
                request.setValue("close", forHTTPHeaderField: "Connection")

                let savedVoice = UserDefaults.standard.string(forKey: "macmini_edge_tts_voice") ?? "zh-TW-HsiaoChenNeural"
                let savedRate = UserDefaults.standard.string(forKey: "macmini_tts_speed_rate") ?? "+0%"
                var payload: [String: Any] = [
                    "query": query,
                    "client": client,
                    "tts_voice": savedVoice,
                    "tts_rate": savedRate,
                    "enable_tts": enableTTS
                ]
                if let lvl = level {
                    payload["level"] = lvl
                }
                if let multi = imagesBase64, !multi.isEmpty {
                    let mediaArray = multi.map { ["data_base64": $0, "mime_type": "image/jpeg"] }
                    payload["media"] = mediaArray
                    if let first = multi.first {
                        payload["image_base64"] = first
                    }
                } else if let imgB64 = imageBase64, !imgB64.isEmpty {
                    payload["image_base64"] = imgB64
                    payload["media"] = [["data_base64": imgB64, "mime_type": "image/jpeg"]]
                }
                if let attachedFiles = files, !attachedFiles.isEmpty {
                    payload["files"] = attachedFiles
                }

                guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
                    continuation.finish(throwing: URLError(.cannotDecodeContentData))
                    return
                }
                request.httpBody = body

                do {
                    var asyncBytes: URLSession.AsyncBytes?
                    var streamConnectError: Error?

                    // 自動重試最多 2 次（共 3 次嘗試），帶微小延遲重試
                    for attempt in 0...2 {
                        if attempt > 0 {
                            try? await Task.sleep(nanoseconds: UInt64(250_000_000 * attempt))
                        }
                        do {
                            let (bytes, resp) = try await self.sseSession.bytes(for: request)
                            if let httpResp = resp as? HTTPURLResponse, httpResp.statusCode == 200 {
                                asyncBytes = bytes
                                streamConnectError = nil
                                break
                            } else {
                                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                                throw NSError(domain: "Server", code: code, userInfo: [NSLocalizedDescriptionKey: "HTTP \(code)"])
                            }
                        } catch {
                            streamConnectError = error
                        }
                    }

                    guard let asyncBytes = asyncBytes else {
                        continuation.finish(throwing: streamConnectError ?? URLError(.badServerResponse))
                        return
                    }

                    for try await rawLine in asyncBytes.lines {
                        let line = rawLine.trimmingCharacters(in: .whitespaces)
                        guard line.hasPrefix("data:") else { continue }

                        let jsonString = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                        guard let jsonData = jsonString.data(using: .utf8),
                              let json = try? JSONSerialization.jsonObject(with: jsonData) as? [String: Any],
                              let type = json["type"] as? String else {
                            continue
                        }

                        switch type {
                        case "queued":
                            let turnId = json["turn_id"] as? String ?? ""
                            let pos = json["position"] as? Int ?? 1
                            continuation.yield(.queued(turnId: turnId, position: pos))

                        case "cancelled":
                            let turnId = json["turn_id"] as? String ?? ""
                            continuation.yield(.cancelled(turnId: turnId))

                        case "thought_delta":
                            let delta = json["delta"] as? String ?? ""
                            continuation.yield(.thoughtDelta(delta: delta))

                        case "status":
                            let text = json["text"] as? String ?? ""
                            let tts = json["tts"] as? String
                            continuation.yield(.status(text: text, tts: tts))

                        case "text_delta":
                            let delta = json["delta"] as? String ?? ""
                            continuation.yield(.textDelta(delta: delta))

                        case "tts_sentence":
                            let sentence = json["sentence"] as? String ?? ""
                            continuation.yield(.ttsSentence(sentence: sentence))

                        case "audio_chunk":
                            let seq = json["seq"] as? Int ?? 0
                            let sentence = json["sentence"] as? String ?? ""
                            if let b64 = json["audio_base64"] as? String,
                               let audioData = Data(base64Encoded: b64) {
                                continuation.yield(.audioChunk(seq: seq, sentence: sentence, audioData: audioData))
                            }

                        case "done":
                            let fullReply = json["full_reply"] as? String ?? ""
                            let latency = (json["latency"] as? NSNumber)?.doubleValue ?? 0.0
                            let thinkingLevel = json["thinking_level"] as? String ?? "med"
                            let reportUrl = json["report_url"] as? String ?? ""
                            let quickReplies = json["quick_replies"] as? [String] ?? []
                            var parsedMeta: TurnMetadata? = nil
                            if let metaObj = json["metadata"] as? [String: Any],
                               let metaData = try? JSONSerialization.data(withJSONObject: metaObj) {
                                parsedMeta = try? JSONDecoder().decode(TurnMetadata.self, from: metaData)
                            }
                            let turnId = (json["turn_id"] as? NSNumber)?.intValue
                            continuation.yield(.done(
                                fullReply: fullReply,
                                latency: latency,
                                thinkingLevel: thinkingLevel,
                                reportUrl: reportUrl,
                                quickReplies: quickReplies,
                                metadata: parsedMeta,
                                turnId: turnId
                            ))
                        case "error":
                            let errMsg = json["error"] as? String ?? "未知錯誤"
                            continuation.yield(.error(message: errMsg))

                        case "browser_status":
                            if let bObj = json["browser"] as? [String: Any],
                               let bData = try? JSONSerialization.data(withJSONObject: bObj),
                               let bInfo = try? JSONDecoder().decode(BrowserSessionInfo.self, from: bData) {
                                continuation.yield(.browserStatus(browser: bInfo))
                            }

                        default:
                            break
                        }
                    }

                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
        }
    }

    public struct RemoteHistoryItem: Codable {
        public let id: Int?
        public let turn_id: Int?
        public var resolvedTurnId: Int? { turn_id ?? id }
        public let timestamp: String
        public let query: String
        public let reply: String
        public let is_unread: Bool?
        public let source: String?
        public let metadata: TurnMetadata?
        public let images: [String]?
        public let quick_replies: [String]?
    }

    public struct ActiveTurnSnapshot: Codable {
        public let turn_id: String
        public let timestamp: String
        public let query: String
        public let thought: String
        public let tools: [String]
        public let reply: String
        public let status: String
    }

    private struct RemoteHistoryResponse: Codable {
        let history: [RemoteHistoryItem]
        let last_read_turn_id: Int?
        let unread_count: Int?
        let active_turn: ActiveTurnSnapshot?
    }

    public func fetchHistory(limit: Int = 40, since: String? = nil) async -> [RemoteHistoryItem] {
        let result = await fetchHistoryPayload(limit: limit, since: since)
        return result.history
    }

    public func fetchHistoryWithActiveTurn(limit: Int = 40, since: String? = nil) async -> (history: [RemoteHistoryItem], activeTurn: ActiveTurnSnapshot?) {
        let result = await fetchHistoryPayload(limit: limit, since: since)
        return (result.history, result.activeTurn)
    }

    public func fetchHistoryPayload(limit: Int = 40, since: String? = nil) async -> (history: [RemoteHistoryItem], activeTurn: ActiveTurnSnapshot?, lastReadTurnId: Int?, unreadCount: Int) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var components = URLComponents(string: "\(cleanBase)/api/history")
        var queryItems = [URLQueryItem(name: "limit", value: "\(limit)")]
        if let since = since, !since.isEmpty {
            queryItems.append(URLQueryItem(name: "since", value: since))
        }
        components?.queryItems = queryItems
        guard let url = components?.url else { return ([], nil, nil, 0) }

        var request = URLRequest(url: url)
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")

        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return ([], nil, nil, 0)
            }
            let decoded = try JSONDecoder().decode(RemoteHistoryResponse.self, from: data)
            let computedUnread = decoded.unread_count ?? decoded.history.filter { $0.is_unread == true }.count
            return (decoded.history, decoded.active_turn, decoded.last_read_turn_id, computedUnread)
        } catch {
            return ([], nil, nil, 0)
        }
    }

    @discardableResult
    public func markHistoryRead(maxTurnId: Int? = nil) async -> (Bool, Int, Int) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/history/mark-read") else {
            return (false, 0, 0)
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 5.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var payload: [String: Any] = ["channel": "ios"]
        if let maxId = maxTurnId {
            payload["max_turn_id"] = maxId
        }
        request.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200,
                  let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  (root["status"] as? String) == "ok" else {
                return (false, 0, 0)
            }
            let cursor = (root["last_read_turn_id"] as? NSNumber)?.intValue ?? 0
            let remaining = (root["unread_count"] as? NSNumber)?.intValue ?? 0
            return (true, cursor, remaining)
        } catch {
            return (false, 0, 0)
        }
    }

    public struct TrackedTaskItem: Codable, Identifiable, Equatable {
        public let task_id: String
        public let pid: Int?
        public let name: String
        public let script: String?
        public let status: String
        public let category: String?
        public let progress: Double?
        public let last_stage: String?
        public let last_heartbeat_at: String?
        public let started_at: String?
        public let finished_at: String?
        public let ttl_minutes: Int?
        public let exit_code: Int?
        public let summary: String?
        public let browser_session: BrowserSessionInfo?
        public var id: String { task_id }

        public var normalizedCategory: String {
            let raw = (category ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if ["daemon", "monitor", "worker", "ci"].contains(raw) {
                return raw
            }
            let combined = "\(name) \(script ?? "")".lowercased()
            if combined.contains("ci ") || combined.contains("gh run") || combined.contains("reload") || combined.contains("build") {
                return "ci"
            }
            if combined.contains("watchdog") || combined.contains("patrol") || combined.contains("守護") {
                return "daemon"
            }
            if combined.contains("monitor") || combined.contains("tracker") || combined.contains("dispatcher") || combined.contains("巡檢") || combined.contains("監控") {
                return "monitor"
            }
            if ttl_minutes == 0 {
                return "daemon"
            }
            return "worker"
        }
    }

    public struct TrackedTasksResponse: Codable {
        public let running: [TrackedTaskItem]
        public let failed: [TrackedTaskItem]
        public let completed: [TrackedTaskItem]

        private enum CodingKeys: String, CodingKey {
            case running, failed, completed
        }

        public init(running: [TrackedTaskItem], failed: [TrackedTaskItem], completed: [TrackedTaskItem] = []) {
            self.running = running
            self.failed = failed
            self.completed = completed
        }

        public init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            self.running = (try? container.decode([TrackedTaskItem].self, forKey: .running)) ?? []
            self.failed = (try? container.decode([TrackedTaskItem].self, forKey: .failed)) ?? []
            self.completed = (try? container.decode([TrackedTaskItem].self, forKey: .completed)) ?? []
        }
    }
    public struct TaskLogEntry: Codable, Identifiable, Equatable {
        public let ts: String
        public let level: String
        public let stage: String
        public let msg: String
        public let progress: Double?
        public let heartbeat: Bool?
        public let is_json: Bool?
        public let items: [String]?
        public let details: String?
        public let raw: String?

        public var id: String {
            let itemSig = items?.joined(separator: ";") ?? ""
            return "\(ts)|\(level)|\(stage)|\(msg)|\(itemSig)|\(details ?? "")|\(raw ?? "")"
        }

        private enum CodingKeys: String, CodingKey {
            case ts, level, stage, msg, progress, heartbeat, is_json, items, details, raw
        }

        private struct AnyCodableValue: Decodable {
            let text: String

            init(from decoder: Decoder) throws {
                let container = try decoder.singleValueContainer()
                if let s = try? container.decode(String.self) {
                    self.text = s
                } else if let i = try? container.decode(Int.self) {
                    self.text = String(i)
                } else if let d = try? container.decode(Double.self) {
                    self.text = String(d)
                } else if let b = try? container.decode(Bool.self) {
                    self.text = b ? "true" : "false"
                } else if let dict = try? container.decode([String: AnyCodableValue].self) {
                    let title = dict["title"]?.text ?? dict["name"]?.text ?? dict["label"]?.text ?? ""
                    let option = dict["option"]?.text ?? dict["spec"]?.text ?? ""
                    let price = dict["sale_price"]?.text ?? dict["price"]?.text ?? ""
                    if !title.isEmpty {
                        var parts = [title]
                        if !option.isEmpty { parts.append("(\(option))") }
                        if !price.isEmpty { parts.append("-> $\(price)") }
                        self.text = parts.joined(separator: " ")
                    } else {
                        let pairs = dict.keys.sorted().compactMap { k -> String? in
                            guard let v = dict[k]?.text, !v.isEmpty else { return nil }
                            return "\(k): \(v)"
                        }
                        self.text = pairs.joined(separator: " · ")
                    }
                } else if let arr = try? container.decode([AnyCodableValue].self) {
                    self.text = arr.map(\.text).joined(separator: ", ")
                } else {
                    self.text = ""
                }
            }
        }

        public init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            self.ts = (try? container.decode(String.self, forKey: .ts)) ?? ""
            self.level = (try? container.decode(String.self, forKey: .level)) ?? "INFO"
            self.stage = (try? container.decode(String.self, forKey: .stage)) ?? ""
            self.msg = (try? container.decode(String.self, forKey: .msg)) ?? ""
            self.progress = try? container.decodeIfPresent(Double.self, forKey: .progress)
            self.heartbeat = try? container.decodeIfPresent(Bool.self, forKey: .heartbeat)
            self.is_json = try? container.decodeIfPresent(Bool.self, forKey: .is_json)
            self.raw = try? container.decodeIfPresent(String.self, forKey: .raw)

            if let strItems = try? container.decodeIfPresent([String].self, forKey: .items) {
                let cleaned = strItems.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
                self.items = cleaned.isEmpty ? nil : cleaned
            } else if let anyItems = try? container.decodeIfPresent([AnyCodableValue].self, forKey: .items) {
                let cleaned = anyItems.map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
                self.items = cleaned.isEmpty ? nil : cleaned
            } else if let singleStr = try? container.decodeIfPresent(String.self, forKey: .items),
                      !singleStr.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                self.items = [singleStr.trimmingCharacters(in: .whitespacesAndNewlines)]
            } else {
                self.items = nil
            }

            if let detailStr = try? container.decodeIfPresent(String.self, forKey: .details) {
                let trimmed = detailStr.trimmingCharacters(in: .whitespacesAndNewlines)
                self.details = trimmed.isEmpty ? nil : trimmed
            } else if let anyDetail = try? container.decodeIfPresent(AnyCodableValue.self, forKey: .details) {
                let trimmed = anyDetail.text.trimmingCharacters(in: .whitespacesAndNewlines)
                self.details = trimmed.isEmpty ? nil : trimmed
            } else {
                self.details = nil
            }
        }
    }

    public struct TaskLogResponse: Codable {
        public let task_id: String
        public let file_size_bytes: Int
        public let total_lines: Int
        public let tail_lines: Int
        public let truncated: Bool
        public let is_jsonl: Bool?
        public let entries: [TaskLogEntry]?
        public let content: String
    }

    public func fetchTrackedTasks(categories: [String]? = nil, completedDays: Int = 7) async -> TrackedTasksResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var components = URLComponents(string: "\(cleanBase)/api/tasks/tracked")
        var queryItems: [URLQueryItem] = [URLQueryItem(name: "completed_days", value: String(completedDays))]
        if let categories = categories {
            queryItems.append(URLQueryItem(name: "categories", value: categories.joined(separator: ",")))
        }
        components?.queryItems = queryItems
        guard let url = components?.url else { return nil }
        var request = URLRequest(url: url)
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(TrackedTasksResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func fetchTaskLog(taskId: String, tail: Int = 200) async -> TaskLogResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(cleanBase)/api/tasks/\(encoded)/log?tail=\(tail)") else {
            return nil
        }
        var request = URLRequest(url: url)
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(TaskLogResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func killTrackedTask(taskId: String) async -> Bool {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(cleanBase)/api/tasks/\(encoded)/kill") else {
            return false
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (_, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse else { return false }
            return (200...299).contains(httpResp.statusCode)
        } catch {
            return false
        }
    }

    public func deleteFailedTask(taskId: String) async -> Bool {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(cleanBase)/api/tasks/failed/\(encoded)") else {
            return false
        }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse,
                  (200...299).contains(httpResp.statusCode) else {
                return false
            }
            if let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let ok = root["ok"] as? Bool {
                return ok
            }
            return true
        } catch {
            return false
        }
    }

    public func clearFailedTasks() async -> Bool {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/tasks/failed") else {
            return false
        }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse,
                  (200...299).contains(httpResp.statusCode) else {
                return false
            }
            if let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let ok = root["ok"] as? Bool {
                return ok
            }
            return true
        } catch {
            return false
        }
    }
    public func fetchHistoryImageData(filename: String) async -> Data? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let encoded = filename.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(cleanBase)/api/history/images/\(encoded)") else {
            return nil
        }
        var request = URLRequest(url: url)
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200, !data.isEmpty else {
                return nil
            }
            return data
        } catch {
            return nil
        }
    }

    public func fetchBrainOptions() async -> BrainCatalogResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/brain/options") else { return nil }
        var request = URLRequest(url: url)
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BrainCatalogResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func fetchVoiceVocabulary() async -> [String]? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/voice/vocabulary") else { return nil }
        var request = URLRequest(url: url)
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            let decoded = try JSONDecoder().decode(VoiceVocabularyResponse.self, from: data)
            return decoded.vocabulary.isEmpty ? nil : decoded.vocabulary
        } catch {
            return nil
        }
    }

    public func selectBrainEngine(engine: String, model: String? = nil) async -> BrainCatalogResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/brain/select") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 5.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var body: [String: Any] = ["engine": engine]
        if let model = model, !model.isEmpty {
            body["model"] = model
        }
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BrainCatalogResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func triggerSafeReload() async -> (Bool, String) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/system/safe-reload") else {
            return (false, "無效網址")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 10.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return (false, "排程失敗，請確認連線狀態")
            }
            if let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let msg = root["message"] as? String {
                return (true, msg)
            }
            return (true, "已排程安全重載，約 10~15 秒完成")
        } catch {
            return (false, "連線異常：\(error.localizedDescription)")
        }
    }

    public func searchHistory(query: String, role: String = "all", limit: Int = 50) async -> [HistorySearchHit] {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return [] }
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var comps = URLComponents(string: "\(cleanBase)/api/history/search")
        comps?.queryItems = [
            URLQueryItem(name: "q", value: trimmed),
            URLQueryItem(name: "role", value: role),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        guard let url = comps?.url else { return [] }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 10.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return []
            }
            let decoded = try JSONDecoder().decode(HistorySearchResponse.self, from: data)
            return decoded.results
        } catch {
            return []
        }
    }

    /// 回報 iOS App 前景/背景狀態：切回前景時後端會自動回收未讀的唯一 HA 重要通知
    public func reportAppState(active: Bool) async {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/app/state") else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 4.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["active": active])
        _ = try? await session.data(for: request)
    }

    /// 取得目前線上的 Herdr Agent 清單（供輸入框 @ 選單使用）
    public func fetchHerdrAgents() async -> [HerdrAgentInfo] {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/herdr/agents") else { return [] }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return []
            }
            let decoded = try JSONDecoder().decode(HerdrAgentsResponse.self, from: data)
            return decoded.agents
        } catch {
            return []
        }
    }

    /// 零 Token 即時讀取指定 Herdr Agent/窗格最新終端可視輸出、累計耗時與結構化工具軌跡
    public func fetchHerdrAgentTerminal(agent: String, lines: Int = 140) async -> HerdrAgentTerminalResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let encodedAgent = agent.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? agent
        guard let url = URL(string: "\(cleanBase)/api/herdr/agents/\(encodedAgent)/terminal?lines=\(lines)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(HerdrAgentTerminalResponse.self, from: data)
        } catch {
            return nil
        }
    }

    /// 取得本機 Workspace 常用專案目錄（供輸入框 @ 選單直接開啟全新 OMP 子代理派工）
    public func fetchHerdrProjects() async -> [HerdrProjectInfo] {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/herdr/projects") else { return [] }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return []
            }
            let decoded = try JSONDecoder().decode(HerdrProjectsResponse.self, from: data)
            return decoded.projects
        } catch {
            return []
        }
    }

    /// 於指定專案目錄原子化開啟全新 Herdr OMP 子代理並立即派發任務
    public func spawnHerdrDispatch(
        cwd: String,
        prompt: String,
        kind: String = "omp"
    ) async -> (Bool, String?, [PendingActionItem], [PendingActionItem], String?) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/herdr/spawn-dispatch") else {
            return (false, nil, [], [], "無效的伺服器網址")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 75.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        let bodyObj: [String: Any] = [
            "cwd": cwd,
            "prompt": prompt,
            "kind": kind,
        ]
        request.httpBody = try? JSONSerialization.data(withJSONObject: bodyObj)
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse else {
                return (false, nil, [], [], "無回應")
            }
            if httpResp.statusCode != 200 {
                let errText = String(data: data, encoding: .utf8) ?? "HTTP \(httpResp.statusCode)"
                return (false, nil, [], [], errText)
            }
            let decoded = try JSONDecoder().decode(HerdrSpawnDispatchResponse.self, from: data)
            return (true, decoded.agent, decoded.actions ?? [], decoded.history ?? [], nil)
        } catch {
            return (false, nil, [], [], error.localizedDescription)
        }
    }
    public func fetchPendingActionsPayload() async -> (actions: [PendingActionItem], history: [PendingActionItem]) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/actions/pending") else { return ([], []) }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return ([], [])
            }
            let decoded = try JSONDecoder().decode(PendingActionsResponse.self, from: data)
            return (decoded.actions, decoded.history ?? [])
        } catch {
            return ([], [])
        }
    }

    /// 取得目前等待主人決策或執行中的待辦佇列（Action Queue）
    public func fetchPendingActions() async -> [PendingActionItem] {
        let payload = await fetchPendingActionsPayload()
        return payload.actions
    }

    /// 查詢單筆 Herdr 派工任務詳情（支援完整 act_<ts>_<6hex> 或末 6 碼短碼）
    public func fetchPendingAction(id: String) async -> PendingActionItem? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let encodedId = id.trimmingCharacters(in: .whitespacesAndNewlines).addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id
        guard !encodedId.isEmpty, let url = URL(string: "\(cleanBase)/api/actions/pending/\(encodedId)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            let decoded = try JSONDecoder().decode(PendingActionDetailResponse.self, from: data)
            return decoded.action
        } catch {
            return nil
        }
    }

    /// 取得目前正在工作中的 agy 子代理清單（已結束者不回傳）
    public func fetchActiveSubagents() async -> [ActiveSubagentItem] {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/subagents/active") else { return [] }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return []
            }
            let decoded = try JSONDecoder().decode(ActiveSubagentsResponse.self, from: data)
            return decoded.subagents
        } catch {
            return []
        }
    }

    /// 取得指定 agy 子代理的最新終端機／工具執行 Log
    public func fetchSubagentLogs(conversationId: String, tail: Int = 40) async -> SubagentLogsResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let encodedId = conversationId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? conversationId
        guard let url = URL(string: "\(cleanBase)/api/subagents/\(encodedId)/logs?tail=\(tail)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(SubagentLogsResponse.self, from: data)
        } catch {
            return nil
        }
    }

    /// 回覆決策、原視窗續派修改（action: "followup"）或結案歸檔（dismiss: true）
    public func resolvePendingAction(
        id: String,
        answer: String,
        dismiss: Bool = false,
        action: String? = nil
    ) async -> (Bool, [PendingActionItem], [PendingActionItem], String?) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/actions/pending/\(id)/resolve") else {
            return (false, [], [], nil)
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 20.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var bodyObj: [String: Any] = ["answer": answer, "dismiss": dismiss]
        if let action = action {
            bodyObj["action"] = action
        }
        request.httpBody = try? JSONSerialization.data(withJSONObject: bodyObj)
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return (false, [], [], nil)
            }
            let decoded = try JSONDecoder().decode(PendingActionsResponse.self, from: data)
            return (true, decoded.actions, decoded.history ?? [], decoded.dispatched_to)
        } catch {
            return (false, [], [], nil)
        }
    }

    // MARK: - App 版本檢查 (GitHub SideStore Repo)

    public struct AppUpdateInfo: Equatable {
        public let version: String
        public let buildVersion: Int
        public let releaseNotes: String
        public let downloadURL: String
    }

    private struct SideStoreRepoPayload: Decodable {
        struct AppEntry: Decodable {
            struct VersionEntry: Decodable {
                let version: String
                let buildVersion: String
                let localizedDescription: String?
                let downloadURL: String?
            }
            let bundleIdentifier: String?
            let versions: [VersionEntry]
        }
        let apps: [AppEntry]
    }

    /// 從公開 GitHub 軟體源檢查是否有較新的 Build 版本
    public func checkForAppUpdate(
        repoURLString: String = "https://raw.githubusercontent.com/ricky155030/personal-assistant/main/ios/apps.json"
    ) async -> AppUpdateInfo? {
        guard let url = URL(string: "\(repoURLString)?t=\(Int(Date().timeIntervalSince1970))") else {
            return nil
        }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8.0)
        request.httpMethod = "GET"
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            let payload = try JSONDecoder().decode(SideStoreRepoPayload.self, from: data)
            let bundleId = Bundle.main.bundleIdentifier ?? "com.hungwei.MacMiniAssistant"
            let targetApp = payload.apps.first(where: { $0.bundleIdentifier == bundleId }) ?? payload.apps.first
            guard let latest = targetApp?.versions.first,
                  let remoteBuild = Int(latest.buildVersion) else {
                return nil
            }
            let localBuildStr = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "0"
            let localBuild = Int(localBuildStr) ?? 0
            guard remoteBuild > localBuild else {
                return nil
            }
            return AppUpdateInfo(
                version: latest.version,
                buildVersion: remoteBuild,
                releaseNotes: latest.localizedDescription ?? "",
                downloadURL: latest.downloadURL ?? ""
            )
        } catch {
            return nil
        }
    }

    /// 取得助理曾正式交付的產物清單
    public func fetchArtifacts() async -> [ArtifactItem] {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/artifacts") else { return [] }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return []
            }
            let decoded = try JSONDecoder().decode(ArtifactsResponse.self, from: data)
            return decoded.artifacts
        } catch {
            return []
        }
    }

    /// 從 App 產物清單軟移除（不刪除伺服器原檔）
    public func removeArtifact(id: String) async -> [ArtifactItem]? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/artifacts/\(id)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            let decoded = try JSONDecoder().decode(ArtifactsResponse.self, from: data)
            return decoded.artifacts
        } catch {
            return nil
        }
    }

    // MARK: - 對話待辦提案池 (Backlog)

    public func fetchBacklog(status: String = "pending", sortBy: String = "updated_at") async -> BacklogListResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var components = URLComponents(string: "\(cleanBase)/api/backlog")
        components?.queryItems = [
            URLQueryItem(name: "status", value: status),
            URLQueryItem(name: "sort_by", value: sortBy),
        ]
        guard let url = components?.url else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BacklogListResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func createBacklogItem(
        title: String,
        project: String = "general",
        context: String = "",
        sourceQuery: String = ""
    ) async -> BacklogMutationResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 8.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        let payload: [String: String] = [
            "title": title,
            "project": project,
            "context": context,
            "source_query": sourceQuery
        ]
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BacklogMutationResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func updateBacklogStatus(id: String, status: String) async -> BacklogMutationResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog/\(id)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "PATCH"
        request.timeoutInterval = 8.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: ["status": status])
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BacklogMutationResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func deleteBacklogItem(id: String) async -> BacklogMutationResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog/\(id)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BacklogMutationResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func dispatchBacklogItem(id: String) async -> BacklogDispatchResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog/\(id)/dispatch") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BacklogDispatchResponse.self, from: data)
        } catch {
            return nil
        }
    }

    public func fetchAutoDispatchConfig() async -> AutoDispatchConfig? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog/auto-dispatch") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            let decoded = try JSONDecoder().decode(AutoDispatchConfigResponse.self, from: data)
            return decoded.config
        } catch {
            return nil
        }
    }

    public func updateAutoDispatchConfig(
        enabled: Bool? = nil,
        engine: String? = nil,
        model: String? = nil,
        roleProfiles: [String: RoleProfileItem]? = nil,
        min5hPct: Double? = nil,
        min7dPct: Double? = nil,
        idleMinutes: Int? = nil,
        cooldownMinutes: Int? = nil,
        maxFailures: Int? = nil
    ) async -> AutoDispatchConfig? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog/auto-dispatch") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "PATCH"
        request.timeoutInterval = 8.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var payload: [String: Any] = [:]
        if let enabled { payload["enabled"] = enabled }
        if let engine { payload["engine"] = engine }
        if let model { payload["model"] = model }
        if let roleProfiles {
            var encodedProfiles: [String: [String: String]] = [:]
            for (roleKey, item) in roleProfiles {
                encodedProfiles[roleKey] = [
                    "engine": item.engine,
                    "model": item.model,
                    "thinking": item.thinking
                ]
            }
            payload["role_profiles"] = encodedProfiles
        }
        if let min5hPct { payload["min_5h_pct"] = min5hPct }
        if let min7dPct { payload["min_7d_pct"] = min7dPct }
        if let idleMinutes { payload["idle_minutes"] = idleMinutes }
        if let cooldownMinutes { payload["cooldown_minutes"] = cooldownMinutes }
        if let maxFailures { payload["max_failures"] = maxFailures }
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            let decoded = try JSONDecoder().decode(AutoDispatchConfigResponse.self, from: data)
            return decoded.config
        } catch {
            return nil
        }
    }

    public func toggleBacklogItemPin(id: String, pinned: Bool? = nil) async -> BacklogMutationResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/backlog/\(id)/pin") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "PATCH"
        request.timeoutInterval = 8.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var payload: [String: Any] = [:]
        if let pinned { payload["pinned"] = pinned }
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(BacklogMutationResponse.self, from: data)
        } catch {
            return nil
        }
    }

    // MARK: - 對話佇列查詢與管理 (/api/voice-chat/queue)

    public func fetchVoiceChatQueue() async -> ConversationQueueSnapshot? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/voice-chat/queue") else { return nil }
        var request = URLRequest(url: url)
        request.timeoutInterval = 4.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try JSONDecoder().decode(ConversationQueueSnapshot.self, from: data)
        } catch {
            return nil
        }
    }

    public func cancelQueueTurn(turnId: String) async -> Bool {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let encodedId = turnId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? turnId
        guard let url = URL(string: "\(cleanBase)/api/voice-chat/queue/\(encodedId)") else { return false }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (_, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse else { return false }
            return (200...299).contains(httpResp.statusCode)
        } catch {
            return false
        }
    }

    public func clearPendingQueue() async -> Bool {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/voice-chat/queue") else { return false }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 5.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (_, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse else { return false }
            return (200...299).contains(httpResp.statusCode)
        } catch {
            return false
        }
    }
    // MARK: - 雙向瀏覽器中繼站 (Browser Relay Screencast & Remote Control)

    public func fetchAuthenticatedImageData(pathOrURL: String) async -> Data? {
        let trimmed = pathOrURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let targetURL: URL?
        if trimmed.hasPrefix("http://") || trimmed.hasPrefix("https://") {
            targetURL = URL(string: trimmed)
        } else {
            let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            let normalizedPath = trimmed.hasPrefix("/") ? trimmed : "/\(trimmed)"
            targetURL = URL(string: "\(cleanBase)\(normalizedPath)")
        }
        guard let url = targetURL else { return nil }
        var request = URLRequest(url: url)
        request.timeoutInterval = 8.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200, !data.isEmpty else {
                return nil
            }
            return data
        } catch {
            return nil
        }
    }

    public func fetchBrowserSessions(includeThumbnails: Bool = true) async -> [BrowserSessionInfo] {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard var components = URLComponents(string: "\(cleanBase)/api/browser/sessions") else { return [] }
        components.queryItems = [
            URLQueryItem(name: "include_thumbnails", value: includeThumbnails ? "true" : "false")
        ]
        guard let url = components.url else { return [] }
        var request = URLRequest(url: url)
        request.timeoutInterval = 6.0
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return []
            }
            struct SessionsResponse: Codable {
                let sessions: [BrowserSessionInfo]
            }
            return (try? JSONDecoder().decode(SessionsResponse.self, from: data).sessions) ?? []
        } catch {
            return []
        }
    }

    public func fetchBrowserScreencastFrame(
        sessionId: String,
        quality: Int = 60,
        maxWidth: Int = 1024,
        maxHeight: Int = 2400
    ) async -> BrowserScreencastFrame? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard var components = URLComponents(string: "\(cleanBase)/api/browser/screencast/frame") else { return nil }
        components.queryItems = [
            URLQueryItem(name: "session_id", value: sessionId),
            URLQueryItem(name: "quality", value: String(quality)),
            URLQueryItem(name: "max_width", value: String(maxWidth)),
            URLQueryItem(name: "max_height", value: String(maxHeight)),
        ]
        guard let url = components.url else { return nil }
        var request = URLRequest(url: url)
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else {
                return nil
            }
            return try? JSONDecoder().decode(BrowserScreencastFrame.self, from: data)
        } catch {
            return nil
        }
    }

    public func stopBrowserScreencast(sessionId: String) async {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/browser/screencast/stop") else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 5.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["session_id": sessionId])
        _ = try? await session.data(for: request)
    }

    @discardableResult
    public func sendBrowserInput(
        sessionId: String,
        kind: String,
        x: Double? = nil,
        y: Double? = nil,
        deltaX: Double = 0,
        deltaY: Double = 0,
        text: String? = nil,
        key: String? = nil,
        holdMs: Int = 50,
        clickCount: Int = 1
    ) async -> BrowserInputDispatchResponse? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/browser/input") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 6.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var payload: [String: Any] = [
            "session_id": sessionId,
            "kind": kind,
            "delta_x": deltaX,
            "delta_y": deltaY,
            "hold_ms": holdMs,
            "click_count": clickCount,
        ]
        if let x { payload["x"] = x }
        if let y { payload["y"] = y }
        if let text { payload["text"] = text }
        if let key { payload["key"] = key }
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, (200...299).contains(httpResp.statusCode) else {
                return nil
            }
            if let decoded = try? JSONDecoder().decode(BrowserInputDispatchResponse.self, from: data) {
                return decoded
            }
            return BrowserInputDispatchResponse(ok: true)
        } catch {
            return nil
        }
    }
    public func closeBrowserSession(sessionId: String) async -> Bool {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/browser/sessions/close") else { return false }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 8.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["session_id": sessionId])
        do {
            let (_, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse else { return false }
            return (200...299).contains(httpResp.statusCode)
        } catch {
            return false
        }
    }

    public func openBrowserSession(url: String = "https://www.google.com") async -> BrowserSessionInfo? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let endpoint = URL(string: "\(cleanBase)/api/browser/sessions/open") else { return nil }
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.timeoutInterval = 25.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["url": url, "background": true])
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, (200...299).contains(httpResp.statusCode) else { return nil }
            struct OpenResp: Codable {
                let ok: Bool
                let session: BrowserSessionInfo?
            }
            return try? JSONDecoder().decode(OpenResp.self, from: data).session
        } catch {
            return nil
        }
    }

    public func navigateBrowserSession(sessionId: String, action: String, url: String? = nil) async -> (ok: Bool, url: String?, title: String?) {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let endpoint = URL(string: "\(cleanBase)/api/browser/navigate") else { return (false, nil, nil) }
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.timeoutInterval = 20.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var payload: [String: Any] = [
            "session_id": sessionId,
            "action": action,
        ]
        if let url { payload["url"] = url }
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, (200...299).contains(httpResp.statusCode) else {
                return (false, nil, nil)
            }
            struct NavResp: Codable {
                let ok: Bool
                let url: String?
                let title: String?
            }
            if let decoded = try? JSONDecoder().decode(NavResp.self, from: data) {
                return (decoded.ok, decoded.url, decoded.title)
            }
            return (true, nil, nil)
        } catch {
            return (false, nil, nil)
        }
    }

    public func pauseBrowserForTakeover(
        sessionId: String,
        reason: String = "iOS 端人工接手操作",
        containerWidth: Double? = nil,
        containerHeight: Double? = nil,
        aspectRatio: Double? = nil
    ) async -> BrowserTakeoverState? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/browser/takeover") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 6.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        var body: [String: Any] = [
            "session_id": sessionId,
            "reason": reason,
        ]
        if let containerWidth, containerWidth > 0 {
            body["container_width"] = containerWidth
        }
        if let containerHeight, containerHeight > 0 {
            body["container_height"] = containerHeight
        }
        if let aspectRatio, aspectRatio > 0 {
            body["aspect_ratio"] = aspectRatio
        }
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else { return nil }
            struct TakeoverResp: Codable {
                let ok: Bool
                let takeover: BrowserTakeoverState
            }
            return try? JSONDecoder().decode(TakeoverResp.self, from: data).takeover
        } catch {
            return nil
        }
    }
    public func resumeBrowserFromTakeover(sessionId: String) async -> BrowserTakeoverState? {
        let cleanBase = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: "\(cleanBase)/api/browser/resume") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 6.0
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(apiKey, forHTTPHeaderField: "X-Agent-Key")
        request.httpBody = try? JSONSerialization.data(withJSONObject: [
            "session_id": sessionId,
        ])
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResp = response as? HTTPURLResponse, httpResp.statusCode == 200 else { return nil }
            struct TakeoverResp: Codable {
                let ok: Bool
                let takeover: BrowserTakeoverState
            }
            return try? JSONDecoder().decode(TakeoverResp.self, from: data).takeover
        } catch {
            return nil
        }
    }
}
