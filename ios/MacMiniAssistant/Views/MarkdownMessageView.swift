import SwiftUI

/// 原生輕量 Markdown 渲染器（零第三方依賴，支援動態字體與串流未閉合程式碼區塊）
struct MarkdownMessageView: View {
    let content: String
    @AppStorage("chatBaseFontSize") private var baseFontSize: Double = 15.0

    private enum Block: Identifiable {
        case heading(level: Int, text: String)
        case codeBlock(language: String, code: String)
        case blockquote(text: String)
        case bulletItem(marker: String, text: String)
        case table(headers: [String], rows: [[String]])
        case divider
        case paragraph(text: String)

        var id: String {
            switch self {
            case .heading(let lvl, let txt): return "h\(lvl)-\(txt.hashValue)"
            case .codeBlock(let lang, let code): return "code-\(lang)-\(code.hashValue)"
            case .blockquote(let txt): return "quote-\(txt.hashValue)"
            case .bulletItem(let m, let txt): return "li-\(m)-\(txt.hashValue)"
            case .table(let h, let r): return "tbl-\(h.joined().hashValue)-\(r.count)"
            case .divider: return "div-\(UUID().uuidString)"
            case .paragraph(let txt): return "p-\(txt.hashValue)"
            }
        }
    }

    var body: some View {
        let blocks = parseBlocks(content)
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                renderBlock(block)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private func renderBlock(_ block: Block) -> some View {
        switch block {
        case .heading(let level, let text):
            inlineMarkdownText(text)
                .font(headingFont(for: level))
                .fontWeight(.bold)
                .foregroundColor(.white)
                .padding(.top, level == 1 ? 6 : 4)
                .padding(.bottom, 1)

        case .codeBlock(let language, let code):
            CodeBlockCard(language: language, code: code, fontSize: max(11.5, baseFontSize - 2))

        case .blockquote(let text):
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 1.5)
                    .fill(Color.cyan.opacity(0.65))
                    .frame(width: 3)

                inlineMarkdownText(text)
                    .font(.system(size: max(12.0, baseFontSize - 0.5)))
                    .foregroundColor(.white.opacity(0.82))
                    .lineSpacing(3)
            }
            .padding(.vertical, 2)

        case .bulletItem(let marker, let text):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(marker)
                    .font(.system(size: baseFontSize, weight: .semibold))
                    .foregroundColor(.cyan.opacity(0.9))
                    .frame(minWidth: marker == "•" ? 10 : 18, alignment: .leading)

                inlineMarkdownText(text)
                    .font(.system(size: baseFontSize))
                    .foregroundColor(.white.opacity(0.94))
                    .lineSpacing(3.5)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

        case .table(let headers, let rows):
            MarkdownTableView(headers: headers, rows: rows, fontSize: max(11.5, baseFontSize - 2))

        case .divider:
            Divider()
                .background(Color.white.opacity(0.18))
                .padding(.vertical, 4)

        case .paragraph(let text):
            inlineMarkdownText(text)
                .font(.system(size: baseFontSize))
                .foregroundColor(.white.opacity(0.94))
                .lineSpacing(3.5)
        }
    }

    private func headingFont(for level: Int) -> Font {
        switch level {
        case 1: return .system(size: baseFontSize + 3.0)
        case 2: return .system(size: baseFontSize + 1.5)
        default: return .system(size: baseFontSize + 0.5)
        }
    }

    private func inlineMarkdownText(_ raw: String) -> Text {
        let prepared = Self.linkifyBareURLs(Self.sanitizeMarkdownLinks(raw))
        if let attr = try? AttributedString(
            markdown: prepared,
            options: AttributedString.MarkdownParsingOptions(
                interpretedSyntax: .inlineOnlyPreservingWhitespace
            )
        ) {
            return Text(attr)
        }
        return Text(prepared)
    }

    // MARK: - Block Parser
    private func parseBlocks(_ source: String) -> [Block] {
        let sanitizedSource = Self.sanitizeMarkdownLinks(source)
        let normalized = sanitizedSource
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        let lines = normalized.components(separatedBy: "\n")
        var blocks: [Block] = []
        var paragraphBuffer: [String] = []
        var i = 0

        func flushParagraph() {
            guard !paragraphBuffer.isEmpty else { return }
            let joined = paragraphBuffer.joined(separator: "\n")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty {
                blocks.append(.paragraph(text: joined))
            }
            paragraphBuffer.removeAll()
        }

        while i < lines.count {
            let line = lines[i]
            let trimmed = line.trimmingCharacters(in: .whitespaces)

            // 1. 圍欄程式碼區塊 (```lang ... ```)
            if trimmed.hasPrefix("```") {
                flushParagraph()
                let lang = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                var codeLines: [String] = []
                i += 1
                while i < lines.count {
                    let inner = lines[i]
                    if inner.trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                        i += 1
                        break
                    }
                    codeLines.append(inner)
                    i += 1
                }
                blocks.append(.codeBlock(language: lang, code: codeLines.joined(separator: "\n")))
                continue
            }

            // 2. 空行
            if trimmed.isEmpty {
                flushParagraph()
                i += 1
                continue
            }

            // 3. 分隔線
            if isHorizontalRule(trimmed) {
                flushParagraph()
                blocks.append(.divider)
                i += 1
                continue
            }

            // 4. 標題 (# / ## / ###)
            if let (lvl, title) = parseHeading(trimmed) {
                flushParagraph()
                blocks.append(.heading(level: lvl, text: title))
                i += 1
                continue
            }

            // 5. 表格 (| ... | 且下一行是 | --- |)
            if isTableRow(trimmed), i + 1 < lines.count, isTableSeparator(lines[i + 1]) {
                flushParagraph()
                let headers = splitTableCells(trimmed)
                i += 2
                var rows: [[String]] = []
                while i < lines.count {
                    let rowTrimmed = lines[i].trimmingCharacters(in: .whitespaces)
                    if isTableRow(rowTrimmed) {
                        rows.append(splitTableCells(rowTrimmed))
                        i += 1
                    } else {
                        break
                    }
                }
                blocks.append(.table(headers: headers, rows: rows))
                continue
            }

            // 6. 引言 (> ...)
            if trimmed.hasPrefix(">") {
                flushParagraph()
                var quoteLines: [String] = []
                while i < lines.count {
                    let qt = lines[i].trimmingCharacters(in: .whitespaces)
                    if qt.hasPrefix(">") {
                        let stripped = String(qt.dropFirst()).trimmingCharacters(in: .whitespaces)
                        quoteLines.append(stripped)
                        i += 1
                    } else {
                        break
                    }
                }
                blocks.append(.blockquote(text: quoteLines.joined(separator: "\n")))
                continue
            }

            // 7. 無序 / 有序清單
            if let (marker, itemText) = parseListItem(trimmed) {
                flushParagraph()
                blocks.append(.bulletItem(marker: marker, text: itemText))
                i += 1
                continue
            }

            // 8. 一般段落行
            paragraphBuffer.append(line)
            i += 1
        }

        flushParagraph()
        return blocks
    }

    private func isHorizontalRule(_ trimmed: String) -> Bool {
        let stripped = trimmed.replacingOccurrences(of: " ", with: "")
        guard stripped.count >= 3 else { return false }
        return stripped.allSatisfy { $0 == "-" }
            || stripped.allSatisfy { $0 == "*" }
            || stripped.allSatisfy { $0 == "_" }
    }

    private func parseHeading(_ trimmed: String) -> (Int, String)? {
        var count = 0
        for ch in trimmed {
            if ch == "#" { count += 1 } else { break }
        }
        guard (1...4).contains(count) else { return nil }
        let rest = trimmed.dropFirst(count)
        guard rest.first == " " else { return nil }
        let title = String(rest).trimmingCharacters(in: .whitespaces)
        return title.isEmpty ? nil : (count, title)
    }

    private func parseListItem(_ trimmed: String) -> (String, String)? {
        for prefix in ["- ", "* ", "+ "] {
            if trimmed.hasPrefix(prefix) {
                return ("•", String(trimmed.dropFirst(prefix.count)))
            }
        }
        if let dotRange = trimmed.range(of: ". "), dotRange.lowerBound > trimmed.startIndex {
            let numPart = trimmed[..<dotRange.lowerBound]
            if numPart.allSatisfy(\.isNumber) {
                return ("\(numPart).", String(trimmed[dotRange.upperBound...]))
            }
        }
        return nil
    }

    private func isTableRow(_ trimmed: String) -> Bool {
        trimmed.hasPrefix("|") && trimmed.contains("|") && trimmed.count >= 3
    }

    private func isTableSeparator(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.contains("|") && trimmed.contains("-") else { return false }
        let allowed = CharacterSet(charactersIn: "|-: ")
        return trimmed.unicodeScalars.allSatisfy { allowed.contains($0) }
    }

    private func splitTableCells(_ trimmed: String) -> [String] {
        var s = trimmed
        if s.hasPrefix("|") { s.removeFirst() }
        if s.hasSuffix("|") { s.removeLast() }
        return s.components(separatedBy: "|").map {
            $0.trimmingCharacters(in: .whitespaces)
        }
    }
}

