import SwiftUI
import UIKit

/// 統一雙向瀏覽器中繼接手視窗：等比呈現 Chrome Screencast 即時畫面，支援點擊、長按、滑動捲動、文字輸入與一鍵接手暫停／交還助理
struct BrowserRelayTakeoverSheetView: View {
    let initialSession: BrowserSessionInfo
    @ObservedObject var coordinator: VoiceSessionCoordinator
    @Environment(\.dismiss) private var dismiss

    @State private var currentFrame: BrowserScreencastFrame? = nil
    @State private var takeoverState: BrowserTakeoverState? = nil
    @State private var isLoadingFrame: Bool = true
    @State private var isSendingInput: Bool = false
    @State private var isTogglingTakeover: Bool = false
    @State private var textToSend: String = ""
    @State private var showKeyboardBar: Bool = false
    @State private var tapIndicator: CGPoint? = nil
    @State private var statusBanner: String? = nil
    @FocusState private var isTextFieldFocused: Bool

    private let haptic = UIImpactFeedbackGenerator(style: .medium)
    private let softHaptic = UIImpactFeedbackGenerator(style: .light)

    private var isTakenOver: Bool {
        takeoverState?.active ?? initialSession.takeover_active ?? (initialSession.status == "takeover")
    }

    private var displayTitle: String {
        if let t = currentFrame?.title, !t.isEmpty { return t }
        return initialSession.title
    }

    private var displayUrl: String {
        if let u = currentFrame?.url, !u.isEmpty { return u }
        return initialSession.url
    }

    private var aspectRatio: CGFloat {
        let w = CGFloat(max(1, currentFrame?.viewport_width ?? 1280))
        let h = CGFloat(max(1, currentFrame?.viewport_height ?? 800))
        return w / h
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 12) {
                // 1. 分頁資訊與人工接手狀態列
                headerCard

                if let banner = statusBanner {
                    Text(banner)
                        .font(.caption.weight(.medium))
                        .foregroundColor(.cyan)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.cyan.opacity(0.12))
                        .cornerRadius(10)
                }

