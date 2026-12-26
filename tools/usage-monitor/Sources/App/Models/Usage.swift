import Foundation

/// One month-to-date reading of Cloudflare R2 usage against the free tier.
///
/// Free-tier limits (Standard storage, per month) per Cloudflare's R2
/// pricing docs, checked 2026-12-19:
/// https://developers.cloudflare.com/r2/pricing/
///   - Storage:            10 GB-month
///   - Class A operations: 1 million requests
///   - Class B operations: 10 million requests
/// Overage bills; there is no hard cap. That is the whole reason this
/// monitor exists (Ben, 2026-12-19: guardrails + a way to shut the
/// operation down if limits are hit).
///
/// Everything in this file is a pure value type / function so the
/// threshold logic is unit-testable without Vapor, network, or secrets.
public struct UsageSnapshot: Equatable {
    public var storageBytes: Int64
    public var classAOperations: Int64
    public var classBOperations: Int64
    /// Operation names Cloudflare reported that are not in the documented
    /// Class A / Class B / free lists. Counted as Class A (worst case for
    /// cost) and surfaced in the status line so the mapping gets fixed.
    public var unknownActions: [String]

    public init(storageBytes: Int64, classAOperations: Int64,
                classBOperations: Int64, unknownActions: [String] = []) {
        self.storageBytes = storageBytes
        self.classAOperations = classAOperations
        self.classBOperations = classBOperations
        self.unknownActions = unknownActions
    }

    /// Build a snapshot from per-operation request counts, classifying
    /// each actionType. Unknown actions count as Class A (worst case).
    public init(storageBytes: Int64, operations: [(actionType: String, requests: Int64)]) {
        var classA: Int64 = 0
        var classB: Int64 = 0
        var unknown: [String] = []
        for operation in operations {
            switch OperationClass.classify(operation.actionType) {
            case .classA:
                classA += operation.requests
            case .classB:
                classB += operation.requests
            case .free:
                break
            case .unknown:
                classA += operation.requests
                unknown.append(operation.actionType)
            }
        }
        self.init(storageBytes: storageBytes, classAOperations: classA,
                  classBOperations: classB, unknownActions: unknown)
    }
}

public enum FreeTier {
    /// 10 GB-month. Treated as 10 x 10^9 bytes; if Cloudflare meters
    /// GiB instead this errs ~7% conservative (alerts slightly early),
    /// which is the safe direction for a guardrail.
    public static let storageBytes: Int64 = 10_000_000_000
    public static let classAOperations: Int64 = 1_000_000
    public static let classBOperations: Int64 = 10_000_000
}

/// Operation classification from the R2 pricing docs (see above).
/// Names are the S3-style actionType values the GraphQL
/// `r2OperationsAdaptiveGroups` dataset reports.
public enum OperationClass {
    case classA, classB, free, unknown

    static let classAActions: Set<String> = [
        "ListBuckets", "PutBucket", "ListObjects", "PutObject", "CopyObject",
        "CompleteMultipartUpload", "CreateMultipartUpload",
        "LifecycleStorageTierTransition", "ListMultipartUploads",
        "UploadPart", "UploadPartCopy", "ListParts", "PutBucketEncryption",
        "PutBucketCors", "PutBucketLifecycleConfiguration",
    ]
    static let classBActions: Set<String> = [
        "HeadBucket", "HeadObject", "GetObject", "UsageSummary",
        "GetBucketEncryption", "GetBucketLocation", "GetBucketCors",
        "GetBucketLifecycleConfiguration",
    ]
    static let freeActions: Set<String> = [
        "DeleteObject", "DeleteBucket", "AbortMultipartUpload",
    ]

    public static func classify(_ actionType: String) -> OperationClass {
        if classAActions.contains(actionType) { return .classA }
        if classBActions.contains(actionType) { return .classB }
        if freeActions.contains(actionType) { return .free }
        return .unknown
    }
}

/// Alert bands (Ben, 2026-12-19): routine hourly status below 50%,
/// distinct alerts at 50 / 80 / 95% of any free-tier metric.
public enum Threshold: Equatable {
    case normal, warning50, warning80, critical95

    public static func forPercent(_ percent: Double) -> Threshold {
        if percent >= 95 { return .critical95 }
        if percent >= 80 { return .warning80 }
        if percent >= 50 { return .warning50 }
        return .normal
    }

    /// Process exit code: 0 normally; a distinct nonzero at >=95% so the
    /// GitHub Actions failure path fires. (2 is reserved for errors.)
    public var exitCode: Int32 { self == .critical95 ? 3 : 0 }
}

public struct MetricUsage: Equatable {
    public let name: String
    public let used: Int64
    public let limit: Int64
    public var percent: Double {
        limit > 0 ? Double(used) / Double(limit) * 100 : 0
    }
}

public func metrics(for snapshot: UsageSnapshot) -> [MetricUsage] {
    [
        MetricUsage(name: "storage", used: snapshot.storageBytes,
                    limit: FreeTier.storageBytes),
        MetricUsage(name: "class A ops", used: snapshot.classAOperations,
                    limit: FreeTier.classAOperations),
        MetricUsage(name: "class B ops", used: snapshot.classBOperations,
                    limit: FreeTier.classBOperations),
    ]
}

public func threshold(for snapshot: UsageSnapshot) -> Threshold {
    Threshold.forPercent(metrics(for: snapshot).map(\.percent).max() ?? 0)
}

func formatPercent(_ percent: Double) -> String {
    String(format: "%.1f%%", percent)
}

func formatGB(_ bytes: Int64) -> String {
    String(format: "%.2f GB", Double(bytes) / 1_000_000_000)
}

func formatCount(_ count: Int64) -> String {
    let formatter = NumberFormatter()
    formatter.numberStyle = .decimal
    formatter.locale = Locale(identifier: "en_US")
    return formatter.string(from: NSNumber(value: count)) ?? "\(count)"
}

/// The Slack message for one reading. Routine status is a quiet one-liner;
/// threshold crossings get a visibly different alert format so the hourly
/// posts do not become wallpaper.
public func formatStatus(_ snapshot: UsageSnapshot) -> String {
    let parts = metrics(for: snapshot).map { metric -> String in
        let used = metric.name == "storage"
            ? formatGB(metric.used) : formatCount(metric.used)
        let limit = metric.name == "storage"
            ? formatGB(metric.limit) : formatCount(metric.limit)
        return "\(metric.name) \(used)/\(limit) (\(formatPercent(metric.percent)))"
    }
    var line = "R2 usage (month to date): " + parts.joined(separator: " · ")
    if !snapshot.unknownActions.isEmpty {
        line += " · unknown ops counted as class A: "
            + snapshot.unknownActions.sorted().joined(separator: ", ")
    }
    switch threshold(for: snapshot) {
    case .normal:
        return ":bar_chart: " + line
    case .warning50:
        return ":warning: R2 free-tier usage past 50% — " + line
    case .warning80:
        return ":warning: R2 free-tier usage past 80% — " + line
            + " — check what is driving this before it bills."
    case .critical95:
        return ":rotating_light: R2 free-tier usage past 95% — " + line
            + " — overage bills from here; trip the kill switch if this is not expected."
    }
}
