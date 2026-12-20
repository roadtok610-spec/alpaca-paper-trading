import Vapor

/// Polls month-to-date R2 usage from the Cloudflare GraphQL Analytics API.
///
/// Credentials come from the environment only:
///   CLOUDFLARE_ACCOUNT_ID  account tag for the accountTag filter
///   CLOUDFLARE_API_TOKEN   read-only analytics token — separate from the
///                          ingest and anchor credentials (least privilege;
///                          this token must never be able to write the lake)
public struct CloudflareUsageService {
    let client: any Client
    let accountID: String
    let apiToken: String

    public init(client: any Client, accountID: String, apiToken: String) {
        self.client = client
        self.accountID = accountID
        self.apiToken = apiToken
    }

    public func fetchSnapshot(now: Date = Date()) async throws -> UsageSnapshot {
        let (start, end) = Self.monthToDateWindow(now: now)
        let response = try await client.post(URI(string: CloudflareGraphQL.endpoint)) { req in
            req.headers.bearerAuthorization = .init(token: apiToken)
            req.headers.contentType = .json
            req.body = ByteBuffer(data: try JSONEncoder().encode(
                CloudflareGraphQL.Request(accountTag: accountID, start: start, end: end)
            ))
        }
        guard response.status == HTTPStatus.ok else {
            let body = response.body.map { String(buffer: $0) } ?? ""
            throw UsageMonitorError.http(status: Int(response.status.code), body: body)
        }
        return try response.content.decode(CloudflareGraphQL.Response.self).snapshot()
    }

    /// Free tier is monthly, so the window is month-to-date in UTC.
    /// (R2 analytics retain 31 days; a calendar month always fits.)
    static func monthToDateWindow(now: Date) -> (start: String, end: String) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let start = calendar.date(
            from: calendar.dateComponents([.year, .month], from: now)
        ) ?? now
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return (formatter.string(from: start), formatter.string(from: now))
    }
}
