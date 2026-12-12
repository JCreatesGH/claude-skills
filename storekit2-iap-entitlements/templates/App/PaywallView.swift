import SwiftUI
import StoreKit

/// A paywall built to pass Guideline 3.1.1 and 3.1.2.
///
/// Layout rule: only `productSection` depends on StoreKit loading. Restore Purchases, the offer code button,
/// the general renewal statement and the Terms of Use and Privacy Policy links sit OUTSIDE it, so they render
/// even when products fail to load (offline, products not yet approved, a reviewer on a fresh device).
///
/// Every subscription shows its title, its length and its price per period, with the renewal terms right
/// next to it in `.footnote` on `.secondary` (scales with Dynamic Type). An introductory offer the customer is
/// eligible for (free trial, pay as you go, pay up front) opens those terms with its length and price. Prices
/// only ever come from `Product.displayPrice` and the offer's `displayPrice`; never type a price into the UI.
///
/// Kids Category apps: put this whole view behind your parental gate.
struct PaywallView: View {
    @ObservedObject var store: EntitlementService

    // REPLACE_WITH your own copy, then delete this marker (storekit_gate.py fails while any REPLACE_WITH is
    // left). State plainly what stays free: it is what makes the paywall credible.
    var title = "REPLACE_WITH plan name"
    var freeFeatures = ["REPLACE_WITH what stays free", "REPLACE_WITH another free feature"]
    var paidFeatures = ["REPLACE_WITH what the plan adds", "REPLACE_WITH another paid feature"]

