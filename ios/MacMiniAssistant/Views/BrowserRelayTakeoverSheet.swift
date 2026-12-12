import SwiftUI
import UIKit

/// 統一雙向瀏覽器中繼檢視與接手視窗：預設唯讀旁觀即時 Chrome Screencast 畫面，顯式點擊接手後啟用點擊、長按、滑動捲動與鍵盤控制，並提供雙指縮放、導覽網址列與分頁管理
struct BrowserRelayTakeoverSheetView: View {
    let initialSession: BrowserSessionInfo
    @ObservedObject var coordinator: VoiceSessionCoordinator
    @Environment(\.dismiss) private var dismiss

    @State private var activeSessionId: String = ""
    @State private var currentFrame: BrowserScreencastFrame? = nil
    @State private var lastFrameUpdatedAt: Date? = nil
    @State private var lastFrameHash: String? = nil
    @State private var lastFrameBackendTimestamp: Double? = nil
    @State private var takeoverState: BrowserTakeoverState? = nil
    @State private var interactiveContainerSize: CGSize = .zero
    @State private var isLoadingFrame: Bool = true
    @State private var isSendingInput: Bool = false
    @State private var isTogglingTakeover: Bool = false
    @State private var isNavigating: Bool = false
    @State private var textToSend: String = ""
    @State private var addressInput: String = ""
    @State private var isEditingAddress: Bool = false
    @State private var showKeyboardBar: Bool = false
    @State private var tapIndicator: CGPoint? = nil
    @State private var statusBanner: String? = nil
    @State private var statusBannerIsError: Bool = false
    @State private var zoomScale: CGFloat = 1.0
    @GestureState private var pinchDelta: CGFloat = 1.0
    @State private var panOffset: CGSize = .zero
    @GestureState private var dragPanDelta: CGSize = .zero

    @FocusState private var isTextFieldFocused: Bool
    @FocusState private var isAddressFieldFocused: Bool

    private let haptic = UIImpactFeedbackGenerator(style: .medium)
    private let softHaptic = UIImpactFeedbackGenerator(style: .light)

