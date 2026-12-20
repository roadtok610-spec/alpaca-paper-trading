import Foundation

/// Cloudflare GraphQL Analytics API shapes for R2 usage.
///
/// Datasets (Cloudflare R2 "Metrics and analytics" docs, checked
/// 2026-12-19: https://developers.cloudflare.com/r2/platform/metrics-analytics/):
///   - `r2OperationsAdaptiveGroups` — operations per bucket, dimensions
///     include `actionType`; `sum { requests }` gives volume.
///   - `r2StorageAdaptiveGroups` — storage per bucket; `max { payloadSize
///     metadataSize objectCount }` with a `datetime` dimension.
/// Both require an `accountTag` filter (the account ID) and can be
/// queried for a maximum range of 31 days — month-to-date fits.
public enum CloudflareGraphQL {
    public static let endpoint = "https://api.cloudflare.com/client/v4/graphql"

    /// Month-to-date operations by actionType + latest storage per bucket.
    /// Bucket name filter omitted: account-level overview, per the docs.
    public static let usageQuery = """
    query UsageMonitor($accountTag: string!, $start: Time!, $end: Time!) {
      viewer {
        accounts(filter: { accountTag: $accountTag }) {
          r2OperationsAdaptiveGroups(
            limit: 10000
            filter: { datetime_geq: $start, datetime_leq: $end }
          ) {
            sum { requests }
            dimensions { actionType }
          }
          r2StorageAdaptiveGroups(
            limit: 10000
            filter: { datetime_geq: $start, datetime_leq: $end }
            orderBy: [datetime_DESC]
          ) {
            max { payloadSize metadataSize objectCount }
            dimensions { datetime bucketName }
          }
        }
      }
    }
    """

    public struct Request: Encodable {
        public let query: String
        public let variables: Variables
        public struct Variables: Encodable {
            public let accountTag: String
            public let start: String
            public let end: String
        }
        public init(accountTag: String, start: String, end: String) {
            self.query = CloudflareGraphQL.usageQuery
            self.variables = Variables(accountTag: accountTag, start: start, end: end)
        }
    }

    public struct Response: Decodable {
        public let data: DataField?
        public let errors: [GraphQLError]?

        public struct GraphQLError: Decodable {
            public let message: String
        }
        public struct DataField: Decodable {
            public let viewer: Viewer
        }
        public struct Viewer: Decodable {
            public let accounts: [Account]
        }
        public struct Account: Decodable {
            public let r2OperationsAdaptiveGroups: [OperationGroup]
            public let r2StorageAdaptiveGroups: [StorageGroup]
        }
        public struct OperationGroup: Decodable {
            public let sum: Sum
            public let dimensions: Dimensions
            public struct Sum: Decodable { public let requests: Int64 }
            public struct Dimensions: Decodable { public let actionType: String }
        }
        public struct StorageGroup: Decodable {
            public let max: Max
            public let dimensions: Dimensions
            public struct Max: Decodable {
                public let payloadSize: Int64
                public let metadataSize: Int64
                public let objectCount: Int64
            }
            public struct Dimensions: Decodable {
                public let datetime: String
                public let bucketName: String?
            }
        }

        /// Fold a GraphQL response into a snapshot. Storage is a point
        /// value per bucket, not a sum over time: take the latest
        /// reading per bucket (ISO-8601 strings sort lexicographically)
        /// and add payload + metadata across buckets.
        public func snapshot() throws -> UsageSnapshot {
            if let errors, !errors.isEmpty {
                throw UsageMonitorError.graphQL(errors.map(\.message).joined(separator: "; "))
            }
            guard let account = data?.viewer.accounts.first else {
                throw UsageMonitorError.graphQL("no account in response (check CLOUDFLARE_ACCOUNT_ID / token scope)")
            }
            var latestByBucket: [String: (datetime: String, bytes: Int64)] = [:]
            for group in account.r2StorageAdaptiveGroups {
                let bucket = group.dimensions.bucketName ?? ""
                let bytes = group.max.payloadSize + group.max.metadataSize
                if let existing = latestByBucket[bucket],
                   existing.datetime >= group.dimensions.datetime {
                    continue
                }
                latestByBucket[bucket] = (group.dimensions.datetime, bytes)
            }
            let storageBytes = latestByBucket.values.reduce(Int64(0)) { $0 + $1.bytes }
            let operations = account.r2OperationsAdaptiveGroups.map {
                (actionType: $0.dimensions.actionType, requests: $0.sum.requests)
            }
            return UsageSnapshot(storageBytes: storageBytes, operations: operations)
        }
    }
}

/// Fixture file shape for dry-run mode (see Fixtures/sample-usage.json).
/// Lets the whole pipeline — classification, thresholds, formatting —
/// run before the Cloudflare account exists.
public struct FixtureUsage: Decodable {
    public let storageBytes: Int64
    public let operations: [Operation]
    public struct Operation: Decodable {
        public let actionType: String
        public let requests: Int64
    }
    public func snapshot() -> UsageSnapshot {
        UsageSnapshot(
            storageBytes: storageBytes,
            operations: operations.map { (actionType: $0.actionType, requests: $0.requests) }
        )
    }
}

public enum UsageMonitorError: Error, CustomStringConvertible {
    case missingEnvironment(String)
    case graphQL(String)
    case slack(String)
    case http(status: Int, body: String)

    public var description: String {
        switch self {
        case .missingEnvironment(let name):
            return "missing required environment variable \(name)"
        case .graphQL(let message):
            return "Cloudflare GraphQL error: \(message)"
        case .slack(let message):
            return "Slack error: \(message)"
        case .http(let status, let body):
            return "HTTP \(status): \(body)"
        }
    }
}

/// Thrown after a >=95% reading has been reported, so `Run` can exit
/// with the distinct critical code (3) and the Actions failure path fires.
public struct CriticalThresholdError: Error {}
