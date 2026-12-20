import Vapor

/// Kill-switch interface (Ben, 2026-12-19: "if we hit limits you need to
/// be able to shut down the operation").
///
/// Direction settled by Ben's 2026-12-19 19:06 guardrail addendum:
/// detection alerts at 50/80/95% and AUTO-TRIPS the kill switch at 95%.
/// v1 is the ALERT-ONLY STAGE of that design: the monitor reports and
/// exits nonzero at >=95%, but does not trip anything yet, because the
/// narrowly-scoped credential that can only flip the flag does not exist
/// until Ben creates the Cloudflare account. Next stage: implement
/// `trip` here (flip the repo-committed flag + mirrored R2 object that
/// ingest/scheduler runs check at startup), gated on
/// KILL_SWITCH_MODE=auto-trip. Resume stays Primary-or-Ben only.
public protocol KillSwitch {
    func trip(reason: String, logger: Logger) async throws
}

public struct AlertOnlyKillSwitch: KillSwitch {
    public init() {}
    public func trip(reason: String, logger: Logger) async throws {
        logger.warning(
            "kill switch NOT tripped (alert-only v1): \(reason). "
            + "Trip manually; auto-trip at 95% is the settled design "
            + "(Ben, 2026-12-19) and lands once the scoped credential exists."
        )
    }
}