// MARK: - 程式碼區塊卡片（支援語言標籤、行數統計、長代碼預設摺疊與一鍵複製）
private struct CodeBlockCard: View {
    let language: String
    let code: String
    let fontSize: Double
    @State private var copied: Bool = false
    @State private var isExpanded: Bool = false

    private var lines: [String] {
        code.components(separatedBy: "\n")
    }

    private var isCollapsible: Bool {
        lines.count > 8
    }

    private var displayedCode: String {
        if !isCollapsible || isExpanded {
            return code
        }
        return lines.prefix(6).joined(separator: "\n")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text(language.isEmpty ? "code" : language)
                    .font(.caption2)
                    .fontWeight(.semibold)
                    .foregroundColor(Color(white: 0.72))

                Text("· \(lines.count) 行")
                    .font(.caption2)
                    .foregroundColor(Color(white: 0.48))

                Spacer()

                if isCollapsible {
                    Button(action: {
                        withAnimation(.easeInOut(duration: 0.2)) {
                            isExpanded.toggle()
                        }
                    }) {
                        HStack(spacing: 3) {
                            Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                                .font(.system(size: 9.5, weight: .bold))
                            Text(isExpanded ? "收合" : "展開")
                                .font(.caption2)
                                .fontWeight(.medium)
                        }
                        .foregroundColor(.cyan.opacity(0.9))
                    }
                    .buttonStyle(.plain)
                }

                Button(action: {
                    UIPasteboard.general.string = code
                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                    copied = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                        copied = false
                    }
                }) {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                            .font(.caption2)
                        Text(copied ? "已複製" : "複製")
                            .font(.caption2)
                            .fontWeight(.medium)
                    }
                    .foregroundColor(copied ? .green : Color(white: 0.78))
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(Color.white.opacity(0.06))

