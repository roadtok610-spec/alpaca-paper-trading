import Vapor

/// Kill-switch interface (Ben, 2026-12-19: "if we hit limits you need to
/// be able to shut down the operation").
///
/// v1 is ALERT-ONLY: the monitor reports and exits nonzero at >=95%, but
/// does not trip anything. Whether the monitor may auto-trip at the hard
/// 95% line — with its own narrowly-scoped credential that can only flip
/// the flag — is Ben's decision, not yet made. When he decides, implement
/// `trip` here (flip the repo-committed flag + mirrored R2 object that
/// ingest/scheduler runs check at startup) and gate it on
/// KILL_SWITCH_MODE=auto-trip. Resume stays Primary-or-Ben only.
public protocol KillSwitch {
    func trip(reason: String, logger: Logger) async throws
}

public struct AlertOnlyKillSwitch: KillSwitch {
    public init() {}
    public func trip(reason: String, logger: Logger) async throws {
        logger.warning(
            "kill switch NOT tripped (alert-only v1): \(reason). "
            + "Trip manually, or set KILL_SWITCH_MODE=auto-trip once Ben "
            + "approves auto-trip and a scoped credential exists."
        )
    }
}
