import AppKit
import SwiftUI
import SQLite3
import UserNotifications

// Select the property wrapper when building with standalone Command Line Tools.
typealias ViewState<Value> = SwiftUI.State<Value>

struct Job: Identifiable, Equatable {
    let id, title, kind, suffix, state, detail, output: String
    let received, total: Int64

    let stage, track: String
    let estimated: Bool
    let fragment, fragments: Int64
    let speed, eta, sampled: Double

    var canRemoveImmediately: Bool { ["Complete", "Canceled"].contains(state) }
}

private struct JobProgress: View {
    let job: Job
    private var active: Bool { job.state == "Downloading" }
    private var transferring: Bool { job.stage == "Downloading" }
    private var fraction: Double? {
        if job.total > 0 { return min(1, Double(job.received) / Double(job.total)) }
        if job.fragments > 0 { return min(1, Double(job.fragment) / Double(job.fragments)) }
        return nil
    }

    private func bytes(_ count: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: count, countStyle: .file)
    }

    private var heading: String {
        let format = job.kind == "direct" ? job.suffix : job.kind
        var labels = [format.uppercased(), active ? job.stage : job.state]
        if transferring && (active || job.state == "Paused") {
            if !job.track.isEmpty { labels.append(job.track) }
            if let fraction {
                labels.append((job.estimated ? "~" : "") + "\(Int(fraction * 100))%")
            }
        }
        return labels.joined(separator: " · ")
    }

    private var details: String {
        var labels = [bytes(job.received)]
        if transferring && (active || job.state == "Paused") {
            if job.total > 0 {
                labels[0] += " of " + (job.estimated ? "~" : "") + bytes(job.total)
            } else if job.fragments > 0 {
                labels.append("\(job.fragment) of \(job.fragments) fragments")
            }
            if active && Date().timeIntervalSince1970 - job.sampled <= 5 && job.speed > 0 {
                labels.append(bytes(Int64(job.speed)) + "/s")
                if job.eta >= 0 {
                    let formatter = DateComponentsFormatter()
                    formatter.allowedUnits = job.eta >= 3600 ? [.hour, .minute] : [.minute, .second]
                    formatter.unitsStyle = .abbreviated
                    if let duration = formatter.string(from: job.eta) {
                        labels.append("about " + duration + " left")
                    }
                }
            }
        }
        return labels.joined(separator: " · ")
    }

    var body: some View {
        Text(heading).font(.caption).foregroundStyle(.secondary)
        if transferring && (active || job.state == "Paused"), let fraction {
            ProgressView(value: fraction).accessibilityLabel(heading)
        } else if active {
            ProgressView().progressViewStyle(.linear).accessibilityLabel(heading)
        }
        if job.state == "Complete" || transferring && (active || job.state == "Paused") {
            Text(details).font(.caption).foregroundStyle(.secondary)
        }
    }
}

final class QueueModel: ObservableObject {
    @Published var jobs: [Job] = []
    @Published var focusSearch = false
    @Published var showAdd = false
    @Published var detailsJob: Job?
    @Published var revealID: String?
    @Published var error = ""
    @Published var simultaneousDownloads = 2
    @Published var destination = NSHomeDirectory() + "/Downloads"
    private var database: OpaquePointer?
    private var timer: Timer?
    private var worker: Process?
    private let resources = Bundle.main.resourceURL!

    init() {
        QueueNotifications.shared.configure()
        do {
            let defaultRoot = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Application Support/Video Harbor")
            let root = ProcessInfo.processInfo.environment["VIDEO_HARBOR_DATA"].map { URL(fileURLWithPath: $0) } ?? defaultRoot
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            guard sqlite3_open(root.appendingPathComponent("queue.sqlite").path, &database) == SQLITE_OK else {
                error = "Could not open the download queue."
                return
            }
            sqlite3_busy_timeout(database, 2000)
            let schema = try String(contentsOf: resources.appendingPathComponent("schema.sql"), encoding: .utf8)
            guard sqlite3_exec(database, schema, nil, nil, nil) == SQLITE_OK else {
                error = "Could not initialize the download queue."
                return
            }
            startWorker()
            refresh()
            timer = Timer.scheduledTimer(withTimeInterval: 0.8, repeats: true) { [weak self] _ in self?.refresh() }
        } catch { self.error = error.localizedDescription }
    }