            ScrollView(.horizontal, showsIndicators: false) {
                Text(displayedCode)
                    .font(.system(size: fontSize, design: .monospaced))
                    .foregroundColor(Color(white: 0.92))
                    .textSelection(.enabled)
                    .padding(12)
            }

            if isCollapsible && !isExpanded {
                Button(action: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isExpanded = true
                    }
                }) {
                    HStack {
                        Spacer()
                        Text("展開完整程式碼（還有 \(lines.count - 6) 行）")
                            .font(.caption2)
                            .fontWeight(.medium)
                            .foregroundColor(.cyan.opacity(0.9))
                        Spacer()
                    }
                    .padding(.vertical, 6)
                    .background(Color.white.opacity(0.04))
                }
                .buttonStyle(.plain)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color(red: 0.08, green: 0.09, blue: 0.12))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(Color.white.opacity(0.12), lineWidth: 1)
                )
        )
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

// MARK: - 表格元件（Grid 欄寬自動對齊 + 支援行內 Markdown + 長表摺疊 + 一鍵複製）
private struct MarkdownTableView: View {
    let headers: [String]
    let rows: [[String]]
    let fontSize: Double
    @State private var isExpanded: Bool = false
    @State private var copied: Bool = false

    private var isCollapsible: Bool {
        rows.count > 8
    }

