import Vapor

/// Placeholder webhook routes (Ben, 2026-12-19: "I want to add webhooks
/// to the app later"). Both return 501 until the real handlers land, so
/// the route group, controller, and tests already exist to slot into.
///
/// TODO(Ben): implement handlers + signature verification. Planned
/// env vars (documented in README, not read yet):
///   CLOUDFLARE_WEBHOOK_SECRET, SLACK_SIGNING_SECRET
struct WebhookController: RouteCollection {
    func boot(routes: any RoutesBuilder) throws {
        let webhooks = routes.grouped("webhooks")
        webhooks.post("cloudflare", use: cloudflare)
        webhooks.post("slack", use: slack)
    }

    @Sendable
    func cloudflare(req: Request) async throws -> Response {
        notImplemented("cloudflare")
    }

    @Sendable
    func slack(req: Request) async throws -> Response {
        notImplemented("slack")
    }

    private func notImplemented(_ name: String) -> Response {
        Response(
            status: .notImplemented,
            headers: ["Content-Type": "application/json"],
            body: .init(string: #"{"error":"webhook '\#(name)' not implemented yet"}"#)
        )
    }
}
