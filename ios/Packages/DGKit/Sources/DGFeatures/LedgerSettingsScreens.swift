import DGDesign
import DGModels
import SwiftUI

// Settings › Rules, Categories, Activity and Claude suggestions, bound to the live models.

struct RulesScreen: View {
    let model: AppModel
    @State private var editing: Editing?

    private struct Editing: Identifiable {
        let id = UUID()
        let form: RuleForm
    }

    private var rules: RulesModel { model.ledger.rules }

    var body: some View {
        RulesListView(
            proposals: rules.proposals, rules: rules.ordered, isLoading: !rules.hasLoaded, isBusy: rules.isSaving,
            isOffline: model.ledger.desk.isOffline, message: rules.problem,
            onSet: { rule, status in Task { await set(rule, status) } },
            onReorder: { ids in Task { await rules.reorder(ids) } },
            onEdit: { rule in edit(RuleForm(rule)) }
        )
        .refreshable { await rules.reload() }
        .toolbar {
            ToolbarItem { EditButton() }
            ToolbarItem {
                Button { edit(RuleForm()) } label: {
                    Image(systemName: "plus").accessibilityLabel(Text("New rule"))
                }
            }
        }
        .sheet(item: $editing) { RuleEditorSheet(model: model, form: $0.form) }
        .task {
            rules.problem = nil
            await rules.reload()
            if model.ledger.categories.isEmpty { await model.ledger.reloadCategories() }
        }
    }

    private func edit(_ form: RuleForm) {
        rules.problem = nil
        editing = Editing(form: form)
    }

    private func set(_ rule: LedgerRule, _ status: LedgerRule.Status) async {
        await rules.set(rule, status)
        await model.ledger.refreshLists()
    }
}

struct RuleEditorSheet: View {
    let model: AppModel
    @State var form: RuleForm
    @State private var preview: RulePreview?
    @Environment(\.dismiss) private var dismiss

    private var rules: RulesModel { model.ledger.rules }
    private var saved: LedgerRule? { rules.rules.first { $0.id == form.id } }

    var body: some View {
        NavigationStack {
            RuleEditorView(
                form: $form, categories: model.ledger.categories, accounts: model.connectivity.accounts,
                preview: preview, isBusy: rules.isSaving, message: rules.problem,
                onPreview: { draft in Task { preview = await rules.preview(draft) } },
                onSave: { draft in
                    Task {
                        guard await rules.save(draft, as: form.id) else { return }
                        dismiss()
                        await model.ledger.refreshLists()
                    }
                }
            )
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                if let saved {
                    ToolbarItem(placement: .primaryAction) {
                        Button(saved.status == .active ? "Turn off" : "Turn on") {
                            Task {
                                await rules.set(saved, saved.status == .active ? .disabled : .active)
                                if rules.problem == nil { dismiss() }
                            }
                        }
                        .disabled(rules.isSaving)
                    }
                }
            }
        }
        // What was tried is no longer what is typed.
        .onChange(of: form.draft) { preview = nil }
    }
}

struct CategoriesScreen: View {
    let model: AppModel
    @State private var message: String?
    @State private var adding = false
    @State private var addProblem: String?
    @State private var renaming: LedgerCategory?
    @State private var showsRename = false
    @State private var newName = ""

    private var ledger: LedgerModel { model.ledger }

    var body: some View {
        CategoriesView(
            categories: ledger.categories, isOffline: ledger.desk.isOffline, message: message,
            onRename: { category in
                renaming = category
                newName = category.name
                showsRename = true
            },
            onSetHidden: { category, hidden in
                Task { message = await ledger.changeCategory(category.id, hidden: hidden) }
            }
        )
        .refreshable { await ledger.reloadCategories() }
        .toolbar {
            Button {
                addProblem = nil
                adding = true
            } label: {
                Image(systemName: "plus").accessibilityLabel(Text("New category"))
            }
        }
        .alert("Rename category", isPresented: $showsRename) {
            TextField("Name", text: $newName)
            Button("Save") {
                guard let renaming else { return }
                Task { message = await ledger.changeCategory(renaming.id, name: newName) }
            }
            Button("Cancel", role: .cancel) {}
        }
        .sheet(isPresented: $adding) {
            NavigationStack {
                NewCategoryView(
                    parents: NewCategoryView.parents(ledger.categories), message: addProblem
                ) { name, parent in
                    Task {
                        addProblem = await ledger.addCategory(name: name, under: parent)
                        if addProblem == nil { adding = false }
                    }
                }
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { adding = false }
                    }
                }
            }
        }
        .task { await ledger.reloadCategories() }
    }
}

struct ActivityScreen: View {
    let model: AppModel

    private var activity: LedgerActivityModel { model.ledger.activity }

    var body: some View {
        ActivityView(
            entries: activity.entries, isLoading: !activity.hasLoaded, isOffline: model.ledger.desk.isOffline,
            hasMore: activity.next != nil,
            onUndo: { entry in Task { await model.ledger.undo(entry.id) } },
            onLoadMore: { Task { await activity.loadMore() } }
        )
        .refreshable { await activity.reload() }
        .ledgerNotice(model.ledger)
        .task { await activity.reload() }
    }
}

struct ClaudeSuggestionsScreen: View {
    let model: AppModel

    private var claude: ClaudeSuggestionsModel { model.ledger.claude }

    var body: some View {
        ClaudeSuggestionsView(
            state: claude.state, accounts: model.connectivity.accounts, isBusy: claude.isSaving,
            isOffline: model.ledger.desk.isOffline, message: claude.problem,
            onAgree: { agreed in Task { await claude.setAgreed(agreed) } },
            onExclude: { account, excluded in Task { await claude.setExcluded(account.id, excluded) } }
        )
        .refreshable { await claude.reload() }
        .task {
            claude.problem = nil
            await claude.reload()
        }
    }
}