    @State private var notice: String?
    @State private var introEligible: Set<String> = []
    @State private var showManageSubscriptions = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                header
                productSection
                if let notice {
                    Text(notice)
                        .font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityAddTraits(.updatesFrequently)
                }
                // Outside the product section on purpose: always rendered.
                restoreAndLegalSection
            }
            .padding(20)
        }
        .task {
            await store.loadProducts()
            await loadIntroEligibility()
        }
        .manageSubscriptionsSheet(isPresented: $showManageSubscriptions)
    }

    // MARK: Pieces

    private var header: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title).font(.largeTitle.bold())
            featureList("Always free", freeFeatures, symbol: "checkmark.circle")
            featureList("With \(title)", paidFeatures, symbol: "star.circle")
        }
    }

    private func featureList(_ heading: String, _ items: [String], symbol: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(heading).font(.headline)
            ForEach(items, id: \.self) { item in
                Label(item, systemImage: symbol)
            }
        }
    }

    @ViewBuilder
    private var productSection: some View {
        switch store.productLoadState {
        case .idle, .loading:
            ProgressView("Checking the App Store")
                .frame(maxWidth: .infinity)
                .padding(.vertical, 24)
        case .unavailable:
            VStack(alignment: .leading, spacing: 8) {
                Text("The App Store can't be reached right now. Everything you already own still works.")
                    .fixedSize(horizontal: false, vertical: true)
                Button("Try again") {
                    Task {
                        await store.loadProducts()
                        await loadIntroEligibility() // the first load failed, so eligibility was never read
                    }
                }
                    .buttonStyle(.bordered)
            }
        case .loaded:
            VStack(spacing: 14) {
                ForEach(offeredProducts, id: \.id) { product in
                    productRow(product)
                }
            }
        }
    }

    /// Subscriptions first, then one-time unlocks. Tips live in TipJarView.
    private var offeredProducts: [Product] {
        let subscriptions = store.products.filter { store.catalog.kind(of: $0.id) == .autoRenewable }
        let unlocks = store.products.filter { store.catalog.kind(of: $0.id) == .nonConsumable }
        return subscriptions + unlocks
    }

    private func productRow(_ product: Product) -> some View {
        let owned = store.isEntitled(product.id)
        let period = product.subscription.map { BillingPeriod($0.subscriptionPeriod) }
        return VStack(alignment: .leading, spacing: 8) {
            Text(product.displayName).font(.headline)
            Text(product.description).font(.subheadline).foregroundStyle(.secondary)
            Button {
                Task { await buy(product) }
            } label: {
                Group {
                    if store.purchasingProductID == product.id {
                        ProgressView()
                    } else if owned {
                        Label(period == nil ? "Owned" : "Active", systemImage: "checkmark.seal.fill")
                    } else if let period {
                        Text(SubscriptionCopy.priceLabel(displayPrice: product.displayPrice, period: period))
                    } else {
                        Text("Buy for \(product.displayPrice)")
                    }
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .disabled(owned || store.purchasingProductID != nil)
            .accessibilityLabel(owned ? "\(product.displayName), owned" : "Buy \(product.displayName) for \(product.displayPrice)")

            if let period {
                // 3.1.2: clear and conspicuous. .footnote on .secondary, never a fixed tiny size on .tertiary.
                Text(SubscriptionCopy.renewalTerms(displayPrice: product.displayPrice, period: period,
                                                   intro: introTerms(for: product)))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(16)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 14))
    }

    private var restoreAndLegalSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            Button {
                Task { await restore() }
            } label: {
                if store.isRestoring { ProgressView() } else { Text("Restore Purchases") }
            }
            .disabled(store.isRestoring)

            OfferCodeRedeemButton(store: store)

            if store.hasActiveSubscription {
                Button("Manage subscription") { showManageSubscriptions = true }
            }

            Text("Subscriptions renew automatically until cancelled. Cancel at least 24 hours before the end of the current period in \(SubscriptionCopy.cancelPath).")
                .font(.footnote)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 20) {
                Link("Terms of Use (EULA)", destination: store.catalog.termsOfUseURL)
                Link("Privacy Policy", destination: store.catalog.privacyPolicyURL)
            }
            .font(.footnote.weight(.semibold))
        }
    }

    // MARK: Actions

    private func buy(_ product: Product) async {
        switch await store.purchase(product) {
        case .purchased:
            notice = "Thank you! \(product.displayName) is ready to use."
        case .pending:
            notice = "This purchase is waiting for approval. It will unlock here by itself once it is approved."
        case .cancelled:
            notice = nil
        case .unverified:
            notice = "The App Store couldn't verify this purchase, so nothing was unlocked. If you were charged, tap Restore Purchases in a moment."
        case .failed(let message):
            notice = message // never add "nothing was charged": after a network error the app cannot know
        }
    }

    private func restore() async {
        switch await store.restore() {
        case .restored: notice = "Your purchases are restored."
        case .nothingToRestore: notice = "No earlier purchases were found for this Apple Account."
        case .cancelled: notice = nil
        case .failed(let message): notice = message
        }
    }

    private func loadIntroEligibility() async {
        var eligible: Set<String> = []
        for product in store.products {
            if let subscription = product.subscription, await subscription.isEligibleForIntroOffer {
                eligible.insert(product.id)
            }
        }
        introEligible = eligible
    }

    /// The introductory offer (free trial or discount) the customer is eligible for, as wording. 3.1.2 wants its
    /// length and the price after it in the same block as the regular price.
    private func introTerms(for product: Product) -> IntroTerms? {
        guard introEligible.contains(product.id), let offer = product.subscription?.introductoryOffer else { return nil }
        let period = BillingPeriod(offer.period)
        let whole = BillingPeriod(value: period.value * max(offer.periodCount, 1), unit: period.unit)
        switch offer.paymentMode {
        case .freeTrial: return .freeTrial(whole)
        case .payAsYouGo: return .payAsYouGo(price: offer.displayPrice, period: period, count: offer.periodCount)
        case .payUpFront: return .payUpFront(price: offer.displayPrice, length: whole)
        default: return nil // a payment mode this version does not know: show the regular terms only
        }
    }
}

#Preview {
    PaywallView(store: EntitlementService(listen: false))
}
