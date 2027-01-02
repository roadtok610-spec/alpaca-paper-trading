@testable import App
import XCTVapor

final class WebhookTests: XCTestCase {
    var app: Application!

    override func setUp() async throws {
        app = try await Application.make(.testing)
        try configure(app)
    }

    override func tearDown() async throws {
        try await app.asyncShutdown()
    }

    func testCloudflareWebhookIsPlaceholder501() async throws {
        try await app.test(.POST, "webhooks/cloudflare") { res async in
            XCTAssertEqual(res.status, .notImplemented)
            XCTAssertTrue(res.body.string.contains("not implemented"))
        }
    }

    func testSlackWebhookIsPlaceholder501() async throws {
        try await app.test(.POST, "webhooks/slack") { res async in
            XCTAssertEqual(res.status, .notImplemented)
            XCTAssertTrue(res.body.string.contains("not implemented"))
        }
    }
}
