import Vapor

/// Posts the hourly status / threshold alert to Slack via chat.postMessage.
///
/// Environment:
///   SLACK_BOT_TOKEN   bot token with chat:write (Actions secret)
///   SLACK_CHANNEL_ID  destination channel; default is #agent-status
///                     (C0CU26CE01Z), the channel Ben designated for agent
///                     infra-status noise on 2026-12-19.
public struct SlackService {
    public static let defaultChannelID = "C0CU26CE01Z" // #agent-status

    let client: any Client
    let botToken: String
    let channelID: String

    public init(client: any Client, botToken: String,
                channelID: String = SlackService.defaultChannelID) {
        self.client = client
        self.botToken = botToken
        self.channelID = channelID
    }

    private struct PostMessage: Content {
        let channel: String
        let text: String
    }
    private struct PostResponse: Decodable {
        let ok: Bool
        let error: String?
    }

    public func post(_ text: String) async throws {
        let response = try await client.post(
            URI(string: "https://slack.com/api/chat.postMessage")
        ) { req in
            req.headers.bearerAuthorization = .init(token: botToken)
            req.headers.contentType = .json
            try req.content.encode(PostMessage(channel: channelID, text: text))
        }
        guard response.status == HTTPStatus.ok else {
            let body = response.body.map { String(buffer: $0) } ?? ""
            throw UsageMonitorError.http(status: Int(response.status.code), body: body)
        }
        let decoded = try response.content.decode(PostResponse.self)
        guard decoded.ok else {
            throw UsageMonitorError.slack(decoded.error ?? "unknown error")
        }
    }
}