    private var visibleRows: [[String]] {
        if !isCollapsible || isExpanded {
            return rows
        }
        return Array(rows.prefix(6))
    }

    private func cellText(_ raw: String) -> Text {
        let prepared = MarkdownMessageView.linkifyBareURLs(MarkdownMessageView.sanitizeMarkdownLinks(raw))
        if let attr = try? AttributedString(
            markdown: prepared,
            options: AttributedString.MarkdownParsingOptions(
                interpretedSyntax: .inlineOnlyPreservingWhitespace
            )
        ) {
            return Text(attr)
        }
        return Text(prepared)
    }

    private func tableAsMarkdown() -> String {
        let head = "| " + headers.joined(separator: " | ") + " |"
        let sep = "| " + headers.map { _ in "---" }.joined(separator: " | ") + " |"
        let body = rows.map { row in
            let padded = (0..<headers.count).map { $0 < row.count ? row[$0] : "" }
            return "| " + padded.joined(separator: " | ") + " |"
        }
        return ([head, sep] + body).joined(separator: "\n")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "tablecells")
                    .font(.caption2)
                    .foregroundColor(.cyan.opacity(0.85))
                Text("\(rows.count) 列 × \(headers.count) 欄")
                    .font(.caption2)
                    .foregroundColor(Color(white: 0.58))

                Spacer()

                if isCollapsible {
                    Button(action: {
                        withAnimation(.easeInOut(duration: 0.2)) {
                            isExpanded.toggle()
                        }
                    }) {
                        HStack(spacing: 3) {
                            Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                                .font(.system(size: 9.5, weight: .bold))
                            Text(isExpanded ? "收合" : "展開")
                                .font(.caption2)
                                .fontWeight(.medium)
                        }
                        .foregroundColor(.cyan.opacity(0.9))
                    }
                    .buttonStyle(.plain)
                }

                Button(action: {
                    UIPasteboard.general.string = tableAsMarkdown()
                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                    copied = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                        copied = false
                    }
                }) {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                            .font(.caption2)
                        Text(copied ? "已複製" : "複製")
                            .font(.caption2)
                            .fontWeight(.medium)
                    }
                    .foregroundColor(copied ? .green : Color(white: 0.78))
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(Color.white.opacity(0.05))

            Divider().background(Color.white.opacity(0.1))

            ScrollView(.horizontal, showsIndicators: false) {
                Grid(alignment: .leading, horizontalSpacing: 0, verticalSpacing: 0) {
                    GridRow {
                        ForEach(Array(headers.enumerated()), id: \.offset) { _, header in
                            cellText(header)
                                .font(.system(size: fontSize, weight: .bold))
                                .foregroundColor(.white)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 7)
                                .frame(minWidth: 72, alignment: .leading)
                        }
                    }
                    .background(Color.white.opacity(0.08))

                    ForEach(Array(visibleRows.enumerated()), id: \.offset) { rIdx, row in
                        Divider().background(Color.white.opacity(0.1))
                        GridRow {
                            ForEach(0..<headers.count, id: \.self) { cIdx in
                                let cell = cIdx < row.count ? row[cIdx] : ""
                                cellText(cell)
                                    .font(.system(size: fontSize))
                                    .foregroundColor(.white.opacity(0.88))
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 6)
                                    .frame(minWidth: 72, alignment: .leading)
                            }
                        }
                        .background(rIdx % 2 == 1 ? Color.white.opacity(0.025) : Color.clear)
                    }
                }
                .textSelection(.enabled)
            }

            if isCollapsible && !isExpanded {
                Button(action: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isExpanded = true
                    }
                }) {
                    HStack {
                        Spacer()
                        Text("展開完整表格（還有 \(rows.count - 6) 列）")
                            .font(.caption2)
                            .fontWeight(.medium)
                            .foregroundColor(.cyan.opacity(0.9))
                        Spacer()
                    }
                    .padding(.vertical, 6)
                    .background(Color.white.opacity(0.04))
                }
                .buttonStyle(.plain)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.white.opacity(0.03))
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(Color.white.opacity(0.12), lineWidth: 1)
                )
        )
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