                // 2. 等比鎖定 Viewport 的即時瀏覽器畫面互動區
                GeometryReader { geo in
                    let fitted = fittedSize(container: geo.size, ratio: aspectRatio)
                    ZStack {
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .fill(Color.white.opacity(0.04))
                            .overlay(
                                RoundedRectangle(cornerRadius: 14, style: .continuous)
                                    .stroke(isTakenOver ? Color.orange.opacity(0.65) : Color.cyan.opacity(0.35), lineWidth: 1.2)
                            )

                        if let b64 = currentFrame?.frame_b64,
                           let imgData = Data(base64Encoded: b64),
                           let uiImage = UIImage(data: imgData) {
                            Image(uiImage: uiImage)
                                .resizable()
                                .aspectRatio(aspectRatio, contentMode: .fit)
                                .frame(width: fitted.width, height: fitted.height)
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                                .overlay(
                                    GeometryReader { imgGeo in
                                        Color.clear
                                            .contentShape(Rectangle())
                                            .gesture(
                                                SpatialTapGesture()
                                                    .onEnded { value in
                                                        let rx = clamp01(value.location.x / max(1, imgGeo.size.width))
                                                        let ry = clamp01(value.location.y / max(1, imgGeo.size.height))
                                                        showTapFeedback(at: value.location)
                                                        Task { await sendTap(rx: rx, ry: ry, kind: "click") }
                                                    }
                                            )
                                            .simultaneousGesture(
                                                LongPressGesture(minimumDuration: 0.55)
                                                    .sequenced(before: DragGesture(minimumDistance: 0))
                                                    .onEnded { value in
                                                        if case .second(true, let drag?) = value {
                                                            let rx = clamp01(drag.location.x / max(1, imgGeo.size.width))
                                                            let ry = clamp01(drag.location.y / max(1, imgGeo.size.height))
                                                            showTapFeedback(at: drag.location)
                                                            Task { await sendTap(rx: rx, ry: ry, kind: "long_press") }
                                                        }
                                                    }
                                            )
                                            .simultaneousGesture(
                                                DragGesture(minimumDistance: 24)
                                                    .onEnded { value in
                                                        let rx = clamp01(value.startLocation.x / max(1, imgGeo.size.width))
                                                        let ry = clamp01(value.startLocation.y / max(1, imgGeo.size.height))
                                                        let dx = -Double(value.translation.width) * 1.4
                                                        let dy = -Double(value.translation.height) * 1.4
                                                        Task { await sendScroll(rx: rx, ry: ry, deltaX: dx, deltaY: dy) }
                                                    }
                                            )
                                            .overlay(alignment: .topLeading) {
                                                if let pt = tapIndicator {
                                                    Circle()
                                                        .stroke(Color.orange, lineWidth: 2.5)
                                                        .background(Circle().fill(Color.orange.opacity(0.25)))
                                                        .frame(width: 28, height: 28)
                                                        .position(pt)
                                                        .allowsHitTesting(false)
                                                }
                                            }
                                    }
                                )
                        } else if isLoadingFrame {
                            VStack(spacing: 10) {
                                ProgressView()
                                    .tint(.cyan)
                                Text("正在連線 Chrome Screencast 畫面...")
                                    .font(.caption)
                                    .foregroundColor(.secondary)
                            }
                        } else {
                            VStack(spacing: 8) {
                                Image(systemName: "safari")
                                    .font(.system(size: 28))
                                    .foregroundColor(.secondary)
                                Text("目前無法取得即時畫面，請點擊右上重整")
                                    .font(.caption)
                                    .foregroundColor(.secondary)
                            }
                        }

                        if isSendingInput {
                            VStack {
                                Spacer()
                                HStack(spacing: 6) {
                                    ProgressView().controlSize(.mini).tint(.white)
                                    Text("正在同步操作至 Mac mini Chrome...")
                                        .font(.caption2.weight(.semibold))
                                }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                .background(.ultraThinMaterial)
                                .clipShape(Capsule())
                                .padding(.bottom, 10)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }

                // 3. 文字與常用按鍵輸入列
                if showKeyboardBar {
                    VStack(spacing: 8) {
                        HStack(spacing: 8) {
                            TextField("輸入要送入網頁的文字...", text: $textToSend)
                                .textFieldStyle(.roundedBorder)
                                .focused($isTextFieldFocused)
                                .submitLabel(.send)
                                .onSubmit {
                                    Task { await submitText() }
                                }

                            Button("送出") {
                                Task { await submitText() }
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.cyan)
                            .disabled(textToSend.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isSendingInput)
                        }

                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach([("Enter", "Enter"), ("Tab", "Tab"), ("Backspace", "退格"), ("Escape", "ESC"), ("ArrowDown", "↓"), ("ArrowUp", "↑")], id: \.0) { keyCode, label in
                                    Button(label) {
                                        Task { await sendKey(keyCode) }
                                    }
                                    .font(.caption.weight(.semibold))
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 6)
                                    .background(Color.white.opacity(0.08))
                                    .cornerRadius(8)
                                }
                            }
                        }
                    }
                    .padding(10)
                    .background(Color.white.opacity(0.05))
                    .cornerRadius(12)
                }

