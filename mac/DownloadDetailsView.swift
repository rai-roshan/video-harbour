import AppKit
import SwiftUI

struct DownloadHop: Decodable {
    let url: String
    let status: Int?
    let error: String?
    let refererSent: Bool?
    let curl: String?
}

struct DownloadDiagnostics: Equatable {
    var summary = ""
    var commands = ""
}

func redactedDownloadURL(_ url: String) -> String {
    guard var parts = URLComponents(string: url), parts.host != nil else { return "URL unavailable" }
    let hasQuery = !(parts.percentEncodedQuery ?? "").isEmpty
    parts.user = nil
    parts.password = nil
    parts.query = nil
    parts.fragment = nil
    guard let base = parts.string else { return "URL unavailable" }
    return base + (hasQuery ? "?[redacted]" : "")
}

struct DownloadDetailsView: View {
    let job: Job
    let model: QueueModel
    @Environment(\.dismiss) private var dismiss
    @ViewState private var details = DownloadDiagnostics()
    @ViewState private var showCurl = false
    @ViewState private var copyStatus = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Download Details").font(.title2.bold()).accessibilityAddTraits(.isHeader)
            Text(job.title).lineLimit(2)
            if job.kind == "direct" {
                Picker("Details", selection: $showCurl) {
                    Text("Diagnostics").tag(false)
                    Text("Request cURL").tag(true)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .onChange(of: showCurl) { _ in copyStatus = "" }
            }
            if showCurl {
                Text("Full request URLs may contain access tokens. Keep these commands private.")
                    .foregroundStyle(.secondary)
            }
            ScrollView {
                Text(displayedDetails)
                    .font(.system(.body, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            HStack {
                Button(showCurl ? "Copy cURL" : "Copy Diagnostics") {
                    NSPasteboard.general.clearContents()
                    copyStatus = NSPasteboard.general.setString(displayedDetails, forType: .string)
                        ? (showCurl ? "cURL copied." : "Diagnostics copied.") : "Couldn’t copy."
                }
                .disabled(showCurl ? details.commands.isEmpty : details.summary.isEmpty)
                Text(copyStatus).foregroundStyle(.secondary)
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(minWidth: 540, idealWidth: 620, minHeight: 280, idealHeight: 380)
        .onAppear { details = model.diagnostics(for: job) }
        .onReceive(Timer.publish(every: 1, on: .main, in: .common).autoconnect()) { _ in
            let latest = model.diagnostics(for: job)
            if latest != details { details = latest }
        }
    }

    private var displayedDetails: String {
        if !showCurl { return details.summary }
        return details.commands.isEmpty
            ? "No cURL commands recorded. Start a new direct download or retry this job."
            : details.commands
    }
}
