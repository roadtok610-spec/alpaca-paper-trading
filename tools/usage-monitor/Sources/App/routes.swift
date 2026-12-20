import Vapor

func routes(_ app: Application) throws {
    app.get { req async in
        "usage-monitor: POST /webhooks/cloudflare and /webhooks/slack are placeholders (501). "
            + "The hourly job is the `poll-usage` command."
    }

    try app.register(collection: WebhookController())
}
