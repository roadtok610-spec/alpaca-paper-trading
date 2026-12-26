import Vapor

// configures your application
public func configure(_ app: Application) throws {
    // Hourly usage poll, invoked by GitHub Actions:
    //   swift run Run poll-usage
    // The HTTP server (`swift run Run serve`) is not run in Actions v1;
    // it exists so webhook routes can be added later (Ben, 2026-12-19).
    app.asyncCommands.use(PollUsageCommand(), as: "poll-usage")

    // register routes
    try routes(app)
}
