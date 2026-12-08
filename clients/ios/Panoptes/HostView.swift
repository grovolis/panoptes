import PanoptesKit
import SwiftUI

/// One host: its state, its routines and its open issues.
struct HostView: View {
    let hub: Hub
    let id: Int
    @State private var part = Part.issues

    enum Part: String, CaseIterable, Identifiable {
        case issues = "Open issues"
        case routines = "Routines"
        var id: Self { self }
    }

    private struct Read: Sendable {
        let host: HostLine?
        let issues: IssueList
    }

    var body: some View {
        LoadingView(read: { [id] () async throws(HubError) -> Read in
            let overview = try await hub.overview(host: id)
            let issues = try await hub.issues(host: id)
            return Read(host: overview.hosts.first { $0.id == id }, issues: issues)
        }) { read in
            VStack(spacing: 0) {
                if let host = read.host {
                    HStack {
                        Circle().fill(host.state.colour).frame(width: 8, height: 8)
                        Text(host.state.words)
                        Spacer()
                        if let last = host.lastReadMs { Text("Read \(last.ago)").foregroundStyle(.secondary) }
                    }
                    .font(.subheadline)
                    .padding(.horizontal)
                }
                Picker("Show", selection: $part) {
                    ForEach(Part.allCases) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)
                .padding()
                switch part {
                case .issues:
                    if read.issues.issues.isEmpty {
                        ContentUnavailableView("Nothing open", systemImage: "checkmark.circle")
                    } else {
                        IssuePages(hub: hub, host: id, first: read.issues)
                    }
                case .routines:
                    RoutinesList(hub: hub, host: id)
                }
            }
            .navigationTitle(Text(verbatim: read.host?.untrusted.name ?? "Host"))
        }
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct RoutinesList: View {
    let hub: Hub
    let host: Int

    var body: some View {
        LoadingView(read: { [host] () async throws(HubError) in try await hub.routines(host: host) }) { found in
            RoutineRows(hub: hub, found: found)
        }
    }
}

private struct RoutineRows: View {
    @Environment(AppModel.self) private var model
    @Environment(\.reload) private var reload
    let hub: Hub
    let found: Routines
    @State private var attempt = Attempt()
    @State private var renaming: RoutineLine?
    @State private var name = ""
    @State private var forgetting: RoutineLine?

    var body: some View {
        List {
            if found.routines.isEmpty {
                ContentUnavailableView(
                    "No routines", systemImage: "clock.arrow.circlepath",
                    description: Text("A job this host logs on a schedule is offered as a routine in Tuning."))
            }
            ForEach(found.routines) { routine in
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text(verbatim: routine.untrusted.name).font(.headline)
                        if routine.needsYou == true {
                            Image(systemName: "exclamationmark.circle.fill").foregroundStyle(.orange)
                                .accessibilityLabel("Needs you")
                        }
                    }
                    Text(verbatim: routine.untrusted.stream).font(.caption).foregroundStyle(.secondary)
                    Text(routine.when).font(.subheadline)
                    RunStrip(runs: routine.runs)
                    if let last = routine.lastRun {
                        Text("Last: \(last.state.words), \(last.slotMs.ago)").font(.caption).foregroundStyle(.secondary)
                    }
                    Text(routine.onMiss == .alert ? "A missed run sends an alert." : "A missed run goes in the digest.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                .padding(.vertical, 4)
                .contextMenu {
                    Button("Rename", systemImage: "pencil") {
                        name = routine.untrusted.name
                        renaming = routine
                    }
                    Button(
                        routine.onMiss == .alert ? "Put a miss in the digest" : "Alert on a miss",
                        systemImage: routine.onMiss == .alert ? "tray" : "bell"
                    ) {
                        act { () async throws(HubError) in
                            _ = try await hub.setOnMiss(routine.id, routine.onMiss == .alert ? .digest : .alert)
                        }
                    }
                    Button("Forget", systemImage: "trash", role: .destructive) { forgetting = routine }
                }
            }
        }
        .alert("Rename the routine", isPresented: .constant(renaming != nil), presenting: renaming) { routine in
            TextField("At most 60 characters", text: $name)
            Button("Keep") {
                let words = name
                renaming = nil
                act { () async throws(HubError) in _ = try await hub.renameRoutine(routine.id, to: words) }
            }
            Button("Cancel", role: .cancel) { renaming = nil }
        }
        .confirmationDialog(
            "Forget this routine?", isPresented: .constant(forgetting != nil), titleVisibility: .visible,
            presenting: forgetting
        ) { routine in
            Button("Forget", role: .destructive) {
                forgetting = nil
                act { () async throws(HubError) in _ = try await hub.forgetRoutine(routine.id) }
            }
            Button("Cancel", role: .cancel) { forgetting = nil }
        } message: { _ in
            Text("Its runs are no longer watched, and it is not offered again for a while.")
        }
        .refusals(attempt)
    }

    private func act(_ work: @escaping () async throws(HubError) -> Void) {
        Task { await attempt.run(model, then: reload, work) }
    }
}

/// A dot for each recent run, the newest last.
private struct RunStrip: View {
    let runs: [RoutineRun]

    var body: some View {
        HStack(spacing: 3) {
            ForEach(Array(runs.enumerated()), id: \.offset) { _, run in
                Circle().fill(run.state.colour).frame(width: 8, height: 8)
            }
        }
        .accessibilityElement()
        .accessibilityLabel(runs.isEmpty ? "No recent runs" : "Recent runs: " + runs.map(\.state.words).joined(separator: ", "))
    }
}

extension RunState {
    var words: String {
        switch self {
        case .ok: "On time"
        case .late: "Late"
        case .missed: "Missed"
        case .unknown: "Unknown"
        case .running: "Running"
        }
    }

    var colour: Color {
        switch self {
        case .ok: .green
        case .late: .yellow
        case .missed: .red
        case .unknown: .gray
        case .running: .blue
        }
    }
}

extension RoutineLine {
    /// "Every day at 19:10", "Every hour", "Mondays at 03:00".
    var when: String {
        let names = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]
        let at = String(format: "%02d:%02d", phaseMinute / 60, phaseMinute % 60)
        let zone = frame == "utc" ? " UTC" : ""
        if periodMinutes < 1_440 {
            let every = periodMinutes % 60 == 0 ? "\(periodMinutes / 60) h" : "\(periodMinutes) min"
            return periodMinutes == 60 ? "Every hour" : "Every \(every), from \(at)\(zone)"
        }
        let days = names.indices.filter { weekdays & (1 << $0) != 0 }
        if days.count == 7 { return "Every day at \(at)\(zone)" }
        return days.map { names[$0] }.joined(separator: ", ") + " at \(at)\(zone)"
    }
}
