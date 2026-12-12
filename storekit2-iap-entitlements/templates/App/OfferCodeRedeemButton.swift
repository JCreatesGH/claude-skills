import SwiftUI
import StoreKit

/// "Redeem an offer code" with an honest result note.
///
/// A redeemed code is an out-of-app transaction: StoreKit delivers it on `Transaction.updates`, and the
/// EntitlementService listener unlocks it like a purchase made on another device. No extra unlock code.
///
/// The sheet's `.success` only means the sheet closed. So the note comes from what was entitled before the
/// sheet opened and after a reconciliation, and a product that lands a moment later (through the listener)
/// upgrades a neutral note to the success one by itself.
///
/// The SwiftUI .offerCodeRedemption modifier needs iOS 17 (this template's minimum).
/// Kids Category apps: keep this behind the parental gate.
struct OfferCodeRedeemButton: View {
    @ObservedObject var store: EntitlementService
    @State private var isPresented = false
    @State private var before: Set<String> = []
    @State private var outcome: RedeemOutcome?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button("Redeem an offer code") {
                before = store.entitledProductIDs
                outcome = nil
                isPresented = true
            }
            if let outcome {
                Text(message(for: outcome))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .offerCodeRedemption(isPresented: $isPresented) { result in
            let sheetSucceeded: Bool
            if case .success = result { sheetSucceeded = true } else { sheetSucceeded = false }
            Task { @MainActor in
                await store.refresh()
                outcome = RedeemOutcome.resolve(sheetSucceeded: sheetSucceeded, before: before,
                                                after: store.entitledProductIDs)
            }
        }
        .onChange(of: store.entitledProductIDs) { _, now in
            if let upgraded = RedeemOutcome.upgrade(shown: outcome, before: before, now: now) {
                outcome = upgraded
            }
        }
    }

    private func message(for outcome: RedeemOutcome) -> String {
        switch outcome {
        case .unlocked(let ids):
            let names = ids.sorted().map { store.product(for: $0)?.displayName ?? $0 }
            return "\(names.joined(separator: " and ")) is unlocked. Enjoy!"
        case .noChange:
            return "Nothing new yet. A redeemed code can take a moment to arrive; it will unlock here by itself."
        case .failed:
            return "The code could not be redeemed right now. Please try again later."
        }
    }
}
