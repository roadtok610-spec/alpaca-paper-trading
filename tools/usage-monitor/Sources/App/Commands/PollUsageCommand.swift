import Foundation
import Vapor

/// `swift run Run poll-usage` — the hourly job GitHub Actions runs.
///
/// Behaviour:
///   - Reads month-to-date R2 usage (Cloudflare GraphQL), formats the
///     status/alert line, posts it to Slack #agent-status.
///   - `--fixture <path>` / `--dry-run`: read a fixture JSON instead of
///     the API and print instead of posting. Testable before the
///     Cloudflare account exists (account creation is Ben-only, after
///     his 2026-12-21 exam).
///   - Exit 0 normally; exit 3 at >=95% of any free-tier metric (after
///     reporting) so the Actions failure path fires; exit 2 on errors
///     (handled in Run/main.swift).
///   - If SLACK_BOT_TOKEN is absent the line is printed to stdout with a
///     warning instead of failing — the reading still lands in the
///     Actions log.
public struct PollUsageCommand: AsyncCommand {
    public struct Signature: CommandSignature {
        @Flag(name: "dry-run", help: "Print the status line instead of posting to Slack")
        public var dryRun: Bool

        @Option(name: "fixture", help: "Read usage from a fixture JSON file instead of the Cloudflare API")
        public var fixture: String?

        public init() {}
    }

    public var help: String {
        "Poll Cloudflare R2 usage against the free tier and post status/alert to Slack #agent-status"
    }

    public init() {}

    public func run(using context: CommandContext, signature: Signature) async throws {
        let app = context.application
        let snapshot: UsageSnapshot
        if let fixturePath = signature.fixture {
            let data = try Data(contentsOf: URL(fileURLWithPath: fixturePath))
            snapshot = try JSONDecoder().decode(FixtureUsage.self, from: data).snapshot()
        } else {
            guard let accountID = Environment.get("CLOUDFLARE_ACCOUNT_ID") else {
                throw UsageMonitorError.missingEnvironment("CLOUDFLARE_ACCOUNT_ID")
            }
            guard let apiToken = Environment.get("CLOUDFLARE_API_TOKEN") else {
                throw UsageMonitorError.missingEnvironment("CLOUDFLARE_API_TOKEN")
            }
            let service = CloudflareUsageService(
                client: app.client, accountID: accountID, apiToken: apiToken
            )
            snapshot = try await service.fetchSnapshot()
        }

        let line = formatStatus(snapshot)
        let band = threshold(for: snapshot)

        if signature.dryRun || signature.fixture != nil {
            context.console.print(line)
        } else if let slackToken = Environment.get("SLACK_BOT_TOKEN") {
            let slack = SlackService(
                client: app.client,
                botToken: slackToken,
                channelID: Environment.get("SLACK_CHANNEL_ID")
                    ?? SlackService.defaultChannelID
            )
            try await slack.post(line)
            context.console.print("posted to Slack: \(line)")
        } else {
            app.logger.warning("SLACK_BOT_TOKEN not set; printing instead of posting")
            context.console.print(line)
        }

        if band == .critical95 {
            // Alert-only in v1; see Services/KillSwitch.swift.
            try await AlertOnlyKillSwitch().trip(
                reason: line, logger: app.logger
            )
            throw CriticalThresholdError()
        }
    }
}