                // 4. 底部操作與人機交接控制列
                bottomControlBar
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .navigationTitle("瀏覽器即時控制")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        Task { await refreshFrame() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("關閉") {
                        dismiss()
                    }
                    .bold()
                }
            }
            .task {
                await refreshFrame()
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 1_200_000_000)
                    if !isSendingInput {
                        await refreshFrame(silent: true)
                    }
                }
            }
            .onDisappear {
                let sid = initialSession.session_id
                Task {
                    await coordinator.apiClient.stopBrowserScreencast(sessionId: sid)
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    private var headerCard: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Text(initialSession.displayInstanceBadge)
                    .font(.caption2.weight(.bold))
                    .foregroundColor(initialSession.port == 9227 ? .orange : .cyan)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2.5)
                    .background((initialSession.port == 9227 ? Color.orange : Color.cyan).opacity(0.16))
                    .clipShape(Capsule())

                Text(isTakenOver ? "人工接手中（背景腳本已暫停）" : "助理即時畫面同步")
                    .font(.caption2.weight(.semibold))
                    .foregroundColor(isTakenOver ? .orange : .green)

                Spacer()
            }

            Text(displayTitle)
                .font(.subheadline.weight(.semibold))
                .foregroundColor(.primary)
                .lineLimit(1)

            Text(displayUrl)
                .font(.caption2.monospaced())
                .foregroundColor(.secondary)
                .lineLimit(1)
        }
        .padding(10)
        .background(Color.white.opacity(0.05))
        .cornerRadius(12)
    }

    private var bottomControlBar: some View {
        HStack(spacing: 10) {
            Button {
                softHaptic.impactOccurred()
                withAnimation(.easeInOut(duration: 0.2)) {
                    showKeyboardBar.toggle()
                }
                if showKeyboardBar {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                        isTextFieldFocused = true
                    }
                }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "keyboard")
                    Text("鍵盤")
                }
                .font(.footnote.weight(.semibold))
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .background(showKeyboardBar ? Color.cyan.opacity(0.24) : Color.white.opacity(0.08))
                .foregroundColor(showKeyboardBar ? .cyan : .primary)
                .cornerRadius(10)
            }
            .buttonStyle(.plain)

            Button {
                haptic.impactOccurred()
                Task { await toggleTakeover() }
            } label: {
                HStack(spacing: 6) {
                    if isTogglingTakeover {
                        ProgressView().controlSize(.mini).tint(.white)
                    } else {
                        Image(systemName: isTakenOver ? "play.fill" : "hand.raised.fill")
                    }
                    Text(isTakenOver ? "完成操作，交還助理" : "接手操作（暫停背景腳本）")
                        .lineLimit(1)
                }
                .font(.footnote.weight(.bold))
                .frame(maxWidth: .infinity)
                .padding(.vertical, 10)
                .background(isTakenOver ? Color.green : Color.orange)
                .foregroundColor(.black)
                .cornerRadius(10)
            }
            .buttonStyle(.plain)
            .disabled(isTogglingTakeover)
        }
    }

    private func clamp01(_ v: CGFloat) -> Double {
        min(1.0, max(0.0, Double(v)))
    }

    private func fittedSize(container: CGSize, ratio: CGFloat) -> CGSize {
        let maxW = max(1, container.width - 8)
        let maxH = max(1, container.height - 8)
        if maxW / maxH > ratio {
            let h = maxH
            return CGSize(width: h * ratio, height: h)
        } else {
            let w = maxW
            return CGSize(width: w, height: w / ratio)
        }
    }

    private func showTapFeedback(at point: CGPoint) {
        softHaptic.impactOccurred()
        tapIndicator = point
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) {
            tapIndicator = nil
        }
    }

    private func refreshFrame(silent: Bool = false) async {
        if !silent { isLoadingFrame = true }
        if let frame = await coordinator.apiClient.fetchBrowserScreencastFrame(sessionId: initialSession.session_id) {
            currentFrame = frame
            if let tk = frame.takeover {
                takeoverState = tk
            }
        }
        if !silent { isLoadingFrame = false }
    }

    private func sendTap(rx: Double, ry: Double, kind: String) async {
        isSendingInput = true
        defer { isSendingInput = false }
        if !isTakenOver {
            if let st = await coordinator.apiClient.pauseBrowserForTakeover(sessionId: initialSession.session_id) {
                takeoverState = st
            }
        }
        let ok = await coordinator.apiClient.sendBrowserInput(
            sessionId: initialSession.session_id,
            kind: kind,
            x: rx,
            y: ry,
            holdMs: kind == "long_press" ? 650 : 50
        )
        if ok {
            try? await Task.sleep(nanoseconds: 250_000_000)
            await refreshFrame(silent: true)
        }
    }

    private func sendScroll(rx: Double, ry: Double, deltaX: Double, deltaY: Double) async {
        isSendingInput = true
        defer { isSendingInput = false }
        let ok = await coordinator.apiClient.sendBrowserInput(
            sessionId: initialSession.session_id,
            kind: "scroll",
            x: rx,
            y: ry,
            deltaX: deltaX,
            deltaY: deltaY
        )
        if ok {
            try? await Task.sleep(nanoseconds: 250_000_000)
            await refreshFrame(silent: true)
        }
    }

    private func submitText() async {
        let content = textToSend
        guard !content.isEmpty else { return }
        isSendingInput = true
        defer { isSendingInput = false }
        let ok = await coordinator.apiClient.sendBrowserInput(
            sessionId: initialSession.session_id,
            kind: "text",
            text: content
        )
        if ok {
            textToSend = ""
            try? await Task.sleep(nanoseconds: 250_000_000)
            await refreshFrame(silent: true)
        }
    }

    private func sendKey(_ key: String) async {
        isSendingInput = true
        defer { isSendingInput = false }
        let ok = await coordinator.apiClient.sendBrowserInput(
            sessionId: initialSession.session_id,
            kind: "key",
            key: key
        )
        if ok {
            try? await Task.sleep(nanoseconds: 250_000_000)
            await refreshFrame(silent: true)
        }
    }

    private func toggleTakeover() async {
        isTogglingTakeover = true
        defer { isTogglingTakeover = false }
        if isTakenOver {
            if let st = await coordinator.apiClient.resumeBrowserFromTakeover(sessionId: initialSession.session_id) {
                takeoverState = st
                statusBanner = "✅ 已交還控制權，背景自動化腳本恢復執行"
            }
        } else {
            if let st = await coordinator.apiClient.pauseBrowserForTakeover(sessionId: initialSession.session_id) {
                takeoverState = st
                statusBanner = "✋ 已進入人工接手模式，可直接在上方畫面點擊、滑動或輸入"
            }
        }
        await refreshFrame(silent: true)
    }
}