    private func startWorker() {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = [resources.appendingPathComponent("engine.py").path, "--worker"]
        do { try process.run(); worker = process }
        catch { self.error = "Install the Xcode Command Line Tools to start the download engine." }
    }

    @discardableResult private func rows(_ sql: String, _ values: [String] = [], handle: (OpaquePointer) -> Void) -> Bool {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(database, sql, -1, &statement, nil) == SQLITE_OK, let statement else { return false }
        defer { sqlite3_finalize(statement) }
        for (i, value) in values.enumerated() {
            sqlite3_bind_text(statement, Int32(i + 1), value, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
        }
        var result = sqlite3_step(statement)
        while result == SQLITE_ROW {
            handle(statement)
            result = sqlite3_step(statement)
        }
        return result == SQLITE_DONE
    }

    func diagnostics(for job: Job) -> DownloadDiagnostics {
        var lines: [String] = []
        var commands: [String] = []
        var attempt = 0
        let loaded = rows("""
            SELECT jobs.url,jobs.state,a.id,a.started,a.request_range,a.hops
            FROM jobs LEFT JOIN direct_attempts a ON a.job_id=jobs.id WHERE jobs.id=? ORDER BY a.id
            """, [job.id]) { statement in
            func text(_ index: Int32) -> String { String(cString: sqlite3_column_text(statement, index)) }
            if lines.isEmpty {
                lines = ["Submitted URL · " + redactedDownloadURL(text(0)), "State · " + text(1)]
            }
            guard sqlite3_column_type(statement, 2) != SQLITE_NULL else { return }
            attempt += 1
            let started = Date(timeIntervalSince1970: sqlite3_column_double(statement, 3))
            let range = text(4)
            let hops = try? JSONDecoder().decode([DownloadHop].self, from: Data(text(5).utf8))
            lines.append("")
            lines.append("Attempt \(attempt) · " + started.formatted(date: .abbreviated, time: .standard))
            lines.append(range.isEmpty ? "GET" : "GET · Range " + range)
            if let hops, !hops.isEmpty {
                for (index, hop) in hops.enumerated() {
                    let status = hop.status.map { "HTTP " + String($0) } ?? hop.error ?? "No response recorded"
                    let referer = hop.refererSent == true ? " · Referrer sent" : ""
                    lines.append("\(index + 1). \(status) · \(hop.url)\(referer)")
                    if let curl = hop.curl {
                        commands.append("# Attempt \(attempt), request \(index + 1) · \(status)\n" + curl)
                    }
                }
            } else {
                lines.append("No HTTP response recorded.")
            }
        }
        guard loaded else { return DownloadDiagnostics(summary: "Couldn’t read download details.") }
        guard !lines.isEmpty else { return DownloadDiagnostics(summary: "This download is no longer in the queue.") }
        if attempt == 0 {
            lines.append(job.kind == "direct"
                         ? "No request trace has been recorded for this download."
                         : "Request traces are available for direct downloads.")
        }
        return DownloadDiagnostics(summary: lines.joined(separator: "\n"),
                                   commands: commands.joined(separator: "\n\n"))
    }

    func refresh() {
        var current: [Job] = []
        let loaded = rows("""
            SELECT id,title,kind,state,detail,output,bytes,total,coalesce(p.stage,CASE WHEN state='Paused' AND bytes>0 THEN 'Downloading' ELSE 'Preparing' END),
                   coalesce(p.track,''),p.estimated,p.fragment,p.fragments,p.speed,coalesce(p.eta,-1),p.sampled,jobs.suffix
            FROM jobs LEFT JOIN job_progress p ON p.job_id=jobs.id ORDER BY created DESC
            """) { statement in
            func text(_ i: Int32) -> String { String(cString: sqlite3_column_text(statement, i)) }
            current.append(Job(id: text(0), title: text(1), kind: text(2), suffix: text(16), state: text(3),
                               detail: text(4), output: text(5), received: sqlite3_column_int64(statement, 6),
                               total: sqlite3_column_int64(statement, 7), stage: text(8), track: text(9),
                               estimated: sqlite3_column_int(statement, 10) != 0,
                               fragment: sqlite3_column_int64(statement, 11), fragments: sqlite3_column_int64(statement, 12),
                               speed: sqlite3_column_double(statement, 13), eta: sqlite3_column_double(statement, 14),
                               sampled: sqlite3_column_double(statement, 15)))
        }
        guard loaded else { return }
        QueueNotifications.shared.observe(current)
        if jobs != current { jobs = current }
        rows("SELECT value FROM preferences WHERE key='destination'") {
            let path = String(cString: sqlite3_column_text($0, 0))
            if destination != path { destination = path }
        }
        rows("SELECT value FROM preferences WHERE key='simultaneous_downloads'") {
            let value = Int(sqlite3_column_int($0, 0))
            let limit = (1...4).contains(value) ? value : 2
            if simultaneousDownloads != limit { simultaneousDownloads = limit }
        }
        if let worker, !worker.isRunning && worker.terminationStatus != 0 {
            error = "The download engine stopped. Reopen the app to restart it."
        }
    }

    func execute(_ sql: String, _ values: [String]) {
        if !write(sql, values) { error = "Could not save the change. Try again." }
        refresh()
    }

    private func write(_ sql: String, _ values: [String] = []) -> Bool {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(database, sql, -1, &statement, nil) == SQLITE_OK else { return false }
        defer { sqlite3_finalize(statement) }
        for (i, value) in values.enumerated() {
            sqlite3_bind_text(statement, Int32(i + 1), value, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
        }
        return sqlite3_step(statement) == SQLITE_DONE
    }

    func apply(_ action: QueueAction, to selected: [Job]) {
        let eligible = selected.filter(action.accepts)
        guard !eligible.isEmpty else { return }
        let confirmRemoval = action == .remove &&
            (eligible.count > 1 || eligible.contains(where: { !$0.canRemoveImmediately }))
        if confirmRemoval {
            let alert = NSAlert()
            alert.messageText = eligible.count == 1
                ? "Remove this download from the list?"
                : "Remove \(eligible.count) downloads from the list?"
            alert.informativeText = "Any active transfers among these downloads will stop. Files already on disk are kept."
            alert.addButton(withTitle: "Keep Entries").keyEquivalent = "\r"
            alert.addButton(withTitle: "Remove").hasDestructiveAction = true
            guard alert.runModal() == .alertSecondButtonReturn else { return }
        }
        guard write("BEGIN IMMEDIATE") else { error = "Queue is busy. Try again."; return }
        let success = eligible.allSatisfy { job in
            if action == .pause {
                return write("""
                    UPDATE jobs SET state=CASE state WHEN 'Queued' THEN 'Paused' ELSE 'Pausing' END, detail=''
                    WHERE id=? AND state IN ('Queued','Downloading')
                    """, [job.id])
            }
            if action == .remove {
                // A download can finish while the confirmation is open.
                guard write("DELETE FROM jobs WHERE id=? AND state IN ('Complete','Canceled')", [job.id]) else {
                    return false
                }
                return !confirmRemoval || write("""
                    UPDATE jobs SET state='Removing',detail=''
                    WHERE id=? AND state NOT IN ('Complete','Canceled','Removing')
                    """, [job.id])
            }
            return write("UPDATE jobs SET state=?,detail='' WHERE id=? AND state=?",
                         [action.target(job), job.id, job.state])
        }
        if !success || !write("COMMIT") {
            _ = write("ROLLBACK")
            error = "Could not save queue changes. Try again."
        }
        refresh()
    }

    func transition(_ job: Job, _ state: String) {
        execute("UPDATE jobs SET state=?,detail='' WHERE id=? AND state=?", [state, job.id, job.state])
    }

    func requestRemoval(_ job: Job) {
        apply(.remove, to: [job])
    }

    func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = "Use for new downloads"
        if panel.runModal() == .OK, let url = panel.url {
            execute("INSERT OR REPLACE INTO preferences(key,value) VALUES('destination',?)", [url.path])
        }
    }
}

enum QueueAction: String, CaseIterable {
    case pause = "Pause", resume = "Resume", retry = "Retry", remove = "Remove from List"
    func accepts(_ job: Job) -> Bool {
        switch self {
        case .pause: return ["Queued", "Downloading"].contains(job.state)
        case .resume: return job.state == "Paused"
        case .retry: return ["Failed", "Canceled"].contains(job.state)
        case .remove: return job.state != "Removing"
        }
    }
    func target(_ job: Job) -> String {
        switch self {
        case .pause: return job.state == "Queued" ? "Paused" : "Pausing"
        case .retry, .resume: return "Queued"
        case .remove: return "Removing"
        }
    }
}

private enum QueueSection: String, CaseIterable, Identifiable {
    case active = "In progress"
    case waiting = "Waiting"
    case attention = "Needs attention"
    case history = "History"

