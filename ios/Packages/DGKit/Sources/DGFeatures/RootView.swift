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
            case .ready:
                MainTabView(model: model)
            }
            if model.showsPrivacyCover && model.phase == .ready {
                DGPrivacyCover()
            }
        }
        .tint(DGColor.accent)
        .task { await model.start() }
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
