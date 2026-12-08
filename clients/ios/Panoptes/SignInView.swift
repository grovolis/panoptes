import AuthenticationServices
import SwiftUI

struct SignInView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.webAuthenticationSession) private var session
    @AppStorage("lastHubAddress") private var typed = ""

    private var busy: Bool { if case .signingIn = model.phase { true } else { false } }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://panoptes.example.net", text: $typed)
                        .textContentType(.URL)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.go)
                        .onSubmit(signIn)
                } header: {
                    Text("Your hub's address")
                } footer: {
                    Text("You sign in on your hub's own page, and choose there what the app may do.")
                }
                if let problem = model.problem {
                    Section { Text(verbatim: problem).foregroundStyle(.red) }
                }
                Section {
                    Button(action: signIn) {
                        HStack {
                            Text("Sign in")
                            Spacer()
                            if busy { ProgressView() }
                        }
                    }
                    .disabled(busy || typed.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            .navigationTitle("Panoptes")
        }
    }

    private func signIn() {
        Task { await model.signIn(typed: typed, session: session) }
    }
}