    private static let frameTimeFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "HH:mm:ss"
        return formatter
    }()

    private var effectiveSessionId: String {
        let trimmed = activeSessionId.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? initialSession.session_id : trimmed
    }

    private var effectiveZoom: CGFloat {
        min(3.0, max(1.0, zoomScale * pinchDelta))
    }

    private var isTakenOver: Bool {
        takeoverState?.active ?? initialSession.takeover_active ?? (initialSession.status == "takeover")
    }

    private var displayTitle: String {
        if let t = currentFrame?.title.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty {
            return t
        }
        if let tkTitle = takeoverState?.title?.trimmingCharacters(in: .whitespacesAndNewlines), !tkTitle.isEmpty {
            return tkTitle
        }
        let initialTitle = initialSession.title.trimmingCharacters(in: .whitespacesAndNewlines)
        if !initialTitle.isEmpty {
            return initialTitle
        }
        let fallbackUrl = displayUrl.trimmingCharacters(in: .whitespacesAndNewlines)
        if !fallbackUrl.isEmpty {
            return fallbackUrl
        }
        return "載入中..."
    }

    private var displayUrl: String {
        if let u = currentFrame?.url, !u.isEmpty { return u }
        if let tkUrl = takeoverState?.url, !tkUrl.isEmpty { return tkUrl }
        return initialSession.url
    }

    private var aspectRatio: CGFloat {
        if let fw = currentFrame?.viewport_width, let fh = currentFrame?.viewport_height, fw > 0, fh > 0 {
            return CGFloat(fw) / CGFloat(fh)
        }
        if let tw = takeoverState?.viewport_width, let th = takeoverState?.viewport_height, tw > 0, th > 0 {
            return CGFloat(tw) / CGFloat(th)
        }
        return 1280.0 / 800.0
    }
    var body: some View {
        NavigationStack {
            VStack(spacing: 10) {
                // 1. 瀏覽器導覽與可編輯網址列
                headerCard

                // 1.5 畫面最後更新時間與串流存活狀態膠囊（超過 3 秒未更新轉橘色警示）
                if let updatedAt = lastFrameUpdatedAt {
                    frameFreshnessBar(updatedAt: updatedAt)
                }

                if let banner = statusBanner {
                    HStack(spacing: 6) {
                        Image(systemName: statusBannerIsError ? "exclamationmark.triangle.fill" : "info.circle.fill")
                            .font(.caption)
                        Text(banner)
                            .font(.caption.weight(.medium))
                    }
                    .foregroundColor(statusBannerIsError ? .orange : .cyan)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background((statusBannerIsError ? Color.orange : Color.cyan).opacity(0.14))
                    .cornerRadius(10)
                }

                // 2. 等比鎖定 Viewport 的即時瀏覽器畫面互動區（支援 1.0x~3.0x 雙指縮放與精準 0.0~1.0 相對座標）
                GeometryReader { geo in
                    let fitted = fittedSize(container: geo.size, ratio: aspectRatio)
                    let curZoom = effectiveZoom
                    let curOffset = clampedPanOffset(
                        base: CGSize(width: panOffset.width + dragPanDelta.width, height: panOffset.height + dragPanDelta.height),
                        fitted: fitted,
                        scale: curZoom
                    )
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
                                .overlay(
                                    GeometryReader { imgGeo in
                                        Color.clear
                                            .contentShape(Rectangle())
                                            .gesture(
                                                SpatialTapGesture(count: 2)
                                                    .onEnded { _ in
                                                        softHaptic.impactOccurred()
                                                        withAnimation(.spring(response: 0.25, dampingFraction: 0.85)) {
                                                            zoomScale = 1.0
                                                            panOffset = .zero
                                                        }
                                                    }
                                            )
                                            .gesture(
                                                SpatialTapGesture()
                                                    .onEnded { value in
                                                        guard isTakenOver else { return }
                                                        // GeometryReader 內嵌於經過 scaleEffect/offset 的視圖內，value.location 即為未縮放原圖局部座標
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
                                                        guard isTakenOver else { return }
                                                        if case .second(true, let drag?) = value {
                                                            let rx = clamp01(drag.location.x / max(1, imgGeo.size.width))
                                                            let ry = clamp01(drag.location.y / max(1, imgGeo.size.height))
                                                            showTapFeedback(at: drag.location)
                                                            Task { await sendTap(rx: rx, ry: ry, kind: "long_press") }
                                                        }
                                                    }
                                            )
                                            .simultaneousGesture(
                                                DragGesture(minimumDistance: 20)
                                                    .updating($dragPanDelta) { value, state, _ in
                                                        if zoomScale > 1.02 {
                                                            state = value.translation
                                                        }
                                                    }
                                                    .onEnded { value in
                                                        if zoomScale > 1.02 {
                                                            let nextOffset = CGSize(
                                                                width: panOffset.width + value.translation.width,
                                                                height: panOffset.height + value.translation.height
                                                            )
                                                            panOffset = clampedPanOffset(base: nextOffset, fitted: fitted, scale: zoomScale)
                                                        } else if isTakenOver {
                                                            let rx = clamp01(value.startLocation.x / max(1, imgGeo.size.width))
                                                            let ry = clamp01(value.startLocation.y / max(1, imgGeo.size.height))
                                                            let dx = -Double(value.translation.width) * 1.4
                                                            let dy = -Double(value.translation.height) * 1.4
                                                            Task { await sendScroll(rx: rx, ry: ry, deltaX: dx, deltaY: dy) }
                                                        }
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
                                .scaleEffect(curZoom)
                                .offset(curOffset)
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                                .simultaneousGesture(
                                    MagnificationGesture()
                                        .updating($pinchDelta) { value, state, _ in
                                            state = value
                                        }
                                        .onEnded { value in
                                            let nextZoom = min(3.0, max(1.0, zoomScale * value))
                                            withAnimation(.easeOut(duration: 0.15)) {
                                                zoomScale = nextZoom
                                                if nextZoom <= 1.02 {
                                                    zoomScale = 1.0
                                                    panOffset = .zero
                                                } else {
                                                    panOffset = clampedPanOffset(base: panOffset, fitted: fitted, scale: nextZoom)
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
                                Text("目前無法取得即時畫面，請點擊重整按鈕")
                                    .font(.caption)
                                    .foregroundColor(.secondary)
                            }
                        }

                        if curZoom > 1.02 {
                            VStack {
                                HStack {
                                    Spacer()
                                    Button {
                                        softHaptic.impactOccurred()
                                        withAnimation(.spring(response: 0.25, dampingFraction: 0.85)) {
                                            zoomScale = 1.0
                                            panOffset = .zero
                                        }
                                    } label: {
                                        Text(String(format: "%.1fx 還原", curZoom))
                                            .font(.caption2.weight(.bold))
                                            .padding(.horizontal, 9)
                                            .padding(.vertical, 5)
                                            .background(.ultraThinMaterial)
                                            .clipShape(Capsule())
                                    }
                                    .buttonStyle(.plain)
                                    .padding(10)
                                }
                                Spacer()
                            }
                        }

                        if isSendingInput || isNavigating {
                            VStack {
                                Spacer()
                                HStack(spacing: 6) {
                                    ProgressView().controlSize(.mini).tint(.white)
                                    Text(isNavigating ? "正在載入目標網頁..." : "正在同步操作至 Mac mini Chrome...")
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
                    .onAppear {
                        if geo.size.width > 0 && geo.size.height > 0 {
                            interactiveContainerSize = geo.size
                        }
                    }
                    .onChange(of: geo.size) { _, newSize in
                        if newSize.width > 0 && newSize.height > 0 {
                            interactiveContainerSize = newSize
                        }
                    }
                }
                // 3. 文字與常用按鍵輸入列（僅人工接手模式啟用）
                if showKeyboardBar && isTakenOver {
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
            .navigationTitle(displayTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button(role: .destructive) {
                        Task { await closeCurrentTab() }
                    } label: {
                        Label("關閉分頁", systemImage: "xmark.circle.fill")
                            .foregroundColor(.red)
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") {
                        dismiss()
                    }
                    .bold()
                }
            }
            .task {
                activeSessionId = initialSession.session_id
                addressInput = initialSession.url
                // 預設唯讀旁觀模式：不自動呼叫 pauseBrowserForTakeover，避免中斷背景自動化流程
                await refreshFrame()
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 400_000_000)
                    if !isSendingInput && !isNavigating {
                        await refreshFrame(silent: true)
                    }
                }
            }
            .onDisappear {
                let sid = effectiveSessionId
                Task {
                    await coordinator.apiClient.stopBrowserScreencast(sessionId: sid)
                }
            }
        }
        .preferredColorScheme(.dark)
    }
    private var headerCard: some View {
        // 導覽與可編輯網址列：上一頁 / 下一頁 / 重整 / 網址輸入
        HStack(spacing: 6) {
            Button {
                softHaptic.impactOccurred()
                Task { await triggerNavigate(action: "back") }
            } label: {
                Image(systemName: "chevron.left")
                    .font(.caption.weight(.bold))
                    .frame(width: 28, height: 28)
                    .background(Color.white.opacity(0.08))
                    .cornerRadius(7)
            }
            .buttonStyle(.plain)
            .disabled(isNavigating)

            Button {
                softHaptic.impactOccurred()
                Task { await triggerNavigate(action: "forward") }
            } label: {
                Image(systemName: "chevron.right")
                    .font(.caption.weight(.bold))
                    .frame(width: 28, height: 28)
                    .background(Color.white.opacity(0.08))
                    .cornerRadius(7)
            }
            .buttonStyle(.plain)
            .disabled(isNavigating)

            Button {
                softHaptic.impactOccurred()
                Task { await triggerNavigate(action: "reload") }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.caption.weight(.bold))
                    .frame(width: 28, height: 28)
                    .background(Color.white.opacity(0.08))
                    .cornerRadius(7)
            }
            .buttonStyle(.plain)
            .disabled(isNavigating)

            HStack(spacing: 4) {
                TextField("輸入網址或 Google 搜尋關鍵字...", text: $addressInput, onEditingChanged: { editing in
                    isEditingAddress = editing
                })
                .font(.caption2.monospaced())
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled(true)
                .keyboardType(.URL)
                .submitLabel(.go)
                .focused($isAddressFieldFocused)
                .onSubmit {
                    Task { await submitAddressBar() }
                }

                if isEditingAddress && !addressInput.isEmpty {
                    Button {
                        addressInput = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 28)
            .background(Color.black.opacity(0.28))
            .overlay(
                RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .stroke(isAddressFieldFocused ? Color.cyan.opacity(0.7) : Color.white.opacity(0.12), lineWidth: 0.8)
            )
            .cornerRadius(7)
        }
        .padding(10)
        .background(Color.white.opacity(0.05))
        .cornerRadius(12)
    }

    private func frameFreshnessBar(updatedAt: Date) -> some View {
        TimelineView(.periodic(from: .now, by: 1.0)) { context in
            let elapsedInterval = max(0, context.date.timeIntervalSince(updatedAt))
            let elapsedSeconds = Int(elapsedInterval.rounded(.down))
            let isStale = elapsedInterval > 3.0
            let timeText = Self.frameTimeFormatter.string(from: updatedAt)

            HStack {
                Spacer()
                HStack(spacing: 5) {
                    if isStale {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.caption2)
                            .foregroundColor(.orange)
                    } else {
                        Circle()
                            .fill(Color.green)
                            .frame(width: 6, height: 6)
                    }
                    Text("更新於 \(timeText) · \(elapsedSeconds) 秒前")
                        .font(.caption2.monospacedDigit().weight(.semibold))
                        .foregroundColor(isStale ? .orange : .secondary)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(isStale ? Color.orange.opacity(0.18) : Color.white.opacity(0.07))
                .overlay(
                    Capsule()
                        .stroke(isStale ? Color.orange.opacity(0.6) : Color.white.opacity(0.12), lineWidth: 0.8)
                )
                .clipShape(Capsule())
                .accessibilityIdentifier("browserFrameFreshnessPill")
            }
        }
    }

    private var bottomControlBar: some View {
        HStack(spacing: 10) {
            Button {
                guard isTakenOver else { return }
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
                .background(showKeyboardBar && isTakenOver ? Color.cyan.opacity(0.24) : Color.white.opacity(0.08))
                .foregroundColor(showKeyboardBar && isTakenOver ? .cyan : .primary)
                .cornerRadius(10)
            }
            .buttonStyle(.plain)
            .disabled(!isTakenOver)
            .opacity(isTakenOver ? 1.0 : 0.45)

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
        let pad: CGFloat = isTakenOver ? 2 : 8
        let maxW = max(1, container.width - pad)
        let maxH = max(1, container.height - pad)
        if maxW / maxH > ratio {
            let h = maxH
            return CGSize(width: h * ratio, height: h)
        } else {
            let w = maxW
            return CGSize(width: w, height: w / ratio)
        }
    }
    private func clampedPanOffset(base: CGSize, fitted: CGSize, scale: CGFloat) -> CGSize {
        guard scale > 1.01 else { return .zero }
        let maxX = fitted.width * (scale - 1.0) * 0.5
        let maxY = fitted.height * (scale - 1.0) * 0.5
        return CGSize(
            width: min(maxX, max(-maxX, base.width)),
            height: min(maxY, max(-maxY, base.height))
        )
    }

    private func showTapFeedback(at point: CGPoint) {
        softHaptic.impactOccurred()
        tapIndicator = point
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) {
            tapIndicator = nil
        }
    }

    private func showBanner(_ text: String, isError: Bool = false) {
        statusBannerIsError = isError
        statusBanner = text
    }

    private func syncSwitchedSession(newSessionId: String?, newTargetId: String?, port: Int?, url: String?, title: String?) {
        let resolvedSid: String? = {
            if let s = newSessionId, !s.isEmpty { return s }
            if let tid = newTargetId, !tid.isEmpty {
                return "\(port ?? initialSession.port):\(tid)"
            }
            return nil
        }()
        if let sid = resolvedSid, sid != effectiveSessionId {
            activeSessionId = sid
            lastFrameHash = nil
            lastFrameBackendTimestamp = nil
            if !isEditingAddress, let u = url, !u.isEmpty {
                addressInput = u
            }
            if let idx = coordinator.activeBrowserSessions.firstIndex(where: { $0.session_id == initialSession.session_id || $0.session_id == sid }) {
                var updated = coordinator.activeBrowserSessions[idx]
                updated.session_id = sid
                if let tid = newTargetId, !tid.isEmpty { updated.target_id = tid }
                if let u = url, !u.isEmpty { updated.url = u }
                if let t = title, !t.isEmpty { updated.title = t }
                coordinator.activeBrowserSessions[idx] = updated
            }
        }
    }

    private func refreshFrame(silent: Bool = false) async {
        if !silent { isLoadingFrame = true }
        if let frame = await coordinator.apiClient.fetchBrowserScreencastFrame(sessionId: effectiveSessionId) {
            currentFrame = frame
            syncSwitchedSession(
                newSessionId: frame.session_id ?? frame.takeover?.session_id,
                newTargetId: frame.target_id,
                port: frame.port,
                url: frame.url,
                title: frame.title
            )
            if frame.ok, let b64 = frame.frame_b64, !b64.isEmpty {
                let incomingHash = frame.frame_hash
                let incomingTs = frame.frame_updated_at
                let hashChanged: Bool = {
                    guard let h = incomingHash, !h.isEmpty else { return false }
                    return h != lastFrameHash
                }()
                let tsChanged: Bool = {
                    guard let ts = incomingTs, ts > 0 else { return false }
                    guard let prevTs = lastFrameBackendTimestamp else { return true }
                    return abs(ts - prevTs) > 0.0001
                }()
                let hasMetadata = (incomingHash != nil && !(incomingHash?.isEmpty ?? true)) || (incomingTs != nil && (incomingTs ?? 0) > 0)
                if !hasMetadata || hashChanged || tsChanged || lastFrameUpdatedAt == nil {
                    if let h = incomingHash, !h.isEmpty { lastFrameHash = h }
                    if let ts = incomingTs, ts > 0 {
                        lastFrameBackendTimestamp = ts
                        let backendDate = Date(timeIntervalSince1970: ts)
                        lastFrameUpdatedAt = backendDate > Date() ? Date() : backendDate
                    } else {
                        lastFrameUpdatedAt = Date()
                    }
                }
            }
            if !isEditingAddress && !frame.url.isEmpty {
                addressInput = frame.url
            }
            if let tk = frame.takeover {
                takeoverState = tk
                if !tk.active {
                    showKeyboardBar = false
                    isTextFieldFocused = false
                }
            }
        }
        if !silent { isLoadingFrame = false }
    }

    private func sendTap(rx: Double, ry: Double, kind: String) async {
        guard isTakenOver else { return }
        isSendingInput = true
        defer { isSendingInput = false }
        if let resp = await coordinator.apiClient.sendBrowserInput(
            sessionId: effectiveSessionId,
            kind: kind,
            x: rx,
            y: ry,
            holdMs: kind == "long_press" ? 650 : 50
        ), resp.ok {
            let prevSid = effectiveSessionId
            syncSwitchedSession(
                newSessionId: resp.session_id,
                newTargetId: resp.target_id,
                port: resp.port,
                url: resp.url,
                title: resp.title
            )
            if resp.switched_tab == true || effectiveSessionId != prevSid {
                showBanner("已自動切換至新開啟分頁", isError: false)
            } else if statusBannerIsError {
                statusBanner = nil
            }
            try? await Task.sleep(nanoseconds: 50_000_000)
            await refreshFrame(silent: true)
        } else {
            showBanner("點擊操作同步失敗，請確認瀏覽器分頁連線後重試", isError: true)
        }
    }

    private func sendScroll(rx: Double, ry: Double, deltaX: Double, deltaY: Double) async {
        guard isTakenOver else { return }
        isSendingInput = true
        defer { isSendingInput = false }
        if let resp = await coordinator.apiClient.sendBrowserInput(
            sessionId: effectiveSessionId,
            kind: "scroll",
            x: rx,
            y: ry,
            deltaX: deltaX,
            deltaY: deltaY
        ), resp.ok {
            if statusBannerIsError { statusBanner = nil }
            try? await Task.sleep(nanoseconds: 140_000_000)
            await refreshFrame(silent: true)
        } else {
            showBanner("畫面捲動同步失敗，請稍後重試", isError: true)
        }
    }

    private func submitText() async {
        guard isTakenOver else { return }
        let content = textToSend
        guard !content.isEmpty else { return }
        isSendingInput = true
        defer { isSendingInput = false }
        if let resp = await coordinator.apiClient.sendBrowserInput(
            sessionId: effectiveSessionId,
            kind: "text",
            text: content
        ), resp.ok {
            textToSend = ""
            if statusBannerIsError { statusBanner = nil }
            try? await Task.sleep(nanoseconds: 140_000_000)
            await refreshFrame(silent: true)
        } else {
            showBanner("文字送出失敗，請確認網頁輸入框已聚焦", isError: true)
        }
    }

    private func sendKey(_ key: String) async {
        guard isTakenOver else { return }
        isSendingInput = true
        defer { isSendingInput = false }
        if let resp = await coordinator.apiClient.sendBrowserInput(
            sessionId: effectiveSessionId,
            kind: "key",
            key: key
        ), resp.ok {
            if statusBannerIsError { statusBanner = nil }
            try? await Task.sleep(nanoseconds: 140_000_000)
            await refreshFrame(silent: true)
        } else {
            showBanner("按鍵指令送出失敗，請重試", isError: true)
        }
    }

    private func triggerNavigate(action: String, url: String? = nil) async {
        isNavigating = true
        defer { isNavigating = false }
        let res = await coordinator.apiClient.navigateBrowserSession(
            sessionId: effectiveSessionId,
            action: action,
            url: url
        )
        if res.ok {
            if statusBannerIsError { statusBanner = nil }
            if let updatedUrl = res.url, !updatedUrl.isEmpty {
                addressInput = updatedUrl
            }
            await refreshFrame(silent: true)
        } else {
            showBanner("頁面導覽失敗，請確認網址或網路狀態", isError: true)
        }
    }

    private func submitAddressBar() async {
        let raw = addressInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return }
        isAddressFieldFocused = false
        await triggerNavigate(action: "goto", url: raw)
    }

    private func closeCurrentTab() async {
        haptic.impactOccurred()
        let closingSid = effectiveSessionId
        let ok = await coordinator.apiClient.closeBrowserSession(sessionId: closingSid)
        if ok {
            coordinator.activeBrowserSessions.removeAll { $0.session_id == closingSid || $0.session_id == initialSession.session_id }
            dismiss()
        } else {
            showBanner("關閉分頁失敗，請重試", isError: true)
        }
    }

    private func toggleTakeover() async {
        isTogglingTakeover = true
        defer { isTogglingTakeover = false }
        if isTakenOver {
            if let st = await coordinator.apiClient.resumeBrowserFromTakeover(sessionId: effectiveSessionId) {
                takeoverState = st
                showKeyboardBar = false
                isTextFieldFocused = false
                showBanner("✅ 已交還控制權，背景自動化腳本恢復執行", isError: false)
            }
        } else {
            let cw = interactiveContainerSize.width > 0 ? Double(interactiveContainerSize.width) : nil
            let ch = interactiveContainerSize.height > 0 ? Double(interactiveContainerSize.height) : nil
            let ar: Double? = {
                if let w = cw, let h = ch, h > 0 { return w / h }
                return nil
            }()
            if let st = await coordinator.apiClient.pauseBrowserForTakeover(
                sessionId: effectiveSessionId,
                containerWidth: cw,
                containerHeight: ch,
                aspectRatio: ar
            ) {
                takeoverState = st
                syncSwitchedSession(
                    newSessionId: st.session_id,
                    newTargetId: st.target_id ?? st.tab_id,
                    port: st.port,
                    url: st.url,
                    title: st.title
                )
                showBanner("✋ 已進入人工接手模式，可直接在上方畫面點擊、滑動或輸入", isError: false)
            }
        }
        await refreshFrame(silent: true)
    }
}

/// 入口一總覽面板：僅列出互動實例 (9223) 有效 http(s) 分頁，支援按鈕與左滑直接關閉及「＋ 新開分頁」
struct BrowserSessionsOverviewSheet: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    let onSelectSession: (BrowserSessionInfo) -> Void
    @Environment(\.dismiss) private var dismiss

    @State private var sessions: [BrowserSessionInfo] = []
    @State private var thumbnails: [String: Data] = [:]
    @State private var isLoading: Bool = true
    @State private var isOpeningTab: Bool = false
    @State private var actionErrorMessage: String? = nil

    private let haptic = UIImpactFeedbackGenerator(style: .medium)

    var body: some View {
        NavigationStack {
            Group {
                if isLoading && sessions.isEmpty {
                    ProgressView("掃描開啟中的互動瀏覽器分頁...")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if sessions.isEmpty {
                    ContentUnavailableView {
                        Label("目前無開啟中的網頁分頁", systemImage: "safari")
                    } description: {
                        Text("互動瀏覽器 (9223) 目前無开启中的 http(s) 網頁，可點擊下方按鈕立即開啟新分頁。")
                    } actions: {
                        Button {
                            Task { await openNewTabAndEnter() }
                        } label: {
                            Label("新開分頁", systemImage: "plus")
                                .font(.subheadline.weight(.bold))
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.cyan)
                        .disabled(isOpeningTab)
                    }
                } else {
                    List {
                        if let err = actionErrorMessage {
                            Text(err)
                                .font(.caption)
                                .foregroundColor(.orange)
                        }
                        ForEach(sessions) { session in
                            HStack(spacing: 12) {
                                Button {
                                    onSelectSession(session)
                                } label: {
                                    HStack(spacing: 12) {
                                        thumbnailBox(for: session)
                                        VStack(alignment: .leading, spacing: 4) {
                                            HStack(spacing: 6) {
                                                Text(session.displayInstanceBadge)
                                                    .font(.caption2.weight(.bold))
                                                    .foregroundColor(.cyan)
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
                                    }
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)

                                Button {
                                    Task { await closeSessionDirectly(session) }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.title3)
                                        .foregroundColor(.secondary)
                                        .padding(4)
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.vertical, 4)
                            .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                Button(role: .destructive) {
                                    Task { await closeSessionDirectly(session) }
                                } label: {
                                    Label("關閉", systemImage: "trash")
                                }
                            }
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
                    HStack(spacing: 12) {
                        Button { Task { await reload() } } label: {
                            Image(systemName: "arrow.clockwise")
                        }
                        Button {
                            Task { await openNewTabAndEnter() }
                        } label: {
                            if isOpeningTab {
                                ProgressView().controlSize(.mini)
                            } else {
                                Label("新開分頁", systemImage: "plus")
                                    .font(.caption.weight(.bold))
                            }
                        }
                        .disabled(isOpeningTab)
                    }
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

    private func closeSessionDirectly(_ target: BrowserSessionInfo) async {
        haptic.impactOccurred()
        let ok = await coordinator.apiClient.closeBrowserSession(sessionId: target.session_id)
        if ok {
            actionErrorMessage = nil
            sessions.removeAll { $0.session_id == target.session_id }
            coordinator.activeBrowserSessions.removeAll { $0.session_id == target.session_id }
        } else {
            actionErrorMessage = "關閉分頁失敗，請重試"
        }
    }

    private func openNewTabAndEnter() async {
        haptic.impactOccurred()
        isOpeningTab = true
        defer { isOpeningTab = false }
        if let created = await coordinator.apiClient.openBrowserSession(url: "https://www.google.com") {
            actionErrorMessage = nil
            sessions.insert(created, at: 0)
            coordinator.activeBrowserSessions = sessions
            onSelectSession(created)
        } else {
            actionErrorMessage = "開啟新分頁失敗，請確認互動瀏覽器連線"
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
