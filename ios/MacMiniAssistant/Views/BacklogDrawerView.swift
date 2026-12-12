import SwiftUI

/// 對話待辦提案池抽屜：管理對話中衍生之架構優化、技術債與跨專案待辦提案，支援篩選、新增、封存與一鍵派工。
struct BacklogDrawerView: View {
    var onDispatchPrompt: (String, Int) -> Void
    var onDiscussItem: ((BacklogItem) -> Void)? = nil
    var onPendingCountChanged: ((Int) -> Void)? = nil

    @Environment(\.dismiss) private var dismiss
    @State private var filterMode: BacklogFilter = .inbox
    @State private var items: [BacklogItem] = []
    @State private var stageCounts: [String: Int] = [:]
    @State private var isLoading: Bool = true
    @State private var expandedItemId: String? = nil
    @State private var readingSpecItem: BacklogItem? = nil
    @State private var dispatchingId: String? = nil
    @State private var deletingId: String? = nil
    @State private var quickTitle: String = ""
    @State private var isQuickCreating: Bool = false
    @State private var showAddSheet: Bool = false
    @State private var errorMessage: String? = nil
    @State private var autoConfig: AutoDispatchConfig = AutoDispatchConfig()
    @State private var brainCatalog: BrainCatalogResponse? = nil
    @State private var isAutoExpanded: Bool = false
    @State private var isUpdatingAutoConfig: Bool = false
    @State private var pinningId: String? = nil
    @State private var confirmRedispatchItem: BacklogItem? = nil
    @State private var sortMode: BacklogSortMode = .updatedAt

    enum BacklogSortMode: String, CaseIterable, Identifiable {
        case updatedAt = "updated_at"
        case createdAt = "created_at"

        var id: String { rawValue }
        var title: String {
            switch self {
            case .updatedAt: return "依修改時間（新到舊）"
            case .createdAt: return "依建立時間（新到舊）"
            }
        }
        var shortLabel: String {
            switch self {
            case .updatedAt: return "依修改"
            case .createdAt: return "依建立"
            }
        }
    }

    enum BacklogFilter: String, CaseIterable, Identifiable {
        case inbox = "inbox"
        case refining = "refining"
        case ready = "ready"
        case closed = "closed"

        var id: String { rawValue }
        var title: String {
            switch self {
            case .inbox: return "待整理"
            case .refining: return "討論中"
            case .ready: return "可派工"
            case .closed: return "已結案"
            }
        }

        var emptyTitle: String {
            switch self {
            case .inbox: return "目前無待整理提案"
            case .refining: return "目前無討論中提案"
            case .ready: return "目前無可派工提案"
            case .closed: return "尚無已結案或封存紀錄"
            }
        }
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 6) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        ForEach(BacklogFilter.allCases) { mode in
                            let isSelected = filterMode == mode
                            Button {
                                guard filterMode != mode else { return }
                                UIImpactFeedbackGenerator(style: .light).impactOccurred()
                                filterMode = mode
                                expandedItemId = nil
                                Task { await reload() }
                            } label: {
                                Text(tabLabel(for: mode))
                                    .font(.system(size: 13, weight: isSelected ? .semibold : .medium))
                                    .foregroundColor(isSelected ? .white : .primary)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .background(
                                        Capsule()
                                            .fill(isSelected ? Color.cyan : Color.secondary.opacity(0.12))
                                    )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 6)
                    .padding(.bottom, 2)
                }

                // 可收合「自動派工排程」精簡狀態條
                autoDispatchControlStrip
                    .padding(.horizontal, 16)