    var id: Self { self }

    init(state: String) {
        switch state {
        case "Queued", "Paused": self = .waiting
        case "Failed": self = .attention
        case "Complete", "Canceled": self = .history
        default: self = .active
        }
    }
}

private struct DownloadRow: View {
    let job: Job
    let model: QueueModel

    @ViewBuilder private var primaryAction: some View {
        switch job.state {
        case "Downloading", "Queued":
            Button("Pause") { model.transition(job, job.state == "Queued" ? "Paused" : "Pausing") }
        case "Paused":
            Button("Resume") { model.transition(job, "Queued") }
        case "Failed", "Canceled":
            Button("Retry") { model.transition(job, "Queued") }
        case "Complete":
            Button("Show in Finder") {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: job.output)])
            }
        default:
            EmptyView()
        }
    }

    @ViewBuilder private var secondaryActions: some View {
        Button("Download Details") { model.detailsJob = job }
        if ["Queued", "Downloading", "Paused", "Failed", "Pausing"].contains(job.state) {
            Button("Cancel", role: .destructive) { model.transition(job, "Canceling") }
        }
        Button("Remove from List", role: .destructive) { model.requestRemoval(job) }
            .disabled(job.state == "Removing")
    }

    var body: some View {
        HStack(alignment: .top, spacing: 16) {
            VStack(alignment: .leading, spacing: 6) {
                Text(job.title)
                    .font(.headline)
                    .lineLimit(2)
                    .help(job.title)
                JobProgress(job: job)
                if !job.detail.isEmpty {
                    Text(job.detail).font(.callout)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 8) {
                primaryAction
                Menu("More") { secondaryActions }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                    .accessibilityLabel("More options for " + job.title)
            }
            .buttonStyle(.borderless)
            .controlSize(.regular)
        }
        .padding(.vertical, 7)
        .contextMenu { secondaryActions }
    }
}

