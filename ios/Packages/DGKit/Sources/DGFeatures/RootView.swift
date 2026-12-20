import AuthenticationServices
import DGDesign
import DGModels
import SwiftUI

/// Sign in → Face ID → five tabs, with a privacy cover over everything while locked or in the
/// app switcher (spec M0.7 §4.5).
public struct RootView: View {
    @Bindable var model: AppModel
    @Environment(\.scenePhase) private var scenePhase

    public init(model: AppModel) {
        self.model = model
    }

    public var body: some View {
        ZStack {
            switch model.phase {
            case .launching:
                DGPrivacyCover()
            case .signedOut:
                SignInView(model: model)
            case .locked:
                LockView { Task { await model.unlock() } }
            case .needsHousehold:
                CreateHouseholdView(
                    suggestedName: model.suggestedName ?? "", isBusy: model.isCreatingHousehold,
                    errorMessage: model.errorMessage
                ) { name, myName in
                    Task { await model.createHousehold(name: name, myName: myName) }
                }
            case .ready:
                MainTabView(model: model)
            }
            if model.showsPrivacyCover && model.phase == .ready {
                DGPrivacyCover()
            }
        }
        .tint(DGColor.accent)
        .task { await model.start() }
        .onOpenURL { url in
            guard url.isFileURL else { return }
            model.openShared(url)
        }
        .onChange(of: scenePhase) { _, phase in
            switch phase {
            case .background: model.didEnterBackground()
            case .inactive: model.showsPrivacyCover = true
            case .active: Task { await model.willEnterForeground() }
            @unknown default: break
            }
        }
    }
}

struct SignInView: View {
    let model: AppModel
    @State private var challenge: String?

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.xl) {
            Spacer()
            Text("DollarGuru").font(.largeTitle.weight(.bold)).foregroundStyle(DGColor.ink)
            Text("Your household's money, understood. Accounts, plans and answers in one place.")
                .font(.title3).foregroundStyle(DGColor.ink2)
            Spacer()
            SignInWithAppleButton(.signIn) { request in
                request.requestedScopes = [.fullName]
                // The nonce binds Apple's token to this server challenge (M0.4).
                if let pending = model.pendingNonce { request.nonce = pending }
            } onCompletion: { result in
                guard case .success(let auth) = result,
                    let credential = auth.credential as? ASAuthorizationAppleIDCredential,
                    let tokenData = credential.identityToken,
                    let token = String(data: tokenData, encoding: .utf8),
                    let challenge
                else { return }
                Task {
                    await model.didSignIn(
                        identityToken: token, challenge: challenge,
                        givenName: credential.fullName?.givenName,
                        familyName: credential.fullName?.familyName)
                }
            }
            .signInWithAppleButtonStyle(.black)
            .frame(height: 50)
            .disabled(challenge == nil)
            Label("DollarGuru never moves money and never sells your data.", systemImage: "lock.shield")
                .font(.footnote).foregroundStyle(DGColor.muted)
            if let message = model.errorMessage {
                Text(message).font(.footnote).foregroundStyle(DGColor.negative)
            }
        }
        .padding(DGSpace.xl)
        .background(DGColor.bg.ignoresSafeArea())
        .task {
            if let fresh = await model.prepareSignIn() { challenge = fresh }
        }
    }
}

struct LockView: View {
    let unlock: () -> Void

    var body: some View {
        ZStack {
            DGPrivacyCover()
            VStack {
                Spacer()
                Button(action: unlock) {
                    Label("Unlock with Face ID", systemImage: "faceid")
                        .foregroundStyle(DGColor.onAccent)  // white on dark-mode accent is only 2.1:1
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(.borderedProminent)
                .tint(DGColor.accent)  // also set at the root; explicit so the lock screen is brand-coloured on its own
                .padding(DGSpace.xl)
            }
        }
        .onAppear(perform: unlock)
    }
}

/// First run after sign-in: the user has no household yet (spec M0.7 exit test: "see an empty
/// household"). Currency and province use the server defaults until onboarding (M1.12).
struct CreateHouseholdView: View {
    let isBusy: Bool
    let errorMessage: String?
    let create: (String, String) -> Void
    @State private var name = ""
    @State private var myName: String

    init(
        suggestedName: String, isBusy: Bool, errorMessage: String?,
        create: @escaping (String, String) -> Void
    ) {
        self.isBusy = isBusy
        self.errorMessage = errorMessage
        self.create = create
        _myName = State(initialValue: suggestedName)
    }

    private var canCreate: Bool {
        !isBusy && !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.l) {
            Text("Set up your household").font(.largeTitle.weight(.bold)).foregroundStyle(DGColor.ink)
            Text("Everything in DollarGuru belongs to a household. You can add people later.")
                .font(.body).foregroundStyle(DGColor.ink2)
            VStack(alignment: .leading, spacing: DGSpace.s) {
                Text("Household name").font(.subheadline.weight(.semibold)).foregroundStyle(DGColor.ink)
                TextField("e.g. Rivera household", text: $name)
                    .textContentType(.organizationName)
                    .textFieldStyle(.roundedBorder)
                    .submitLabel(.next)
            }
            VStack(alignment: .leading, spacing: DGSpace.s) {
                Text("Your name").font(.subheadline.weight(.semibold)).foregroundStyle(DGColor.ink)
                TextField("How you appear to others", text: $myName)
                    .textContentType(.givenName)
                    .textFieldStyle(.roundedBorder)
                    .submitLabel(.done)
                    .onSubmit { if canCreate { create(name, myName) } }
            }
            Text("Amounts are in Canadian dollars, with Ontario tax rules.")
                .font(.footnote).foregroundStyle(DGColor.muted)
            if let errorMessage {
                Text(errorMessage).font(.footnote).foregroundStyle(DGColor.negative)
            }
            Spacer()
            Button {
                create(name, myName)
            } label: {
                Group {
                    if isBusy { ProgressView() } else { Text("Create household") }
                }
                .foregroundStyle(DGColor.onAccent)
                .frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(.borderedProminent)
            .tint(DGColor.accent)
            .disabled(!canCreate)
        }
        .padding(DGSpace.xl)
        .background(DGColor.bg.ignoresSafeArea())
    }
}