// MARK: - 連結淨化、裸網址超連結與正文圖片抽離工具（避開程式碼區塊與行內代碼）
extension MarkdownMessageView {
    private static let validURLPrefixes = ["http://", "https://", "/static/", "/reports/"]
    private static let codeSegmentRegex = try? NSRegularExpression(
        pattern: "(```[\\s\\S]*?(?:```|$)|`[^`\\n]+`)",
        options: []
    )
    private static let innerMdLinkRegex = try? NSRegularExpression(
        pattern: "\\[[^\\]]*\\]\\(\\s*<?((?:https?://|/static/|/reports/)[^\\s>)]+)>?(?:\\s+(?:\"[^\"]*\"|'[^']*'))?\\s*\\)",
        options: []
    )
    private static let brokenJoinURLRegex = try? NSRegularExpression(
        pattern: "\\]\\(\\s*<?((?:https?://|/static/|/reports/)[^\\s>)]+)>?(?:\\s+(?:\"[^\"]*\"|'[^']*'))?\\s*\\)\\s*$",
        options: []
    )
    private static let imageExtRegex = try? NSRegularExpression(
        pattern: "\\.(?:jpe?g|png|webp|gif)(?:[?#][^\\s)]*)?$",
        options: [.caseInsensitive]
    )
    private static let bareImageURLRegex = try? NSRegularExpression(
        pattern: "(?<![(\\w\"'=])<?((?:https?://[^\\s<>()\\[\\]\"']+|(?:/static/|/reports/)[^\\s<>()\\[\\]\"']+?)\\.(?:jpe?g|png|webp|gif)(?:[?#][^\\s<>()\\[\\]\"']*)?)>?",
        options: [.caseInsensitive]
    )
    private static let bareHTTPURLRegex = try? NSRegularExpression(
        pattern: "https?://[^\\s<>\\[\\]\"']+",
        options: [.caseInsensitive]
    )

    private static func isValidURL(_ url: String) -> Bool {
        validURLPrefixes.contains { url.hasPrefix($0) }
    }

    private static func isImageURL(_ url: String) -> Bool {
        guard isValidURL(url), let regex = imageExtRegex else { return false }
        let ns = url as NSString
        return regex.firstMatch(in: url, options: [], range: NSRange(location: 0, length: ns.length)) != nil
    }