struct DownloadsView: View {
    @ObservedObject var model: QueueModel

    @FocusState private var searchFocused: Bool
    @ViewState private var search = ""
    @ViewState private var filter: QueueSection?
    @ViewState private var selection = Set<String>()
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        let visible = model.jobs.filter { job in
            (filter == nil || QueueSection(state: job.state) == filter) &&
            (search.isEmpty || job.title.localizedCaseInsensitiveContains(search) ||
             (!job.output.isEmpty && URL(fileURLWithPath: job.output).lastPathComponent.localizedCaseInsensitiveContains(search)))
        }
        let groups = Dictionary(grouping: visible) { QueueSection(state: $0.state) }
        let selected = visible.filter { selection.contains($0.id) }
        ScrollViewReader { proxy in
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("Downloads").font(.largeTitle.bold()).accessibilityAddTraits(.isHeader)
                    Spacer()
                    TextField("Search Downloads", text: $search)
                        .focused($searchFocused).frame(maxWidth: 220)
                    Picker("Filter", selection: $filter) {
                        Text("All").tag(nil as QueueSection?)
                        ForEach(QueueSection.allCases) { Text($0.rawValue).tag(Optional($0)) }
                    }.fixedSize()
                    Button(search.isEmpty && filter == nil ? "Select All" : "Select All Results") {
                        selectAll(visible)
                    }
                    .disabled(visible.isEmpty || selected.count == visible.count)
                }
                if !selected.isEmpty {
                    HStack {
                        ForEach(QueueAction.allCases, id: \.self) { action in
                            let count = selected.filter(action.accepts).count
                            if count > 0 {
                                Button("\(action.rawValue) \(count)", role: action == .remove ? .destructive : nil) {
                                    model.apply(action, to: selected)
                                }
                            }
                        }
                    }
                }
                if !model.error.isEmpty {
                    Label(model.error, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(.red)
                }
                if model.jobs.isEmpty {
                    VStack(spacing: 10) {
                        Image(systemName: "arrow.down.to.line").font(.largeTitle).accessibilityHidden(true)
                        Text("Your download queue is empty").font(.headline)
                        Text("Add a URL or select a video in Chrome.")
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .foregroundStyle(.secondary)
                } else if visible.isEmpty {
                    Text("No matching downloads").frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    List(selection: $selection) {
                        ForEach(QueueSection.allCases) { section in
                            if let jobs = groups[section] {
                                Section {
                                    ForEach(jobs) { job in DownloadRow(job: job, model: model).tag(job.id).id(job.id) }
                                } header: {
                                    Text(section.rawValue).accessibilityAddTraits(.isHeader)
                                }
                            }
                        }
                    }
                    .listStyle(.inset)
                    .onCommand(#selector(NSResponder.selectAll(_:))) { selectAll(visible) }
                }
            }
            .onChange(of: visible.map(\.id)) { ids in selection.formIntersection(ids) }
            .onChange(of: model.revealID) { _ in reveal(using: proxy) }
            .onAppear {
                reveal(using: proxy)
                if model.focusSearch { searchFocused = true; model.focusSearch = false }
                QueueNotifications.shared.handle = { id, finder in
                    model.refresh()
                    if finder, let job = model.jobs.first(where: { $0.id == id }),
                       !job.output.isEmpty, FileManager.default.fileExists(atPath: job.output) {
                        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: job.output)])
                    } else {
                        openWindow(id: "downloads")
                        NSApp.activate(ignoringOtherApps: true)
                        model.revealID = id
                    }
                }
            }
        }
        .onChange(of: model.focusSearch) { requested in
            if requested { searchFocused = true; model.focusSearch = false }
        }
        .toolbar { Button("Add URL…") { model.showAdd = true } }
        .sheet(isPresented: $model.showAdd) {
            AddURLView(destination: model.destination) { id in model.refresh(); model.revealID = id }
        }
        .sheet(item: $model.detailsJob) { job in
            DownloadDetailsView(job: job, model: model)
        }
        .padding(20)
        .frame(minWidth: 580, minHeight: 340)
    }

    private func selectAll(_ jobs: [Job]) {
        searchFocused = false
        selection = Set(jobs.map(\.id))
    }

    private func reveal(using proxy: ScrollViewProxy) {
        guard let id = model.revealID else { return }
        search = ""
        filter = nil
        DispatchQueue.main.async {
            selection = model.jobs.contains(where: { $0.id == id }) ? [id] : []
            proxy.scrollTo(id)
            model.revealID = nil
        }
    }

}

