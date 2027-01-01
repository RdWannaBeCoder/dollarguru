import DGDesign
import DGModels
import SwiftUI
import UniformTypeIdentifiers

// Import screens bound to the live models (spec M1.2 §7). Entry points: Money › ⋯ › Import a
// statement, a connection's "Import a statement instead", "Open in DollarGuru" from another app,
// and Settings › Statement imports.

/// The import sheet: choose a file (or take the shared one), then the preview, then done.
struct ImportSheet: View {
    let model: AppModel
    /// Pre-selects this account as the target ("Import a statement instead").
    var account: UUID?
    @Environment(\.dismiss) private var dismiss
    @State private var choosing = false

    private var imports: ImportModel { model.imports }

    var body: some View {
        NavigationStack {
            Group {
                if case .preview(let preview) = imports.step {
                    ImportPreviewView(
                        preview: preview, accounts: model.connectivity.accounts, isBusy: imports.isBusy,
                        message: imports.message, names: imports.newNames,
                        investments: imports.investments, keepHoldings: imports.keepHoldings,
                        onKeepHoldings: { imports.keepHoldings = $0 },
                        onOutside: { row, on in Task { await imports.setPaidFromOutside(row, on) } },
                        onName: { name, key in imports.newNames[key] = name },
                        onDateFormat: { format in Task { await imports.chooseDateFormat(format) } },
                        onTarget: { target, key in Task { await imports.setTarget(target, for: key) } },
                        onClaude: { Task { await imports.readWithClaude() } },
                        onCommit: { force in Task { await imports.commit(force: force) } },
                        onDiscard: { Task { await imports.discard() } })
                } else {
                    ImportStatusView(
                        step: imports.step, onChoose: { choosing = true },
                        onDone: {
                            Task { await model.connectivity.reload() }
                            dismiss()
                        })
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { dismiss() }
                }
            }
        }
        .fileImporter(isPresented: $choosing, allowedContentTypes: Self.types) { result in
            guard case .success(let url) = result else { return }
            Task { await start(url) }
        }
        .task {
            if let shared = imports.sharedFile {
                imports.sharedFile = nil
                imports.reset()
                await start(shared)
            }
        }
        .onDisappear {
            // An unfinished import stays in Settings › Statement imports, where Continue resumes it.
            switch imports.step {
            case .preview, .done, .failed: imports.reset()
            case .choosing, .uploading, .reading: break
            }
        }
    }

    private func start(_ url: URL) async {
        do {
            await start(try StatementFile.read(url, source: .upload))
        } catch StatementFile.ReadError.tooLarge {
            imports.refuse(ImportMessages.text(for: "too_large") ?? "")
        } catch {
            imports.refuse(String(localized: "That file couldn't be opened."))
        }
    }

    private func start(_ file: StatementFile) async {
        await imports.start(file, account: account)
    }

    static let types: [UTType] =
        [.commaSeparatedText, .pdf] + ["ofx", "qfx", "qif"].compactMap { UTType(filenameExtension: $0) }
}

extension StatementFile {
    enum ReadError: Error { case tooLarge, unreadable }

    /// Read a picked or shared file. Files from other apps are security-scoped; nothing is copied
    /// anywhere but memory.
    static func read(_ url: URL, source: Source) throws(ReadError) -> StatementFile {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        if let size = try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize, size > maxBytes {
            throw .tooLarge
        }
        guard let data = try? Data(contentsOf: url, options: .mappedIfSafe) else { throw .unreadable }
        return StatementFile(data: data, filename: url.lastPathComponent, source: source)
    }
}

/// Settings › Statement imports.
struct ImportsScreen: View {
    let model: AppModel

    var body: some View {
        ImportsListView(
            imports: model.imports.imports, isBusy: model.imports.isBusy, message: model.imports.message,
            onUndo: { batch in
                Task {
                    if await model.imports.undo(batch) { await model.connectivity.reload() }
                }
            },
            onContinue: { batch in
                model.showImport()
                Task { await model.imports.resume(batch.id) }
            },
            onImport: { model.showImport() }
        )
        .refreshable { await model.imports.loadImports() }
        .task {
            model.imports.message = nil
            await model.imports.loadImports()
        }
    }
}

/// "Update balance" from an account's detail.
struct UpdateBalanceScreen: View {
    let model: AppModel
    let account: AccountSummary
    var onSaved: () -> Void = {}
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            UpdateBalanceView(
                account: account, isBusy: model.imports.isBusy, message: model.imports.message
            ) { text, day in
                Task {
                    if await model.imports.addBalance(account: account, text: text, on: day) {
                        onSaved()
                        dismiss()
                    }
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .task { model.imports.message = nil }
    }
}