/// 入口一總覽面板：列出互動實例 (9223) 與背景巡檢實例 (9227) 所有有效 http(s) 分頁縮圖與接手入口
struct BrowserSessionsOverviewSheet: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    let onSelectSession: (BrowserSessionInfo) -> Void
    @Environment(\.dismiss) private var dismiss

    @State private var sessions: [BrowserSessionInfo] = []
    @State private var thumbnails: [String: Data] = [:]
    @State private var isLoading: Bool = true

    var body: some View {
        NavigationStack {
            Group {
                if isLoading && sessions.isEmpty {
                    ProgressView("掃描開啟中的瀏覽器分頁...")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if sessions.isEmpty {
                    ContentUnavailableView(
                        "目前無運作中的網頁分頁",
                        systemImage: "safari",
                        description: Text("互動瀏覽器 (9223) 與背景巡檢 (9227) 目前皆無開啟中的 http(s) 網頁。")
                    )
                } else {
                    List {
                        ForEach(sessions) { session in
                            Button {
                                onSelectSession(session)
                            } label: {
                                HStack(spacing: 12) {
                                    thumbnailBox(for: session)
                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack(spacing: 6) {
                                            Text(session.displayInstanceBadge)
                                                .font(.caption2.weight(.bold))
                                                .foregroundColor(session.port == 9227 ? .orange : .cyan)
                                            if session.takeover_active == true {
                                                Text("人工接手中")
                                                    .font(.caption2.weight(.bold))
                                                    .foregroundColor(.orange)
                                            }
                                        }
                                        Text(session.title)
                                            .font(.subheadline.weight(.semibold))
                                            .foregroundColor(.primary)
                                            .lineLimit(1)
                                        Text(session.url)
                                            .font(.caption2.monospaced())
                                            .foregroundColor(.secondary)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                    Image(systemName: "hand.tap.fill")
                                        .foregroundColor(.cyan)
                                }
                                .padding(.vertical, 4)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .listStyle(.insetGrouped)
                    .refreshable { await reload() }
                }
            }
            .navigationTitle("瀏覽器分頁總覽")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button { Task { await reload() } } label: { Image(systemName: "arrow.clockwise") }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }.bold()
                }
            }
            .task { await reload() }
        }
        .preferredColorScheme(.dark)
    }

    @ViewBuilder
    private func thumbnailBox(for session: BrowserSessionInfo) -> some View {
        if let data = thumbnails[session.session_id], let img = UIImage(data: data) {
            Image(uiImage: img)
                .resizable()
                .aspectRatio(contentMode: .fill)
                .frame(width: 72, height: 48)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        } else {
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.white.opacity(0.08))
                .frame(width: 72, height: 48)
                .overlay(Image(systemName: "globe").foregroundColor(.secondary))
        }
    }

    private func reload() async {
        isLoading = true
        let list = await coordinator.apiClient.fetchBrowserSessions(includeThumbnails: true)
        sessions = list
        coordinator.activeBrowserSessions = list
        for s in list {
            if let path = s.preferredThumbnailPath,
               let data = await coordinator.apiClient.fetchAuthenticatedImageData(pathOrURL: path) {
                thumbnails[s.session_id] = data
            }
        }
        isLoading = false
    }
}