private struct DownloadSettings: View {
    @ObservedObject var model: QueueModel

    var body: some View {
        Form {
            LabeledContent("Download folder") {
                HStack {
                    Text(URL(fileURLWithPath: model.destination).lastPathComponent)
                        .lineLimit(1)
                        .help(model.destination)
                        .accessibilityLabel(model.destination)
                    Button("Choose…") { model.chooseFolder() }
                        .accessibilityLabel("Choose download folder")
                }
            }
            Picker("Simultaneous downloads", selection: Binding(
                get: { model.simultaneousDownloads },
                set: { model.execute("INSERT OR REPLACE INTO preferences(key,value) VALUES('simultaneous_downloads',?)", [String($0)]) }
            )) {
                ForEach(1...4, id: \.self) { Text(String($0)).tag($0) }
            }
            ForEach(["Complete", "Failed"], id: \.self) { state in
                NotificationToggle(state: state)
            }
            if !model.error.isEmpty {
                Label(model.error, systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.red)
            }
        }
        .padding(24)
        .frame(width: 460)
    }
}

private struct NotificationToggle: View {
    let state: String
    @AppStorage private var enabled: Bool
    @ViewState private var message = ""
    init(state: String) {
        self.state = state
        _enabled = AppStorage(wrappedValue: false, "notify" + state)
    }
    var body: some View {
        Toggle(state == "Complete" ? "Download completed" : "Download failed", isOn: Binding(
            get: { enabled },
            set: { value in
                enabled = value
                message = ""
                if value {
                    UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, _ in
                        DispatchQueue.main.async {
                            if !granted && enabled {
                                enabled = false
                                message = "Allow Video Harbor notifications in System Settings."
                            }
                        }
                    }
                }
            }
        ))
        if !message.isEmpty { Text(message).font(.caption) }
    }
}

@main struct VideoHarbor: App {
    @StateObject private var model = QueueModel()
    @Environment(\.openWindow) private var openWindow
    var body: some Scene {
        Window("Video Harbor", id: "downloads") { DownloadsView(model: model) }
            .commands {
                CommandGroup(after: .textEditing) {
                    Button("Search Downloads") {
                        openWindow(id: "downloads")
                        model.focusSearch = true
                    }.keyboardShortcut("f")
                }
                CommandGroup(replacing: .newItem) {
                    Button("Add URL…") {
                        openWindow(id: "downloads")
                        model.showAdd = true
                    }.keyboardShortcut("n")
                }
            }
        Settings { DownloadSettings(model: model) }
    }
}