    private static func stripTargetURL(_ rawTarget: String) -> String {
        var target = rawTarget.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !target.isEmpty else { return "" }
        if let quoteRange = target.range(of: "\\s+(?:\"[^\"]*\"|'[^']*')\\s*$", options: .regularExpression) {
            target = String(target[..<quoteRange.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if target.hasPrefix("<"), target.hasSuffix(">"), target.count > 2 {
            target = String(target.dropFirst().dropLast()).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return target
    }

    private static func transformOutsideCode(_ text: String, transform: (String) -> String) -> String {
        guard !text.isEmpty, let regex = codeSegmentRegex else { return text }
        let ns = text as NSString
        let matches = regex.matches(in: text, options: [], range: NSRange(location: 0, length: ns.length))
        if matches.isEmpty {
            return transform(text)
        }

        var result = ""
        var cursor = 0
        for match in matches {
            let range = match.range
            if range.location > cursor {
                let plain = ns.substring(with: NSRange(location: cursor, length: range.location - cursor))
                result += transform(plain)
            }
            result += ns.substring(with: range)
            cursor = range.location + range.length
        }
        if cursor < ns.length {
            let tail = ns.substring(with: NSRange(location: cursor, length: ns.length - cursor))
            result += transform(tail)
        }
        return result
    }

    private static func extractRestoredURL(from rawTarget: String) -> String? {
        let target = rawTarget.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !target.isEmpty else { return nil }
        let ns = target as NSString

        if let regex = innerMdLinkRegex {
            let matches = regex.matches(in: target, options: [], range: NSRange(location: 0, length: ns.length))
            if let last = matches.last, last.numberOfRanges > 1 {
                let candidate = ns.substring(with: last.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
                if isValidURL(candidate) {
                    return candidate
                }
            }
        }

        if let regex = brokenJoinURLRegex,
           let match = regex.firstMatch(in: target, options: [], range: NSRange(location: 0, length: ns.length)),
           match.numberOfRanges > 1 {
            let candidate = ns.substring(with: match.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
            if isValidURL(candidate) {
                return candidate
            }
        }
        return nil
    }

    private static func scanMarkdownLinks(
        in segment: String,
        onLink: (_ isImage: Bool, _ label: String, _ target: String, _ fullRaw: String) -> String
    ) -> String {
        let chars = Array(segment)
        let n = chars.count
        var i = 0
        var out = ""

        while i < n {
            // 雙層方括號 [[label](url1)](url2)
            if chars[i] == "[", i + 1 < n, chars[i + 1] == "[" {
                let innerStart = i + 1
                var closeInner = innerStart + 1
                while closeInner < n, chars[closeInner] != "]" {
                    if chars[closeInner] == "\n" { break }
                    closeInner += 1
                }
                if closeInner < n, chars[closeInner] == "]", closeInner + 1 < n, chars[closeInner + 1] == "(" {
                    var depth = 1
                    var p = closeInner + 2
                    while p < n, depth > 0 {
                        if chars[p] == "(" { depth += 1 }
                        else if chars[p] == ")" { depth -= 1 }
                        p += 1
                    }
                    if depth == 0, p < n, chars[p] == "]", p + 1 < n, chars[p + 1] == "(" {
                        var depth2 = 1
                        var p2 = p + 2
                        while p2 < n, depth2 > 0 {
                            if chars[p2] == "(" { depth2 += 1 }
                            else if chars[p2] == ")" { depth2 -= 1 }
                            p2 += 1
                        }
                        if depth2 == 0 {
                            let label = String(chars[(innerStart + 1)..<closeInner])
                            let innerTarget = String(chars[(closeInner + 2)..<(p - 1)])
                            let cleanedInner = extractRestoredURL(from: innerTarget) ?? stripTargetURL(innerTarget)
                            if isValidURL(cleanedInner) {
                                let collapsed = "[\(label)](\(cleanedInner))"
                                out += onLink(false, label, cleanedInner, collapsed)
                                i = p2
                                continue
                            }
                        }
                    }
                }
            }

            var isImage = false
            var bracketStart = i
            if chars[i] == "!", i + 1 < n, chars[i + 1] == "[" {
                isImage = true
                bracketStart = i + 1
            } else if chars[i] != "[" {
                out.append(chars[i])
                i += 1
                continue
            }

            var j = bracketStart + 1
            var bracketDepth = 1
            var validLabel = true
            while j < n, bracketDepth > 0 {
                let ch = chars[j]
                if ch == "\n", j + 1 < n, chars[j + 1] == "\n" {
                    validLabel = false
                    break
                }
                if ch == "\\", j + 1 < n {
                    j += 2
                    continue
                }
                if ch == "[" {
                    bracketDepth += 1
                } else if ch == "]" {
                    bracketDepth -= 1
                    if bracketDepth == 0 { break }
                }
                j += 1
            }

            if !validLabel || bracketDepth != 0 || j + 1 >= n || chars[j + 1] != "(" {
                out.append(chars[i])
                i += 1
                continue
            }

            let label = String(chars[(bracketStart + 1)..<j])
            let parenStart = j + 1
            var k = parenStart + 1
            var parenDepth = 1
            while k < n, parenDepth > 0 {
                let ch = chars[k]
                if ch == "\n" { break }
                if ch == "(" {
                    parenDepth += 1
                } else if ch == ")" {
                    parenDepth -= 1
                    if parenDepth == 0 {
                        k += 1
                        break
                    }
                }
                k += 1
            }

            if parenDepth == 1 {
                var lineEnd = parenStart + 1
                while lineEnd < n, chars[lineEnd] != "\n" { lineEnd += 1 }
                let rawSlice = String(chars[(parenStart + 1)..<lineEnd])
                if rawSlice.hasSuffix(")"), extractRestoredURL(from: rawSlice) != nil {
                    let fullRaw = String(chars[i..<lineEnd])
                    out += onLink(isImage, label, rawSlice, fullRaw)
                    i = lineEnd
                    continue
                }
            }

            if parenDepth != 0 {
                out.append(chars[i])
                i += 1
                continue
            }

            let target = String(chars[(parenStart + 1)..<(k - 1)])
            let fullRaw = String(chars[i..<k])
            out += onLink(isImage, label, target, fullRaw)
            i = k
        }

        return out
    }

    public static func sanitizeMarkdownLinks(_ source: String) -> String {
        guard !source.isEmpty else { return source }
        return transformOutsideCode(source) { segment in
            var result = segment
            for _ in 0..<3 {
                let updated = scanMarkdownLinks(in: result) { isImage, label, target, fullRaw in
                    if let restored = extractRestoredURL(from: target) {
                        let prefix = isImage ? "!" : ""
                        return "\(prefix)[\(label)](\(restored))"
                    }
                    return fullRaw
                }
                if updated == result { break }
                result = updated
            }
            return result
        }
    }

    public static func linkifyBareURLs(_ source: String) -> String {
        guard !source.isEmpty, let regex = bareHTTPURLRegex else { return source }
        return transformOutsideCode(source) { segment in
            // 先保留既有 [label](url) 與 ![alt](url) 與 <url>，只對其餘純文字段落將裸網址包為 [url](url)
            var protectedParts: [String] = []
            let marked = scanMarkdownLinks(in: segment) { _, _, _, fullRaw in
                let idx = protectedParts.count
                protectedParts.append(fullRaw)
                return "\u{0000}MDLINK_\(idx)\u{0000}"
            }

            let ns = marked as NSString
            let matches = regex.matches(in: marked, options: [], range: NSRange(location: 0, length: ns.length))
            var output = ""
            var cursor = 0
            let trailingPunctuation = CharacterSet(charactersIn: ".,;:!?。，、；：！？")

            for match in matches {
                let range = match.range
                if range.location > cursor {
                    output += ns.substring(with: NSRange(location: cursor, length: range.location - cursor))
                }
                let prefixChar: Character? = range.location > 0
                    ? Character(UnicodeScalar(ns.character(at: range.location - 1))!)
                    : nil
                var rawUrl = ns.substring(with: range)

                if prefixChar == "<" {
                    output += rawUrl
                } else {
                    var suffix = ""
                    // 剝除尾端標點與未配對右括號
                    while let last = rawUrl.last {
                        if let scalar = last.unicodeScalars.first, last.unicodeScalars.count == 1, trailingPunctuation.contains(scalar) {
                            suffix = String(last) + suffix
                            rawUrl.removeLast()
                        } else if last == ")" {
                            let opens = rawUrl.filter { $0 == "(" }.count
                            let closes = rawUrl.filter { $0 == ")" }.count
                            if closes > opens {
                                suffix = ")" + suffix
                                rawUrl.removeLast()
                            } else {
                                break
                            }
                        } else {
                            break
                        }
                    }

                    if !rawUrl.isEmpty {
                        output += "[\(rawUrl)](\(rawUrl))\(suffix)"
                    } else {
                        output += ns.substring(with: range)
                    }
                }
                cursor = range.location + range.length
            }

            if cursor < ns.length {
                output += ns.substring(with: NSRange(location: cursor, length: ns.length - cursor))
            }

            for (idx, part) in protectedParts.enumerated() {
                output = output.replacingOccurrences(of: "\u{0000}MDLINK_\(idx)\u{0000}", with: part)
            }
            return output
        }
    }

    public static func extractBodyImages(from source: String) -> (cleanedText: String, imageURLStrings: [String]) {
        guard !source.isEmpty else { return ("", []) }
        let sanitized = sanitizeMarkdownLinks(source)
        var extracted: [String] = []

        var cleaned = transformOutsideCode(sanitized) { segment in
            var updated = scanMarkdownLinks(in: segment) { isImage, label, target, fullRaw in
                let url = stripTargetURL(target)
                if isImage {
                    if isValidURL(url) {
                        extracted.append(url)
                        return ""
                    }
                    return fullRaw
                }

                // 處理 [![alt](img_url)](link_url)
                let trimmedLabel = label.trimmingCharacters(in: .whitespacesAndNewlines)
                if trimmedLabel.hasPrefix("!["),
                   let openParen = trimmedLabel.firstIndex(of: "("),
                   trimmedLabel.hasSuffix(")") {
                    let closeBracket = trimmedLabel.index(before: openParen)
                    if trimmedLabel[closeBracket] == "]" {
                        let altStart = trimmedLabel.index(trimmedLabel.startIndex, offsetBy: 2)
                        let altText = String(trimmedLabel[altStart..<closeBracket]).trimmingCharacters(in: .whitespacesAndNewlines)
                        let imgRaw = String(trimmedLabel[trimmedLabel.index(after: openParen)..<trimmedLabel.index(before: trimmedLabel.endIndex)])
                        let imgUrl = stripTargetURL(imgRaw)
                        if isValidURL(imgUrl) {
                            extracted.append(imgUrl)
                            if !isValidURL(url) || url == imgUrl || isImageURL(url) {
                                return ""
                            }
                            return altText.isEmpty ? "" : "[\(altText)](\(url))"
                        }
                    }
                }

                if isImageURL(url) {
                    extracted.append(url)
                    return ""
                }
                return fullRaw
            }

            if let bareRegex = bareImageURLRegex {
                let ns = updated as NSString
                let matches = bareRegex.matches(in: updated, options: [], range: NSRange(location: 0, length: ns.length))
                if !matches.isEmpty {
                    var rebuilt = ""
                    var cursor = 0
                    for match in matches {
                        let fullRange = match.range
                        if fullRange.location > cursor {
                            rebuilt += ns.substring(with: NSRange(location: cursor, length: fullRange.location - cursor))
                        }
                        let url = match.numberOfRanges > 1
                            ? ns.substring(with: match.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
                            : ""
                        if isImageURL(url) {
                            extracted.append(url)
                        } else {
                            rebuilt += ns.substring(with: fullRange)
                        }
                        cursor = fullRange.location + fullRange.length
                    }
                    if cursor < ns.length {
                        rebuilt += ns.substring(with: NSRange(location: cursor, length: ns.length - cursor))
                    }
                    updated = rebuilt
                }
            }

            return updated
        }

        if !extracted.isEmpty {
            let emptyBulletPattern = "^[ \\t]*(?:[-*+]|\\d+\\.)[ \\t]*$"
            let filteredLines = cleaned.components(separatedBy: "\n").compactMap { line -> String? in
                if line.range(of: emptyBulletPattern, options: .regularExpression) != nil {
                    return nil
                }
                return line.replacingOccurrences(of: "\\s+$", with: "", options: .regularExpression)
            }
            cleaned = filteredLines.joined(separator: "\n")
        }

        cleaned = cleaned.replacingOccurrences(of: "\\n{3,}", with: "\n\n", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)

        var unique: [String] = []
        var seen = Set<String>()
        for url in extracted where !seen.contains(url) {
            seen.insert(url)
            unique.append(url)
        }
        return (cleaned, unique)
    }
}