/// 入口二：對話氣泡內嵌瀏覽器即時狀態卡片（進行中 / 人工接手中 / 已完成狀態 + JPEG 60% 縮圖預覽 + 一鍵接手）
struct LiveBrowserSessionCard: View {
    let session: BrowserSessionInfo
    let onOpenTakeover: (BrowserSessionInfo) -> Void
    @State private var thumbData: Data? = nil

    private var accentColor: Color {
        if session.takeover_active == true || session.status == "takeover" { return .orange }
        if (session.status ?? "").lowercased() == "completed" { return .green }
        return .cyan
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "safari.fill")
                    .font(.caption.weight(.bold))
                    .foregroundColor(accentColor)
                Text(session.displayInstanceBadge)
                    .font(.caption2.weight(.bold))
                    .foregroundColor(.primary)
                Spacer()
                Text(session.displayStatusLabel)
                    .font(.caption2.weight(.bold))
                    .foregroundColor(accentColor)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2.5)
                    .background(accentColor.opacity(0.16))
                    .clipShape(Capsule())
            }

            if let data = thumbData, let img = UIImage(data: data) {
                Image(uiImage: img)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
                    .frame(maxWidth: .infinity)
                    .frame(height: 132)
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
            }

            VStack(alignment: .leading, spacing: 2) {
                Text(session.title)
                    .font(.footnote.weight(.semibold))
                    .foregroundColor(.primary)
                    .lineLimit(1)
                Text(session.url)
                    .font(.caption2.monospaced())
                    .foregroundColor(.secondary)
                    .lineLimit(1)
            }

            Button {
                onOpenTakeover(session)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "hand.tap.fill")
                    Text("開啟瀏覽器 / 接手操作")
                        .font(.caption.weight(.bold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
                .background(accentColor.opacity(0.22))
                .foregroundColor(accentColor)
                .cornerRadius(9)
            }
            .buttonStyle(.plain)
        }
        .padding(11)
        .background(Color.white.opacity(0.05))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(accentColor.opacity(0.35), lineWidth: 1)
        )
        .cornerRadius(14)
        .task(id: session.preferredThumbnailPath) {
            if let path = session.preferredThumbnailPath,
               let data = await MacMiniAPIClient.shared.fetchAuthenticatedImageData(pathOrURL: path) {
                thumbData = data
            }
        }
    }
}
