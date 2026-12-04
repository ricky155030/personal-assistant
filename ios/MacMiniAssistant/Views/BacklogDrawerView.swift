import SwiftUI

/// 對話待辦提案池抽屜：管理對話中衍生之架構優化、技術債與跨專案待辦提案，支援篩選、新增、封存與一鍵派工。
struct BacklogDrawerView: View {
    var onDispatchPrompt: (String, Int) -> Void
    var onDiscussItem: ((BacklogItem) -> Void)? = nil
    var onPendingCountChanged: ((Int) -> Void)? = nil

    @Environment(\.dismiss) private var dismiss
    @State private var filterMode: BacklogFilter = .pending
    @State private var items: [BacklogItem] = []
    @State private var isLoading: Bool = true
    @State private var expandedIds: Set<String> = []
    @State private var dispatchingId: String? = nil
    @State private var deletingId: String? = nil
    @State private var quickTitle: String = ""
    @State private var isQuickCreating: Bool = false
    @State private var showAddSheet: Bool = false
    @State private var errorMessage: String? = nil

    enum BacklogFilter: String, CaseIterable, Identifiable {
        case pending = "pending"
        case all = "all"

        var id: String { rawValue }
        var title: String {
            switch self {
            case .pending: return "待處理"
            case .all: return "全部 / 已歸檔"
            }
        }
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("篩選狀態", selection: $filterMode) {
                    ForEach(BacklogFilter.allCases) { mode in
                        Text(mode.title).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .onChange(of: filterMode) { _, _ in
                    Task { await reload() }
                }

                // 頂部內嵌快速新增列（僅需輸入一句話即可建立 general 待處理提案）
                HStack(spacing: 8) {
                    TextField("快速記下想法或待辦，按送出即收錄...", text: $quickTitle)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 14))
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
                                    .scaleEffect(0.75)
                                    .tint(.white)
                            } else {
                                Image(systemName: "arrow.up.circle.fill")
                                    .font(.system(size: 20, weight: .semibold))
                            }
                        }
                        .foregroundColor(.white)
                        .frame(width: 34, height: 34)
                        .background(
                            Circle()
                                .fill(quickTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? Color.secondary.opacity(0.35) : Color.cyan)
                        )
                    }
                    .buttonStyle(.plain)
                    .disabled(quickTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isQuickCreating)
                    .accessibilityLabel("快速新增提案")
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 10)

                if let err = errorMessage {
                    Text(err)
                        .font(.caption)
                        .foregroundColor(.red)
                        .padding(.horizontal, 16)
                        .padding(.bottom, 6)
                }

                Group {
                    if isLoading && items.isEmpty {
                        ProgressView("載入 Backlog 中...")
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else if items.isEmpty {
                        ContentUnavailableView(
                            filterMode == .pending ? "目前無待處理提案" : "Backlog 尚無紀錄",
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
                            .font(.system(size: 16, weight: .semibold))
                    }
                    .accessibilityLabel("新增提案")
                }

                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .bold()
                }
            }
            .sheet(isPresented: $showAddSheet) {
                AddBacklogItemSheet { title, project, context in
                    if let res = await MacMiniAPIClient.shared.createBacklogItem(
                        title: title,
                        project: project,
                        context: context
                    ) {
                        onPendingCountChanged?(res.pendingCount)
                        await reload()
                    }
                }
                .presentationDetents([.medium])
                .presentationDragIndicator(.visible)
            }
            .task {
                await reload()
            }
        }
    }

    @ViewBuilder
    private func backlogCardRow(_ item: BacklogItem) -> some View {
        let isExpanded = expandedIds.contains(item.id)
        let isDispatching = dispatchingId == item.id
        let isDeleting = deletingId == item.id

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

                Spacer()

                Text(formattedTime(item.updatedAt.isEmpty ? item.createdAt : item.updatedAt))
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
            }

            Text(item.title)
                .font(.system(size: 15, weight: .semibold))
                .foregroundColor(.primary)
                .fixedSize(horizontal: false, vertical: true)

            if !item.context.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.context)
                        .font(.system(size: 13))
                        .foregroundColor(.secondary)
                        .lineLimit(isExpanded ? nil : 2)
                        .fixedSize(horizontal: false, vertical: true)

                    Button {
                        withAnimation(.easeInOut(duration: 0.18)) {
                            if isExpanded {
                                expandedIds.remove(item.id)
                            } else {
                                expandedIds.insert(item.id)
                            }
                        }
                    } label: {
                        Text(isExpanded ? "收合脈絡" : "展開脈絡")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundColor(.cyan)
                    }
                    .buttonStyle(.plain)
                }
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    // 帶入討論（主推互動：保持 pending 狀態，關閉抽屜並帶入主對話討論）
                    Button {
                        dismiss()
                        onDiscussItem?(item)
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "bubble.left.and.bubble.right.fill")
                                .font(.system(size: 11, weight: .semibold))
                            Text("帶入討論")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 6)
                        .background(Color.cyan)
                        .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)

                    // 一鍵派工
                    Button {
                        Task { await handleDispatch(item) }
                    } label: {
                        HStack(spacing: 4) {
                            if isDispatching {
                                ProgressView()
                                    .scaleEffect(0.7)
                            } else {
                                Image(systemName: "paperplane.fill")
                                    .font(.system(size: 11, weight: .semibold))
                            }
                            Text(isDispatching ? "派工中..." : "一鍵派工")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundColor(.white)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 6)
                        .background(Color.orange)
                        .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)

                    if item.status != "completed" {
                        Button {
                            Task { await handleStatusChange(item, newStatus: "completed") }
                        } label: {
                            Label("完成", systemImage: "checkmark.circle")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundColor(.green)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(Color.green.opacity(0.14))
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(isDispatching || isDeleting)
                    }

                    if item.status != "archived" {
                        Button {
                            Task { await handleStatusChange(item, newStatus: "archived") }
                        } label: {
                            Label("封存", systemImage: "archivebox")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundColor(.secondary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(Color.secondary.opacity(0.14))
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(isDispatching || isDeleting)
                    }

                    // 直接刪除按鈕
                    Button {
                        Task { await handleDelete(item) }
                    } label: {
                        HStack(spacing: 4) {
                            if isDeleting {
                                ProgressView()
                                    .scaleEffect(0.7)
                            } else {
                                Image(systemName: "trash")
                                    .font(.system(size: 11, weight: .semibold))
                            }
                            Text("刪除")
                                .font(.system(size: 12, weight: .medium))
                        }
                        .foregroundColor(.red)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.red.opacity(0.14))
                        .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(isDispatching || isDeleting)
                }
            }
            .padding(.top, 2)
        }
        .padding(.vertical, 4)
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
            case "dispatched": return ("已派工", .orange)
            case "completed": return ("已完成", .green)
            case "archived": return ("已封存", .gray)
            default: return ("待處理", .blue)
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

    private func reload() async {
        isLoading = true
        errorMessage = nil
        if let res = await MacMiniAPIClient.shared.fetchBacklog(status: filterMode.rawValue) {
            items = res.items
            onPendingCountChanged?(res.pendingCount)
        } else {
            errorMessage = "無法載入 Backlog，請確認 Mac mini 連線。"
        }
        isLoading = false
    }

    private func handleStatusChange(_ item: BacklogItem, newStatus: String) async {
        if let res = await MacMiniAPIClient.shared.updateBacklogStatus(id: item.id, status: newStatus) {
            onPendingCountChanged?(res.pendingCount)
            await reload()
        }
    }

    private func handleDispatch(_ item: BacklogItem) async {
        guard dispatchingId == nil else { return }
        dispatchingId = item.id
        if let res = await MacMiniAPIClient.shared.dispatchBacklogItem(id: item.id) {
            dispatchingId = nil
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
            onPendingCountChanged?(res.pendingCount)
            await reload()
        } else {
            errorMessage = "刪除失敗，請稍後再試。"
        }
        deletingId = nil
    }

    private func formattedTime(_ iso: String) -> String {
        guard iso.count >= 16 else { return iso }
        return String(iso.prefix(16)).replacingOccurrences(of: "T", with: " ")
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
