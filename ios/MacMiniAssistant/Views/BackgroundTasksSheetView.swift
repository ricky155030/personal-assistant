import SwiftUI

/// 背景任務追蹤專屬面板：依任務分類（常駐守護 / 定期輪詢 / 一次性派工 / 建置 CI）分組呈現進行中、近期異常與最近 7 天已完成任務，支援分類白名單篩選、日誌檢視與一鍵帶入對話討論。
struct BackgroundTasksSheetView: View {
    @ObservedObject var coordinator: VoiceSessionCoordinator
    var onDiscussTask: ((MacMiniAPIClient.TrackedTaskItem) -> Void)? = nil
    @Environment(\.dismiss) private var dismiss
    @AppStorage("completedTasksCategoryWhitelist") private var completedTasksCategoryWhitelistRaw: String = "worker"
    @State private var trackedTasks: MacMiniAPIClient.TrackedTasksResponse? = nil
    @State private var selectedTaskForLog: MacMiniAPIClient.TrackedTaskItem? = nil
    @State private var selectedBrowserSession: BrowserSessionInfo? = nil
    @State private var taskPendingKill: MacMiniAPIClient.TrackedTaskItem? = nil
    @State private var killingTaskIds: Set<String> = []
    @State private var deletingFailedTaskIds: Set<String> = []
    @State private var isConfirmingClearFailed: Bool = false
    @State private var isClearingFailed: Bool = false
    @State private var isCompletedSectionExpanded: Bool = true
    @State private var completedDisplayLimit: Int = 15
    @State private var isLoading: Bool = true
    private var snap: QuotaSnapshot {
        coordinator.quotaSnapshot ?? QuotaSnapshot()
    }

    private struct CategoryGroupMeta {
        let key: String
        let title: String
        let icon: String
        let tint: Color
    }

    private let categoryGroups: [CategoryGroupMeta] = [
        CategoryGroupMeta(key: "daemon", title: "常駐守護", icon: "shield.lefthalf.filled", tint: .green),
        CategoryGroupMeta(key: "monitor", title: "定期輪詢", icon: "antenna.radiowaves.left.and.right", tint: .cyan),
        CategoryGroupMeta(key: "worker", title: "一次性派工", icon: "cpu", tint: .indigo),
        CategoryGroupMeta(key: "ci", title: "建置與 CI 追蹤", icon: "hammer.fill", tint: .orange),
    ]
    private var selectedCompletedCategories: Set<String> {
        let valid = Set(categoryGroups.map(\.key))
        let parsed = completedTasksCategoryWhitelistRaw
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
            .filter { valid.contains($0) }
        return Set(parsed)
    }

    private func toggleCompletedCategory(_ key: String) {
        var current = selectedCompletedCategories
        if current.contains(key) {
            current.remove(key)
        } else {
            current.insert(key)
        }
        let ordered = categoryGroups.map(\.key).filter { current.contains($0) }
        completedTasksCategoryWhitelistRaw = ordered.joined(separator: ",")
        completedDisplayLimit = 15
        Task { await reload() }
    }

    private func categoryMeta(for key: String) -> CategoryGroupMeta {
        categoryGroups.first(where: { $0.key == key }) ?? categoryGroups[2]
    }

