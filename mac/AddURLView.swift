import AppKit
import SwiftUI

private func manualRequest(_ command: String, _ message: [String: Any]) async throws -> [String: String] {
    let input = try JSONSerialization.data(withJSONObject: message)
    let engine = Bundle.main.resourceURL!.appendingPathComponent("engine.py")
    return try await Task.detached {
        let process = Process(), request = Pipe(), response = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = [engine.path, command]
        process.standardInput = request
        process.standardOutput = response
        try process.run()
        try request.fileHandleForWriting.write(contentsOf: input)
        try request.fileHandleForWriting.close()
        let reply = response.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return try JSONDecoder().decode([String: String].self, from: reply)
    }.value
}

struct AddURLView: View {
    @Environment(\.dismiss) private var dismiss
    @ViewState var destination: String
    let added: (String) -> Void
    @ViewState private var source = ""
    @ViewState private var name = ""
    @ViewState private var audio = ""
    @ViewState private var subtitle = ""
    @ViewState private var container = "mkv"
    @ViewState private var tracks: [String: String] = [:]
    @ViewState private var quality = 0
    @ViewState private var media: [String: String] = [:]
    @ViewState private var requestID = UUID()
    @ViewState private var busy = false
    @ViewState private var error = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Add URL").font(.title2.bold())
            TextField("Media or manifest URL", text: $source)
                .onChange(of: source) { _ in media = [:]; tracks = [:]; audio = ""; subtitle = ""; quality = 0; error = "" }
            TextField("Output name (optional)", text: $name)
            LabeledContent("Download folder") {
                Text(destination).lineLimit(1).truncationMode(.middle).help(destination)
                Button("Choose…") {
                    let panel = NSOpenPanel()
                    panel.canChooseFiles = false
                    panel.canChooseDirectories = true
                    panel.canCreateDirectories = true
                    if panel.runModal() == .OK, let url = panel.url { destination = url.path }
                }
            }
            if let kind = media["kind"] {
                if kind == "direct" { Text(media["suffix"]?.uppercased() ?? "Media") }
                else {
                    Picker("Output container", selection: $container) {
                        Text("MKV").tag("mkv")
                        Text("MP4 when compatible").tag("mp4")
                    }
                    if tracks.isEmpty {
                        Button("Find available tracks") { Task { await loadTracks() } }
                    } else {
                        Picker("Audio", selection: $audio) {
                            Text("Default audio").tag("")
                            ForEach(codes("audio"), id: \.self) { Text($0).tag($0) }
                        }
                        Picker("Subtitles", selection: $subtitle) {
                            Text("None").tag("")
                            ForEach(codes("subtitle"), id: \.self) { Text($0).tag($0) }
                        }
                    }
                    Picker("\(kind.uppercased()) quality", selection: $quality) {
                        Text("Best available").tag(0)
                        ForEach([2160,1080,720,480], id: \.self) { Text("Up to \($0)p").tag($0) }
                    }
                }
            }
            if !error.isEmpty { Text(error).foregroundStyle(.red) }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(media.isEmpty ? "Check URL" : "Add to Queue") { Task { await submit() } }
                    .keyboardShortcut(.defaultAction).disabled(source.isEmpty)
            }
        }
        .padding(22).frame(width: 480).disabled(busy).interactiveDismissDisabled(busy)
    }

    private func codes(_ key: String) -> [String] {
        (tracks[key] ?? "").split(separator: ",").map(String.init)
    }

    @MainActor private func loadTracks() async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do {
            let result = try await manualRequest("--track-choices", ["version": 1, "url": source.trimmingCharacters(in: .whitespacesAndNewlines)])
            error = result["error"] ?? ""
            if error.isEmpty { tracks = result }
        } catch { self.error = "Could not read available tracks." }
    }

    @MainActor private func submit() async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        error = ""
        let url = source.trimmingCharacters(in: .whitespacesAndNewlines)
        var message: [String: Any] = ["url": url, "version": 1]
        let inspect = media.isEmpty
        if !inspect {
            let fallback = URL(string: url)?.deletingPathExtension().lastPathComponent ?? ""
            let title = name.trimmingCharacters(in: .whitespacesAndNewlines)
            message["title"] = title.isEmpty ? (fallback.isEmpty ? "Video" : fallback) : title
            message["kind"] = media["kind"]
            message["suffix"] = media["suffix"]
            if media["kind"] != "direct" {
                message["audio"] = audio
                message["subtitle"] = subtitle
                message["container"] = container
            }
            message["quality"] = quality
            message["id"] = requestID.uuidString
            message["destination"] = destination
        }
        do {
            let reply = try await manualRequest(inspect ? "--inspect-url" : "--enqueue-url", message)
            if let reason = reply["error"] { error = reason }
            else if inspect { media = reply }
            else if let id = reply["id"] { added(id); dismiss() }
        } catch { self.error = "Could not reach the download engine. Try again." }
    }
}
