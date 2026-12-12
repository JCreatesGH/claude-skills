import SwiftUI
import StoreKit

/// Consumable tips. Tips are a thank-you and unlock nothing (an app that sells nothing else still needs the
/// Paid Apps Agreement, and every tip product must ship with an app version the first time).
///
/// Delivery happens in EntitlementService (purchase result, `Transaction.updates`, `Transaction.unfinished`),
/// once per transaction ID, then the transaction is finished. Count tips, if you want to, in
/// `EntitlementService.onConsumableDelivered`, which also covers an Ask to Buy approval that arrives later.
///
/// Consider showing tips only to customers who already bought the main unlock: a tip jar next to the main
/// purchase can cannibalize it and muddies a single-purchase story.
struct TipJarView: View {
    @ObservedObject var store: EntitlementService
    @State private var note: String?

    private var tips: [Product] {
        store.products
            .filter { store.catalog.kind(of: $0.id) == .consumable }
            .sorted { $0.price < $1.price }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Tip jar").font(.headline)
            Text("Tips say thanks and unlock nothing. Every feature works without them.")
                .font(.footnote)
                .foregroundStyle(.secondary)
            if tips.isEmpty {
                Text(store.productLoadState == .loading ? "Checking the App Store" : "Tips aren't available right now.")
                    .foregroundStyle(.secondary)
            }
            ForEach(tips, id: \.id) { tip in
                HStack {
                    Text(tip.displayName)
                    Spacer()
                    Button {
                        Task { await give(tip) }
                    } label: {
                        if store.purchasingProductID == tip.id { ProgressView() } else { Text(tip.displayPrice) }
                    }
                    .buttonStyle(.bordered)
                    .disabled(store.purchasingProductID != nil)
                    .accessibilityLabel("Tip \(tip.displayPrice)")
                }
            }
            if let note {
                Text(note).font(.footnote)
            }
        }
        .task { if store.products.isEmpty { await store.loadProducts() } }
    }

    private func give(_ tip: Product) async {
        switch await store.purchase(tip) {
        case .purchased: note = "Thank you for the tip!"
        case .pending: note = "Waiting for approval. Thank you!"
        case .cancelled: note = nil
        case .unverified: note = "The App Store couldn't verify this tip. If you were charged, Apple can refund it."
        case .failed(let message): note = message
        }
    }
}