                // 頂部內嵌快速新增列
                HStack(spacing: 8) {
                    TextField("快速記下想法或待辦，按送出即收錄...", text: $quickTitle)
                        .font(.system(size: 13.5))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.secondary.opacity(0.10))
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .stroke(Color.secondary.opacity(0.16), lineWidth: 0.8)
                        )
                        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .submitLabel(.send)
                        .disabled(isQuickCreating)
                        .onSubmit {
                            Task { await handleQuickAdd() }
                        }

                    Button {
                        Task { await handleQuickAdd() }
                    } label: {
                        Group {
                            if isQuickCreating {
                                ProgressView()
                                    .scaleEffect(0.7)
                                    .tint(.white)
                            } else {
                                Image(systemName: "arrow.up")
                                    .font(.system(size: 13, weight: .bold))
                            }
                        }
                        .foregroundColor(.white)
                        .frame(width: 28, height: 28)
                        .background(
                            Circle()
                                .fill(quickTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? Color.secondary.opacity(0.32) : Color.cyan)
                        )
                    }
                    .buttonStyle(.plain)
                    .disabled(quickTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isQuickCreating)
                    .accessibilityLabel("快速新增提案")
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 4)

                if let err = errorMessage {
                    Text(err)
                        .font(.caption)
                        .foregroundColor(.red)
                        .padding(.horizontal, 16)
                        .padding(.bottom, 2)
                }

                Group {
                    if isLoading && items.isEmpty {
                        ProgressView("載入 Backlog 中...")
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else if items.isEmpty {
                        ContentUnavailableView(
                            filterMode.emptyTitle,
                            systemImage: "tray",
                            description: Text("對話中討論到的架構優化或「先記下來」的技術待辦會自動收錄於此，也可點擊左上角 ＋ 手動新增。")
                        )
                    } else {
                        List {
                            ForEach(items) { item in
                                backlogCardRow(item)
                            }
                        }
                        .listStyle(.insetGrouped)
                        .refreshable {
                            await reload()
                        }
                    }
                }
            }
            .navigationTitle("Backlog 提案池")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        showAddSheet = true
                    } label: {
                        Image(systemName: "plus")
                            .font(.system(size: 15, weight: .medium))
                    }
                    .accessibilityLabel("新增提案")
                }

                ToolbarItemGroup(placement: .topBarTrailing) {
                    Menu {
                        Section("排序方式") {
                            ForEach(BacklogSortMode.allCases) { mode in
                                Button {
                                    guard sortMode != mode else { return }
                                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                                    sortMode = mode
                                    expandedItemId = nil
                                    Task { await reload() }
                                } label: {
                                    if sortMode == mode {
                                        Label(mode.title, systemImage: "checkmark")
                                    } else {
                                        Text(mode.title)
                                    }
                                }
                            }
                        }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .font(.system(size: 15, weight: .medium))
                    }
                    .accessibilityLabel("更多選項與排序：\(sortMode.title)")

                    Button("完成") { dismiss() }
                        .font(.system(size: 15, weight: .medium))
                }
            }
            .sheet(isPresented: $showAddSheet) {
                AddBacklogItemSheet { title, project, context in
                    if let res = await MacMiniAPIClient.shared.createBacklogItem(
                        title: title,
                        project: project,
                        context: context
                    ) {
                        if let counts = res.counts {
                            stageCounts = counts
                        }
                        onPendingCountChanged?(res.pendingCount)
                        await reload()
                    }
                }
                .presentationDetents([.medium])
                .presentationDragIndicator(.visible)
            }
            .sheet(item: $readingSpecItem) { specItem in
                BacklogSpecReaderSheet(item: specItem)
            .confirmationDialog(
                "確定要重新派工嗎？",
                isPresented: Binding(
                    get: { confirmRedispatchItem != nil },
                    set: { if !$0 { confirmRedispatchItem = nil } }
                ),
                titleVisibility: .visible
            ) {
                if let target = confirmRedispatchItem {
                    Button("重新派工", role: .destructive) {
                        confirmRedispatchItem = nil
                        Task { await handleDispatch(target) }
                    }
                }
                Button("取消", role: .cancel) {
                    confirmRedispatchItem = nil
                }
            } message: {
                Text("此提案已有執行中的派工紀錄，重新派工將會開啟新的背景任務視窗。")
            }
            }
            .task {
                await reload()
            }
        }
    }

    @ViewBuilder
    private func backlogCardRow(_ item: BacklogItem) -> some View {
        let isExpanded = expandedItemId == item.id
        let isDispatching = dispatchingId == item.id
        let isDeleting = deletingId == item.id
        let isPinning = pinningId == item.id
        let isReady = item.status == "ready"
        let isRunningDispatched = isReady && !item.dispatchTaskId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let isPreDispatch = item.status == "pending" || item.status == "refining"
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Text("@\(item.project)")
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                        .foregroundColor(.cyan)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Color.cyan.opacity(0.14))
                        .clipShape(Capsule())

                    statusBadge(for: item.status)
                    if isRunningDispatched {
                        Text("執行中")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundColor(.orange)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(Color.orange.opacity(0.16))
                            .clipShape(Capsule())
                    }

                    if item.pinned {
                        HStack(spacing: 3) {
                            Image(systemName: "pin.fill")
                                .font(.system(size: 9, weight: .bold))
                            Text("置頂優先")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .foregroundColor(.orange)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Color.orange.opacity(0.16))
                        .clipShape(Capsule())
                    }

                    if item.autoRetryCount > 0 && item.status != "completed" {
                        Text("重試 \(item.autoRetryCount)/\(max(1, autoConfig.maxFailures))")
                            .font(.system(size: 10, weight: .medium))
                            .foregroundColor(.red)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color.red.opacity(0.12))
                            .clipShape(Capsule())
                    }

                    Spacer()

                    if isReady || item.pinned {
                        Button {
                            Task { await handleTogglePin(item) }
                        } label: {
                            Image(systemName: item.pinned ? "pin.fill" : "pin")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundColor(item.pinned ? .orange : .secondary)
                                .padding(5)
                                .background((item.pinned ? Color.orange : Color.secondary).opacity(0.12))
                                .clipShape(Circle())
                        }
                        .buttonStyle(.plain)
                        .disabled(isPinning || isDispatching || isDeleting)
                        .accessibilityLabel(item.pinned ? "取消置頂優先" : "設為置頂優先")
                    }

                    if !item.context.isEmpty {
                        Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundColor(.secondary.opacity(0.8))
                    }
                }
                Text(item.title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundColor(.primary)
                    .fixedSize(horizontal: false, vertical: true)

                Text(dualTimestampText(for: item))
                    .font(.system(size: 11.5))
                    .monospacedDigit()
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                    .frame(maxWidth: .infinity, alignment: .leading)

                if !item.context.isEmpty {
                    if isExpanded {
                        MarkdownMessageView(content: item.context)
                            .padding(.top, 2)
                    } else {
                        Text(collapsedPreviewText(item.context))
                            .font(.system(size: 13))
                            .foregroundColor(.secondary)
                            .lineLimit(2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            .onTapGesture {
                guard !item.context.isEmpty else { return }
                withAnimation(.easeInOut(duration: 0.18)) {
                    expandedItemId = isExpanded ? nil : item.id
                }
            }
            HStack(spacing: 12) {
                if isReady {
                    // 可派工狀態：單一高辨識度橘色主按鈕
                    Button {
                        if isRunningDispatched {
                            confirmRedispatchItem = item
                        } else {
                            Task { await handleDispatch(item) }
                        }
                    } label: {
                        HStack(spacing: 4) {
                            if isDispatching {
                                ProgressView()
                                    .scaleEffect(0.7)
                                    .tint(.white)
                            } else {
                                Image(systemName: isRunningDispatched ? "arrow.clockwise" : "paperplane.fill")
                                    .font(.system(size: 11, weight: .semibold))
                            }
                            Text(isDispatching ? "派工中..." : (isRunningDispatched ? "重新派工" : "一鍵派工"))
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(Color.orange)
                        .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)

                    // 次要操作：低調純文字／輕量圖示
                    Button {
                        dismiss()
                        onDiscussItem?(item)
                    } label: {
                        Label("繼續討論", systemImage: "bubble.left.and.bubble.right")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)

                    Button {
                        Task { await handleStatusChange(item, newStatus: "completed") }
                    } label: {
                        Label("完成", systemImage: "checkmark.circle")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)
                } else if isPreDispatch {
                    // 待整理 / 討論中狀態：單一高辨識度青色主按鈕
                    Button {
                        dismiss()
                        onDiscussItem?(item)
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "bubble.left.and.bubble.right.fill")
                                .font(.system(size: 11, weight: .semibold))
                            Text(item.status == "refining" ? "繼續討論" : "帶入討論")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(Color.cyan)
                        .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)
                } else {
                    // 已結案狀態：低調純文字／輕量圖示次要按鈕
                    Button {
                        dismiss()
                        onDiscussItem?(item)
                    } label: {
                        Label("帶入討論", systemImage: "bubble.left.and.bubble.right")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)
                }

                Spacer(minLength: 0)
            }
            .padding(.top, 2)
        }
        .padding(.vertical, 4)
        .contextMenu {
            if !item.context.isEmpty {
                Button {
                    readingSpecItem = item
                } label: {
                    Label("檢視規格全文", systemImage: "doc.text.magnifyingglass")
                }
            }

            if isPreDispatch {
                Button {
                    Task { await handleStatusChange(item, newStatus: "ready") }
                } label: {
                    Label("標記為可派工 (Ready)", systemImage: "checkmark.seal.fill")
                }

                Button {
                    Task { await handleDispatch(item) }
                } label: {
                    Label("直接派工（跳過討論）", systemImage: "paperplane.fill")
                }
            } else if isReady {
                Button {
                    Task { await handleTogglePin(item) }
                } label: {
                    Label(
                        item.pinned ? "取消置頂優先" : "置頂優先插隊",
                        systemImage: item.pinned ? "pin.slash" : "pin.fill"
                    )
                }

                Button {
                    if isRunningDispatched {
                        confirmRedispatchItem = item
                    } else {
                        Task { await handleDispatch(item) }
                    }
                } label: {
                    Label(isRunningDispatched ? "重新派工" : "一鍵派工", systemImage: isRunningDispatched ? "arrow.clockwise" : "paperplane.fill")
                }
            }

            Divider()

            Button(role: .destructive) {
                Task { await handleDelete(item) }
            } label: {
                Label("刪除", systemImage: "trash")
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            Button(role: .destructive) {
                Task { await handleDelete(item) }
            } label: {
                Label("刪除", systemImage: "trash")
            }
        }
    }

    @ViewBuilder
    private func statusBadge(for status: String) -> some View {
        let (label, color): (String, Color) = {
            switch status {
            case "pending": return ("待整理", .blue)
            case "refining": return ("討論中", .cyan)
            case "ready": return ("可派工", .green)
            case "completed": return ("已完成", .green)
            case "archived": return ("已封存", .gray)
            default: return ("待整理", .blue)
            }
        }()
        Text(label)
            .font(.system(size: 10, weight: .semibold))
            .foregroundColor(color)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(color.opacity(0.15))
            .clipShape(Capsule())
    }

    private func tabLabel(for mode: BacklogFilter) -> String {
        let count = stageCounts[mode.rawValue] ?? 0
        return "\(mode.title) (\(count))"
    }

    @ViewBuilder
    private var autoDispatchControlStrip: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: autoConfig.enabled ? "bolt.badge.clock.fill" : "bolt.slash")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(autoConfig.enabled ? .orange : .secondary)

                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 5) {
                        Text("自動派工排程")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundColor(.primary)
                        if !autoConfig.activeAgent.isEmpty {
                            Text("執行中")
                                .font(.system(size: 9.5, weight: .semibold))
                                .foregroundColor(.orange)
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1)
                                .background(Color.orange.opacity(0.16))
                                .clipShape(Capsule())
                        }
                    }
                    Text(autoDispatchSummaryText)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                }

                Spacer()

                Toggle("自動派工排程", isOn: Binding(
                    get: { autoConfig.enabled },
                    set: { newValue in
                        autoConfig.enabled = newValue
                        Task { await saveAutoDispatchPatch(enabled: newValue) }
                    }
                ))
                .labelsHidden()
                .scaleEffect(0.85)
                .tint(.orange)
                .disabled(isUpdatingAutoConfig)

                Button {
                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isAutoExpanded.toggle()
                    }
                } label: {
                    Image(systemName: isAutoExpanded ? "chevron.up.circle.fill" : "gearshape.fill")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundColor(isAutoExpanded ? .orange : .secondary)
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("展開自動派工參數設定")
            }

            if isAutoExpanded {
                Divider()
                VStack(spacing: 8) {
                    HStack {
                        Text("派工引擎")
                            .font(.system(size: 12))
                        Spacer()
                        Menu {
                            Button {
                                autoConfig.engine = ""
                                autoConfig.model = ""
                                Task { await saveAutoDispatchPatch(engine: "", model: "") }
                            } label: {
                                if autoConfig.engine.isEmpty {
                                    Label("跟隨主腦", systemImage: "checkmark")
                                } else {
                                    Text("跟隨主腦")
                                }
                            }
                            Divider()
                            ForEach(availableDispatchEngines) { eng in
                                Button {
                                    let validModels = eng.models.map(\.id)
                                    let nextModel = validModels.contains(autoConfig.model) ? autoConfig.model : ""
                                    autoConfig.engine = eng.id
                                    autoConfig.model = nextModel
                                    Task { await saveAutoDispatchPatch(engine: eng.id, model: nextModel) }
                                } label: {
                                    if autoConfig.engine == eng.id {
                                        Label(eng.label, systemImage: "checkmark")
                                    } else {
                                        Text(eng.label)
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Text(selectedDispatchEngineLabel)
                                    .font(.system(size: 12, weight: .semibold))
                                Image(systemName: "chevron.up.chevron.down")
                                    .font(.system(size: 9.5, weight: .semibold))
                            }
                            .foregroundColor(.orange)
                        }
                        .disabled(isUpdatingAutoConfig)
                    }

                    HStack {
                        Text("派工模型")
                            .font(.system(size: 12))
                        Spacer()
                        Menu {
                            Button {
                                autoConfig.model = ""
                                Task { await saveAutoDispatchPatch(model: "") }
                            } label: {
                                if autoConfig.model.isEmpty {
                                    Label(autoConfig.engine.isEmpty ? "跟隨主腦模型" : "引擎預設模型", systemImage: "checkmark")
                                } else {
                                    Text(autoConfig.engine.isEmpty ? "跟隨主腦模型" : "引擎預設模型")
                                }
                            }
                            if !availableDispatchModels.isEmpty {
                                Divider()
                                ForEach(availableDispatchModels) { m in
                                    Button {
                                        let targetEng = autoConfig.engine.isEmpty ? (brainCatalog?.activeEngine ?? "") : autoConfig.engine
                                        autoConfig.model = m.id
                                        if autoConfig.engine.isEmpty && !targetEng.isEmpty {
                                            autoConfig.engine = targetEng
                                            Task { await saveAutoDispatchPatch(engine: targetEng, model: m.id) }
                                        } else {
                                            Task { await saveAutoDispatchPatch(model: m.id) }
                                        }
                                    } label: {
                                        if autoConfig.model == m.id {
                                            Label(m.label, systemImage: "checkmark")
                                        } else {
                                            Text(m.label)
                                        }
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Text(selectedDispatchModelLabel)
                                    .font(.system(size: 12, weight: .semibold))
                                    .lineLimit(1)
                                Image(systemName: "chevron.up.chevron.down")
                                    .font(.system(size: 9.5, weight: .semibold))
                            }
                            .foregroundColor(.cyan)
                        }
                        .disabled(isUpdatingAutoConfig)
                    }

                    Divider()

                    Stepper(value: $autoConfig.min5hPct, in: 10...95, step: 5) {
                        HStack {
                            Text("5h 剩餘額度門檻")
                                .font(.system(size: 12))
                            Spacer()
                            Text("> \(Int(autoConfig.min5hPct))%")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundColor(.orange)
                        }
                    }
                    .onChange(of: autoConfig.min5hPct) { _, val in
                        Task { await saveAutoDispatchPatch(min5hPct: val) }
                    }

                    Stepper(value: $autoConfig.min7dPct, in: 10...95, step: 5) {
                        HStack {
                            Text("7d 週額度門檻")
                                .font(.system(size: 12))
                            Spacer()
                            Text("> \(Int(autoConfig.min7dPct))%")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundColor(.orange)
                        }
                    }
                    .onChange(of: autoConfig.min7dPct) { _, val in
                        Task { await saveAutoDispatchPatch(min7dPct: val) }
                    }

                    Stepper(value: $autoConfig.idleMinutes, in: 5...240, step: 5) {
                        HStack {
                            Text("對話閒置觸發")
                                .font(.system(size: 12))
                            Spacer()
                            Text("\(autoConfig.idleMinutes) 分鐘")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundColor(.cyan)
                        }
                    }
                    .onChange(of: autoConfig.idleMinutes) { _, val in
                        Task { await saveAutoDispatchPatch(idleMinutes: val) }
                    }

                    Stepper(value: $autoConfig.cooldownMinutes, in: 10...360, step: 10) {
                        HStack {
                            Text("完工冷卻間隔")
                                .font(.system(size: 12))
                            Spacer()
                            Text("\(autoConfig.cooldownMinutes) 分鐘")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundColor(.cyan)
                        }
                    }
                    .onChange(of: autoConfig.cooldownMinutes) { _, val in
                        Task { await saveAutoDispatchPatch(cooldownMinutes: val) }
                    }

                    Stepper(value: $autoConfig.maxFailures, in: 1...5, step: 1) {
                        HStack {
                            Text("連續失敗熔斷上限")
                                .font(.system(size: 12))
                            Spacer()
                            Text("\(autoConfig.maxFailures) 次退回討論")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundColor(.red)
                        }
                    }
                    .onChange(of: autoConfig.maxFailures) { _, val in
                        Task { await saveAutoDispatchPatch(maxFailures: val) }
                    }
                }
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(Color.secondary.opacity(0.07))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(autoConfig.enabled ? Color.orange.opacity(0.24) : Color.secondary.opacity(0.12), lineWidth: 0.8)
        )
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var availableDispatchEngines: [BrainEngineOption] {
        brainCatalog?.engines ?? [
            BrainEngineOption(id: "agy", label: "Antigravity (agy)", supportsQuota: true, selectedModel: "hydrogen", models: []),
            BrainEngineOption(id: "omp", label: "Oh-My-Pi (omp)", supportsQuota: true, selectedModel: "Gemini-GW-LB/gemini-4-hydrogen", models: [
                BrainModelOption(id: "Gemini-GW-LB/gemini-4-hydrogen", label: "Gemini 4 Hydrogen (LB)"),
                BrainModelOption(id: "Gemini-GW-LB/gemini-4-neon", label: "Gemini 4 Neon (LB)")
            ])
        ]
    }

    private var availableDispatchModels: [BrainModelOption] {
        let targetEngineId = autoConfig.engine.isEmpty ? (brainCatalog?.activeEngine ?? "omp") : autoConfig.engine
        return availableDispatchEngines.first(where: { $0.id == targetEngineId })?.models ?? []
    }

    private var selectedDispatchEngineLabel: String {
        if autoConfig.engine.isEmpty {
            if let active = brainCatalog?.activeEngine, !active.isEmpty {
                return "跟隨主腦 (\(active))"
            }
            return "跟隨主腦"
        }
        return availableDispatchEngines.first(where: { $0.id == autoConfig.engine })?.label ?? autoConfig.engine
    }

    private var selectedDispatchModelLabel: String {
        if autoConfig.model.isEmpty {
            return autoConfig.engine.isEmpty ? "跟隨主腦模型" : "引擎預設模型"
        }
        return availableDispatchModels.first(where: { $0.id == autoConfig.model })?.label ?? autoConfig.model
    }

    private var autoDispatchSummaryText: String {
        if !autoConfig.enabled {
            return "已關閉 · 僅手動點擊派工"
        }
        let engTag = autoConfig.engine.isEmpty ? "跟隨主腦" : autoConfig.engine
        let modTag = autoConfig.model.isEmpty ? "" : "·\(selectedDispatchModelLabel)"
        return "\(engTag)\(modTag) · 5h>\(Int(autoConfig.min5hPct))% · 7d>\(Int(autoConfig.min7dPct))%"
    }

    private func reload() async {
        isLoading = true
        errorMessage = nil
        async let listTask = MacMiniAPIClient.shared.fetchBacklog(status: filterMode.rawValue, sortBy: sortMode.rawValue)
        async let configTask = MacMiniAPIClient.shared.fetchAutoDispatchConfig()
        async let catalogTask = MacMiniAPIClient.shared.fetchBrainOptions()
        let (res, cfg, cat) = await (listTask, configTask, catalogTask)
        if let cfg {
            autoConfig = cfg
        }
        if let cat {
            brainCatalog = cat
        }
        if let res {
            items = res.items
            if let counts = res.counts {
                stageCounts = counts
            }
            onPendingCountChanged?(res.pendingCount)
        } else {
            errorMessage = "無法載入 Backlog，請確認 Mac mini 連線。"
        }
        isLoading = false
    }

    private func saveAutoDispatchPatch(
        enabled: Bool? = nil,
        engine: String? = nil,
        model: String? = nil,
        min5hPct: Double? = nil,
        min7dPct: Double? = nil,
        idleMinutes: Int? = nil,
        cooldownMinutes: Int? = nil,
        maxFailures: Int? = nil
    ) async {
        isUpdatingAutoConfig = true
        if let updated = await MacMiniAPIClient.shared.updateAutoDispatchConfig(
            enabled: enabled,
            engine: engine,
            model: model,
            min5hPct: min5hPct,
            min7dPct: min7dPct,
            idleMinutes: idleMinutes,
            cooldownMinutes: cooldownMinutes,
            maxFailures: maxFailures
        ) {
            autoConfig = updated
        }
        isUpdatingAutoConfig = false
    }

    private func handleTogglePin(_ item: BacklogItem) async {
        guard pinningId == nil else { return }
        pinningId = item.id
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
        if let res = await MacMiniAPIClient.shared.toggleBacklogItemPin(id: item.id, pinned: !item.pinned) {
            if let counts = res.counts {
                stageCounts = counts
            }
            onPendingCountChanged?(res.pendingCount)
            await reload()
        } else {
            errorMessage = "更新置頂狀態失敗，請稍後再試。"
        }
        pinningId = nil
    }
    private func handleStatusChange(_ item: BacklogItem, newStatus: String) async {
        if let res = await MacMiniAPIClient.shared.updateBacklogStatus(id: item.id, status: newStatus) {
            if let counts = res.counts {
                stageCounts = counts
            }
            onPendingCountChanged?(res.pendingCount)
            await reload()
        }
    }

    private func handleDispatch(_ item: BacklogItem) async {
        guard dispatchingId == nil else { return }
        dispatchingId = item.id
        if let res = await MacMiniAPIClient.shared.dispatchBacklogItem(id: item.id) {
            dispatchingId = nil
            if let counts = res.counts {
                stageCounts = counts
            }
            onPendingCountChanged?(res.pendingCount)
            dismiss()
            onDispatchPrompt(res.dispatchPrompt, res.pendingCount)
        } else {
            dispatchingId = nil
            errorMessage = "派工請求失敗，請稍後再試。"
        }
    }

    private func handleQuickAdd() async {
        let trimmed = quickTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !isQuickCreating else { return }
        isQuickCreating = true
        errorMessage = nil
        if let res = await MacMiniAPIClient.shared.createBacklogItem(
            title: trimmed,
            project: "general",
            context: ""
        ) {
            quickTitle = ""
            if let counts = res.counts {
                stageCounts = counts
            }
            onPendingCountChanged?(res.pendingCount)
            await reload()
        } else {
            errorMessage = "快速新增失敗，請確認 Mac mini 連線。"
        }
        isQuickCreating = false
    }

    private func handleDelete(_ item: BacklogItem) async {
        guard deletingId == nil else { return }
        deletingId = item.id
        errorMessage = nil
        if let res = await MacMiniAPIClient.shared.deleteBacklogItem(id: item.id) {
            if let counts = res.counts {
                stageCounts = counts
            }
            onPendingCountChanged?(res.pendingCount)
            await reload()
        } else {
            errorMessage = "刪除失敗，請稍後再試。"
        }
        deletingId = nil
    }

    private func dualTimestampText(for item: BacklogItem) -> String {
        let createdSource = item.createdAt.isEmpty ? item.updatedAt : item.createdAt
        let updatedSource = item.updatedAt.isEmpty ? item.createdAt : item.updatedAt
        return "建立 \(formattedCompactTime(createdSource)) · 更新 \(formattedCompactTime(updatedSource))"
    }

    private func formattedCompactTime(_ iso: String) -> String {
        guard iso.count >= 16 else { return iso.isEmpty ? "--" : iso }
        return String(iso.dropFirst(5).prefix(11)).replacingOccurrences(of: "T", with: " ")
    }

    private func collapsedPreviewText(_ markdown: String) -> String {
        markdown
            .components(separatedBy: .newlines)
            .map { line in
                var s = line.trimmingCharacters(in: .whitespaces)
                while s.hasPrefix("#") { s.removeFirst() }
                s = s.trimmingCharacters(in: .whitespaces)
                if s.hasPrefix("- ") || s.hasPrefix("* ") {
                    s = String(s.dropFirst(2))
                }
                return s.replacingOccurrences(of: "**", with: "")
                    .replacingOccurrences(of: "`", with: "")
            }
            .filter { !$0.isEmpty }
            .joined(separator: " ")
    }
}

private struct AddBacklogItemSheet: View {
    var onSubmit: (String, String, String) async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var title: String = ""
    @State private var project: String = "general"
    @State private var context: String = ""
    @State private var isSaving: Bool = false

    var body: some View {
        NavigationStack {
            Form {
                Section("提案摘要") {
                    TextField("標題（例如：重構行情快取鎖）", text: $title)
                    TextField("所屬專案（例如：market-ticker）", text: $project)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled(true)
                }

                Section("技術方案與討論脈絡") {
                    TextEditor(text: $context)
                        .frame(minHeight: 110)
                }
            }
            .navigationTitle("新增 Backlog 提案")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSaving ? "儲存中..." : "新增") {
                        guard !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, !isSaving else { return }
                        isSaving = true
                        Task {
                            await onSubmit(
                                title.trimmingCharacters(in: .whitespacesAndNewlines),
                                project.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "general" : project.trimmingCharacters(in: .whitespacesAndNewlines),
                                context.trimmingCharacters(in: .whitespacesAndNewlines)
                            )
                            isSaving = false
                            dismiss()
                        }
                    }
                    .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isSaving)
                    .bold()
                }
            }
        }
    }
}