    var body: some View {
        let runningItems = trackedTasks?.running ?? []
        let failedItems = trackedTasks?.failed ?? []
        let rawCompletedItems = trackedTasks?.completed ?? []
        let allowedCats = selectedCompletedCategories
        let completedItems = rawCompletedItems.filter { allowedCats.contains($0.normalizedCategory) }
        let activeCount = max(snap.activeTaskCount, runningItems.count)

        NavigationStack {
            Group {
                if isLoading && trackedTasks == nil && snap.activeTaskNames.isEmpty {
                    ProgressView("載入背景任務中...")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    List {
                        if !runningItems.isEmpty {
                            ForEach(categoryGroups, id: \.key) { group in
                                let matched = runningItems.filter { $0.normalizedCategory == group.key }
                                if !matched.isEmpty {
                                    Section {
                                        ForEach(matched) { item in
                                            trackedTaskRow(item: item, isError: false, accentColor: group.tint)
                                        }
                                    } header: {
                                        HStack(spacing: 6) {
                                            Image(systemName: group.icon)
                                                .foregroundColor(group.tint)
                                            Text("\(group.title) (\(matched.count))")
                                        }
                                    }
                                }
                            }
                        } else if !snap.activeTaskNames.isEmpty {
                            Section("進行中 (\(activeCount))") {
                                ForEach(snap.activeTaskNames, id: \.self) { name in
                                    HStack(spacing: 8) {
                                        Circle()
                                            .fill(Color.green)
                                            .frame(width: 7, height: 7)
                                        Text(name)
                                            .font(.system(size: 14, weight: .medium))
                                            .foregroundColor(.primary)
                                            .lineLimit(1)
                                    }
                                }
                            }
                        }

                        if !failedItems.isEmpty {
                            Section {
                                ForEach(failedItems.prefix(15)) { item in
                                    trackedTaskRow(item: item, isError: true, accentColor: .red)
                                }
                            } header: {
                                HStack {
                                    Text("近期失敗 / 異常（點擊查看日誌）")
                                    Spacer()
                                    Button {
                                        isConfirmingClearFailed = true
                                    } label: {
                                        if isClearingFailed {
                                            ProgressView().scaleEffect(0.65)
                                        } else {
                                            Text("清空")
                                                .font(.system(size: 12, weight: .semibold))
                                                .foregroundColor(.red)
                                        }
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(isClearingFailed)
                                    .textCase(nil)
                                }
                            }
                        }

                        Section {
                            if isCompletedSectionExpanded {
                                ScrollView(.horizontal, showsIndicators: false) {
                                    HStack(spacing: 8) {
                                        ForEach(categoryGroups, id: \.key) { group in
                                            let isSelected = allowedCats.contains(group.key)
                                            Button {
                                                toggleCompletedCategory(group.key)
                                            } label: {
                                                HStack(spacing: 5) {
                                                    Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                                                        .font(.system(size: 11, weight: .semibold))
                                                    Text(group.title)
                                                        .font(.system(size: 12, weight: .semibold))
                                                }
                                                .foregroundColor(isSelected ? .white : .secondary)
                                                .padding(.horizontal, 10)
                                                .padding(.vertical, 5)
                                                .background(isSelected ? group.tint.opacity(0.28) : Color.white.opacity(0.06))
                                                .overlay(
                                                    Capsule()
                                                        .stroke(isSelected ? group.tint.opacity(0.75) : Color.white.opacity(0.14), lineWidth: 0.9)
                                                )
                                                .clipShape(Capsule())
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                    .padding(.vertical, 2)
                                }
                                .listRowInsets(EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 12))

                                if completedItems.isEmpty {
                                    Text(allowedCats.isEmpty ? "請至少勾選一個任務分類以檢視已完成紀錄" : "最近 7 天內無符合勾選分類的已完成任務")
                                        .font(.system(size: 13))
                                        .foregroundColor(.secondary)
                                        .padding(.vertical, 6)
                                } else {
                                    ForEach(completedItems.prefix(completedDisplayLimit)) { item in
                                        let meta = categoryMeta(for: item.normalizedCategory)
                                        trackedTaskRow(item: item, isError: false, isCompleted: true, accentColor: meta.tint)
                                    }
                                    if completedItems.count > completedDisplayLimit {
                                        Button {
                                            completedDisplayLimit += 15
                                        } label: {
                                            HStack {
                                                Spacer()
                                                Text("載入更多（剩餘 \(completedItems.count - completedDisplayLimit) 筆）")
                                                    .font(.system(size: 13, weight: .semibold))
                                                    .foregroundColor(.cyan)
                                                Spacer()
                                            }
                                        }
                                    }
                                }
                            }
                        } header: {
                            Button {
                                withAnimation(.easeInOut(duration: 0.2)) {
                                    isCompletedSectionExpanded.toggle()
                                }
                            } label: {
                                HStack(spacing: 6) {
                                    Image(systemName: isCompletedSectionExpanded ? "chevron.down" : "chevron.right")
                                        .font(.system(size: 11, weight: .bold))
                                        .foregroundColor(.secondary)
                                    Text("近期已完成（7 天內）")
                                    if !completedItems.isEmpty {
                                        Text("(\(completedItems.count))")
                                            .foregroundColor(.secondary)
                                    }
                                    Spacer()
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .listStyle(.insetGrouped)
                    .refreshable {
                        await reload()
                    }
                }
            }
            .navigationTitle("背景任務")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        Task { await reload() }
                    } label: {
                        if isLoading {
                            ProgressView().scaleEffect(0.75)
                        } else {
                            Image(systemName: "arrow.clockwise")
                        }
                    }
                    .disabled(isLoading)
                }

                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .bold()
                }
            }
            .task {
                await reload()
            }
            .confirmationDialog(
                "確定要終止此背景任務？",
                isPresented: Binding(
                    get: { taskPendingKill != nil },
                    set: { if !$0 { taskPendingKill = nil } }
                ),
                titleVisibility: .visible,
                presenting: taskPendingKill
            ) { target in
                Button("終止「\(target.name)」", role: .destructive) {
                    Task { await performKill(target) }
                }
                Button("取消", role: .cancel) {
                    taskPendingKill = nil
                }
            } message: { target in
                Text("任務 ID：\(target.task_id)\n終止後將立即結束對應背景進程。")
            }
            .confirmationDialog(
                "確定要清空所有近期失敗紀錄？",
                isPresented: $isConfirmingClearFailed,
                titleVisibility: .visible
            ) {
                Button("清空全部失敗紀錄（\(failedItems.count) 筆）", role: .destructive) {
                    Task { await performClearFailed() }
                }
                Button("取消", role: .cancel) {
                    isConfirmingClearFailed = false
                }
            } message: {
                Text("清空後將移除面板上的近期失敗與異常紀錄，且不會在下次輪詢時重複出現。")
            }
            .sheet(item: $selectedTaskForLog) { task in
                TaskLogViewerSheet(
                    task: task,
                    coordinator: coordinator,
                    onDiscussTask: { target in
                        selectedTaskForLog = nil
                        onDiscussTask?(target)
                        dismiss()
                    },
                    onAttachAndClose: {
                        selectedTaskForLog = nil
                        dismiss()
                    }
                )
            }
            .sheet(item: $selectedBrowserSession) { session in
                BrowserRelayTakeoverSheetView(initialSession: session, coordinator: coordinator)
                    .presentationDetents([.large])
                    .presentationDragIndicator(.visible)
            }
        }
        .preferredColorScheme(.dark)
    }

    private func reload() async {
        isLoading = true
        let cats = Array(selectedCompletedCategories)
        async let tasksReq = coordinator.apiClient.fetchTrackedTasks(categories: cats, completedDays: 7)
        coordinator.refreshQuotaStatus(force: true)
        trackedTasks = await tasksReq
        isLoading = false
    }

    private func performKill(_ item: MacMiniAPIClient.TrackedTaskItem) async {
        killingTaskIds.insert(item.task_id)
        let ok = await coordinator.apiClient.killTrackedTask(taskId: item.task_id)
        killingTaskIds.remove(item.task_id)
        taskPendingKill = nil
        if ok {
            await reload()
        }
    }

    private func performDeleteFailed(_ item: MacMiniAPIClient.TrackedTaskItem) async {
        let previous = trackedTasks
        deletingFailedTaskIds.insert(item.task_id)
        if let current = trackedTasks {
            let remaining = current.failed.filter { $0.task_id != item.task_id }
            trackedTasks = MacMiniAPIClient.TrackedTasksResponse(
                running: current.running,
                failed: remaining,
                completed: current.completed
            )
        }
        let ok = await coordinator.apiClient.deleteFailedTask(taskId: item.task_id)
        deletingFailedTaskIds.remove(item.task_id)
        if !ok {
            trackedTasks = previous
        }
    }

    private func performClearFailed() async {
        let previous = trackedTasks
        isClearingFailed = true
        if let current = trackedTasks {
            trackedTasks = MacMiniAPIClient.TrackedTasksResponse(
                running: current.running,
                failed: [],
                completed: current.completed
            )
        }
        let ok = await coordinator.apiClient.clearFailedTasks()
        isClearingFailed = false
        if !ok {
            trackedTasks = previous
        }
    }

    private func trackedTaskRow(
        item: MacMiniAPIClient.TrackedTaskItem,
        isError: Bool,
        isCompleted: Bool = false,
        accentColor: Color
    ) -> some View {
        HStack(spacing: 10) {
            Button {
                selectedTaskForLog = item
            } label: {
                HStack(spacing: 10) {
                    Image(systemName: isError ? "exclamationmark.triangle.fill" : (isCompleted ? "checkmark.circle.fill" : "circle.fill"))
                        .font(.system(size: (isError || isCompleted) ? 13 : 8))
                        .foregroundColor(isError ? .red : (isCompleted ? .green : accentColor))
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Text(item.name)
                                .font(.system(size: 14, weight: .medium))
                                .foregroundColor(.primary)
                                .lineLimit(2)
                            if isCompleted {
                                let meta = categoryMeta(for: item.normalizedCategory)
                                Text(meta.title)
                                    .font(.system(size: 10, weight: .semibold))
                                    .foregroundColor(meta.tint)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1.5)
                                    .background(meta.tint.opacity(0.15))
                                    .cornerRadius(5)
                            } else if let stage = item.last_stage, !stage.isEmpty {
                                Text(stage)
                                    .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                    .foregroundColor(accentColor)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1.5)
                                    .background(accentColor.opacity(0.15))
                                    .cornerRadius(5)
                            }
                        }
                        if isCompleted, let summary = item.summary, !summary.isEmpty {
                            Text(summary)
                                .font(.system(size: 12))
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                        } else if let pct = item.progress, pct >= 0 {
                            HStack(spacing: 6) {
                                ProgressView(value: min(100.0, max(0.0, pct)), total: 100.0)
                                    .tint(accentColor)
                                Text("\(Int(pct.rounded()))%")
                                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                                    .foregroundColor(.secondary)
                            }
                        }
                        let subTime: String = {
                            if isCompleted {
                                let fin = (item.finished_at?.isEmpty == false ? item.finished_at! : nil) ?? item.started_at ?? item.task_id
                                return "完成於 \(fin)"
                            }
                            return (item.last_heartbeat_at?.isEmpty == false ? "心跳 \(item.last_heartbeat_at!)" : nil) ?? item.started_at ?? item.task_id
                        }()
                        Text("\(item.status) · \(subTime)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(.secondary)
                            .lineLimit(1)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.secondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if !isError && !isCompleted && item.status == "RUNNING", let bSession = item.browser_session {
                Button {
                    selectedBrowserSession = bSession
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "safari.fill")
                            .font(.system(size: 10, weight: .bold))
                        Text("看畫面")
                            .font(.system(size: 11, weight: .bold))
                    }
                    .foregroundColor(.cyan)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Color.cyan.opacity(0.16))
                    .overlay(Capsule().stroke(Color.cyan.opacity(0.4), lineWidth: 0.8))
                    .clipShape(Capsule())
                }
                .buttonStyle(.plain)
            }

            if !isError && !isCompleted && item.status == "RUNNING" {
                Button {
                    taskPendingKill = item
                } label: {
                    if killingTaskIds.contains(item.task_id) {
                        ProgressView().scaleEffect(0.7)
                    } else {
                        Image(systemName: "stop.circle.fill")
                            .font(.system(size: 18))
                            .foregroundColor(.red.opacity(0.85))
                    }
                }
                .buttonStyle(.plain)
                .disabled(killingTaskIds.contains(item.task_id))
                .accessibilityLabel("終止任務")
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            if !isError && !isCompleted && item.status == "RUNNING" {
                Button(role: .destructive) {
                    taskPendingKill = item
                } label: {
                    Label("終止", systemImage: "stop.fill")
                }
            } else if isError {
                Button(role: .destructive) {
                    Task { await performDeleteFailed(item) }
                } label: {
                    Label("刪除", systemImage: "trash")
                }
                .disabled(deletingFailedTaskIds.contains(item.task_id))
            }
            Button {
                onDiscussTask?(item)
                dismiss()
            } label: {
                Label("帶入討論", systemImage: "bubble.left.and.text.bubble.right")
            }
            .tint(.cyan)
        }
    }
}
