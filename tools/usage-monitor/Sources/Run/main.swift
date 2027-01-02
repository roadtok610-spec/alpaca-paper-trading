import App
import Foundation
import Vapor

var env = try Environment.detect()
try LoggingSystem.bootstrap(from: &env)

let app = try await Application.make(env)
do {
    try configure(app)
    try await app.execute()
} catch is CriticalThresholdError {
    // >=95% of a free-tier metric, already reported to Slack.
    // Distinct exit code so the Actions failure path fires.
    try? await app.asyncShutdown()
    Foundation.exit(Threshold.critical95.exitCode)
} catch {
    app.logger.error("usage-monitor failed: \(error)")
    try? await app.asyncShutdown()
    Foundation.exit(2)
}
try await app.asyncShutdown()