/// 共用半屏 Markdown 規格全文閱讀抽屜：支援 Markdown 渲染預覽與原生 UITextView 自由反白選字切換。
struct BacklogSpecReaderSheet: View {
    let item: BacklogItem

    @Environment(\.dismiss) private var dismiss
    @AppStorage("chatBaseFontSize") private var chatBaseFontSize: Double = 15.0
    @State private var isSelectableMode: Bool = false
    @State private var copiedAll: Bool = false

    private var specContent: String {
        let trimmed = item.context.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "（尚無詳細規格內容，可先帶入對話與助理討論收斂。）" : item.context
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.05, green: 0.07, blue: 0.14).ignoresSafeArea()

                VStack(alignment: .leading, spacing: 12) {
                    // 頂部標題、專案標籤與狀態徽章
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 6) {
                            Text("@\(item.project)")
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundColor(.cyan)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(Color.cyan.opacity(0.16))
                                .clipShape(Capsule())

                            readerStatusBadge(for: item.status)

                            Spacer()
                        }

                        Text(item.title)
                            .font(.system(size: 16.5, weight: .bold))
                            .foregroundColor(.white)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 10)

                    // 操作列：Markdown 預覽 / 自由選字模式切換 + 複製全文
                    HStack(spacing: 8) {
                        Button {
                            withAnimation(.easeInOut(duration: 0.16)) {
                                isSelectableMode.toggle()
                            }
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: isSelectableMode ? "doc.richtext" : "selection.pin.in.out")
                                    .font(.system(size: 11.5, weight: .semibold))
                                Text(isSelectableMode ? "Markdown 預覽" : "自由選字")
                                    .font(.system(size: 12, weight: .semibold))
                            }
                            .foregroundColor(.cyan)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(
                                Capsule()
                                    .fill(Color.cyan.opacity(0.14))
                                    .overlay(
                                        Capsule()
                                            .stroke(Color.cyan.opacity(0.35), lineWidth: 0.8)
                                    )
                            )
                        }
                        .buttonStyle(.plain)

                        Spacer()

                        Button {
                            UIPasteboard.general.string = specContent
                            UIImpactFeedbackGenerator(style: .light).impactOccurred()
                            copiedAll = true
                            DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) {
                                copiedAll = false
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: copiedAll ? "checkmark" : "doc.on.doc")
                                    .font(.system(size: 11.5, weight: .bold))
                                Text(copiedAll ? "已複製" : "複製全文")
                                    .font(.system(size: 12, weight: .semibold))
                            }
                            .foregroundColor(copiedAll ? .green : .cyan)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(
                                Capsule()
                                    .fill((copiedAll ? Color.green : Color.cyan).opacity(0.15))
                                    .overlay(
                                        Capsule()
                                            .stroke((copiedAll ? Color.green : Color.cyan).opacity(0.35), lineWidth: 0.8)
                                    )
                            )
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 16)

                    // 內容視圖：Markdown 預覽 或 UITextView 自由反白複製
                    Group {
                        if isSelectableMode {
                            SelectableUITextView(text: specContent, fontSize: max(15.0, chatBaseFontSize + 0.5))
                        } else {
                            ScrollView {
                                MarkdownMessageView(content: specContent)
                                    .padding(14)
                            }
                        }
                    }
                    .background(
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .fill(Color.white.opacity(0.05))
                            .overlay(
                                RoundedRectangle(cornerRadius: 16, style: .continuous)
                                    .stroke(Color.white.opacity(0.10), lineWidth: 1)
                            )
                    )
                    .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .padding(.horizontal, 14)
                    .padding(.bottom, 12)
                }
            }
            .navigationTitle("提案規格全文")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .bold()
                }
            }
        }
        .presentationDetents([.fraction(0.75), .large])
        .presentationDragIndicator(.visible)
        .preferredColorScheme(.dark)
    }

    @ViewBuilder
    private func readerStatusBadge(for status: String) -> some View {
        let (label, color): (String, Color) = {
            switch status {
            case "pending": return ("待整理", .blue)
            case "refining": return ("討論中", .cyan)
            case "ready": return ("可派工", .green)
            case "dispatched": return ("已派工", .orange)
            case "completed": return ("已完成", .green)
            case "archived": return ("已封存", .gray)
            default: return ("待整理", .blue)
            }
        }()
        Text(label)
            .font(.system(size: 10, weight: .semibold))
            .foregroundColor(color)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(color.opacity(0.16))
            .clipShape(Capsule())
    }
}
